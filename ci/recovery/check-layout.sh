#!/system/bin/sh
# Read-only. Compare Ubuntu and Unified Recovery cache views or validate the
# source fs_mgr table on the CI host. Never mount or open a partition.
set -eu
ufs=/dev/block/platform/13d60000.ufs/by-name

fail() {
    echo "S10e recovery: $*" >&2
    exit 1
}

check_table() {
    # Recovery writes a six-field fstab with literal spaces. The upgrader
    # uses grep | cut -d' ' for SYSTEM, then matches /boot by mount point.
    awk -v mode="$1" -v base="$ufs/" '
        BEGIN {
            entry["system"] = "/system ext4 noatime wait"
            entry["userdata"] = "/data ext4 noatime,nosuid,nodev wait,check,formattable"
            entry["boot"] = "/boot emmc defaults recoveryonly"
            entry["recovery"] = "/recovery emmc defaults recoveryonly"
            entry["misc"] = "/misc emmc defaults defaults"
            for (p in entry) {
                spec = entry[p]
                if (mode == "generated") {
                    split(spec, f, " ")
                    spec = (p == "system" ? "/mnt/system" : f[1]) " " f[2] " defaults 0 0"
                }
                expected[base p " " spec] = 1
            }
        }
        !NF || $1 ~ /^#/ { next }
        {
            if (mode == "input") $1 = $1
            if (!($0 in expected)) {
                print "Unexpected or duplicate entry: " $0
                bad = 1
            } else delete expected[$0]
        }
        END {
            for (row in expected) { print "Missing: " row; bad = 1 }
            exit bad
        }
    ' "$2" || fail "unexpected $1 fstab: $2"
}

check_cache() {
    # setup-fake-cache signals completion even on failure. #633 can later
    # unmount /data while the independent /cache bind remains mounted.
    # Reject unexpected mounts, including a second mount hiding a valid one.
    userdata=$(cat /sys/class/block/sda34/dev)
    state=$(awk -v dev="$userdata" -v data="$1" -v cache="$2" '
        function writable() {
            return $3 == dev && $6 ~ /^rw(,|$)/ && $(NF-2) == "ext4" && $NF ~ /^rw(,|$)/
        }
        $5 == data { if (!writable() || $4 != "/") bad = 1; roots++ }
        $5 == cache { if (!writable() || $4 != "/cache") bad = 1; binds++ }
        $5 == data "/cache" || index($5, data "/cache/") == 1 || index($5, cache "/") == 1 { bad = 1 }
        END {
            if (bad || binds != 1 || roots > 1) exit 1
            print roots ? "mounted" : "detached"
        }
    ' /proc/self/mountinfo) || fail "expected writable ext4 userdata cache bind mount"
    [ -d "$2" ] && [ ! -L "$2" ] && [ -x "$2" ] || fail "invalid cache directory"
    if [ "$state" = mounted ]; then
        [ -d "$1/cache" ] && [ ! -L "$1/cache" ] &&
            [ "$(stat -Lc '%d:%i' "$1/cache")" = "$(stat -Lc '%d:%i' "$2")" ] ||
            fail "$2 and $1/cache differ"
    elif [ -z "$expected" ]; then
        fail "$1 is detached: need --cache-inodes from the same Ubuntu installation"
    fi
    [ -d "$2/recovery" ] && [ ! -L "$2/recovery" ] && [ -x "$2/recovery" ] ||
        fail "missing or inaccessible cache/recovery directory"
    for file in "$2/recovery/ubuntu_command" "$2/recovery/ubuntu_command.applying" "$2/recovery/command"; do
        [ ! -e "$file" ] && [ ! -L "$file" ] || fail "pending or interrupted update: $file"
    done
    # #633 can process a stale /cache/removed when its optional extraction
    # finds no such member. Check the whole scratch area before transferring.
    for file in "$2/removed" "$2/system" "$2/partitions" "$2/data"; do
        [ ! -e "$file" ] && [ ! -L "$file" ] || fail "unexpected recovery scratch path: $file"
    done
    file="$2/ubuntu_updater.log"
    [ ! -L "$file" ] && { [ ! -e "$file" ] || [ -f "$file" ]; } ||
        fail "unexpected recovery log type: $file"
    parent=$(stat -Lc '%i' "$2")
    child=$(stat -Lc '%i' "$2/recovery")
    identity=$parent:$child
    [ -z "$expected" ] || [ "$identity" = "$expected" ] ||
        fail "cache inodes differ from Ubuntu"
}

expected=
case "${1-}" in
    --input)
        [ "$#" -eq 2 ] || fail "expected --input recovery.fstab"
        check_table input "$2"
        exit 0
        ;;
    --ubuntu)
        [ "$#" -eq 1 ] || fail "expected --ubuntu"
        [ "$(readlink -f /dev/disk/by-partlabel/userdata)" = /dev/sda34 ] &&
            [ -b /dev/sda34 ] && [ "$(cat /sys/class/block/sda34/size)" = 226097112 ] &&
            grep -Fxq PARTNAME=userdata /sys/class/block/sda34/uevent ||
            fail "unexpected Ubuntu userdata partition"
        check_cache /userdata /android/cache
        [ "$(readlink -f /cache)" = /android/cache ] || fail "unexpected Ubuntu /cache"
        echo "$identity"
        exit 0
        ;;
    --cache-inodes)
        [ "$#" -eq 2 ] && [ -n "$2" ] || fail "expected --cache-inodes parent:child"
        expected=$2
        ;;
    *) [ "$#" -eq 0 ] || fail "unknown arguments" ;;
esac

property() {
    value=$(getprop "$1") || fail "cannot read $1"
    [ "$value" = "$2" ] || fail "$1: expected '$2', got '$value'"
}

partition() {
    node=$ufs/$1
    info=/sys/class/block/$2
    [ -b "$node" ] && [ "$(readlink -f "$node")" = "/dev/block/$2" ] ||
        fail "$node does not point to block device $2"
    grep -Fxq "PARTNAME=$1" "$info/uevent" || fail "unexpected label on $2"
    [ "$(cat "$info/size")" = "$3" ] || fail "unexpected sector count for $2"
    echo "$1: $2 ($3 sectors)"
}

property ro.ubuntu.recovery true
property ro.product.device beyond0lte
property ro.systemimage.use_lvm false
property ro.systemimage.system_partition_size ""
property ro.ubuntu.recovery.fakecache true
property halium.datamount.done 1
[ ! -e /dev/ubports/rootfs ] && [ ! -e /dev/ubports/userdata ] ||
    fail "unexpected LVM mapping"
check_table input /etc/recovery.fstab
check_table generated /etc/fstab

# These are the measured 512-byte sector counts for the tested SM-G970F GPT.
partition boot sda14 112640
partition recovery sda15 132096
partition misc sda19 2048
partition system sda25 14336000
partition vendor sda26 3072000
partition userdata sda34 226097112
[ "$(readlink -f /dev/block/by-name/userdata)" = /dev/block/sda34 ] ||
    fail "setup-fake-cache cannot resolve userdata"

check_cache /data /cache
echo "S10e recovery: /data $state; cache inodes $identity"
df -k /cache
df -i /cache
echo "S10e recovery: physical layout and cache mount match"
