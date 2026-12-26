#!/bin/bash
# Run on Ubuntu 24.04. Each case gets private sysfs, udev state and D-Bus.
set -euo pipefail
here=$(dirname "$(realpath -e "$0")")
rules=$here/../../../overlay/system/usr/lib/udev/rules.d/72-beyond0lte-power.rules
if [[ ${1:-} == --all ]]; then
    children=()
    for pair in 'short usb' 'short-stale usb' 'normal usb' 'stale usb' 'edge usb' 'mixed usb' 'mixed ac' \
                'mixed wireless' 'lost usb' 'zero usb' 'late-status usb' 'replug wireless' 'replug usb'; do
        read -r scenario supply <<< "$pair"
        bash "$here/run-case.sh" "$scenario" "$supply" &
        children+=("$!")
    done
    status=0
    for pid in "${children[@]}"; do wait "$pid" || status=1; done
    exit "$status"
fi

# No host /run, system bus, sysfs, /dev devices or inherited bus addresses.
# Only the test rule is visible to udevadm. Fail if isolation is unavailable.
exec timeout -k 5s 50s bwrap --unshare-all --uid 0 --gid 0 --cap-drop ALL --die-with-parent --clearenv \
    --ro-bind /usr /usr --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
    --symlink usr/bin /bin --proc /proc --dev /dev --tmpfs /sys --tmpfs /run --tmpfs /tmp \
    --tmpfs /usr/lib/udev/rules.d --dir /run/udev/data \
    --ro-bind "$rules" /etc/udev/rules.d/72-beyond0lte-power.rules \
    --ro-bind /etc/passwd /etc/passwd --ro-bind /etc/group /etc/group \
    --ro-bind /etc/UPower/UPower.conf /etc/UPower/UPower.conf \
    --ro-bind "$here/case.py" /case.py --setenv PATH /usr/bin:/bin \
    --setenv HOME /tmp --setenv LC_ALL C.UTF-8 --chdir /tmp dbus-run-session -- \
    env SYSTEMD_DEVICE_VERIFY_SYSFS=0 umockdev-wrapper python3 -I -B -u \
    /case.py "${1:-mixed}" "${2:-usb}"
