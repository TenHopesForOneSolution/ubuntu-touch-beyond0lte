#!/usr/bin/env bash
# UBports halium-generic-adaptation-build-tools, build-tarball-mainline.sh
# (usrmerge layout). Use the same allowlist as the standalone image.
set -euo pipefail
umask 022
work=$(realpath -e "${1:?staging directory}")
release=${2:?kernel release}
shift 2
[[ $work != / && $release =~ ^[a-zA-Z0-9._+-]+-ut-s10e-g[0-9a-f]{12}$ ]]
dir=$work/device
name=out/device_beyond0lte
mkdir -p "$dir/partitions" "$dir/system"
install -m644 out/boot.img "$dir/partitions/boot.img"
set -- "$@" \
    opt/halium-overlay \
    usr/lib/systemd/user/pulseaudio.service.d/zz-beyond0lte-hidl.conf \
    usr/lib/systemd/system/lxc-android-config.service.d/50-beyond0lte-proximity.conf \
    usr/libexec/beyond0lte-proximity.py \
    usr/share/repowerd/device-configs/config-beyond0lte.xml \
    "usr/lib/modules/$release"
(
    cd "$work/system"
    cp -a --parents "$@" "$dir/system/"
)
chmod 755 "$dir/system"
# Keep the archive independent of extraction and checkout times. The separate
# UBports build stamp records the actual UTC packaging time.
epoch=${SOURCE_DATE_EPOCH:-$(git -C "$(dirname "$0")" log -1 --format=%ct)}
[[ $epoch =~ ^[0-9]+$ ]]
LC_ALL=C XZ_OPT="-T2 -3" tar --sort=name --mtime="@$epoch" --owner=root --group=root \
    -cJf "$name.tar.xz" -C "$dir" partitions/ system/

# A tar reader can reach the last entry even with a truncated XZ footer.
xz --test "$name.tar.xz"
python3 -IB "$(dirname "$0")/check-device-tarball.py" "$name.tar.xz" "$work/system" "$release" "$@"
date -u '+%Y%m%d-%H%M%SZ' > "$name.tar.build"
