#!/usr/bin/env bash
# Stop Android from killing Termux. Runs on the Mac, talks to the phone over adb.
#
#   ./infra/android/harden.sh              # apply, then verify
#   DRY_RUN=1 ./infra/android/harden.sh    # print the commands only
#   ANDROID_SERIAL=<serial> ./infra/android/harden.sh   # only needed with several devices attached
#
# Safe to re-run, and meant to be: a One UI update can silently reset these (plan R2), so run it
# again after every OS update. The Samsung-only toggles that adb cannot reach are listed in
# docs/plan-android-host.md, Phase 1.

set -euo pipefail

SERIAL="${ANDROID_SERIAL:-}"
DRY_RUN="${DRY_RUN:-0}"
PACKAGES=(com.termux com.termux.boot com.termux.api)

log() { printf '\033[1m== %s\033[0m\n' "$*"; }

command -v adb >/dev/null 2>&1 || { echo "adb not found (brew install android-platform-tools)" >&2; exit 1; }

if [ -z "$SERIAL" ]; then
    # No serial given: use the one attached device, refuse to guess between several.
    devices="$(adb devices | awk 'NR > 1 && $2 == "device" { print $1 }')"
    count="$(printf '%s\n' "$devices" | grep -c . || true)"
    if [ "$count" -ne 1 ]; then
        echo "found $count authorised devices; set ANDROID_SERIAL=<serial> (see \`adb devices\`)" >&2
        exit 1
    fi
    SERIAL="$devices"
fi

if ! adb -s "$SERIAL" get-state >/dev/null 2>&1; then
    echo "device not reachable — plug it in and accept the USB debugging prompt" >&2
    exit 1
fi

# Runs on the phone. A failing optional step (e.g. Termux:API not installed) must not abort.
phone() {
    echo "+ $*"
    if [ "$DRY_RUN" = 1 ]; then return 0; fi
    adb -s "$SERIAL" shell "$@" 2>&1 | grep -v 'Shell does not have permission to access user' || true
}

installed() { adb -s "$SERIAL" shell pm list packages --user 0 "$1" 2>/dev/null | grep -q "package:$1\$"; }

log "phantom-process killer (Android 12+ kills Termux child processes otherwise)"
phone settings put global settings_enable_monitor_phantom_procs false
# Without this Google's remote config can switch the limit back on.
phone device_config set_sync_disabled_for_tests persistent
phone device_config put activity_manager max_phantom_processes 2147483647

log "background + Doze exemptions"
for pkg in "${PACKAGES[@]}"; do
    if [ "$DRY_RUN" != 1 ] && ! installed "$pkg"; then
        echo "- $pkg not installed, skipping"
        continue
    fi
    phone cmd appops set --user 0 "$pkg" RUN_ANY_IN_BACKGROUND allow
    phone dumpsys deviceidle whitelist "+$pkg"
done

log "keep the screen subsystem awake while on the charger (AC + USB)"
phone settings put global stay_on_while_plugged_in 3

if [ "$DRY_RUN" = 1 ]; then
    exit 0
fi

log "verify"
phantom="$(adb -s "$SERIAL" shell settings get global settings_enable_monitor_phantom_procs | tr -d '\r')"
limit="$(adb -s "$SERIAL" shell device_config get activity_manager max_phantom_processes | tr -d '\r')"
stay="$(adb -s "$SERIAL" shell settings get global stay_on_while_plugged_in | tr -d '\r')"
idle="$(adb -s "$SERIAL" shell dumpsys deviceidle whitelist 2>/dev/null | grep -c 'com.termux' || true)"

printf 'phantom monitor : %s (want false)\n' "$phantom"
printf 'phantom limit   : %s (want 2147483647)\n' "$limit"
printf 'stay awake      : %s (want 3)\n' "$stay"
printf 'doze allowlist  : %s termux package(s)\n' "$idle"

if [ "$phantom" != "false" ] || [ "$limit" != "2147483647" ]; then
    echo "FAIL: phantom-process settings did not stick" >&2
    exit 1
fi
echo "ok"
