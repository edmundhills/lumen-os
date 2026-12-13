#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lumen OS contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Check that Fedora's Koji still serves what image/multilib.py falls back to
# when the mirrors have moved past the image (ADR 0019, Follow-up): a build
# whose signed copy koji-gc has pruned comes back from the file as built and
# the signature header Koji keeps, and Fedora's key accepts it.
#
# Usage: python3 tests/koji/check-koji.py KEY
#
# KEY is Fedora 45's signing key, such as
# /etc/pki/rpm-gpg/RPM-GPG-KEY-fedora-45-primary from fedora-gpg-keys. The
# koji workflow runs this in a Fedora container, which has rpm, rpmkeys and
# curl. Exits 0 when every build comes back signed, 1 otherwise.

import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "image"))
import multilib  # noqa: E402

# (source package, its key's short ID, package, version-release, architecture).
# The first is the build whose signed copy was gone on 2026-11-11 (image run
# 43106109097); the second is a build Koji still had a signed copy of then.
BUILDS = [
    ("mesa-26.2.5-1.fc45.src.rpm", "f577861e", "mesa-dri-drivers", "26.2.5-1.fc45", "i686"),
    ("llvm-23.1.4-1.fc45.src.rpm", "f577861e", "llvm-libs", "23.1.4-1.fc45", "i686"),
]


def main(argv):
    if len(argv) != 2 or not os.path.isfile(argv[1]):
        print("Usage: check-koji.py KEY", file=sys.stderr)
        return 2
    failures = 0
    with tempfile.TemporaryDirectory(prefix="lumen-koji-") as work:
        db = os.path.join(work, "rpmdb")
        os.mkdir(db)
        subprocess.run(["rpmkeys", "--dbpath", db, "--import", argv[1]], check=True)
        for source, key, name, vr, arch in BUILDS:
            spec = f"{name}-{vr}.{arch}"
            urls = multilib.koji_urls(source, key, name, vr, arch)
            path = os.path.join(work, f"{spec}.rpm")
            signed = multilib.download(urls[0], path)
            how = "Koji's signed copy" if signed else "the build joined with its signature header"
            try:
                if not signed and not multilib.from_koji(urls, path, spec):
                    raise multilib.MultilibError(f"Koji has neither {urls[0]} nor {urls[1]} with {urls[2]}")
                multilib.verify(path, db)
                print(f"PASS  {spec}, from {how}, carries Fedora's signature", flush=True)
            except multilib.MultilibError as e:
                print(f"FAIL  {spec}: {e}", flush=True)
                failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
