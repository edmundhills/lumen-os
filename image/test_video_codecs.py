# SPDX-FileCopyrightText: 2026 Lumen OS contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Unit tests for lumen-video-codecs (step 1.14c-1, ADR 0025, decision 4): where
# it looks for RPM Fusion's video drivers, which build it picks, which files it
# lets through, RPM Fusion's key, and turning the drivers on and off (step
# 1.14c-2). RPM Fusion doesn't run here: downloads
# are served from files. Where rpmbuild, rpmsign, rpm2archive and gpg are
# installed, as in the lint container, packages shaped like RPM Fusion's are
# built, signed and fetched end to end. `just test` runs them in the lint
# container:
#   python3 -m unittest discover --start-directory image

import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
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

UPDATES = "https://download1.rpmfusion.org/free/fedora/updates/45/x86_64/m/"
RELEASE = "https://download1.rpmfusion.org/free/fedora/releases/45/Everything/x86_64/os/Packages/m/"


def listing(*files):
    """A folder listing of RPM Fusion's server, as Apache writes it."""
    rows = "".join(f'<tr><td><a href="{f}">{f}</a></td><td>2026-12-10 08:12</td></tr>\n' for f in files)
    return f'<html><body><h1>Index of /free/fedora</h1><table><tr><th><a href="?C=N;O=D">Name</a></th></tr>\n{rows}</table>'


class Key(unittest.TestCase):
    def test_rpm_fusions_free_key(self):
        self.assertEqual(fingerprint(KEY.read_text()), FINGERPRINT)
        self.assertEqual(hashlib.sha256(KEY.read_bytes()).hexdigest(), KEY_SHA256)

    def test_the_key_the_command_reads_is_the_one_in_the_overlay(self):
        self.assertEqual(codecs.KEY, "/" + str(KEY.relative_to(HERE / "overlay")))


class Builds(unittest.TestCase):
    def test_rpm_fusions_updates_then_its_release(self):
        self.assertEqual(codecs.folders("45"), [UPDATES, RELEASE])

    def test_reads_the_package_from_a_listing(self):
        page = listing("mesa-va-drivers-freeworld-26.2.5-1.fc45.x86_64.rpm",
                       "mesa-va-drivers-freeworld-26.2.5-1.fc45.i686.rpm",
                       "mesa-vdpau-drivers-freeworld-26.2.5-1.fc45.x86_64.rpm", "mpv-0.40.0-3.fc45.x86_64.rpm")
        self.assertEqual(codecs.builds(page, UPDATES), {
            ("26.2.5", "1.fc45", "x86_64"): UPDATES + "mesa-va-drivers-freeworld-26.2.5-1.fc45.x86_64.rpm",
            ("26.2.5", "1.fc45", "i686"): UPDATES + "mesa-va-drivers-freeworld-26.2.5-1.fc45.i686.rpm"})

    def test_the_newest_release_of_the_images_version_with_every_architecture(self):
        found = {(v, r, a): "url" for v, r, a in [
            ("26.2.5", "1.fc45", "x86_64"), ("26.2.5", "1.fc45", "i686"),
            ("26.2.5", "2.fc45", "x86_64"), ("26.2.5", "10.fc45", "x86_64"), ("26.2.5", "10.fc45", "i686"),
            ("26.2.6", "1.fc45", "x86_64"), ("26.2.5", "1.fc44", "x86_64")]}
        self.assertEqual(codecs.choose(found, "26.2.5", ".fc45", ["x86_64"]), "10.fc45")
        self.assertEqual(codecs.choose(found, "26.2.5", ".fc45", ["i686", "x86_64"]), "10.fc45")
        del found[("26.2.5", "10.fc45", "i686")]
        self.assertEqual(codecs.choose(found, "26.2.5", ".fc45", ["i686", "x86_64"]), "1.fc45")
        self.assertIsNone(codecs.choose(found, "26.2.4", ".fc45", ["x86_64"]))
        self.assertIsNone(codecs.choose(found, "26.2.5", ".fc47", ["x86_64"]))

    def test_releases_sort_as_rpm_sorts_them(self):
        self.assertEqual(sorted(["1.fc45", "1.1.fc45", "10.fc45", "2.fc45"], key=codecs.release_key),
                         ["1.fc45", "1.1.fc45", "2.fc45", "10.fc45"])


class Files(unittest.TestCase):
    def test_only_the_driver_folders_licences_and_documents(self):
        for path in ("/usr/lib64/dri-freeworld", "/usr/lib64/dri-freeworld/radeonsi_drv_video.so",
                     "/usr/lib/dri-freeworld/libgallium-26.2.5.so", "/etc/ld.so.conf.d/mesa-freeworld-x86_64.conf",
                     "/usr/share/licenses/mesa-va-drivers-freeworld/docs/mesa.license",
                     "/usr/share/metainfo/org.mesa3d.vaapi.freeworld.metainfo.xml",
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
        self.assertEqual(self.run_main("on", "now"), 2)
        self.assertEqual(self.run_main("start-up"), 2)

    def test_no_build_yet_has_its_own_exit_status(self):
        with mock.patch.object(codecs, "fetch", side_effect=codecs.NotYet("not yet")):
            self.assertEqual(self.run_main("fetch", "/nonexistent/x"), 3)
        with mock.patch.object(codecs, "fetch", side_effect=codecs.Error("broken")):
            self.assertEqual(self.run_main("fetch", "/nonexistent/x"), 1)


class OnAndOff(unittest.TestCase):
    """on, off, start and update, on folders of the test's own; mount, umount and ldconfig only pretend."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="lumen-codecs-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.state = self.dir / "codecs"
        self.mountinfo = self.dir / "mountinfo"
        self.mounts, self.cache, self.ran, self.failing = [], set(), [], None
        self.mesa = ("26.2.5", "1.fc45", ["i686", "x86_64"])
        self.offered = "26.2.5"  # The version RPM Fusion's server has.
        self.write_mounts()
        for name, value in (("STATE", str(self.state)), ("MOUNTINFO", str(self.mountinfo)),
                            ("image_mesa", lambda: self.mesa), ("fetch", self.fetch)):
            patch = mock.patch.object(codecs, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        for target, name, value in ((codecs.subprocess, "run", self.run_command), (codecs.os, "geteuid", lambda: 0),
                                    (codecs, "label", lambda folder: self.ran.append(["label"]))):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def write_mounts(self):
        lines = ["25 1 0:23 / / rw - btrfs /dev/vda3 rw"]
        lines += [f"99 25 0:23 /x {m} ro,nosuid,nodev - btrfs /dev/vda3 rw" for m in self.mounts]
        self.mountinfo.write_text("\n".join(lines) + "\n")

    def run_command(self, cmd, **_kwargs):
        self.ran.append(cmd)
        if self.failing in (cmd[0], cmd[-1]):
            raise subprocess.CalledProcessError(32, cmd)
        out = ""
        if cmd[0] == "mount":
            self.assertEqual(cmd[2], "bind,ro,nosuid,nodev")
            self.assertTrue(Path(cmd[3]).is_dir(), cmd[3])
            self.mounts.append(cmd[4])
        elif cmd[0] == "umount":
            self.mounts.remove(cmd[-1])
        elif cmd == ["ldconfig"]:
            self.cache = {f"{m}/libgallium-{self.mesa[0]}.so" for m in self.mounts}
        elif cmd[0] == "ldconfig":
            out = "".join(f"\tlibgallium.so (libc6) => {path}\n" for path in sorted(self.cache))
        else:
            raise AssertionError(f"unexpected command {cmd}")
        self.write_mounts()
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    def fetch(self, dest):
        version, release, arches = self.mesa
        if self.offered != version:
            raise codecs.NotYet("RPM Fusion has no build")
        for arch in arches:
            folder = Path(dest + codecs.FOLDERS[arch])
            folder.mkdir(parents=True)
            (folder / f"libgallium-{version}.so").touch()
        Path(dest, codecs.RECORD).write_text(json.dumps({
            "mesa": f"{version}-{release}", "libgallium": {arch: f"libgallium-{version}.so" for arch in arches}}))

    def command(self, name):
        """Run one of the commands; return its exit status and what it printed."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            status = codecs.main(["lumen-video-codecs", name])
        return status, out.getvalue()

    def restart(self):
        """What a restart does: the mounts go, the linker's cache stays."""
        self.mounts.clear()
        self.write_mounts()
        self.ran.clear()

    def drivers(self):
        folder = self.state / "drivers"
        return sorted(p.name for p in folder.iterdir()) if folder.exists() else []

    BOTH = ["/usr/lib/dri-freeworld", "/usr/lib64/dri-freeworld"]

    def test_on_uses_a_matching_build_at_once_and_at_each_start(self):
        status, out = self.command("on")
        self.assertEqual(status, 0, out)
        self.assertIn("patent licence", out)
        self.assertEqual(self.mounts, self.BOTH)
        self.assertEqual(self.cache, {f"{folder}/libgallium-26.2.5.so" for folder in self.BOTH})
        self.assertEqual(self.drivers(), ["26.2.5-1.fc45"])
        # Labelled before anything can load them.
        self.assertLess(self.ran.index(["label"]), [cmd[0] for cmd in self.ran].index("mount"))
        self.assertIn("turned on and in use", self.command("status")[1])
        self.restart()
        self.assertEqual(self.command("start")[0], 0)
        self.assertEqual(self.mounts, self.BOTH)
        # ldconfig, which is slow, has nothing left to do before the login screen.
        self.assertNotIn(["ldconfig"], self.ran)

    def test_on_with_no_matching_build_says_so_and_waits_for_one(self):
        self.offered = "26.2.6"
        status, out = self.command("on")
        self.assertEqual(status, 3)
        self.assertIn("can't be used yet", out)
        self.assertEqual((self.mounts, self.drivers()), ([], []))
        self.assertIn("no download for this Mesa version", self.command("status")[1])
        self.assertEqual(self.command("update")[0], 3)
        self.offered = "26.2.5"
        self.assertEqual(self.command("update")[0], 0)
        self.assertEqual(self.mounts, self.BOTH)

    def test_an_update_that_moves_mesa_turns_them_off_until_a_build_matches(self):
        self.command("on")
        for mesa in (("26.2.6", "1.fc45", ["i686", "x86_64"]), ("26.2.5", "2.fc45", ["i686", "x86_64"])):
            with self.subTest(mesa):
                self.restart()
                self.mesa = mesa
                self.assertEqual(self.command("start")[0], 0)
                self.assertEqual(self.mounts, [])
        # Also when the old ones are somehow still mounted.
        self.mounts = list(self.BOTH)
        self.write_mounts()
        self.command("start")
        self.assertEqual(self.mounts, [])
        self.mesa, self.offered = ("26.2.6", "1.fc45", ["i686", "x86_64"]), "26.2.6"
        self.assertEqual(self.command("update")[0], 0)
        self.assertEqual(self.mounts, self.BOTH)
        self.assertIn("/usr/lib64/dri-freeworld/libgallium-26.2.6.so", self.cache)

    def test_going_back_to_the_previous_system_needs_no_download(self):
        self.command("on")
        for version in ("26.2.6", "26.2.7"):
            self.restart()
            self.mesa, self.offered = (version, "1.fc45", ["i686", "x86_64"]), version
            self.command("update")
            os.utime(self.state / "drivers" / f"{version}-1.fc45", (time.time() + int(version[-1]) * 100,) * 2)
        self.assertEqual(self.drivers(), ["26.2.6-1.fc45", "26.2.7-1.fc45"])
        self.restart()
        self.mesa = ("26.2.6", "1.fc45", ["i686", "x86_64"])
        self.command("start")
        self.assertEqual(self.mounts, self.BOTH)

    def test_switching_to_the_gaming_edition_needs_the_32_bit_drivers_too(self):
        self.mesa = ("26.2.5", "1.fc45", ["x86_64"])
        self.command("on")
        self.assertEqual(self.mounts, ["/usr/lib64/dri-freeworld"])
        self.restart()
        self.mesa = ("26.2.5", "1.fc45", ["i686", "x86_64"])
        self.command("start")
        self.assertEqual(self.mounts, [])
        self.command("update")
        self.assertEqual(self.mounts, self.BOTH)

    def test_update_does_nothing_when_off_or_already_in_use(self):
        self.assertEqual(self.command("update")[0], 0)
        self.assertEqual((self.mounts, self.drivers()), ([], []))
        self.command("on")
        self.ran.clear()
        self.assertEqual(self.command("update")[0], 0)
        self.assertEqual(self.ran, [])

    def test_off_leaves_nothing_behind(self):
        self.command("on")
        status, out = self.command("off")
        self.assertEqual(status, 0, out)
        self.assertEqual((self.mounts, self.cache, self.drivers()), ([], set(), []))
        self.assertFalse((self.state / "on").exists())
        self.restart()
        self.command("start")
        self.assertEqual(self.mounts, [])
        self.assertEqual(self.command("off")[0], 0)

    def test_a_mount_or_ldconfig_that_fails_leaves_the_images_drivers(self):
        self.command("on")
        for fail in ("/usr/lib64/dri-freeworld", "ldconfig"):
            with self.subTest(fail):
                self.restart()
                self.cache = set()
                # umount of the folder isn't reached: its mount is what fails.
                self.failing = fail
                self.assertEqual(self.command("start")[0], 1)
                self.assertEqual(self.mounts, [])

    def test_a_broken_download_isnt_used(self):
        self.command("on")
        folder = self.state / "drivers/26.2.5-1.fc45"
        (folder / "usr/lib64/dri-freeworld/libgallium-26.2.5.so").unlink()
        self.assertIsNone(codecs.ready())
        for record in ("{", "[]", '{"mesa": "26.2.5-1.fc45"}'):
            (folder / codecs.RECORD).write_text(record)
            self.assertIsNone(codecs.ready(), record)

    def test_a_download_cut_off_leaves_nothing_and_is_tried_again(self):
        def cut_off(dest):
            os.makedirs(dest)
            raise codecs.Error("cut off")
        with mock.patch.object(codecs, "fetch", cut_off):
            self.assertEqual(self.command("on")[0], 1)
        self.assertEqual(self.drivers(), [])
        self.assertEqual(self.command("update")[0], 0)
        self.assertEqual(self.mounts, self.BOTH)

    def test_only_root_changes_anything(self):
        with mock.patch.object(codecs.os, "geteuid", lambda: 1000):
            for name in ("on", "off", "start", "update"):
                status, out = self.command(name)
                self.assertEqual(status, 1)
                self.assertIn("sudo", out)
        self.assertFalse(self.state.exists())


class System(unittest.TestCase):
    """The units and the dynamic linker's folders."""

    UNITS = HERE / "overlay/usr/lib/systemd/system"

    def lines(self, path):
        return [line for line in path.read_text().splitlines() if line and not line.startswith("#")]

    def test_the_linker_looks_in_the_folders_they_are_mounted_on(self):
        conf = HERE / "overlay/etc/ld.so.conf.d/lumen-video-codecs.conf"
        self.assertCountEqual(self.lines(conf), codecs.FOLDERS.values())

    def test_used_before_the_login_screen_only_when_turned_on(self):
        unit = self.lines(self.UNITS / "lumen-video-codecs.service")
        self.assertIn(f"ConditionPathExists={codecs.marker()}", unit)
        self.assertIn("Before=display-manager.service", unit)
        self.assertIn("ExecStart=/usr/libexec/lumen-video-codecs start", unit)

    def test_fetched_once_online_only_when_turned_on(self):
        unit = self.lines(self.UNITS / "lumen-video-codecs-update.service")
        conditions = [line for line in unit if line.startswith("ExecCondition=")]
        self.assertEqual(conditions[0], f"ExecCondition=/usr/bin/test -e {codecs.marker()}")
        self.assertIn("nm-online", conditions[1])
        # No matching build yet isn't a failure.
        self.assertIn("SuccessExitStatus=3", unit)
        self.assertIn("OnUnitInactiveSec=3h", self.lines(self.UNITS / "lumen-video-codecs-update.timer"))

    def test_the_services_mounts_reach_the_whole_system(self):
        for name in ("lumen-video-codecs.service", "lumen-video-codecs-update.service"):
            for line in self.lines(self.UNITS / name):
                self.assertNotRegex(line, r"^(Private|Protect|ReadOnly|ReadWrite|Inaccessible|MountFlags|DynamicUser)")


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

    FILE = "mesa-va-drivers-freeworld-26.2.5-1.fc45.x86_64.rpm"

    def listings(self, folder=UPDATES):
        """RPM Fusion's server with the build in FOLDER, and newer ones of other versions."""
        page = listing(self.FILE, "mesa-va-drivers-freeworld-26.2.6-1.fc45.x86_64.rpm")
        return {UPDATES: page if folder == UPDATES else listing("mesa-va-drivers-freeworld-26.2.7-1.fc45.x86_64.rpm"),
                RELEASE: page if folder == RELEASE else listing()}

    def test_from_rpm_fusions_updates(self):
        dest, record, asked = self.fetch({**self.listings(), UPDATES + self.FILE: self.good})
        self.assertEqual((dest / "usr/lib64/dri-freeworld/radeonsi_drv_video.so").read_text(), "driver\n")
        self.assertEqual((dest / "usr/lib64/dri-freeworld/libgallium-26.2.5.so").read_text(), "gallium\n")
        self.assertTrue((dest / "etc/ld.so.conf.d/mesa-freeworld-x86_64.conf").is_file())
        self.assertEqual(record, json.loads((dest / codecs.RECORD).read_text()))
        self.assertEqual(record["build"], "mesa-va-drivers-freeworld-26.2.5-1.fc45")
        self.assertEqual(record["packages"], {"x86_64": UPDATES + self.FILE})
        self.assertEqual(record["libgallium"], {"x86_64": "libgallium-26.2.5.so"})
        self.assertEqual(asked, [UPDATES, RELEASE, UPDATES + self.FILE])

    def test_from_rpm_fusions_release_when_the_updates_have_moved_on(self):
        dest, record, _asked = self.fetch({**self.listings(RELEASE), RELEASE + self.FILE: self.good})
        self.assertEqual(record["packages"], {"x86_64": RELEASE + self.FILE})
        self.assertTrue((dest / "usr/lib64/dri-freeworld/radeonsi_drv_video.so").is_file())

    def test_rpm_fusions_key_alone_decides(self):
        for package in (self.stranger, self.unsigned):
            with self.subTest(package.name), self.assertRaisesRegex(codecs.Error, "isn't signed with RPM Fusion's key"):
                self.fetch({**self.listings(), UPDATES + self.FILE: package})

    def test_files_outside_the_driver_folders_stop_it(self):
        with self.assertRaisesRegex(codecs.Error, "outside its driver folders: /usr/bin/vainfo"):
            self.fetch({**self.listings(), UPDATES + self.FILE: self.evil})

    def test_another_mesas_libgallium_stops_it(self):
        with self.assertRaisesRegex(codecs.Error, "libgallium-26.2.4.so, not libgallium-26.2.5.so"):
            self.fetch({**self.listings(), UPDATES + self.FILE: self.stale})

    def test_no_build_of_the_images_mesa(self):
        with self.assertRaisesRegex(codecs.NotYet, "no build of its video drivers for Mesa 26.2.5 on Fedora 45: "
                                                   "its server has 26.2.7-1.fc45"):
            self.fetch({UPDATES: listing("mesa-va-drivers-freeworld-26.2.7-1.fc45.x86_64.rpm"), RELEASE: listing()})
        # The server is there but has no such package at all.
        with self.assertRaisesRegex(codecs.NotYet, "its server has none"):
            self.fetch({UPDATES: listing(), RELEASE: listing()})

    def test_a_server_it_cant_read_isnt_taken_for_no_build(self):
        with self.assertRaisesRegex(codecs.Error, "RPM Fusion's server can't be read"):
            self.fetch({})

    def test_a_listed_file_that_cant_be_downloaded(self):
        with self.assertRaisesRegex(codecs.Error, "can't be downloaded"):
            self.fetch(self.listings())


if __name__ == "__main__":
    unittest.main()
