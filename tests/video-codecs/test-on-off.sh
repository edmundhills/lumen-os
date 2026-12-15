#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Lumen OS contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Turns RPM Fusion's real video drivers on and off in a Lumen image, with its
# own command (step 1.14c-2, ADR 0025, decision 4). Run it as root inside the
# image, in a container that may mount and has a network:
#
#   podman run --rm --privileged --volume "$PWD/tests/video-codecs:/test:ro" \
#     --entrypoint bash IMAGE /test/test-on-off.sh
#
# The boot test covers the service, SELinux and restarts, with a stand-in for
# the drivers. This covers what only the real ones can show: that libva's video
# drivers load with every symbol found, and get RPM Fusion's libgallium, not
# the image's. There is no AMD graphics card here, so nothing is encoded (step
# 1.14c-3).
#
# Exits 3 when RPM Fusion has no build of the image's Mesa version now.

set -euo pipefail

readonly COMMAND=/usr/libexec/lumen-video-codecs

# loaded_from FOLDER [DRIVER]: load DRIVER, or Mesa's libgallium by name, with
# every symbol resolved, and check that the libgallium in use is FOLDER's.
loaded_from() {
  python3 - "$@" <<'EOF_PYTHON'
import ctypes, glob, os, sys
name = os.path.basename(glob.glob("/usr/lib64/libgallium-*.so")[0])
what = sys.argv[2] if len(sys.argv) > 2 else name
ctypes.CDLL(what, mode=os.RTLD_NOW)
with open("/proc/self/maps") as maps:
    used = {line.split()[-1] for line in maps if line.rstrip().endswith(name)}
if used != {f"{sys.argv[1]}/{name}"}:
    sys.exit(f"FAIL  {what}: {name} comes from {sorted(used)}, not {sys.argv[1]}")
print(f"PASS  {what} loads, with {sys.argv[1]}/{name}")
EOF_PYTHON
}

loaded_from /usr/lib64

status=0
"$COMMAND" on || status=$?
((status == 0)) || exit "$status"
"$COMMAND" status
loaded_from /usr/lib64/dri-freeworld
for driver in /usr/lib64/dri-freeworld/*_drv_video.so; do
  loaded_from /usr/lib64/dri-freeworld "$driver"
done

# The image has no 32-bit Python: the linker's cache says what 32-bit programs get.
if rpm --query mesa-dri-drivers | grep -q '\.i686$'; then
  first=$(ldconfig --print-cache | sed -n 's|.*libgallium-.*(libc6) => ||p' | head -n 1)
  if [[ $first != /usr/lib/dri-freeworld/libgallium-*.so ]]; then
    printf "FAIL  32-bit programs get %s, not RPM Fusion's libgallium\n" "${first:-no libgallium}"
    exit 1
  fi
  printf 'PASS  32-bit programs get %s\n' "$first"
fi

"$COMMAND" off
loaded_from /usr/lib64
if [[ -n $(ls -A /usr/lib64/dri-freeworld) || -e /var/lib/lumen/codecs/drivers ]]; then
  printf 'FAIL  turning them off left drivers behind\n'
  exit 1
fi
printf 'PASS  turned off, nothing is left\n'
