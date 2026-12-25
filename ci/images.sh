#!/usr/bin/env bash
set -euo pipefail
source deviceinfo-beyond0lte
release=$(jq -er '.kernel_release' kernel/build-info.json)
[[ "$release" =~ ^[a-zA-Z0-9._+-]+-ut-s10e-g[0-9a-f]{12}$ ]] || exit 1
work=$(mktemp -d)
trap 'sudo rm -rf -- "$work"' EXIT
mkdir -p out "$work/system"

fetch() {
    curl --fail --location --retry 3 --output "$work/$2" "$1"
    (cd "$work" && echo "$3  $2" | sha256sum --strict -c -)
    printf '%s  %s\n' "$3" "$2" >> out/inputs.sha256
}
cp kernel/build-info.json out/
cp kernel/SHA256SUMS out/kernel.sha256
: > out/inputs.sha256
fetch "$deviceinfo_prebuilt_boot_ramdisk_source" initrd \
    0bbac4577f3567aec935c958216de5d30c7355452ca56248d6728f4f2634bdb6
fetch https://codeload.github.com/LineageOS/android_system_tools_mkbootimg/tar.gz/40a19c4c5ffe8b86c6c61318c8aa4ffe35d6e7ad mkboot.tar.gz \
    e670ad60ef963b85ea0b0bc1cb5ea0b659270ae1424a35a9046d87d6f2eb49bc
mkdir "$work/mkboot"
tar -xzf "$work/mkboot.tar.gz" --strip-components=1 -C "$work/mkboot"
python3 "$work/mkboot/mkbootimg.py" --kernel kernel/Image --ramdisk "$work/initrd" \
    --cmdline "$deviceinfo_kernel_cmdline" --header_version "$deviceinfo_bootimg_header_version" \
    --os_version "$deviceinfo_bootimg_os_version" --os_patch_level "$deviceinfo_bootimg_os_patch_level" \
    --base "$deviceinfo_flash_offset_base" --pagesize "$deviceinfo_flash_pagesize" \
    --kernel_offset "$deviceinfo_flash_offset_kernel" --ramdisk_offset "$deviceinfo_flash_offset_ramdisk" \
    --second_offset "$deviceinfo_flash_offset_second" --tags_offset "$deviceinfo_flash_offset_tags" \
    -o out/boot.img
test "$(head -c 8 out/boot.img)" = 'ANDROID!'
# Check the complete image including the ramdisk and alignment padding.
test "$(stat -c %s out/boot.img)" -le 57671680

# Extract the same layers as UBports' system-image-from-ota into a staging
# directory, preserving owners and file capabilities. No debug OTA overlays.
ci=https://ci.ubports.com/job
# Jenkins expires its .tar.gz after a handful of builds. Use the same
# android9plus arm64 rootfs from the UBports system-image pool. The pool
# filename is NOT the SHA-256 of the .tar.xz; pin the signed index checksum.
rootfs_job="$ci/ubuntu-touch-rootfs/job/ubports%252F${deviceinfo_ubuntu_touch_release}"
rootfs_build=200
rootfs_url=https://system-image.ubports.com/pool/rootfs-2faf926ef99954dd47e8ceebbfb5263d195be57471017bd96db0f09277024762.tar.xz
rootfs_sha256=3e2fdfa825faa758ae734c7eaa782af0d1337d7b642af8927f26d64ed21d4069
if [[ -n ${GITHUB_STEP_SUMMARY:-} ]]; then
    echo "Ubuntu Touch: [$deviceinfo_ubuntu_touch_release #$rootfs_build]($rootfs_url)" >> "$GITHUB_STEP_SUMMARY"
    latest=$(curl -fsSL --max-time 15 "$rootfs_job/lastSuccessfulBuild/buildNumber" || true)
    if [[ $latest =~ ^[0-9]+$ ]] && (( latest > rootfs_build )); then
        echo "::warning::UBports rootfs #$latest is available. Review the camera and biometryd pins before updating."
    fi
fi
fetch "$rootfs_url" rootfs.tar.xz "$rootfs_sha256"
fetch "$ci/UBportsCommunityPortsJenkinsCI/job/ubports%252Fporting%252Fcommunity-ports%252Fjenkins-ci%252Fgeneric_arm64/job/halium-12.0/1378/artifact/halium_halium_arm64.tar.xz" halium.tar.xz \
    0d8b04b60ff1bf1ab2c772e87a92f2d74c74c4baae5bd0d91c4221b07204b705
root=$work/system
extract=(sudo tar --numeric-owner --xattrs --xattrs-include='*' -xp)
# Both archives already include the system/ prefix, including hard links.
"${extract[@]}" -f "$work/rootfs.tar.xz" -C "$work"
"${extract[@]}" -f "$work/halium.tar.xz" -C "$work"
sudo bash ci/rootfs-metadata.sh "$root"
lxc=$root/var/lib/lxc/android
if sudo test -f "$lxc/system.img"; then
    sudo mv "$lxc/system.img" "$lxc/android-rootfs.img"
fi
sudo test -s "$lxc/android-rootfs.img"
sudo test -x "$root/usr/bin/repowerd" || sudo test -x "$root/usr/sbin/repowerd"
sudo test -x "$root/usr/bin/fscrypt"
sudo install -Dm755 ci/gps/gnss-status "$root/usr/libexec/beyond0lte-gnss-status"
tag="ut-24.04-${GITHUB_RUN_NUMBER}.${GITHUB_RUN_ATTEMPT}"
jq -n --arg tag "$tag" --arg commit "$GITHUB_SHA" --arg kernel "$KERNEL_TAG" \
    --arg branch "$deviceinfo_ubuntu_touch_release" --argjson rootfs "$rootfs_build" \
    '{format:1, device:"beyond0lte", tag:$tag, commit:$commit, kernel:$kernel,
      branch:$branch, rootfs:$rootfs, halium:12}' > "$work/version.json"
sudo python3 ci/locale-ru.py "$root"
sudo bash ci/biometry-install.sh "$root"
sudo install -Dm644 ci/proximity/proximity.py "$root/usr/libexec/beyond0lte-proximity.py"
sudo install -Dm644 ci/proximity/50-beyond0lte-proximity.conf \
    "$root/usr/lib/systemd/system/lxc-android-config.service.d/50-beyond0lte-proximity.conf"
bash ci/camera/build.sh "$root" "$work/libaalmediaplayer.so"
sudo install -m644 "$work/libaalmediaplayer.so" \
    "$root/usr/lib/aarch64-linux-gnu/qt5/plugins/mediaservice/libaalmediaplayer.so"
(cd "$work" && sha256sum libaalmediaplayer.so) >> out/inputs.sha256

# Rootfs #200 uses journald without rsyslog. Preserve the upstream size
# limits and postrotate hooks for systems that do have these optional logs.
sed '/^    missingok$/d' overlay/system/etc/logrotate.d/touch-syslog |
    cmp - "$root/etc/logrotate.d/touch-syslog"

# Install only the S10e adaptation, not unrelated Samsung device profiles.
adaptation=(etc/deviceinfo/devices/beyond0lte.yaml etc/default/lsc-wrapper.d/10-force-hwc2.conf \
            etc/gbinder.d/50-beyond0lte.conf \
            etc/logrotate.d/touch-syslog \
            usr/lib/systemd/system/dpkg-db-backup.service.d/50-beyond0lte.conf \
            etc/ofono/ril_subscription.conf usr/lib/udev/rules.d/70-beyond0lte.rules \
            usr/lib/udev/rules.d/72-beyond0lte-power.rules \
            usr/lib/systemd/system/upower.service.d/50-beyond0lte.conf \
            usr/lib/systemd/system/repowerd.service.d/50-beyond0lte-dt2w.conf \
            usr/lib/systemd/system/beyond0lte-dt2w.path \
            usr/lib/systemd/system/beyond0lte-dt2w.service \
            usr/libexec/beyond0lte-dt2w \
            usr/lib/udev/rules.d/91-beyond0lte-audio.rules \
            usr/lib/NetworkManager/conf.d/50-beyond0lte-p2p.conf \
            usr/lib/systemd/system/console-setup.service.d/50-beyond0lte.conf \
            usr/share/lightdm/lightdm.conf.d/90-beyond0lte.conf \
            usr/share/repowerd/device-configs/config-beyond0.xml)
for path in "${adaptation[@]}"; do
    sudo install -D -m644 "overlay/system/$path" "$root/$path"
done
udevadm verify -N never "$root/usr/lib/udev/rules.d/72-beyond0lte-power.rules"
sudo ln -s config-beyond0.xml "$root/usr/share/repowerd/device-configs/config-beyond0lte.xml"
if [[ ${AUDIO_DIAGNOSTICS:-false} == true ]]; then
    units=$root/usr/lib/systemd/system
    sudo install -m644 ci/diagnostics/beyond0lte-audio.{service,timer} "$units/"
    sudo install -m644 ci/diagnostics/beyond0lte-audio-snapshot "$root/usr/libexec/"
    sudo mkdir -p "$units/timers.target.wants"
    sudo ln -s ../beyond0lte-audio.timer "$units/timers.target.wants/"
fi
# Rootfs 200 treats a skipped cache check as an ExecStartPre failure on
# standalone images. Keep real cache errors fatal and load all profiles.
helper=$root/usr/libexec/lxc-android-config/wipe-aa-cache-on-channel-switch.py
sudo sed -i '/Current system is not system-image based/{n;s/^        return 1$/        return 0/;}' "$helper"
sudo mkdir -p "$root/opt"
sudo cp -r --no-preserve=ownership overlay/system/opt/halium-overlay "$root/opt/"
sudo bash ci/check-android-init.sh "$root"
python3 -B ci/audio/check-boot.py "$root/opt/halium-overlay"
sudo bash ci/audio/install.sh "$root"
sudo mkdir -p "$root/usr/lib/modules"
"${extract[@]}" -f kernel/modules.tar.gz -C "$root/usr" "lib/modules/$release"
sudo depmod -b "$root" "$release"
sudo test -s "$root/usr/lib/modules/$release/modules.dep"

# The system-image server supplies rootfs, generic Halium and channel/version
# separately. Package only the S10e files, never the entire staging tree.
bash ci/device-tarball.sh "$work" "$release" "${adaptation[@]}"
install -m644 installer/beyond0lte.yml out/

# Match UBports' default raw system image size and the S10e block size.
truncate -s 3584M out/ubuntu.img
sudo mkfs.ext4 -q -F -b "$deviceinfo_rootfs_image_sector_size" -O '^orphan_file' \
    -d "$root" out/ubuntu.img
e2fsck -fn out/ubuntu.img
system_hash=$(sha256sum out/ubuntu.img | cut -d' ' -f1)
zstd -T0 -8 --rm out/ubuntu.img
zstd -dc out/ubuntu.img.zst | sha256sum -c <(echo "$system_hash  -")
jq --arg boot "$(sha256sum out/boot.img | cut -d' ' -f1)" \
   --arg archive "$(sha256sum out/ubuntu.img.zst | cut -d' ' -f1)" \
   --arg system "$system_hash" \
   '. + {boot_partition_bytes:57671680, system_bytes:3758096384,
         boot_sha256:$boot, archive_sha256:$archive, system_sha256:$system}' \
   "$work/version.json" > out/images.json
(cd out && sha256sum boot.img ubuntu.img.zst build-info.json inputs.sha256 kernel.sha256 \
    images.json device_beyond0lte.tar.xz device_beyond0lte.tar.build beyond0lte.yml > SHA256SUMS)
