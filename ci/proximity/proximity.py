"""Adapt G970FXXSGHWC1 physical proximity to Android TYPE_PROXIMITY."""

import hashlib
import mmap
from pathlib import Path
import struct
import subprocess
import sys
import tempfile


HAL = Path("/android/vendor/lib64/sensors.sensorhub.so")
CONTAINER_HAL = Path("/var/lib/lxc/android/rootfs/vendor/lib64/sensors.sensorhub.so")
STOCK = "410b3cb163336f5d1482ccec2066bfc1e6da55a94ff2f1c8b83826c2405299ac"
ADAPTED = "289eea3090797d27cb9f2566e9dc3f9fdc46d106587d5c6e99a208c741d56961"


def adapt(data):
    if hashlib.sha256(data).hexdigest() != STOCK:
        raise ValueError("unexpected Samsung HAL; skipping proximity overlay")
    result = bytearray(data)
    # File offsets, not ELF virtual addresses. The constructor copies the
    # first 16 bytes of sensors_event_t from .rodata at 0x121d0.
    # The other two fields are sensor_t.type in ProxiLightSensorList[0]
    # and proximity respectively. Keep the handle (8) and flags (3).
    for offset in (0x121D8, 0x31140, 0x31CA0):
        if struct.unpack_from("<I", data, offset)[0] != 65592:
            raise ValueError("unexpected physical proximity type")
        struct.pack_into("<I", result, offset, 8)
    # Both descriptors point to this same string.
    old = b"com.samsung.sensor.physical_proximity"
    result = result.replace(old, b"android.sensor.proximity".ljust(len(old), b"\0"))
    if hashlib.sha256(result).hexdigest() != ADAPTED:
        raise ValueError("proximity overlay digest mismatch")
    return result


def overlay():
    data = HAL.read_bytes()
    if hashlib.sha256(data).hexdigest() == ADAPTED:
        return
    result = adapt(data)
    # /run is noexec. Allow executable mappings only on the read-only
    # single-file bind. The mount keeps the inode alive after unlink.
    with tempfile.NamedTemporaryFile(dir="/run", prefix="beyond0-prox-") as tmp:
        tmp.write(result)
        tmp.flush()
        Path(tmp.name).chmod(0o644)
        subprocess.run(["mount", "--bind", tmp.name, HAL], check=True)
        try:
            # The shared vendor mount propagates binds but not per-mount flags.
            for path in (HAL, CONTAINER_HAL):
                if not path.samefile(tmp.name):
                    raise ValueError(f"proximity overlay missing at {path}")
                subprocess.run(["mount", "-o", "remount,bind,ro,exec,nosuid,nodev", path],
                               check=True)
                with path.open("rb") as f, mmap.mmap(
                    f.fileno(), 0, flags=mmap.MAP_PRIVATE, prot=mmap.PROT_READ | mmap.PROT_EXEC
                ) as view:
                    if hashlib.sha256(view).hexdigest() != ADAPTED:
                        raise ValueError("unexpected mounted HAL")
        except Exception:
            subprocess.run(["umount", HAL], check=True)
            raise
    print("beyond0lte: physical proximity mapped to Android type 8")


if __name__ == "__main__":
    if sys.argv[1:] == ["--overlay"]:
        overlay()
    elif len(sys.argv) == 3 and sys.argv[1] == "--check":
        print(hashlib.sha256(adapt(Path(sys.argv[2]).read_bytes())).hexdigest())
    else:
        sys.exit("usage: proximity.py --check STOCK_HAL | --overlay")
