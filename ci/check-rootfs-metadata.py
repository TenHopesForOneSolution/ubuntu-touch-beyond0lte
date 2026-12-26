"""Verify the standalone #200 metadata in the finished ext4 image, without mounting it."""

import os
from pathlib import Path
import re
import struct
import subprocess
import sys


if len(sys.argv) != 2 or not Path(sys.argv[1]).is_file():
    sys.exit("Usage: python3 ci/check-rootfs-metadata.py ubuntu.img")
image = Path(sys.argv[1]).resolve()


def read(command):
    # debugfs may exit successfully for a missing inode or xattr.
    result = subprocess.run(["debugfs", "-R", command, image], env={**os.environ, "LC_ALL": "C"},
                            capture_output=True, timeout=15)
    if result.returncode or not result.stdout:
        sys.exit(f"Cannot read {command}: {result.stderr.decode(errors='replace')}")
    return result.stdout


def inode(path, kind, mode, gid=0):
    data = read("stat " + path).decode()
    attrs = re.search(r"Type:\s+(\w+)\s+Mode:\s+([0-7]+)", data)
    owner = re.search(r"User:\s+(\d+)\s+Group:\s+(\d+)", data)
    if (not attrs or not owner or (attrs[1], int(attrs[2], 8)) != (kind, mode)
            or (int(owner[1]), int(owner[2])) != (0, gid)):
        sys.exit(f"Unexpected inode for {path}: {data[:220]}")


def capability(path, *bits):
    inode(path, "regular", 0o755)
    value = read(f"ea_get -f /dev/stdout {path} security.capability")
    # VFS_CAP_REVISION_2, effective, only the expected permitted bits.
    if value != struct.pack("<5I", 0x02000001, sum(1 << bit for bit in bits), 0, 0, 0):
        sys.exit(f"Unexpected file capabilities on {path}: {value.hex()}")


capability("/usr/bin/ping", 13)  # NET_RAW
capability("/usr/lib/aarch64-linux-gnu/gstreamer1.0/gstreamer-1.0/gst-ptp-helper",
           10, 12, 23)  # NET_BIND_SERVICE, NET_ADMIN, SYS_NICE

journal = "/var/log/journal"
inode(journal, "directory", 0o2755, 105)
for acl in ("system.posix_acl_access", "system.posix_acl_default"):
    value = read(f"ea_get -f /dev/stdout {journal} {acl}")
    if len(value) != 44 or value[:4] != struct.pack("<I", 2):
        sys.exit(f"Unexpected {acl} encoding on {journal}")
    # user::rwx,group::r-x,group:adm:r-x,mask::r-x,other::r-x. Only the
    # named group carries a meaningful ID in the Linux POSIX ACL format.
    entries = list(struct.iter_unpack("<HHI", value[4:]))
    if [e[:2] for e in entries] != [(1, 7), (4, 5), (8, 5), (16, 5), (32, 5)] or entries[2][2] != 4:
        sys.exit(f"Unexpected {acl} on {journal}: {entries}")

for directory in ("/var", "/var/lib"):
    inode(directory, "directory", 0o755)
for path, mode, text in (("/etc/default/locale", 0o664, b'LANG="en_US.UTF-8"\n'),
                         ("/etc/locale.conf", 0o644, b"#LANG=C.UTF-8\n")):
    inode(path, "regular", mode)
    if read("cat " + path) != text:
        sys.exit(f"Changed locale defaults: {path}")
rules = read("cat /usr/lib/tmpfiles.d/debian.conf").splitlines()
if [line.split() for line in rules if b"/etc/default/locale" in line] != [
        b"L /etc/default/locale - - - - ../locale.conf".split()]:
    sys.exit("Unexpected tmpfiles locale rule")
print("Verified standalone ext4 capabilities, journal ACLs, /var modes and locale defaults")
