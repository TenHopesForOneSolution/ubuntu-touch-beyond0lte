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

# The pinned initrd reads this exact property from /android-system/build.prop.
# A missing API level can redirect charger boots away from Ubuntu entirely.
debugfs -R 'cat /system/build.prop' "$image" | awk '
    /^ro\.build\.version\.sdk=/ { count++; sdk = $0 }
    END { exit !(count == 1 && sdk == "ro.build.version.sdk=32") }
'

# Check the normal boot sequence used by ut-abox-prime. Charger mode must
# retain its own Halium entry point even with Samsung gadget actions masked.
debugfs -R 'cat /system/etc/ueventd.rc' "$image" |
    grep -E '^firmware_directories( [^ ]+)* /vendor/firmware/([[:space:]]|$)'
read_rc hw/init.rc | awk '
    /^[^ \t#]/ {
        early = ($0 == "on early-init")
        init = ($0 == "on init")
        late = ($0 == "on late-init")
        charger = ($0 == "on charger")
    }
    early && $1 == "exec_start" && $2 == "apexd-bootstrap" { apex = 1 }
    early && $1 == "update_linker_config" { linker = apex }
    init && $1 == "start" && $2 == "hwservicemanager" { hwsm = 1 }
    late && $1 == "trigger" && $2 == "firmware_mounts_complete" { ready = 1 }
    late && $1 == "trigger" && $2 == "boot" { boot = ready }
    charger && $1 == "class_start" && $2 == "charger" { start = 1 }
    END { exit !(linker && hwsm && boot && start) }
'
read_rc init.halium.rc | awk '
    /^[^ \t#]/ { action = ($0 == "on charger"); service = ($0 == "service charger /system/bin/charger") }
    action && $1 == "start" && $2 == "charger" { start = 1 }
    service && $1 == "class" && $2 == "charger" { class = 1 }
    service && $1 == "group" { for (i = 2; i <= NF; i++) if ($i == "graphics") graphics = 1 }
    END { exit !(start && class && graphics) }
'

# mount-halium-overlay would bind Android's modules over the release kernel's
# /lib/modules. Check a known file too: debugfs can succeed on a missing path.
debugfs -R 'ls -p /system/lib' "$image" | awk -F/ '
    $6 == "libhardware.so" { found = 1 }
    $6 == "modules" { shadowed = 1 }
    END { exit (!found || shadowed) }
'

# Both Samsung USB scripts are masked. UBports must create its own gadget and
# provide authenticated ADB, including the socket for prompting new hosts.
system=$root/usr/lib/systemd/system
user=$root/usr/lib/systemd/user
grep -qxF 'ExecStartPre=/usr/libexec/ubports-usb-moded-configurator' \
    "$system/usb-moded.service.d/ubports-usb-moded-configurator.conf"
grep -qF 'mkdir -p "${USB_GADGET}/g1/configs/c.1"' "$root/usr/libexec/ubports-usb-moded-configurator"
grep -qxF 'function_mtp = mtp.mtp' "$root/etc/usb-moded/10-ubports-defaults.ini"
grep -qxF 'function_adb = ffs.adb' "$root/etc/usb-moded/10-ubports-defaults.ini"
# Unit links are absolute in the target image. Do not follow them on the runner.
[[ $(readlink "$root/etc/systemd/system/adbd.service.wants/adbd-prepare.service") == \
    /usr/lib/systemd/system/adbd-prepare.service ]]
grep -qxF 'Before=adbd.service' "$system/adbd-prepare.service"
grep -qxF 'ExecStart=/usr/libexec/usb-moded/adbd-functionfs.sh' "$system/adbd-prepare.service"
ffs=$root/usr/libexec/usb-moded/adbd-functionfs.sh
test -x "$ffs"
grep -qF 'mkdir -p "${USB_GADGET}/g1/functions/ffs.adb"' "$ffs"
grep -qxF '/bin/mount -t functionfs adb /dev/usb-ffs/adb -o uid=phablet,gid=phablet' "$ffs"
grep -qxF 'ExecStart=/usr/bin/adbd' "$system/adbd.service"
grep -qxF 'Requires=adbd.socket' "$system/adbd.service"
grep -qxF 'ADBD_SECURE=1' "$root/etc/default/adbd"
grep -qxF 'ListenStream=/dev/socket/adbd' "$system/adbd.socket"
[[ $(readlink "$root/etc/systemd/user/graphical-session.target.wants/adbd-approver.service") == \
    /usr/lib/systemd/user/adbd-approver.service ]]
grep -qxF 'ExecStart=/usr/libexec/adbd-approver' "$user/adbd-approver.service"
[[ $(readlink "$root/etc/systemd/user/ubuntu-touch-session.target.wants/mtp-server-usb-moded-watcher.service") == \
    /usr/lib/systemd/user/mtp-server-usb-moded-watcher.service ]]
grep -qxF 'ExecStart=/usr/bin/mtp-server' "$user/mtp-server.service"
for rc in init.exynos9820.usb.rc init.recovery.exynos9820.rc; do
    gadget=$overlay/vendor/etc/init/$rc
    test -s "$gadget"
    if grep -Ev '^[[:space:]]*(#.*)?$' "$gadget"; then
        echo "Unexpected Android USB actions in $rc" >&2
        exit 1
    fi
done
# The flattened adbd APEX in #1378 declares a disabled core service with
# a socket that would collide with Ubuntu's. Check the entire service block.
debugfs -R 'cat /system/apex/com.android.adbd/etc/init.rc' "$image" |
    sha256sum --strict -c <(echo '8c4616cf413f243405836e49366a665b7fc363941fd334d7b9a2e760eea05003  -')
read_rc usbd.rc | grep -Fx 'service usbd /system/bin/usbd_DISABLED'
read_rc hw/init.rc | awk '
    $1 == "import" && $2 ~ /\/init\.usb(\.configfs)?\.rc$/ { bad = 1 }
    $1 == "start" && $2 == "adbd" { bad = 1 }
    END { exit bad }
'

# Preserve all Android 12 storaged parameters except automatic activation.
# Volume management (vold) must remain intact.
read_rc storaged.rc | cmp - <(sed '/^#/d; /^    disabled$/d; /^    oneshot$/d' "$init/storaged.rc")
grep -qxF '    disabled' "$init/storaged.rc"
grep -qxF '    oneshot' "$init/storaged.rc"
test ! -e "$init/vold.rc"
read_rc vold.rc | grep -F 'service vold /system/bin/vold '
read_rc servicemanager.rc | grep -Fx 'service minimedia /system/bin/minimediaservice'
