"""Reproduce the SM-G970F recovery DT table from the kernel release."""
import struct
import sys
import tarfile
from pathlib import Path

ranges = [(17, 17), (18, 18), (19, 19), (20, 21), (22, 23), (24, 24), (25, 255)]
page = 2048
table = bytearray(32 * (1 + len(ranges)))
with tarfile.open(sys.argv[1], "r:gz") as archive:
    for index, (first, last) in enumerate(ranges, 1):
        member = archive.getmember(f"./samsung/exynos9820-beyond0lte_eur_open_{first}.dtbo")
        if not member.isfile() or not 40 <= member.size <= 1024 * 1024:
            raise ValueError(member.name)
        blob = archive.extractfile(member).read()
        if struct.unpack_from(">II", blob) != (0xd00dfeed, len(blob)):
            raise ValueError(member.name)
        # Samsung stores the revision bounds in the first byte of custom[0:2].
        struct.pack_into(">8I", table, index * 32, len(blob), len(table), 0, 0,
                         first << 24, last << 24, 0, 0)
        table.extend(blob)
struct.pack_into(">8I", table, 0, 0xd7b7ab1e, len(table), 32, 32, len(ranges), 32, page, 0)
table.extend(bytes(-len(table) % page))
Path(sys.argv[2]).write_bytes(table)
