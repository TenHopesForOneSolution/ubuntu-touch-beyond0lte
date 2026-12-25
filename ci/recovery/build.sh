#!/usr/bin/env bash
# Run from the OS checkout in a clean Linux CI job after verifying kernel/Image.
set -euo pipefail
source deviceinfo-beyond0lte
source ci/fetch-input.sh
test -s kernel/Image
test -s kernel/dtbs.tar.gz
# The generic recovery uses 32-bit ARM BusyBox for xzcat and awk.
grep -Fxq 'CONFIG_COMPAT=y' kernel/kernel.config
grep -Fxq 'CONFIG_COMPAT_BINFMT_ELF=y' kernel/kernel.config
size=67633152
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

job=https://ci.ubports.com/job/UBportsCommunityPortsJenkinsCI/job/ubports%2Fporting%2Fcommunity-ports%2Fjenkins-ci%2Fgeneric_arm64/job/halium-14.0
# Jenkins also republishes unchanged ramdisks. Accept only #633's digest.
fetch recovery.gz "$job/633/artifact/ramdisk-recovery.img" \
    "$job/lastSuccessfulBuild/artifact/ramdisk-recovery.img"
fetch mkboot.tar.gz https://codeload.github.com/LineageOS/android_system_tools_mkbootimg/tar.gz/40a19c4c5ffe8b86c6c61318c8aa4ffe35d6e7ad
fetch avbtool.py https://raw.githubusercontent.com/LineageOS/android_external_avb/5b9967317241775cdf985c9236741ac4243de420/avbtool.py
mkdir "$work/ramdisk" "$work/mkboot"
tar -xzf "$work/mkboot.tar.gz" --strip-components=1 -C "$work/mkboot"

python3 ci/recovery/dtbo.py kernel/dtbs.tar.gz "$work/dtbo"

# Preserve ownership across extraction and repacking, like UBports make-bootimage.
fakeroot -- bash -s -- "$work" "$PWD" <<'SH'
set -euo pipefail
source "$2/deviceinfo-beyond0lte"
cd "$1/ramdisk"
gzip -dc ../recovery.gz | cpio --no-absolute-filenames -id
for marker in /cache/recovery/ubuntu_command --update_ubuntu /system/bin/system-image-upgrader; do
    grep -aFq -- "$marker" system/bin/recovery
done
test -x system/bin/system-image-upgrader
test -s system/etc/system-image/archive-master.tar.xz
test -s system/etc/system-image/archive-master.tar.xz.asc
install -m644 "$2/ci/recovery/recovery.fstab" system/etc/recovery.fstab
bash "$2/ci/recovery/check-layout.sh" --input system/etc/recovery.fstab
rc=system/etc/init/hw/init.rc
grep -q 'setprop ro.ubuntu.recovery true' "$rc"
grep -q 'setprop ro.ubuntu.recovery.fakecache true' "$rc"
grep -q 'wait_for_prop halium.datamount.done 1' "$rc"
grep -Fq 'MOUNT_DEV=/dev/block/by-name/userdata' system/bin/setup-fake-cache
grep -Fq 'mount -o bind /data/cache /cache' system/bin/setup-fake-cache
cat >> prop.default <<EOF

ro.product.brand=$deviceinfo_manufacturer
ro.product.device=$deviceinfo_codename
ro.product.manufacturer=$deviceinfo_manufacturer
ro.product.model=$deviceinfo_name
ro.product.name=halium_$deviceinfo_codename
ro.recovery.usb.vid=18D1
ro.recovery.usb.adb.pid=D001
ro.recovery.usb.fastboot.pid=4EE0
sys.usb.controller=10c00000.dwc3
service.adb.root=1
ro.build.ab_update=false
ro.systemimage.use_lvm=false
EOF
find . -print0 | LC_ALL=C sort -z | cpio -0 -o -H newc | gzip -n -9 > ../initrd.gz
SH

image=$work/recovery.img
python3 "$work/mkboot/mkbootimg.py" --kernel kernel/Image --ramdisk "$work/initrd.gz" \
    --header_version 1 --recovery_dtbo "$work/dtbo" \
    --base "$deviceinfo_flash_offset_base" --pagesize "$deviceinfo_flash_pagesize" \
    --kernel_offset "$deviceinfo_flash_offset_kernel" --ramdisk_offset "$deviceinfo_flash_offset_ramdisk" \
    --second_offset "$deviceinfo_flash_offset_second" --tags_offset "$deviceinfo_flash_offset_tags" \
    --os_version "$deviceinfo_bootimg_os_version" --os_patch_level "$deviceinfo_bootimg_os_patch_level" \
    --cmdline 'androidboot.boot_devices=13d60000.ufs' -o "$image"
avb=(python3 "$work/avbtool.py")
footer=(--partition_name recovery --partition_size "$size")
max=$("${avb[@]}" add_hash_footer "${footer[@]}" --calc_max_image_size)
actual=$(stat -c %s "$image")
echo "Recovery payload: $actual / $max bytes before AVB"
test "$actual" -le "$max"
"${avb[@]}" add_hash_footer "${footer[@]}" --algorithm NONE --image "$image"
"${avb[@]}" info_image --image "$image"
test "$(stat -c %s "$image")" -eq "$size"
test "$(head -c 8 "$image")" = 'ANDROID!'
mkdir -p out
mv "$image" out/recovery.img
(cd out && sha256sum recovery.img > recovery.img.sha256)
