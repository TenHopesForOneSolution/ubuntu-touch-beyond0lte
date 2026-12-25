#!/usr/bin/env bash
# UBports halium-generic-adaptation-build-tools, build-tarball-mainline.sh
# (usrmerge layout). Use the same allowlist as the standalone image.
set -euo pipefail
work=$(realpath -e "${1:?staging directory}")
release=${2:?kernel release}
shift 2
[[ $work != / && $release =~ ^[a-zA-Z0-9._+-]+-ut-s10e-g[0-9a-f]{12}$ ]]
dir=$work/device
name=out/device_beyond0lte
mkdir -p "$dir/partitions" "$dir/system"
install -m644 out/boot.img "$dir/partitions/boot.img"
(
    cd "$work/system"
    cp -a --parents "$@" \
        opt/halium-overlay \
        usr/lib/systemd/user/pulseaudio.service.d/zz-beyond0lte-hidl.conf \
        usr/lib/systemd/system/lxc-android-config.service.d/50-beyond0lte-proximity.conf \
        usr/libexec/beyond0lte-proximity.py \
        usr/share/repowerd/device-configs/config-beyond0lte.xml \
        "usr/lib/modules/$release" "$dir/system/"
)
chmod 755 "$dir/system"
XZ_OPT="-T2 -3" tar --owner=root --group=root -cJf "$name.tar.xz" -C "$dir" partitions/ system/
date -u '+%Y%m%d-%H%M%SZ' > "$name.tar.build"

# Round-trip the serialized archive before publishing it.
tar -tJf "$name.tar.xz" > "$work/device.list"
grep -Fxq 'system/etc/deviceinfo/devices/beyond0lte.yaml' "$work/device.list"
grep -Fxq 'system/usr/lib/udev/rules.d/72-beyond0lte-power.rules' "$work/device.list"
grep -Fxq "system/usr/lib/modules/$release/modules.dep" "$work/device.list"
grep -Fxq 'system/opt/halium-overlay/system/etc/init/init.disabled.rc' "$work/device.list"
grep -Fxq 'system/opt/halium-overlay/system/etc/init/storaged.rc' "$work/device.list"
grep -Fxq 'system/opt/halium-overlay/vendor/etc/init/init.exynos9820.usb.rc' "$work/device.list"
grep -Fxq 'system/opt/halium-overlay/vendor/etc/init/init.recovery.exynos9820.rc' "$work/device.list"
grep -Fxq 'system/opt/halium-overlay/vendor/etc/init/android.hardware.audio.service.rc' "$work/device.list"
if grep -Ev '^(partitions/(boot\.img)?|system/.*)$' "$work/device.list" ||
   grep -Eq '^system/(etc/system-image|var/lib/lxc|home|userdata|lib/)' "$work/device.list"; then
    echo "Unexpected files in the UBports device layer" >&2
    exit 1
fi
tar -xOJf "$name.tar.xz" partitions/boot.img | cmp - out/boot.img
