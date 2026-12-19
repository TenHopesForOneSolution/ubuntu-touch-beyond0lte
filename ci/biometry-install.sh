#!/usr/bin/env bash
# Run as the image staging owner, after extracting rootfs and Halium.
set -euo pipefail
root=${1:?missing staging root}
[[ $root == /* && $(realpath -e "$root") != / ]]
lib=libbiometry.so.2.0.0
target=$root/usr/lib/aarch64-linux-gnu/$lib
[[ -f $target && ! -L $target ]]
# Refuse a different base package, including future upstream fixes.
echo "422fee3efe086471a88bd2f824c60d056d154cc5c3a79b2dc41e015d35226d0e  $target" | sha256sum --strict -c -
test -s "$root/usr/lib/aarch64-linux-gnu/libapparmor.so.1"
install -m644 "biometry/$lib" "$target"
sha256sum "biometry/$lib" >> out/inputs.sha256
