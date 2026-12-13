# SPDX-FileCopyrightText: 2026 Lumen OS contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Unit tests for multilib.py: how it sorts what dnf would install, where it
# finds a build on Koji, how it puts a signed copy back together, and the
# checks after installing. dnf and Koji don't run here; install() and fetch()
# are tested with them stood in. Where rpmbuild, rpmsign and gpg are installed,
# as in the lint container, a real package is built, signed and put back
# together too. `just test` runs them in the lint container:
#   python3 -m unittest discover --start-directory image

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import multilib

MESA = "0:25.2.5-1.fc44"
NEWER = "0:25.2.6-1.fc44"
HAVE = {
    ("mesa-dri-drivers", "x86_64"): MESA,
    ("mesa-filesystem", "x86_64"): MESA,
    ("glibc", "x86_64"): "0:2.42-5.fc44",
    ("kwin", "x86_64"): "0:6.7.5-1.fc44",
}


class Parse(unittest.TestCase):
    def test_reads_rpms_query_lines(self):
        text = "glibc x86_64 0:2.42-5.fc44\nglibc i686 0:2.42-5.fc44\n\n"
        self.assertEqual(multilib.parse(text), {("glibc", "x86_64"): "0:2.42-5.fc44",
                                                ("glibc", "i686"): "0:2.42-5.fc44"})

    def test_version_release_drops_the_epoch(self):
        self.assertEqual(multilib.version_release(MESA), "25.2.5-1.fc44")
        self.assertEqual(multilib.version_release("2:1.6.3-2.fc44"), "1.6.3-2.fc44")


class Plan(unittest.TestCase):
    def test_a_32bit_twin_at_the_images_version_is_kept(self):
        files = {"/d/a.rpm": ("mesa-dri-drivers", "i686", MESA), "/d/b.rpm": ("steam", "x86_64", "0:1.0.0.87-4.fc44")}
        self.assertEqual(multilib.plan(files, HAVE), (["/d/a.rpm", "/d/b.rpm"], [], []))

    def test_a_newer_32bit_twin_is_fetched_at_the_images_version(self):
        files = {"/d/a.rpm": ("mesa-dri-drivers", "i686", NEWER)}
        self.assertEqual(multilib.plan(files, HAVE), ([], [("mesa-dri-drivers", MESA)], []))

    def test_an_upgrade_of_an_installed_package_is_dropped(self):
        files = {"/d/f.rpm": ("mesa-filesystem", "x86_64", NEWER), "/d/l.rpm": ("libnsl", "i686", "0:2.0.1-4.fc44")}
        keep, fetch, dropped = multilib.plan(files, HAVE)
        self.assertEqual((keep, fetch), (["/d/l.rpm"], []))  # A 32-bit package with no twin comes as it is.
        self.assertEqual(dropped, [f"mesa-filesystem.x86_64 {MESA} -> {NEWER}"])


class Checks(unittest.TestCase):
    def test_mismatched_twins_are_named(self):
        have = {**HAVE, ("mesa-dri-drivers", "i686"): NEWER, ("glibc", "i686"): "0:2.42-5.fc44"}
        self.assertEqual(multilib.mismatches(have), [f"mesa-dri-drivers: i686 {NEWER}, x86_64 {MESA}"])

    def test_source_package_names(self):
        self.assertEqual(multilib.source_nvr("mesa-25.2.5-1.fc44.src.rpm"), ("mesa", "25.2.5", "1.fc44"))
        self.assertEqual(multilib.source_nvr("xorg-x11-server-Xwayland-24.1.9-1.fc44.src.rpm"),
                         ("xorg-x11-server-Xwayland", "24.1.9", "1.fc44"))
        with self.assertRaises(multilib.MultilibError):
            multilib.source_nvr("(none)")

    def test_key_id_from_rpms_signature_line(self):
        self.assertEqual(multilib.key_id("RSA/SHA256, Mon Oct 26 2026, Key ID 829B606631645531"), "31645531")
        with self.assertRaises(multilib.MultilibError):
            multilib.key_id("(none)")

    def test_kojis_signed_copy(self):
        self.assertEqual(
            multilib.koji_url("mesa-25.2.5-1.fc44.src.rpm", "31645531", "mesa-dri-drivers", MESA),
            "https://kojipkgs.fedoraproject.org/packages/mesa/25.2.5/1.fc44/data/signed/31645531/i686/"
            "mesa-dri-drivers-25.2.5-1.fc44.i686.rpm")

    def test_kojis_build_and_signature_header(self):
        """Koji's pathinfo.rpm() and pathinfo.sighdr(), which koji-gc keeps when it prunes the signed copy."""
        base = "https://kojipkgs.fedoraproject.org/packages/mesa/26.2.5/1.fc45"
        self.assertEqual(
            multilib.koji_urls("mesa-26.2.5-1.fc45.src.rpm", "f577861e", "mesa-dri-drivers", "0:26.2.5-1.fc45"),
            (f"{base}/data/signed/f577861e/i686/mesa-dri-drivers-26.2.5-1.fc45.i686.rpm",
             f"{base}/i686/mesa-dri-drivers-26.2.5-1.fc45.i686.rpm",
             f"{base}/data/sigcache/f577861e/i686/mesa-dri-drivers-26.2.5-1.fc45.i686.rpm.sig"))


def header(entries, store, fill=b"h"):
    """An RPM header with ENTRIES index entries and STORE bytes of data, padded to 8 bytes."""
    data = multilib.HEADER_MAGIC + bytes(4) + entries.to_bytes(4, "big") + store.to_bytes(4, "big")
    data += fill * (16 * entries + store)
    return data + bytes((8 - len(data) % 8) % 8)


def package(signature, rest=b"main header and payload"):
    """An RPM file: the lead, a signature header, and the main header with the payload."""
    return multilib.LEAD_MAGIC + bytes(multilib.LEAD_SIZE - 4) + signature + multilib.HEADER_MAGIC + rest


class Splice(unittest.TestCase):
    """Putting a signed copy back together: the file as built, with the signature header Koji keeps."""

    def test_header_sizes_include_the_padding(self):
        self.assertEqual(multilib.header_size(header(2, 3), 0), 56)  # 16 + 32 + 3, padded to 56.
        self.assertEqual(multilib.header_size(header(1, 8), 0), 40)  # Already a multiple of 8.

    def test_the_signature_header_is_replaced_and_the_rest_kept(self):
        built, signature = package(header(3, 100, b"d")), header(5, 517, b"s")
        spliced = multilib.splice_signature(built, signature)
        self.assertEqual(spliced, package(signature))
        self.assertTrue(spliced.endswith(multilib.HEADER_MAGIC + b"main header and payload"))

    def test_refuses_what_isnt_an_rpm_or_a_header(self):
        with self.assertRaisesRegex(multilib.MultilibError, "not an RPM package"):
            multilib.splice_signature(b"<html>Not Found</html>" + bytes(200), header(1, 8))
        with self.assertRaisesRegex(multilib.MultilibError, "no RPM header"):
            multilib.splice_signature(package(header(1, 8)), b"<html>Not Found</html>")
        with self.assertRaisesRegex(multilib.MultilibError, "not the 40 its index says"):
            multilib.splice_signature(package(header(1, 8)), header(1, 8) + bytes(8))
        lead = multilib.LEAD_MAGIC + bytes(multilib.LEAD_SIZE - 4)
        with self.assertRaisesRegex(multilib.MultilibError, "main header isn't where"):
            multilib.splice_signature(lead + header(1, 8) + b"not a header", header(1, 8))
        with self.assertRaisesRegex(multilib.MultilibError, "cut short"):
            multilib.header_size(multilib.HEADER_MAGIC + bytes(6), 0)


@unittest.skipUnless(all(shutil.which(tool) for tool in ("rpmbuild", "rpmsign", "rpmkeys", "gpg")),
                     "needs rpmbuild, rpmsign, rpmkeys and gpg, which the lint container has")
class RealPackages(unittest.TestCase):
    """A package built and signed with rpm's own tools, as Fedora's are, then put back together."""

    SPEC = """Name: lumen-test
Version: {version}
Release: 1
Summary: A package for multilib.py's tests
License: GPL-3.0-or-later
BuildArch: noarch
%description
A package for multilib.py's tests.
%install
mkdir -p %{{buildroot}}/usr/share/lumen-test
echo {version} >%{{buildroot}}/usr/share/lumen-test/version
%files
/usr/share/lumen-test/version
"""

    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp(prefix="lumen-rpm-"))
        env = dict(os.environ, GNUPGHOME=str(cls.dir / "gnupg"))
        (cls.dir / "gnupg").mkdir(mode=0o700)
        quiet = {"check": True, "capture_output": True, "env": env}
        subprocess.run(["gpg", "--batch", "--passphrase", "", "--quick-gen-key",
                        "Lumen test key <test@example.invalid>", "rsa2048", "sign", "1d"], **quiet)
        for version in (1, 2):
            spec = cls.dir / f"lumen-test-{version}.spec"
            spec.write_text(cls.SPEC.format(version=version))
            subprocess.run(["rpmbuild", "-bb", "--define", f"_topdir {cls.dir / 'top'}", str(spec)], **quiet)
        rpms = cls.dir / "top" / "RPMS" / "noarch"
        cls.built = (rpms / "lumen-test-1-1.noarch.rpm").read_bytes()
        cls.other = (rpms / "lumen-test-2-1.noarch.rpm").read_bytes()
        signed = cls.dir / "signed.rpm"
        signed.write_bytes(cls.built)
        subprocess.run(["rpmsign", "--addsign", "--define", "_gpg_name Lumen test key",
                        "--define", f"_gpg_path {cls.dir / 'gnupg'}", str(signed)], **quiet)
        cls.signed = signed.read_bytes()
        key = cls.dir / "key.asc"
        key.write_bytes(subprocess.run(["gpg", "--armor", "--export", "Lumen test key"], **quiet).stdout)
        cls.db = cls.dir / "rpmdb"
        cls.db.mkdir()
        subprocess.run(["rpmkeys", "--dbpath", str(cls.db), "--import", str(key)], **quiet)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def checksig(self, data, name):
        path = self.dir / name
        path.write_bytes(data)
        return subprocess.run(["rpmkeys", "--dbpath", str(self.db), "--checksig", str(path)],
                              capture_output=True, text=True).stdout

    def signature_header(self):
        return self.signed[multilib.LEAD_SIZE:multilib.LEAD_SIZE + multilib.header_size(self.signed, multilib.LEAD_SIZE)]

    def test_signing_changes_only_the_signature_header(self):
        """What Koji relies on: the main header and payload of the signed copy are the file as built."""
        def rest(data):
            return data[multilib.LEAD_SIZE + multilib.header_size(data, multilib.LEAD_SIZE):]
        self.assertNotEqual(self.signed, self.built)
        self.assertEqual(rest(self.signed), rest(self.built))

    def test_the_signed_copy_comes_back_byte_for_byte(self):
        spliced = multilib.splice_signature(self.built, self.signature_header())
        self.assertEqual(spliced, self.signed)
        self.assertIn("signatures OK", self.checksig(spliced, "spliced.rpm"))

    def test_another_packages_signature_header_fails_the_check(self):
        spliced = multilib.splice_signature(self.other, self.signature_header())
        self.assertNotIn("signatures OK", self.checksig(spliced, "wrong.rpm"))
        # verify() refuses it, with rpmkeys reading the test's key.
        real_run = subprocess.run

        def run(cmd, **kwargs):
            return real_run(cmd[:1] + ["--dbpath", str(self.db)] + cmd[1:], **kwargs)
        with (self.assertRaisesRegex(multilib.MultilibError, "fails its signature check"),
              mock.patch.object(multilib.subprocess, "run", side_effect=run)):
            multilib.verify(str(self.dir / "wrong.rpm"))


class Signatures(unittest.TestCase):
    def checked(self, stdout, returncode=0):
        result = subprocess.CompletedProcess([], returncode, stdout=stdout, stderr="")
        with mock.patch.object(multilib.subprocess, "run", return_value=result):
            multilib.verify("/d/steam.rpm")

    def test_a_signed_package_passes(self):
        self.checked("/d/steam.rpm: digests signatures OK\n")

    def test_an_unsigned_package_fails_though_rpm_passes_it(self):
        with self.assertRaises(multilib.MultilibError):
            self.checked("/d/steam.rpm: digests OK\n")

    def test_a_package_signed_with_an_unknown_key_fails(self):
        with self.assertRaises(multilib.MultilibError):
            self.checked("/d/steam.rpm: digests SIGNATURES NOT OK\n", returncode=1)

    def test_imports_the_keys_of_enabled_repositories(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            key = Path(d, "RPM-GPG-KEY-fedora-44-x86_64")
            key.write_text("key")
            other = Path(d, "RPM-GPG-KEY-other")
            other.write_text("key")
            repo = Path(d, "fedora.repo")
            repo.write_text(f"[fedora]\nenabled=1\ngpgkey=file://{d}/RPM-GPG-KEY-fedora-$releasever-$basearch\n"
                            f"[off]\nenabled=0\ngpgkey=file://{other}\n"
                            f"[updates]\ngpgkey=file://{d}/RPM-GPG-KEY-fedora-$releasever_major-$basearch "
                            "https://example.org/key\n")
            runs = []

            def run(cmd, **kwargs):
                runs.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, stdout="44\n", stderr="")
            with (mock.patch.object(multilib.glob, "glob", return_value=[str(repo)]),
                  mock.patch.object(multilib.subprocess, "run", side_effect=run)):
                self.assertEqual(multilib.import_keys(), [str(key)])
            self.assertEqual(runs[-1], ["rpmkeys", "--import", str(key)])


class FetchLike(unittest.TestCase):
    def test_kernel_devel_at_the_kernels_version_from_koji(self):
        calls = []

        def run(cmd, **kwargs):
            calls.append(cmd)
            if cmd[:2] == ["rpm", "--query"] and cmd[3] == multilib.QUERY:
                return subprocess.CompletedProcess(cmd, 0, stdout="kernel-core x86_64 0:7.2.13-300.fc45\n", stderr="")
            if cmd[:2] == ["rpm", "--query"]:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="kernel-7.2.13-300.fc45.src.rpm\nRSA/SHA256, Mon, Key ID 829b6066c8ac4916\n", stderr="")
            if "download" in cmd:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")  # The mirrors have moved on.
            if cmd[:2] == ["rpmkeys", "--checksig"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="x: digests signatures OK\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="45\n", stderr="")
        with (mock.patch.object(multilib.subprocess, "run", side_effect=run),
              mock.patch.object(multilib.glob, "glob", return_value=[])):
            path = multilib.fetch_like("kernel-devel", "kernel-core", "/d")
        self.assertEqual(path, "/d/kernel-devel-7.2.13-300.fc45.x86_64.rpm")
        curl = next(c for c in calls if c[0] == "curl")
        self.assertEqual(curl[-1], "https://kojipkgs.fedoraproject.org/packages/kernel/7.2.13/300.fc45/data/signed/"
                                   "c8ac4916/x86_64/kernel-devel-7.2.13-300.fc45.x86_64.rpm")
        self.assertIn(["rpmkeys", "--checksig", path], calls)


class FetchFromKoji(unittest.TestCase):
    """fetch() when the mirrors have moved on: Koji's signed copy, or the build put back together."""

    def setUp(self):
        self.dest = tempfile.mkdtemp(prefix="lumen-fetch-")
        self.addCleanup(shutil.rmtree, self.dest, ignore_errors=True)
        self.served = {}  # url -> bytes Koji serves
        self.urls = multilib.koji_urls("mesa-26.2.5-1.fc45.src.rpm", "f577861e", "mesa-dri-drivers",
                                       "0:26.2.5-1.fc45")

    def run_fetch(self):
        def run(cmd, **kwargs):
            if cmd[0] == "dnf":
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")  # Not in the mirrors.
            if cmd[0] == "rpm":
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="mesa-26.2.5-1.fc45.src.rpm\nRSA/SHA256, Mon, Key ID 7a8b9c0df577861e\n", stderr="")
            if cmd[0] == "curl":
                url, path = cmd[-1], cmd[cmd.index("--output") + 1]
                if url not in self.served:
                    return subprocess.CompletedProcess(cmd, 22, stdout="", stderr="404")
                Path(path).write_bytes(self.served[url])
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            raise AssertionError(cmd)
        with mock.patch.object(multilib.subprocess, "run", side_effect=run):
            return multilib.fetch("mesa-dri-drivers", "0:26.2.5-1.fc45", self.dest)

    def test_the_signed_copy_when_koji_still_has_it(self):
        self.served[self.urls[0]] = b"signed"
        path = self.run_fetch()
        self.assertEqual(Path(path).read_bytes(), b"signed")
        self.assertEqual(os.listdir(self.dest), ["mesa-dri-drivers-26.2.5-1.fc45.i686.rpm"])

    def test_the_build_and_its_signature_header_when_the_copy_is_pruned(self):
        signature = header(7, 300, b"s")
        self.served[self.urls[1]] = package(header(2, 40, b"d"))
        self.served[self.urls[2]] = signature
        path = self.run_fetch()
        self.assertEqual(Path(path).read_bytes(), package(signature))
        self.assertEqual(os.listdir(self.dest), ["mesa-dri-drivers-26.2.5-1.fc45.i686.rpm"])  # No parts left.

    def test_says_where_it_looked_when_koji_has_neither(self):
        self.served[self.urls[1]] = package(header(2, 40))
        with self.assertRaises(multilib.MultilibError) as caught:
            self.run_fetch()
        for url in self.urls:
            self.assertIn(url, str(caught.exception))
        self.assertEqual(os.listdir(self.dest), [])


class Install(unittest.TestCase):
    """install() with dnf, rpm and curl stood in: the mirrors have an older Mesa than dnf picks first."""

    def setUp(self):
        self.have = dict(HAVE)
        self.calls = []
        patches = [
            mock.patch.object(multilib, "installed", side_effect=lambda: dict(self.have)),
            mock.patch.object(multilib, "headers", side_effect=self.headers),
            mock.patch.object(multilib, "downloaded", side_effect=lambda d: [f"{d}/mesa-dri-drivers.i686.rpm",
                                                                            f"{d}/steam.rpm"]),
            mock.patch.object(multilib.subprocess, "run", side_effect=self.fake_run),
            mock.patch.object(multilib.glob, "glob", side_effect=self.glob),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.fetched = []

    def headers(self, paths):
        return {p: ("mesa-dri-drivers", "i686", NEWER) if "mesa" in p else ("steam", "x86_64", "0:1.0.0.87-4.fc44")
                for p in paths}

    def glob(self, pattern):
        if pattern.endswith("exact/*.rpm"):
            return list(self.fetched)
        return []

    def fake_run(self, cmd, **kwargs):
        self.calls.append(cmd)
        if cmd[:2] == ["rpm", "--eval"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="44\n", stderr="")
        if cmd[:2] == ["rpmkeys", "--checksig"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{cmd[2]}: digests signatures OK\n", stderr="")
        if "download" in cmd and "--resolve" not in cmd:
            self.fetched.append(cmd[-1] + ".rpm")
        if "--disablerepo=*" in cmd:
            self.have[("steam", "x86_64")] = "0:1.0.0.87-4.fc44"
            self.have[("mesa-dri-drivers", "i686")] = MESA
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    def test_installs_the_32bit_build_at_the_images_version(self):
        multilib.install(["steam"])
        self.assertIn("--resolve", self.calls[0])
        checked = [c[2] for c in self.calls if c[:2] == ["rpmkeys", "--checksig"]]
        self.assertEqual(len(checked), 2)  # Every file, Steam's included.
        final = self.calls[-1]
        self.assertIn("--disablerepo=*", final)
        self.assertIn("mesa-dri-drivers-25.2.5-1.fc44.i686.rpm", final)
        self.assertTrue(any(a.endswith("/steam.rpm") for a in final))
        # dnf's first pick, the newer Mesa, is left out.
        self.assertFalse(any(a.endswith("mesa-dri-drivers.i686.rpm") for a in final))

    def test_stops_when_the_twins_still_differ(self):
        def run(cmd, **kwargs):
            result = self.fake_run(cmd, **kwargs)
            if "--disablerepo=*" in cmd:
                self.have[("mesa-dri-drivers", "i686")] = NEWER
            return result
        multilib.subprocess.run.side_effect = run
        with self.assertRaises(multilib.MultilibError) as caught:
            multilib.install(["steam"])
        self.assertIn("32-bit and 64-bit builds differ: mesa-dri-drivers", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
