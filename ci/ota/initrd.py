"""Insert the offline installer into the pinned Halium newc initramfs."""
import gzip
from pathlib import Path
import sys


HOOK = b"""
    ota_dir=/tmpmnt/.beyond0lte-ota
    if [ ! -L "$ota_dir" ] && [ "$(stat -c '%u:%a' "$ota_dir" 2>/dev/null)" = 0:700 ] &&
       { [ -f "$ota_dir/pending" ] || [ -f "$ota_dir/applying" ]; }; then
        tell_kmsg "Checking S10e offline update"
        if /bin/sh -s >"$ota_dir/install.log" 2>&1 <<'S10E_OTA_EOF'
""" + Path(__file__).with_name("apply.sh").read_bytes() + b"""
S10E_OTA_EOF
        then
            tell_kmsg "S10e update verified, rebooting"
            sync
            umount /tmpmnt || true
            /sbin/reboot -f
            while :; do sleep 60; done
        elif [ -f "$ota_dir/applying" ] || [ -f "$ota_dir/complete" ]; then
            tell_kmsg "S10e update interrupted; use Lineage Recovery"
            sync
            while :; do sleep 60; done
        else
            tell_kmsg "S10e OTA preflight failed; retaining installed OS"
            mv "$ota_dir/pending" "$ota_dir/rejected" || true
        fi
    fi
"""


def insert(data):
    offset = 0
    while data[offset:offset+6] == b"070701":
        size = int(data[offset+54:offset+62], 16)
        end = offset + 110 + int(data[offset+94:offset+102], 16)
        start = (end + 3) & ~3
        following = (start + size + 3) & ~3
        if data[offset+110:end-1] == b"scripts/halium":
            script = data[start:start+size]
            marker = b"\n\tidentify_file_layout\n"
            if script.count(marker) != 1 or b"S10E_OTA_EOF" in script:
                raise ValueError("Unexpected Halium script")
            script = script.replace(marker, HOOK + marker)
            return (data[:offset+54] + f"{len(script):08x}".encode() +
                    data[offset+62:start] + script + bytes(-len(script) % 4) + data[following:])
        offset = following
    raise ValueError("Missing Halium script")


if __name__ == "__main__":
    path = Path(sys.argv[1])
    path.write_bytes(gzip.compress(insert(gzip.decompress(path.read_bytes())), mtime=0))
