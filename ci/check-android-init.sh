#!/usr/bin/env bash
# Check the actual Halium and host files before relying on init overlays.
set -euo pipefail
root=${1:?expected staging directory}
image=$root/var/lib/lxc/android/android-rootfs.img
overlay=$root/opt/halium-overlay
init=$overlay/system/etc/init
read_rc() {
    debugfs -R "cat /system/etc/init/$1" "$image"
}

# The Samsung gadget rc is masked. UBports must create its own gadget and
# provide authenticated ADB, including the socket for prompting new hosts.
grep -qF 'mkdir -p "${USB_GADGET}/g1/configs/c.1"' "$root/usr/libexec/ubports-usb-moded-configurator"
grep -qxF 'ExecStart=/usr/bin/adbd' "$root/usr/lib/systemd/system/adbd.service"
grep -qxF 'ADBD_SECURE=1' "$root/etc/default/adbd"
grep -qxF 'ListenStream=/dev/socket/adbd' "$root/usr/lib/systemd/system/adbd.socket"
gadget=$overlay/vendor/etc/init/init.exynos9820.usb.rc
test -s "$gadget"
if grep -Ev '^[[:space:]]*(#.*)?$' "$gadget"; then
    echo "Unexpected Android USB gadget actions" >&2
    exit 1
fi

# Preserve all Android 12 storaged parameters except automatic activation.
# Volume management (vold) must remain intact.
read_rc storaged.rc | cmp - <(sed '/^#/d; /^    disabled$/d; /^    oneshot$/d' "$init/storaged.rc")
grep -qxF '    disabled' "$init/storaged.rc"
grep -qxF '    oneshot' "$init/storaged.rc"
test ! -e "$init/vold.rc"
read_rc vold.rc | grep -F 'service vold /system/bin/vold '
read_rc servicemanager.rc | grep -Fx 'service minimedia /system/bin/minimediaservice'
