#!/bin/bash
# Run on Ubuntu 24.04. Each case gets private sysfs, udev state and D-Bus.
set -euo pipefail
here=$(dirname "$(realpath -e "$0")")
rules=$here/../../../overlay/system/usr/lib/udev/rules.d/72-beyond0lte-power.rules
extra=()
if [[ ${1:-} == --repowerd ]]; then
    if [[ $# -lt 2 || $# -gt 3 || ! -f $2 || ( $# == 3 && $3 != --on-battery && $3 != --usb-order ) ]]; then
        echo "Usage: bash $0 --repowerd /path/to/rootfs.tar.xz [--on-battery|--usb-order]" >&2
        exit 2
    fi
    qemu=$(command -v qemu-aarch64-static) || { echo "Install qemu-user-static" >&2; exit 1; }
    guest=$(mktemp -d)
    trap 'rm -rf -- "$guest"' EXIT
    # Extract only the required runtime from the same verified pool archive
    # as ci/images.sh. Never execute an extracted program on the host.
    pin=$(awk '$2 == "rootfs.tar.xz" {print $1}' "$here/../../inputs.sha256")
    [[ $pin =~ ^[0-9a-f]{64}$ ]]
    sha256sum --strict -c <(printf '%s  -\n' "$pin") < "$2"
    lib=system/./usr/lib/aarch64-linux-gnu
    tar -xJf "$2" -C "$guest" --strip-components=2 --no-same-owner --wildcards \
        system/./usr/sbin/repowerd system/./etc/deviceinfo/default.yaml \
        system/./usr/share/repowerd/device-configs/config-default.xml \
        "$lib"/ld-linux-aarch64.so.1 "$lib"/libhybris/linker/q.so \
        "$lib"/lib{android-properties,blkid,c,deviceinfo,ffi,gbinder,gcc_s,gio-2.0,glib-2.0}.so.'*' \
        "$lib"/lib{glibutil,gmodule-2.0,gobject-2.0,hybris-common,m,mount,pcre2-8,selinux,stdc++,yaml-cpp,z}.so.'*'
    for path in etc/deviceinfo/devices/beyond0lte.yaml usr/share/repowerd/device-configs/config-beyond0.xml; do
        install -Dm644 "$here/../../../overlay/system/$path" "$guest/$path"
    done
    extra=(--ro-bind "$guest" /ut --ro-bind "$guest/etc/deviceinfo" /etc/deviceinfo
           --ro-bind "$here/repower_test.py" /fixture/repower_test.py
           --ro-bind "$qemu" /qemu --tmpfs /usr/sbin)
    cases=('edge usb immediate' 'stale usb stale' 'late-status usb threshold'
           'mixed usb late' 'mixed usb later' 'edge usb denied'
           'replug usb replug' 'edge usb libsuspend'
           'edge usb empty' 'edge usb unavailable' 'edge usb tty'
           'edge usb inactive' 'edge usb removed' 'cold2 usb cold' 'resume usb resume')
    reads=('stable usb get-error' 'stable usb get-ok' 'stable usb get-timeout' 'stable usb get-fast')
    order=('order usb attach-line-first' 'order usb attach-battery-first'
           'order usb detach-line-first' 'order usb detach-battery-first')
    case "${3:-}" in
        --on-battery) cases=("${reads[@]}") ;;
        --usb-order) cases=("${order[@]}") ;;
        *) cases+=("${reads[@]}" "${order[@]}") ;;
    esac
elif [[ ${1:-} == --all ]]; then
    cases=('short usb' 'short-stale usb' 'normal usb' 'stale usb' 'edge usb' 'mixed usb' 'mixed ac'
           'mixed wireless' 'lost usb' 'zero usb' 'late-status usb' 'late-status ac' 'late-status wireless'
           'replug wireless' 'replug usb' 'replug-lost usb' 'replug-status usb' 'replug-late usb'
           'replug-mixed usb' 'unplug-mixed usb'
           'cold2 usb' 'cold1 usb' 'cold0 usb' 'late-input usb' 'residual usb'
           'resume usb' 'resume-only usb' 'no-resume usb'
           'residual-stale usb' 'empty-unknown usb' 'empty-pending usb')
fi

run_case() {
    local bridge=()
    if [[ $1 == stable && -n ${3:-} ]]; then
        # Expand the first bus address only inside bwrap's dbus-run-session.
        # shellcheck disable=SC2016
        bridge=(/bin/sh -ec 'export REPOWERD_BUS="$DBUS_SESSION_BUS_ADDRESS"; exec dbus-run-session -- "$@"' sh)
    fi
    # No host /run, system bus, sysfs, /dev devices or inherited bus addresses.
    # Only the test rule is visible to udevadm. Fail if isolation is unavailable.
    timeout -k 5s 90s bwrap --unshare-all --uid 0 --gid 0 --cap-drop ALL --die-with-parent --clearenv \
        --ro-bind /usr /usr --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
        --symlink usr/bin /bin --proc /proc --dev /dev --tmpfs /sys --tmpfs /run --tmpfs /tmp \
        --tmpfs /usr/lib/udev/rules.d --dir /run/udev/data \
        --ro-bind "$rules" /etc/udev/rules.d/72-beyond0lte-power.rules \
        --ro-bind /etc/passwd /etc/passwd --ro-bind /etc/group /etc/group \
        --ro-bind /etc/UPower/UPower.conf /etc/UPower/UPower.conf \
        --ro-bind "$here/case.py" /case.py --setenv PATH /usr/bin:/bin \
        "${extra[@]}" --setenv S10E_REPOWERD "${3:-}" \
        --setenv HOME /tmp --setenv LC_ALL C.UTF-8 --chdir /tmp dbus-run-session -- \
        "${bridge[@]}" env SYSTEMD_DEVICE_VERIFY_SYSFS=0 umockdev-wrapper python3 -I -B -u \
        /case.py "$1" "$2"
}

if [[ ${1:-} == --all || ${1:-} == --repowerd ]]; then
    children=()
    for pair in "${cases[@]}"; do
        read -r scenario supply mode <<< "$pair"
        run_case "$scenario" "$supply" "$mode" &
        children+=("$!")
    done
    status=0
    for pid in "${children[@]}"; do wait "$pid" || status=1; done
    exit "$status"
fi
run_case "${1:-mixed}" "${2:-usb}"
