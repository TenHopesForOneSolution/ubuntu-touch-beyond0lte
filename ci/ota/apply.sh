#!/bin/sh
# Executed in a separate BusyBox shell before Halium mounts SYSTEM.
set -eu
cd /tmpmnt/.beyond0lte-ota
system=/dev/sda25
boot=/dev/sda14

partition() {
    dev=$1
    name=$2
    bytes=$3
    sys=/sys/class/block/${dev##*/}
    [ -b "$dev" ]
    [ "$(readlink -f "/dev/disk/by-partlabel/$name")" = "$dev" ]
    [ "$(blockdev --getsize64 "$dev")" = "$bytes" ]
    if [ "$name" != userdata ]; then
        [ -z "$(ls -A "$sys/holders")" ]
        [ "$(blockdev --getro "$dev")" = 0 ]
        awk -v id="$(cat "$sys/dev")" '$3==id {exit 1}' /proc/self/mountinfo
    else
        awk -v id="$(cat "$sys/dev")" '$3==id && $5=="/tmpmnt" {ok=1} END {exit !ok}' /proc/self/mountinfo
    fi
}

verify() {
    [ -f "$1" ] && [ ! -L "$1" ] || exit 1
    [ "$(stat -c '%u:%s' "$1")" = "0:$2" ]
    [ "$(sha256sum "$1")" = "$3  $1" ]
}

write_image() {
    dd if="$1" of="$2" bs=1048576 conv=notrunc,fsync
    blockdev --flushbufs "$2"
    actual=$(dd if="$2" bs=1048576 count="$3" | sha256sum)
    [ "${actual%% *}" = "$4" ]
}

umask 077
[ "$(stat -c '%u:%a' .)" = 0:700 ]
[ ! -L /tmpmnt/.beyond0lte-ota ]
grep -q BEYOND0LTE /proc/device-tree/model
partition /dev/sda34 userdata 115761721344
partition "$system" system 7340032000
partition "$boot" boot 57671680
[ "$(cat /sys/class/power_supply/battery/capacity)" -ge 40 ]
read -r system_hash boot_hash < hashes
verify ubuntu.img 3758096384 "$system_hash"
verify boot.img 57671680 "$boot_hash"
if [ -f pending ]; then
    mv pending applying
    sync
fi
write_image ubuntu.img "$system" 3584 "$system_hash"
write_image boot.img "$boot" 55 "$boot_hash"
mv applying complete
sync
rm -f ubuntu.img boot.img || true
sync
