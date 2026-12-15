#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Lumen OS contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later
#
# The checks inside the system that tests/boot/boot_disk.py starts from a
# build's qcow2 (step 1.9). The VM's firmware tables carry this script as the
# systemd credential lumen.boot-check, and carry a service that runs it and a
# drop-in that starts that service at boot, as systemd.extra-unit and
# systemd.unit-dropin credentials (systemd-debug-generator), so the image stays
# as it is. The service writes what this prints to the VM's second serial
# port:
#
#   bash /run/credentials/@system/lumen.boot-check
#
# The disk has no user, as a newly installed system has none, so it runs twice:
#
# 1. The first boot. With no user yet, Kinoite's plasma-setup.service has
#    Plasma Login Manager log its plasma-setup user straight into Plasma Setup,
#    KDE's first-run wizard, which creates the first user (Welcome takes its
#    place at step 6.5). The checks wait for that screen and for the system to
#    finish starting, check them, then finish Plasma Setup as its wizard does
#    (a user, the setup marked done) and restart the system.
# 2. The second boot, with a user: the checks wait for Plasma Login Manager's
#    greeter and for the system to finish starting, and check them.
#
# Prints LUMEN-CHECKS-BEGIN first, LUMEN-CHECKS-FIRST-BOOT-DONE before the
# restart, LUMEN-CHECKS-SECOND-BOOT when the second boot's checks start (the
# firmware and GRUB write to this port too as the system restarts), and
# LUMEN-CHECKS-<status>-DONE last, which boot_disk.py waits for.
# The last status is 0 when every check of both boots passed and 1 when one
# failed.

set -u

# What the first boot leaves for the second: its passes and failures.
readonly STATE=/var/lib/lumen-boot-check/first-boot

# The spec's budget: the login screen within 60 seconds (spec, "Boot test"),
# counted from the kernel's start, so the firmware and GRUB don't count.
readonly LOGIN_BUDGET=60

work=$(mktemp -d)
readonly work
# The trap below runs it, which shellcheck doesn't see.
# shellcheck disable=SC2329
cleanup() { rm -rf "$work"; }
trap cleanup EXIT

passes=0 failures=0

# check NAME FUNCTION: run one check, and show its output only if it fails:
# its first 40 lines, as tests/boot/live-session.sh does.
check() {
  local name=$1 out lines
  if out=$("$2" 2>&1); then
    passes=$((passes + 1))
    printf '  PASS  %s\n' "$name"
  else
    failures=$((failures + 1))
    printf '  FAIL  %s\n' "$name"
    [[ -n $out ]] || return 0
    lines=$(wc -l <<<"$out")
    head -n 40 <<<"$out" | sed 's/^/        /'
    ((lines <= 40)) || printf '        (and %d more lines)\n' "$((lines - 40))"
  fi
}

# info NAME VALUE: something the test records without judging it.
info() { printf '  INFO  %s: %s\n' "$1" "${2:-none}"; }

# The firmware started the system with Secure Boot on, as for the ISO
# (tests/boot/live-session.sh).
secure_boot() {
  local var=/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c value
  if [[ ! -e $var ]]; then
    printf 'The firmware has no SecureBoot variable: did the system start with UEFI?\n'
    return 1
  fi
  value=$(od --address-radix=n --format=u1 --skip-bytes=4 --read-bytes=1 "$var")
  value=${value// /}
  if [[ $value != 1 ]]; then
    printf 'Secure Boot is off: SecureBoot is %s\n' "$value"
    return 1
  fi
}

selinux() {
  local mode policy
  mode=$(getenforce)
  policy=$(sestatus | sed -n 's/^Loaded policy name: *//p')
  if [[ $mode != Enforcing || $policy != targeted ]]; then
    printf 'SELinux is %s, with the policy %s, not Enforcing with targeted\n' "$mode" "${policy:-none}"
    return 1
  fi
}

# find_session CLASS [USER]: print the number of an active or online session
# of CLASS on seat0, and of USER if given, if logind has one.
find_session() {
  local id _
  # read drops the spaces loginctl puts before each session's number.
  while read -r id _; do
    [[ $(loginctl show-session "$id" --property=Class --value) == "$1" ]] || continue
    [[ -z ${2:-} || $(loginctl show-session "$id" --property=Name --value) == "$2" ]] || continue
    [[ $(loginctl show-session "$id" --property=Seat --value) == seat0 ]] || continue
    if [[ $(loginctl show-session "$id" --property=State --value) =~ ^(active|online)$ ]]; then
      printf '%s\n' "$id"
      return 0
    fi
  done < <(loginctl list-sessions --no-legend)
  return 1
}

# on_screen WHAT CLASS [USER]: the display manager is Plasma Login Manager and
# active, and a Wayland session of CLASS on seat0, and of USER if given,
# started within LOGIN_BUDGET seconds of the kernel. Waits up to 4 minutes for
# the session, and writes when it started to $work/screen.
on_screen() {
  local what=$1 deadline=$((SECONDS + 240)) id manager type started
  until id=$(find_session "$2" "${3:-}"); do
    if ((SECONDS >= deadline)); then
      printf 'No session of %s after 4 minutes. display-manager.service is %s. Sessions:\n' "$what" \
        "$(systemctl is-active display-manager.service)"
      loginctl list-sessions --no-pager
      return 1
    fi
    sleep 1
  done
  manager=$(systemctl show --property=Id --value display-manager.service)
  type=$(loginctl show-session "$id" --property=Type --value)
  # The session's start, in microseconds since the kernel started.
  started=$(loginctl show-session "$id" --property=TimestampMonotonic --value)
  printf '%d s after the kernel started (session %s, %s, user %s)\n' "$((started / 1000000))" "$id" "$type" \
    "$(loginctl show-session "$id" --property=Name --value)" >"$work/screen"
  if [[ $manager != plasmalogin.service || $(systemctl is-active display-manager.service) != active ]]; then
    printf 'The display manager is %s and %s, not plasmalogin.service and active\n' "$manager" \
      "$(systemctl is-active display-manager.service)"
    return 1
  fi
  if [[ $type != wayland ]]; then
    printf 'The session of %s, %s, is %s, not wayland\n' "$what" "$id" "$type"
    return 1
  fi
  if ((started > LOGIN_BUDGET * 1000000)); then
    printf '%s came %s, over the budget of %d s\n' "$what" "$(cat "$work/screen")" "$LOGIN_BUDGET"
    return 1
  fi
}

# The first boot's screen: Plasma Setup, in a session of Plasma Login
# Manager's autologin as the plasma-setup user.
first_run_screen() { on_screen "Plasma Setup" user plasma-setup; }

# The second boot's screen: Plasma Login Manager's greeter, which runs in a
# session of the class "greeter" (ADR 0005).
login_screen() { on_screen "the greeter" greeter; }

# The sessions the login screen offers: Plasma Login Manager lists each entry
# in /usr/share/wayland-sessions that isn't hidden and whose TryExec, if it
# names one, is installed. One line per session: its name and file.
sessions_offered() {
  local entry tryexec
  for entry in /usr/share/wayland-sessions/*.desktop; do
    [[ -f $entry ]] || continue
    grep -qiE '^(Hidden|NoDisplay)=true' "$entry" && continue
    tryexec=$(sed -n 's/^TryExec=//p' "$entry")
    [[ -z $tryexec ]] || command -v "$tryexec" >/dev/null || continue
    printf '%s (%s)\n' "$(sed -n 's/^Name=//p' "$entry" | head -n 1)" "${entry##*/}"
  done
}

# The gaming edition's login screen offers the Gamescope session, and what it
# starts is installed (step 1.10c, ADR 0020).
gamescope_session_offered() {
  local program status=0
  if ! sessions_offered | grep -qF '(gamescope-session-steam.desktop)'; then
    printf 'The login screen offers no Gamescope session. It offers:\n%s\n' "$(sessions_offered)"
    status=1
  fi
  for program in gamescope-session-plus gamescope steam; do
    command -v "$program" >/dev/null || {
      printf '%s is not installed\n' "$program"
      status=1
    }
  done
  return "$status"
}

# The NVIDIA edition with no NVIDIA card and Lumen's key not enrolled, as in
# this VM (step 1.11c, risk 7): the kernel arguments keep nouveau out until
# nvidia-fallback.service loads it, which it did, and NVIDIA's module isn't
# loaded.
nouveau_fallback() {
  local status=0
  if [[ $(</proc/cmdline) != *rd.driver.blacklist=nouveau,nova_core* ]]; then
    printf "The kernel arguments don't keep nouveau and nova out: %s\n" "$(</proc/cmdline)"
    status=1
  fi
  if [[ $(systemctl is-active nvidia-fallback.service) != active ]]; then
    printf 'nvidia-fallback.service is %s, not active:\n' "$(systemctl is-active nvidia-fallback.service)"
    systemctl status --no-pager --lines=8 nvidia-fallback.service 2>&1 | head -n 14
    status=1
  fi
  if [[ ! -d /sys/module/nouveau ]]; then
    printf 'nouveau is not loaded\n'
    status=1
  fi
  if [[ -d /sys/module/nvidia ]]; then
    printf "NVIDIA's module is loaded, on a machine with no NVIDIA card\n"
    status=1
  fi
  return "$status"
}

# Under Secure Boot the kernel loads only modules signed by a key it trusts:
# NVIDIA's, signed with a key this machine hasn't enrolled as a MOK, must be
# refused (ADR 0021). Runs after nouveau_fallback, which it would disturb only
# if the kernel wrongly took the module.
nvidia_refused() {
  local out
  if out=$(modprobe nvidia 2>&1); then
    printf "The kernel loaded NVIDIA's module, though its key isn't enrolled\n"
    return 1
  fi
  if [[ $out != *"Key was rejected by service"* ]]; then
    printf "modprobe nvidia failed, but not for the key: %s\n" "$out"
    return 1
  fi
}

# Finish Plasma Setup as its wizard does when someone completes it
# (plasma-setup's src/auth/authhelper.cpp): create the first user with
# useradd -m -U, create /etc/plasma-setup-done, which stops
# plasma-setup.service, and remove the autologin its bootutil wrote. The user
# has no password, so nobody can log in as it.
finish_setup() {
  local user=lumentest
  if ! useradd -m -U -c "Lumen boot test" "$user"; then
    printf 'useradd could not create %s\n' "$user"
    return 1
  fi
  touch /etc/plasma-setup-done
  rm -f /etc/plasmalogin.conf.d/99-plasma-setup.conf
  if [[ ! -d $(getent passwd "$user" | cut -d: -f6) ]]; then
    printf '%s has no home folder: %s\n' "$user" "$(getent passwd "$user")"
    return 1
  fi
}

# No failed units once the system has finished starting (spec, "Boot test").
no_failed_units() {
  local state units unit
  state=$(timeout 300 systemctl is-system-running --wait)
  units=$(systemctl --failed --no-legend --plain | cut -d' ' -f1)
  if [[ -n $units ]]; then
    printf 'The system is %s, with failed units:\n' "$state"
    for unit in $units; do
      systemctl status --no-pager --lines=8 "$unit" 2>&1 | head -n 14
    done
    return 1
  fi
  if [[ $state != running ]]; then
    printf 'The system is %s, not running, after 5 minutes\n' "${state:-not answering}"
    return 1
  fi
}

# The Btrfs root is mounted with zstd compression: the qcow2's kernel
# arguments carry rootflags=compress=zstd:1 (image/disk.toml, ADR 0016).
btrfs_compression() {
  local options
  options=$(findmnt --raw --noheadings --output OPTIONS /sysroot)
  if [[ ,$options, != *,compress=zstd:1,* ]]; then
    printf '/sysroot is mounted %s, without compress=zstd:1\n' "${options:-not at all}"
    return 1
  fi
}

# Wine's ntsync driver is loaded, and anyone may open its device, Bottles'
# and Steam's sandboxes included (step 1.13, lumen-ntsync.conf).
ntsync_device() {
  local mode
  if [[ ! -c /dev/ntsync ]]; then
    printf '/dev/ntsync is missing; lsmod says: %s\n' "$(lsmod | grep -w ntsync || echo 'not loaded')"
    return 1
  fi
  mode=$(stat --format=%a /dev/ntsync)
  if [[ $mode != 666 ]]; then
    printf '/dev/ntsync has mode %s, not 666\n' "$mode"
    return 1
  fi
}

# The timer that installs the browser, Bottles and the other apps Lumen comes
# with, once the system is online, is waiting (step 1.13), and the system
# running here has it start the service again after a run that was skipped or
# failed: a new PC is often offline when the timer first fires. The VM has no
# network, so the service itself only ever waits or skips here.
first_boot_apps() {
  local state status=0
  state=$(systemctl is-active lumen-flatpak-preinstall.timer)
  if [[ $state != active ]]; then
    printf 'lumen-flatpak-preinstall.timer is %s, not active\n' "$state"
    status=1
  fi
  if ! systemctl cat lumen-flatpak-preinstall.timer | grep -q '^OnUnitInactiveSec='; then
    printf 'lumen-flatpak-preinstall.timer does not start its service again (no OnUnitInactiveSec=)\n'
    status=1
  fi
  return "$status"
}

# codecs_state SERVICE-STATE MOUNTS: lumen-video-codecs.service is in this
# state, and this many driver folders have something mounted on them.
codecs_state() {
  local state mounts
  state=$(systemctl is-active lumen-video-codecs.service)
  mounts=$(grep -cE ' /usr/lib(64)?/dri-freeworld ' /proc/self/mountinfo)
  if [[ $state != "$1" || $mounts != "$2" ]]; then
    printf 'lumen-video-codecs.service is %s, not %s, with %s driver folders mounted, not %s\n' \
      "$state" "$1" "$mounts" "$2"
    systemctl status --no-pager --lines=8 lumen-video-codecs.service 2>&1 | head -n 14
    return 1
  fi
}

# gallium_from FOLDER: a program that loads Mesa's libgallium now gets
# FOLDER's.
gallium_from() {
  python3 - "$1" <<'EOF_PYTHON'
import ctypes, glob, os, sys
name = os.path.basename(glob.glob("/usr/lib64/libgallium-*.so")[0])
ctypes.CDLL(name)
with open("/proc/self/maps") as maps:
    used = {line.split()[-1] for line in maps if line.rstrip().endswith(name)}
if used != {f"{sys.argv[1]}/{name}"}:
    sys.exit(f"{name} comes from {', '.join(sorted(used))}, not {sys.argv[1]}")
EOF_PYTHON
}

# RPM Fusion's video drivers are an opt-in (step 1.14c, ADR 0025): on a system
# that never turned them on, the service is skipped, the timer that would
# fetch them waits, and programs use the image's Mesa.
codecs_never_on() {
  local timer
  codecs_state inactive 0 || return 1
  timer=$(systemctl is-active lumen-video-codecs-update.timer)
  if [[ $timer != active ]]; then
    printf 'lumen-video-codecs-update.timer is %s, not active\n' "$timer"
    return 1
  fi
  gallium_from /usr/lib64
}

# Turn them on as "lumen-video-codecs on" leaves them after its download, with
# a stand-in: the image's own libgallium, as the VM has no network. The next
# start must use it before the login screen.
codecs_stand_in() {
  python3 - <<'EOF_PYTHON' || return 1
import importlib.machinery, importlib.util, json, os, shutil
loader = importlib.machinery.SourceFileLoader("codecs", "/usr/libexec/lumen-video-codecs")
codecs = importlib.util.module_from_spec(importlib.util.spec_from_loader("codecs", loader))
loader.exec_module(codecs)
version, release, arches = codecs.image_mesa()
name = f"libgallium-{version}.so"
folder = f"{codecs.downloads()}/{version}-{release}"
for arch in arches:
    drivers = folder + codecs.FOLDERS[arch]
    os.makedirs(drivers)
    shutil.copy(os.path.join(os.path.dirname(codecs.FOLDERS[arch]), name), drivers)
with open(f"{folder}/{codecs.RECORD}", "w") as f:
    json.dump({"mesa": f"{version}-{release}", "libgallium": {arch: name for arch in arches}}, f)
open(codecs.marker(), "w").close()
EOF_PYTHON
  /usr/libexec/lumen-video-codecs start && gallium_from /usr/lib64/dri-freeworld
}

# The start after that: in use before the login screen, for each architecture
# the image has Mesa for.
codecs_in_use() {
  local service manager
  codecs_state active "$(rpm --query mesa-dri-drivers | wc -l)" || return 1
  service=$(systemctl show --property=ActiveEnterTimestampMonotonic --value lumen-video-codecs.service)
  manager=$(systemctl show --property=ExecMainStartTimestampMonotonic --value display-manager.service)
  if ((service > manager)); then
    printf 'lumen-video-codecs.service finished after the display manager started (%s, %s)\n' "$service" "$manager"
    return 1
  fi
  gallium_from /usr/lib64/dri-freeworld
}

# After an update that moved Mesa, the download is for another version: the
# next start leaves it alone, and programs get the image's Mesa although the
# dynamic linker's cache still names the other one. The stand-in's record and
# folder are renamed here rather than the image updated.
codecs_other_mesa() {
  local drivers=/var/lib/lumen/codecs/drivers
  mv "$drivers"/* "$drivers/0.0.1-1" || return 1
  sed -i 's/"mesa": "[^"]*"/"mesa": "0.0.1-1"/' "$drivers/0.0.1-1/lumen-video-codecs.json"
  systemctl restart lumen-video-codecs.service
  codecs_state active 0 && gallium_from /usr/lib64
}

# Turning them off deletes the download and what the cache says of it.
codecs_off() {
  /usr/libexec/lumen-video-codecs off || return 1
  if [[ -e /var/lib/lumen/codecs/on || -e /var/lib/lumen/codecs/drivers ]] ||
    ldconfig --print-cache | grep -F /dri-freeworld/; then
    printf 'Something is left of the video drivers:\n'
    ls -lR /var/lib/lumen/codecs
    return 1
  fi
  systemctl restart lumen-video-codecs.service
  codecs_state inactive 0 && gallium_from /usr/lib64
}

# No SELinux denial since this boot started, in the journal or the audit log,
# as the ISO's tests check.
no_denials() {
  {
    journalctl --boot --no-pager --output=short-monotonic | grep -E 'avc: +denied|SELINUX_ERR|type=1401'
    if [[ -s /var/log/audit/audit.log ]]; then
      ausearch --start boot --message AVC,USER_AVC,SELINUX_ERR,USER_SELINUX_ERR 2>/dev/null | grep -v '^----$'
    fi
  } >"$work/denials"
  if [[ -s $work/denials ]]; then
    printf '%d lines of SELinux denials, the first 40 at the end of this boot'"'"'s report\n' \
      "$(wc -l <"$work/denials")"
    return 1
  fi
}

# What both boots record without judging it.
boot_info() {
  info "$1" "$(cat "$work/screen" 2>/dev/null)"
  info "Startup" "$(systemd-analyze time 2>&1 | head -n 1)"
  info "Slowest units" "$(systemd-analyze blame --no-pager 2>&1 | head -n 8 | sed 's/^ *//' | paste -sd ';' -)"
  info "Failed units" "$(systemctl --failed --no-legend --plain | cut -d' ' -f1 | paste -sd ' ' -)"
}

# The denials this boot found, after its report.
show_denials() {
  if [[ -s $work/denials ]]; then
    printf '\nSELinux denials, the first 40:\n'
    head -n 40 "$work/denials"
  fi
}

if [[ ! -e $STATE ]]; then
  printf 'LUMEN-CHECKS-BEGIN\n'
  printf 'The first boot, with no user\n'
  check "Secure Boot on" secure_boot
  check "SELinux enforcing, targeted policy" selinux
  check "The first-run screen within $LOGIN_BUDGET s: Plasma Setup" first_run_screen
  check "No failed units" no_failed_units
  check "Btrfs mounted with zstd compression" btrfs_compression
  check "Wine's ntsync driver: /dev/ntsync, open to anyone" ntsync_device
  check "RPM Fusion's video drivers are off until someone turns them on" codecs_never_on
  check "Turned on, with a stand-in for the download, they are in use at once" codecs_stand_in
  check "No SELinux denials" no_denials
  boot_info "First-run screen"
  info "Follows" "$(bootc status --format=json 2>/dev/null | python3 -c 'import json,sys
i=(json.load(sys.stdin)["status"].get("booted") or {}).get("image") or {}
r=i.get("image") or {}
print(r.get("image"), r.get("transport"), r.get("signature"), i.get("version"))' 2>&1)"
  info "Kernel command line" "$(cat /proc/cmdline)"
  info "Kernel lockdown" "$(cat /sys/kernel/security/lockdown 2>&1)"
  info "Sleep states offered" "$(cat /sys/power/state 2>&1)"
  info "Hibernation modes" "$(cat /sys/power/disk 2>&1)"
  info "Labels" "$(stat --format="%n %C" /sysroot/.bootc-aleph.json /boot/bootupd-state.json 2>&1 | paste -sd ";" -)"
  show_denials
  check "Plasma Setup finished as its wizard does: a user, and setup marked done" finish_setup
  mkdir -p "${STATE%/*}"
  printf '%d %d\n' "$passes" "$failures" >"$STATE"
  printf 'LUMEN-CHECKS-FIRST-BOOT-DONE\n'
  # Time for boot_disk.py's screenshot of Plasma Setup.
  sleep 5
  systemctl reboot
  exit 0
fi

read -r passes failures <"$STATE"
printf 'LUMEN-CHECKS-SECOND-BOOT\n'
printf '\nThe second boot, with a user\n'
check "The login screen within $LOGIN_BUDGET s: Plasma Login Manager's greeter" login_screen
if grep -qE '^VARIANT_ID=gaming(-nvidia)?$' /usr/lib/os-release; then
  check "The login screen offers the Gamescope session (Steam Big Picture)" gamescope_session_offered
fi
if grep -qE '^VARIANT_ID=(gaming-)?nvidia$' /usr/lib/os-release; then
  check "No NVIDIA card or key: nouveau took over, NVIDIA's module isn't loaded" nouveau_fallback
  check "The kernel refuses NVIDIA's module until its key is enrolled" nvidia_refused
fi
check "The apps Lumen comes with install once online: the timer waits, and tries again" first_boot_apps
# Which programs of the login screen run on them, before they are turned off.
codecs_users=$(grep -lsE '/usr/lib64/dri-freeworld/libgallium' /proc/[0-9]*/maps | while IFS=/ read -r _ _ pid _; do
  cat "/proc/$pid/comm" 2>/dev/null
done | sort | uniq -c | sed 's/^ *//' | paste -sd ';' -)
check "Video drivers that match Mesa are in use before the login screen" codecs_in_use
check "Video drivers for another Mesa are left alone, and the image's used" codecs_other_mesa
check "Turning the video drivers off leaves nothing behind" codecs_off
check "No failed units" no_failed_units
check "No SELinux denials" no_denials
boot_info "Login screen"
info "Programs that used the stand-in video drivers" "$codecs_users"
info "First-boot apps" "$(systemctl show --property=Result,ConditionResult lumen-flatpak-preinstall.service |
  paste -sd ' ' -)"
info "Sessions offered" "$(sessions_offered | paste -sd ';' -)"
info "Display drivers" "$(for card in /sys/class/drm/card[0-9]; do
  [[ -e $card/device/driver ]] && basename "$(readlink -f "$card/device/driver")"
done | paste -sd ' ' -)"
show_denials

printf '\nPassed: %d   Failed: %d\n' "$passes" "$failures"
status=$((failures == 0 ? 0 : 1))
printf 'LUMEN-CHECKS-%d-DONE\n' "$status"
((status == 0))
