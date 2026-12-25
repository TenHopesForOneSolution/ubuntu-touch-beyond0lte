#!/usr/bin/env bash
# Install into a staged S10e rootfs, after copying /opt/halium-overlay.
set -euo pipefail
root=${1:?expected staging directory}
[[ -d $root && $(realpath "$root") != / ]]
image=$root/var/lib/lxc/android/android-rootfs.img
units=$root/usr/lib/systemd/user/pulseaudio.service.d
hw=$root/opt/halium-overlay/system/lib64/hw
wrapper=audio.hidl_compat.default.so
alias=$hw/audio.primary.exynos9820.so

# These are the loader and wrapper inspected on Halium 12 #1378.
# debugfs is read-only here. Check the bytes, not debugfs's exit status.
check_image_file() {
    debugfs -R "cat $1" "$image" | sha256sum -c <(echo "$2  -")
}
check_image_file /system/lib64/libhardware.so 17e153dbb6869dfdac37dcf5b8541469ff3dadf379fb61a9583fc58d0aba6c63
check_image_file /system/lib64/hw/$wrapper e1590613740e6fba5b9ddec3d0c968b81cba82099edb73f92b5a0980f3d66a4c
grep -qF '.halium-overlay-dir' "$root/usr/libexec/lxc-android-config/mount-halium-overlay"
grep -qxF 'Environment=HYBRIS_USE_VENDOR_NAMESPACE=1' "$units/ubuntu-touch.conf"
grep -q '^load-module module-droid-discover ' "$root/etc/pulse/touch.pa"

# A single-file bind mount cannot create an absent HAL variant. Merge the
# directory instead; the relative link resolves inside the merged directory.
install -d -m755 "$hw"
if [[ $(readlink "$alias" || true) != "$wrapper" ]]; then
    ln -sT "$wrapper" "$alias"
fi
install -m644 /dev/null "$hw/.halium-overlay-dir"

# libhybris checks getenv() for presence, so setting it to 0 would still
# put libaudiohal.so in the wrong linker namespace.
install -m644 /dev/stdin "$units/zz-beyond0lte-hidl.conf" <<'EOF'
[Unit]
# A blocked Samsung HAL takes ~180 s per failed start/stop cycle. The
# default 10 s rate limit never catches this failure.
StartLimitIntervalSec=15min
StartLimitBurst=3

[Service]
UnsetEnvironment=HYBRIS_USE_VENDOR_NAMESPACE
EOF
