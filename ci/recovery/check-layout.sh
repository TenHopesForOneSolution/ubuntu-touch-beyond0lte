#!/system/bin/sh
# Read-only. Run in Unified Recovery with no arguments, or check the source
# fs_mgr table on the CI host with --input. Never mount or open a partition.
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

if [ "$#" -ne 0 ]; then
    [ "$#" -eq 2 ] && [ "$1" = --input ] || fail "expected --input recovery.fstab"
    check_table input "$2"
    exit 0
fi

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

# setup-fake-cache signals completion even on failure. Check the mounts
# themselves and the directory identity without creating a marker.
userdata=$(cat /sys/class/block/sda34/dev)
awk -v dev="$userdata" '
    $3 == dev && $6 ~ /^rw(,|$)/ && / - ext4 / {
        if ($4 == "/" && $5 == "/data") data++
        if ($4 == "/cache" && $5 == "/cache") cache++
    }
    END { exit !(data == 1 && cache == 1) }
' /proc/self/mountinfo || fail "expected writable ext4 userdata and its cache bind mount"
cache=$(stat -Lc "%d:%i" /data/cache)
[ -n "$cache" ] && [ "$cache" = "$(stat -Lc "%d:%i" /cache)" ] ||
    fail "/cache and /data/cache differ"
df -k /cache
echo "S10e recovery: physical layout and cache mount match"
