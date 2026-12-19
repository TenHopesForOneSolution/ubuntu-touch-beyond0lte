#!/usr/bin/env bash
# Native Ubuntu 24.04 arm64. Link against the actual UT runtime in the image.
set -euo pipefail
[[ $(dpkg --print-architecture) == arm64 ]]
lib=$(realpath "${1:?staged rootfs required}/usr/lib/aarch64-linux-gnu")
output=$(realpath -m "${2:?output plugin path required}")
here=$(dirname "$(realpath "$0")")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"

# Fail on rootfs drift: review the upstream slot and dependencies on upgrades.
echo "bcd036847263a51ceaaea61e67b30972b62f8c53696d026a5fa081efbe56c3ce  $lib/qt5/plugins/mediaservice/libaalmediaplayer.so" | sha256sum -c -
fetch() {
    git init -q "$1"
    git -C "$1" fetch -q --depth=1 "$2" "$3"
    git -C "$1" checkout -q --detach "$3"
}
core=https://gitlab.com/ubports/development/core
fetch player "$core/qtubuntu-media.git" 6873bd32b5d84ad76705f92cb2455a70a9d37c3e
fetch hub "$core/media-hub.git" 3b6947149b6454af10847d50adc8dc13e113b213
fetch signals "$core/qtubuntu-media-signals.git" 407f735433e45e37ffc6f8da7eb53e4f79c2ef4a
fetch hybris https://github.com/libhybris/libhybris.git 7079712a42ea2754adf747e70c6cc75764c8596e
git -C player apply "$here/qtubuntu-media.patch"

# Override UT-only development package paths. No target executables are run.
qmake -qt=5 player/src/aal/aal.pro -after \
    'PKGCONFIG=' \
    "INCLUDEPATH+= $work/hub/src/lib $work/signals/src $work/hybris/hybris/include/hybris" \
    "LIBS=-L$lib -l:libqtubuntu-media-signals.so.2 -l:libMediaHub.so.5" \
    'QMAKE_LFLAGS+=-Wl,-z,defs,-z,relro,-z,now'
make -j"$(nproc)"
strip --strip-unneeded libaalmediaplayer.so
readelf -h libaalmediaplayer.so | grep -F AArch64
install -m644 libaalmediaplayer.so "$output"
