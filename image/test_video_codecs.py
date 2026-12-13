# SPDX-FileCopyrightText: 2026 Lumen OS contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Unit tests for lumen-video-codecs (step 1.14c-1, ADR 0025, decision 4): where
# it looks for RPM Fusion's video drivers, which build it picks, which files it
# lets through, and RPM Fusion's key. RPM Fusion doesn't run here: downloads
# are served from files. Where rpmbuild, rpmsign, rpm2archive and gpg are
# installed, as in the lint container, packages shaped like RPM Fusion's are
# built, signed and fetched end to end. `just test` runs them in the lint
# container:
#   python3 -m unittest discover --start-directory image

import hashlib
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import multilib
from test_gaming import fingerprint

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "overlay/usr/libexec/lumen-video-codecs"
KEY = HERE / "overlay/usr/share/pki/lumen/RPM-GPG-KEY-rpmfusion-free-fedora-2020"
# RPM Fusion's free key for Fedora, as RPM Fusion publishes its fingerprint,
# and the SHA-256 of the file copied unchanged from its release package
# (github.com/rpmfusion/rpmfusion-free-release at bf8cce9).
FINGERPRINT = "E9A491A3DE247814E7E067EAE06F8ECDD651FF2E"
KEY_SHA256 = "10fc0a3e1a0307e8088357a31a9c5e4e3d9f9e0b01db2b03b5790d949a47f3b3"


def load():
    loader = importlib.machinery.SourceFileLoader("lumen_video_codecs", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


codecs = load()

LISTING = """<html><body><h1>Index of /kojifiles/packages/mesa-freeworld/26.2.5</h1>
<a href="?C=N;O=D">Name</a> <a href="/kojifiles/packages/mesa-freeworld/">Parent Directory</a>
<a href="1.fc44/">1.fc44/</a> <a href="1.fc45/">1.fc45/</a> <a href="2.fc45/">2.fc45/</a>
<a href="10.fc45/">10.fc45/</a> <a href="1.fc46/">1.fc46/</a> <a href="1.fc45.1/">1.fc45.1/</a>
</body></html>"""


class Key(unittest.TestCase):
    def test_rpm_fusions_free_key(self):
        self.assertEqual(fingerprint(KEY.read_text()), FINGERPRINT)
        self.assertEqual(hashlib.sha256(KEY.read_bytes()).hexdigest(), KEY_SHA256)

    def test_koji_files_its_signed_copies_under_the_end_of_the_fingerprint(self):
        self.assertEqual(codecs.KEY_ID, FINGERPRINT[-8:].lower())
        self.assertEqual(codecs.KEY, "/" + str(KEY.relative_to(HERE / "overlay")))


class Builds(unittest.TestCase):
    def test_the_newest_release_for_this_fedora(self):
        self.assertEqual(codecs.releases(LISTING, ".fc45"), ["10.fc45", "2.fc45", "1.fc45"])
        self.assertEqual(codecs.releases('<a href="1.fc45/">x</a> <a href="1.1.fc45/">y</a>', ".fc45"),
                         ["1.1.fc45", "1.fc45"])
        self.assertEqual(codecs.releases(LISTING, ".fc47"), [])

    def test_releases_sort_as_numbers(self):
        self.assertEqual(sorted(["1.fc45", "1.1.fc45", "10.fc45", "2.fc45"], key=codecs.release_key),
                         ["1.fc45", "1.1.fc45", "2.fc45", "10.fc45"])

    def test_rpm_fusions_server_first_then_its_koji(self):
        server, koji = codecs.sources("26.2.5", "1.fc45", "i686", "45")
        file = "mesa-va-drivers-freeworld-26.2.5-1.fc45.i686.rpm"
        self.assertEqual(server, [
            f"https://download1.rpmfusion.org/free/fedora/updates/45/x86_64/m/{file}",
            f"https://download1.rpmfusion.org/free/fedora/releases/45/Everything/x86_64/os/Packages/m/{file}"])
        base = "https://koji.rpmfusion.org/kojifiles/packages/mesa-freeworld/26.2.5/1.fc45"
        self.assertEqual(koji, (f"{base}/data/signed/d651ff2e/i686/{file}", f"{base}/i686/{file}",
                                f"{base}/data/sigcache/d651ff2e/i686/{file}.sig"))


class Files(unittest.TestCase):
    def test_only_the_driver_folders_licences_and_documents(self):
        for path in ("/usr/lib64/dri-freeworld", "/usr/lib64/dri-freeworld/radeonsi_drv_video.so",
                     "/usr/lib/dri-freeworld/libgallium-26.2.5.so", "/etc/ld.so.conf.d/mesa-freeworld-x86_64.conf",
                     "/usr/share/licenses/mesa-va-drivers-freeworld/docs/mesa.license",
                     "/usr/lib/.build-id/ab/cdef"):
            self.assertTrue(codecs.allowed(path), path)
        for path in ("/usr/bin/vainfo", "/usr/lib64/libgallium-26.2.5.so", "/etc/profile.d/x.sh",
                     "/usr/lib64/dri-freeworld/../../bin/x", "/usr/lib64/dri-freeworldish/x"):
            self.assertFalse(codecs.allowed(path), path)


class Mesa(unittest.TestCase):
    def query(self, out, returncode=0):
        def run(cmd, **kwargs):
            if returncode:
                raise subprocess.CalledProcessError(returncode, cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
        with mock.patch.object(codecs.subprocess, "run", side_effect=run):
            return codecs.image_mesa()

    def test_every_architecture_at_one_version(self):
        self.assertEqual(self.query("26.2.5 1.fc45 x86_64\n26.2.5 1.fc45 i686\n"),
                         ("26.2.5", "1.fc45", ["i686", "x86_64"]))

    def test_two_versions_or_none_stop_it(self):
        with self.assertRaisesRegex(codecs.Error, "more than one Mesa"):
            self.query("26.2.5 1.fc45 x86_64\n26.2.6 1.fc45 i686\n")
        with self.assertRaisesRegex(codecs.Error, "no Mesa"):
            self.query("", returncode=1)


class CommandLine(unittest.TestCase):
    def run_main(self, *args):
        with (mock.patch.object(codecs.sys, "stdout"), mock.patch.object(codecs.sys, "stderr")):
            return codecs.main(["lumen-video-codecs", *args])

    def test_usage(self):
        self.assertEqual(self.run_main(), 2)
        self.assertEqual(self.run_main("fetch"), 2)
        self.assertEqual(self.run_main("on"), 2)

    def test_no_build_yet_has_its_own_exit_status(self):
        with mock.patch.object(codecs, "fetch", side_effect=codecs.NotYet("not yet")):
            self.assertEqual(self.run_main("fetch", "/nonexistent/x"), 3)
        with mock.patch.object(codecs, "fetch", side_effect=codecs.Error("broken")):
            self.assertEqual(self.run_main("fetch", "/nonexistent/x"), 1)


TOOLS = ("rpmbuild", "rpmsign", "rpmkeys", "rpm2archive", "gpg")


@unittest.skipUnless(all(shutil.which(tool) for tool in TOOLS),
                     "needs rpmbuild, rpmsign, rpmkeys, rpm2archive and gpg, which the lint container has")
class Fetch(unittest.TestCase):
    """fetch() end to end, with packages built and signed like RPM Fusion's, served from files."""

    VERSION, RELEASE = "26.2.5", "1.fc45"
    SPEC = """Name: mesa-va-drivers-freeworld
Version: 26.2.5
Release: 1.fc45
Summary: A stand-in for RPM Fusion's package
License: MIT
AutoReqProv: no
%global debug_package %{{nil}}
%global __os_install_post %{{nil}}
%description
A stand-in.
%install
mkdir -p %{{buildroot}}/usr/lib64/dri-freeworld %{{buildroot}}/etc/ld.so.conf.d {extra_dir}
echo driver >%{{buildroot}}/usr/lib64/dri-freeworld/radeonsi_drv_video.so
echo gallium >%{{buildroot}}/usr/lib64/dri-freeworld/{gallium}
echo /usr/lib64/dri-freeworld >%{{buildroot}}/etc/ld.so.conf.d/mesa-freeworld-x86_64.conf
{extra_file}
%files
/usr/lib64/dri-freeworld
/etc/ld.so.conf.d/mesa-freeworld-x86_64.conf
{extra_list}
"""

    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp(prefix="lumen-codecs-"))
        cls.gnupg = cls.dir / "gnupg"
        cls.gnupg.mkdir(mode=0o700)
        env = dict(os.environ, GNUPGHOME=str(cls.gnupg))
        cls.quiet = {"check": True, "capture_output": True, "env": env}
        for name in ("RPM Fusion stand-in", "Someone else"):
            subprocess.run(["gpg", "--batch", "--passphrase", "", "--quick-gen-key", name, "rsa2048", "sign", "1d"],
                           **cls.quiet)
        cls.key = cls.dir / "key.asc"
        cls.key.write_bytes(subprocess.run(["gpg", "--armor", "--export", "RPM Fusion stand-in"], **cls.quiet).stdout)
        cls.good = cls.build("good", "libgallium-26.2.5.so")
        cls.unsigned = cls.build("good", "libgallium-26.2.5.so", signer=None, copy="unsigned")
        cls.evil = cls.build("evil", "libgallium-26.2.5.so", extra="/usr/bin/vainfo")
        cls.stale = cls.build("stale", "libgallium-26.2.4.so")
        cls.stranger = cls.build("stranger", "libgallium-26.2.5.so", signer="Someone else")

    @classmethod
    def build(cls, name, gallium, extra=None, signer="RPM Fusion stand-in", copy=None):
        """Build NAME's package once, and return a copy of it signed by SIGNER (or unsigned, with COPY named)."""
        spec = cls.dir / f"{name}.spec"
        spec.write_text(cls.SPEC.format(
            gallium=gallium, extra_dir=f"%{{buildroot}}{os.path.dirname(extra)}" if extra else "",
            extra_file=f"echo x >%{{buildroot}}{extra}" if extra else "", extra_list=extra or ""))
        top = cls.dir / f"top-{name}"
        if not top.exists():
            subprocess.run(["rpmbuild", "-bb", "--target", "x86_64", "--define", f"_topdir {top}", str(spec)],
                           **cls.quiet)
        built = next((top / "RPMS").glob("*/*.rpm"))
        path = cls.dir / f"{name}-{copy or signer.replace(' ', '-')}.rpm"
        shutil.copyfile(built, path)
        if signer:
            subprocess.run(["rpmsign", "--addsign", "--define", f"_gpg_name {signer}",
                            "--define", f"_gpg_path {cls.gnupg}", str(path)], **cls.quiet)
        return path

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def fetch(self, served):
        """Run fetch() with the URLs in SERVED answering from files; return (dest, record, URLs asked for)."""
        asked = []

        def download(url, path):
            asked.append(url)
            if url not in served:
                return False
            source = served[url]
            if isinstance(source, Path):
                source = source.read_bytes()
            Path(path).write_bytes(source.encode() if isinstance(source, str) else source)
            return True
        dest = self.dir / f"out-{len(os.listdir(self.dir))}"
        with (mock.patch.object(codecs, "image_mesa", return_value=(self.VERSION, "1.fc45", ["x86_64"])),
              mock.patch.object(codecs, "target", return_value=("45", ".fc45")),
              mock.patch.object(codecs, "KEY", str(self.key)),
              mock.patch.object(codecs.multilib, "download", side_effect=download),
              mock.patch.object(codecs.sys, "stdout")):
            record = codecs.fetch(str(dest))
        return dest, record, asked

    def listing(self):
        return {f"{codecs.KOJI}/mesa-freeworld/26.2.5/": LISTING.replace("10.fc45", "0.fc45")
                .replace("2.fc45", "0.1.fc45")}

    def urls(self):
        return codecs.sources(self.VERSION, self.RELEASE, "x86_64", "45")

    def test_from_rpm_fusions_server(self):
        server, _koji = self.urls()
        dest, record, asked = self.fetch({**self.listing(), server[0]: self.good})
        self.assertEqual((dest / "usr/lib64/dri-freeworld/radeonsi_drv_video.so").read_text(), "driver\n")
        self.assertEqual((dest / "usr/lib64/dri-freeworld/libgallium-26.2.5.so").read_text(), "gallium\n")
        self.assertTrue((dest / "etc/ld.so.conf.d/mesa-freeworld-x86_64.conf").is_file())
        self.assertEqual(record, json.loads((dest / codecs.RECORD).read_text()))
        self.assertEqual(record["build"], "mesa-freeworld-26.2.5-1.fc45")
        self.assertEqual(record["packages"], {"x86_64": server[0]})
        self.assertEqual(record["libgallium"], {"x86_64": "libgallium-26.2.5.so"})
        self.assertNotIn(server[1], asked)

    def test_from_koji_when_the_server_has_moved_on(self):
        _server, koji = self.urls()
        dest, record, _asked = self.fetch({**self.listing(), koji[0]: self.good})
        self.assertEqual(record["packages"], {"x86_64": koji[0]})
        self.assertTrue((dest / "usr/lib64/dri-freeworld/radeonsi_drv_video.so").is_file())

    def test_rpm_fusions_key_alone_decides(self):
        server, _koji = self.urls()
        with self.assertRaisesRegex(codecs.Error, "isn't signed with RPM Fusion's key"):
            self.fetch({**self.listing(), server[0]: self.stranger})
        with self.assertRaisesRegex(codecs.Error, "isn't signed with RPM Fusion's key"):
            self.fetch({**self.listing(), server[0]: self.unsigned})

    def test_files_outside_the_driver_folders_stop_it(self):
        server, _koji = self.urls()
        with self.assertRaisesRegex(codecs.Error, "outside its driver folders: /usr/bin/vainfo"):
            self.fetch({**self.listing(), server[0]: self.evil})

    def test_another_mesas_libgallium_stops_it(self):
        server, _koji = self.urls()
        with self.assertRaisesRegex(codecs.Error, "libgallium-26.2.4.so, not libgallium-26.2.5.so"):
            self.fetch({**self.listing(), server[0]: self.stale})

    def test_no_build_for_this_fedora_yet(self):
        with self.assertRaisesRegex(codecs.NotYet, "no build of its video drivers for Mesa 26.2.5 on Fedora 45"):
            self.fetch({f"{codecs.KOJI}/mesa-freeworld/26.2.5/": LISTING.replace(".fc45", ".fc44")})
        # No folder for this Mesa version, but the package's folder is there.
        with self.assertRaises(codecs.NotYet):
            self.fetch({f"{codecs.KOJI}/mesa-freeworld/": "<html></html>"})

    def test_a_koji_it_cant_read_isnt_taken_for_no_build(self):
        with self.assertRaisesRegex(codecs.Error, "Koji can't be read"):
            self.fetch({})

    def test_the_build_joined_with_its_signature_header_when_koji_pruned_the_copy(self):
        _server, koji = self.urls()
        signed = self.good.read_bytes()
        size = multilib.header_size(signed, multilib.LEAD_SIZE)
        dest, record, _asked = self.fetch({
            **self.listing(), koji[1]: self.unsigned, koji[2]: signed[multilib.LEAD_SIZE:multilib.LEAD_SIZE + size]})
        self.assertEqual(record["packages"], {"x86_64": koji[1]})
        self.assertTrue((dest / "usr/lib64/dri-freeworld/radeonsi_drv_video.so").is_file())

    def test_a_build_neither_source_has(self):
        with self.assertRaisesRegex(codecs.Error, "neither its server nor its Koji"):
            self.fetch(self.listing())


if __name__ == "__main__":
    unittest.main()
