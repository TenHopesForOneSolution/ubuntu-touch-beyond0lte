"""Audit an offline copy of one no-wipe system-image transfer. Never apply it."""

import argparse
import configparser
import hashlib
import json
import lzma
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import time


DEVICE = "beyond0lte"
# The archive-master keyring.gpg in both rootfs #200 and Recovery #633.
ROOT_SHA256 = "dbce40165012de0f7468d369a1c0ca784bf486dc99317c46e5280ea62447e365"
MASTER = "image-master.tar.xz"
SIGNING = "image-signing.tar.xz"
ROLES = ["rootfs", "device", "boot", "keyring", "version"]
BOOT_SIZE = 57_671_680
CACHE_MARGIN = 16 * 1024**2
INODE_MARGIN = 16
CHANNELS = {f"24.04-2.x/arm64/android9plus/{track}" for track in ("daily", "rc", "stable")}
SERVICE = "system/etc/system-image/"
ROOT_PATH = "system/usr/share/system-image/archive-master.tar.xz"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def size(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_size > 0, f"Expected a nonempty regular file: {path}")
    return info.st_size


def verify(path, keys, excluded=()):
    signature = path.with_name(path.name + ".asc")
    size(path)
    size(signature)
    result = subprocess.run(
        ["gpgv", "--homedir", keys.parent, "--keyring", keys, "--status-fd=1", signature, path],
        capture_output=True, timeout=180)
    lines = result.stdout.splitlines()
    valid = [line.split() for line in lines if line.startswith(b"[GNUPG:] VALIDSIG ")]
    good = sum(line.startswith(b"[GNUPG:] GOODSIG ") for line in lines)
    require(result.returncode == 0 and len(valid) == good == 1 and len(valid[0]) >= 11,
            f"Signature check failed: {path.name}")
    require(not {valid[0][2], valid[0][-1]}.intersection(excluded), f"Blacklisted signer: {path.name}")


def member(archive, name):
    matches = [item for item in archive if item.name == name]
    require(len(matches) == 1, f"Expected exactly one {name}")
    item = matches[0]
    require(item.isfile() and 0 < item.size <= 1024 * 1024, f"Unexpected metadata: {name}")
    with archive.extractfile(item) as stream:
        return stream.read()


def keyring(path, role, home):
    require(size(path) <= 1024 * 1024, f"Unexpected keyring size: {path.name}")
    with tarfile.open(path, "r:xz") as archive:
        info = json.loads(member(archive, "keyring.json"))
        raw = member(archive, "keyring.gpg")
        require(len(archive.getmembers()) == 2, f"Unexpected keyring entries: {path.name}")
    require(info["type"] == role, f"Wrong keyring type: {path.name}")
    if "expiry" in info or role == "image-signing":
        require(type(info.get("expiry")) is int and info["expiry"] > time.time(),
                f"Missing or expired keyring lifetime: {path.name}")
    if role == "archive-master":
        require(hashlib.sha256(raw).hexdigest() == ROOT_SHA256, "Unknown UBports archive master")
    dest = home / (role + ".gpg")
    dest.write_bytes(raw)
    return dest


def signing_key(metadata, cache, home):
    root = metadata / "archive-master.tar.xz"
    archive = keyring(root, "archive-master", home)
    verify(root, archive)
    verify(cache / MASTER, archive)
    master = keyring(cache / MASTER, "image-master", home)
    blacklist = metadata / "blacklist.tar.xz"
    verify(blacklist, master)
    blocked = keyring(blacklist, "blacklist", home)
    listing = subprocess.run(
        ["gpg", "--no-options", "--batch", "--homedir", home, "--with-colons", "--show-keys", blocked],
        check=True, capture_output=True, timeout=15).stdout.splitlines()
    excluded = {row.split(b":")[9] for row in listing if row.startswith(b"fpr:")}
    require(excluded, "Empty or unreadable UBports blacklist")
    verify(cache / SIGNING, master, excluded)
    return keyring(cache / SIGNING, "image-signing", home), excluded


def layers(images, version, base, prefix):
    kind = "delta" if base is not None else "full"
    choices = [item for item in images if item["type"] == kind and item["version"] == version
               and item.get("base") == base]
    require(len(choices) == 1, f"Expected one signed {kind} for revision {version}")
    image = choices[0]
    require(type(image["version"]) is int and ("base" not in image if base is None
                                                else type(image["base"]) is int),
            "Expected integer revisions")
    level = image.get("si_compat_level", 1)
    require(type(level) is int and 1 <= level <= 2, "Unsupported client compatibility level")
    files = sorted(image["files"], key=lambda item: item["order"])
    roles = {}
    for i, item in enumerate(files):
        path = item["path"]
        name = Path(path).name
        role = name.partition("-")[0]
        require(type(item["order"]) is int and item["order"] == i and role not in roles
                and item["signature"] == path + ".asc", f"Bad order, duplicate or signature path: {name}")
        require(type(item["size"]) is int and item["size"] > 0
                and re.fullmatch("[0-9a-f]{64}", item["checksum"]), f"Bad size or checksum: {name}")
        if role == "version":
            require(path == f"{prefix}/version-{version}.tar.xz", "Wrong version layer path")
        else:
            pattern = r"/pool/([a-z]+)-[0-9a-f]{64}"
            if base is not None and role in ("rootfs", "device"):
                pattern += r"\.delta-\1-[0-9a-f]{64}"
            require(re.fullmatch(pattern + r"\.tar\.xz", path), f"Bad {kind} pool path: {path}")
        roles[role] = item
    expected = ROLES if base is None else [r for r in ROLES if r in roles or r in ROLES[2:]]
    require(list(roles) == expected, f"Unsupported {kind} layer sequence: {list(roles)}")
    require(re.fullmatch(r"tag=[^,\r\n]+,rootfs=[^,\r\n]+,device=[^,\r\n]+,boot=[^,\r\n]+,"
                         rf"keyring=archive-master,version={version}", image["version_detail"]),
            "Unexpected version_detail")
    return image, roles


def select(images, target, base, prefix):
    require(type(target) is int and target > 0 and (base is None or type(base) is int and 0 < base < target),
            "Invalid revision range")
    image, files = layers(images, target, base, prefix)
    if base is not None:
        # A patch name embeds two pool IDs. These are not the SHA-256
        # checksums of the compressed files. Compare both signed endpoints.
        _, old = layers(images, base, None, prefix)
        full, new = layers(images, target, None, prefix)
        require(image["version_detail"] == full["version_detail"], "Full/delta version mismatch")
        for role in ("rootfs", "device"):
            src, dst = old[role]["path"], new[role]["path"]
            if src == dst:
                require(role not in files and all(old[role][k] == new[role][k] for k in ("checksum", "size")),
                        f"Unexpected change to {role}")
            else:
                expected = dst.removesuffix(".tar.xz") + ".delta-" + Path(src).name
                require(role in files and files[role]["path"] == expected, f"Wrong {role} patch")
        for role in ("boot", "keyring", "version"):
            require(all(files[role][key] == new[role][key] for key in ("path", "size", "checksum")),
                    f"Full/delta mismatch: {role}")
    return image, list(files.values())


def check_command(data, names, full):
    require(data.endswith(b"\n"), "Unterminated ubuntu_command: Recovery #633 drops its last line")
    lines = data.decode("ascii").split("\n")[:-1]
    keys = [f"load_keyring {name} {name}.asc" for name in (MASTER, SIGNING)]
    updates = [f"update {name} {name}.asc" for name in names]
    start = keys + (["format system"] if full else []) + ["mount system"]
    # Installer 0.11.2 places format first and leaves an empty wipe=false
    # line. Its current output fails the LF check above.
    if full and lines[:1] == ["format system"]:
        start = ["format system", *keys, "mount system", ""]
    require(lines == [*start, *updates, "unmount system"],
            "Command differs from the signed single-step no-wipe sequence")


def check_version(path, channel, image):
    with tarfile.open(path, "r:xz") as archive:
        build = member(archive, "system/etc/ubuntu-build").decode()
        config = configparser.ConfigParser(interpolation=None)
        config.read_string(member(archive, SERVICE + "channel.ini").decode())
        expected = {SERVICE + "config.d/00_default.ini": "../client.ini",
                    SERVICE + "config.d/01_channel.ini": "../channel.ini"}
        require(len(archive.getmembers()) == 5
                and [m.name for m in archive if m.isdir()] == [SERVICE + "config.d"]
                and {m.name: m.linkname for m in archive if m.issym()} == expected,
                "Unexpected system-image configuration links")
    expected = {"device": DEVICE, "channel": channel, "base": "system-image.ubports.com",
                "http_port": "80", "https_port": "443",
                "build_number": str(image["version"]), "version_detail": image["version_detail"]}
    require(build == expected["build_number"] + "\n", "Wrong /etc/ubuntu-build")
    require(config.sections() == ["service"] and not config.defaults(), "Unexpected channel sections")
    for key, value in expected.items():
        require(config["service"].get(key) == value, f"Wrong [service] {key}")
    require(config["service"].keys() == expected.keys(), "Unexpected channel settings")


def check_root_layer(path, metadata):
    with tarfile.open(path, "r:xz") as archive:
        for suffix in ("", ".asc"):
            data = member(archive, ROOT_PATH + suffix)
            require(data == (metadata / (Path(ROOT_PATH).name + suffix)).read_bytes(),
                    "Installed archive master differs from the verified copy")
        require(len(archive.getmembers()) == 2, "Unexpected keyring layer entries")


def boot_image(stream, length):
    # Match the raw v1 layout built by ci/images.sh, not a recovery image
    # with embedded DTBO or an image intended for dynamic partitions.
    require(2048 <= length <= BOOT_SIZE, "Invalid BOOT size")
    header = stream.read(2048)
    require(len(header) == 2048 and header[:8] == b"ANDROID!", "Expected a raw Android boot image")
    kernel, kaddr, ramdisk, raddr, second, _, tags, page, version = struct.unpack_from("<9I", header, 8)
    require((kaddr, raddr, tags, page, version) == (0x10008000, 0x11000000, 0x10000100, 2048, 1)
            and kernel and ramdisk and not second and struct.unpack_from("<IQI", header, 1632) == (0, 0, 1648),
            "Unexpected S10e BOOT layout")
    require(header[64:576].rstrip(b"\0") == b"systempart=/dev/disk/by-partlabel/system"
            and not header[608:1632].strip(b"\0"), "Unexpected BOOT command line")
    require(length == page * (1 + (kernel + page - 1) // page + (ramdisk + page - 1) // page),
            "BOOT size disagrees with header")
    digest = hashlib.sha256(header)
    while chunk := stream.read(1024 * 1024):
        digest.update(chunk)
    return {"boot_bytes": length, "boot_sha256": digest.hexdigest()}


def removal_size(archive, item):
    require(item.isfile() and item.size <= 8 * 1024**2, "Unexpected removal list")
    with archive.extractfile(item) as stream:
        data = stream.read()
    require(not data or data.endswith(b"\n"), "Unterminated removal list")
    for line in data.split(b"\n")[:-1]:
        parts = line.split(b"/")
        require(parts[0] == b"system" and len(parts) > 1
                and not {b"", b".", b".."}.intersection(parts)
                and not re.search(rb"[\x00-\x20\\*?\[]", line), "Non-literal SYSTEM removal")
    return item.size


def inventory(layers):
    # #633 extracts at /cache with SYSTEM mounted at /cache/system.
    # Account for the transient files outside it. A boot layer from another
    # Samsung can also contain recovery.img or dtbo.img.
    boot = None
    device_info = False
    removed = 0
    for role, path in layers:
        seen_removed = False
        with lzma.open(path) as raw, tarfile.open(fileobj=raw, mode="r|", bufsize=256 * 1024) as archive:
            for item in archive:
                name = Path(item.name)
                require(name.parts and ".." not in name.parts, f"Unexpected path: {name}")
                if name.parts[0] == "system":
                    require(name != Path("system") or item.isdir(), "Expected a SYSTEM directory")
                    if item.islnk():
                        target = Path(item.linkname)
                        require(target.is_relative_to("system") and ".." not in target.parts,
                                f"Hard link outside SYSTEM: {name}")
                    if role != "version" and name.is_relative_to(SERVICE):
                        require(name not in (Path(SERVICE + "client.ini"), Path(SERVICE + "channel.ini"))
                                and (not name.is_relative_to(SERVICE + "config.d")
                                     or name == Path(SERVICE + "config.d") and item.isdir()),
                                f"Configuration outside version layer: {name}")
                    if str(name) == f"system/etc/deviceinfo/devices/{DEVICE}.yaml":
                        require(role == "boot" and not device_info and item.isfile()
                                and 0 < item.size <= 64 * 1024, "Unexpected DeviceInfo entry")
                        with archive.extractfile(item) as stream:
                            text = stream.read().decode()
                        require(re.search(rf"^{DEVICE}:\s", text, re.M), "Missing S10e DeviceInfo profile")
                        device_info = True
                    continue
                if name == Path("partitions") and item.isdir():
                    continue
                if item.name == "removed" and ".delta-" in path.name and not seen_removed:
                    removed = max(removed, removal_size(archive, item))
                    seen_removed = True
                    continue
                require(role == "boot" and name == Path("partitions/boot.img") and boot is None,
                        f"Unexpected entry outside SYSTEM: {name}")
                require(item.isfile(), "Invalid BOOT type")
                with archive.extractfile(item) as stream:
                    boot = boot_image(stream, item.size)
            # tarfile stops at the tar end marker. Also read the XZ footer.
            while raw.read(256 * 1024):
                pass
    require(boot and device_info, "Missing BOOT or device configuration in adaptation")
    return {**boot, "max_removed_bytes": removed}


def space_budget(sizes, before, removed):
    # Reserve BOOT, one removal list and both temporary directories. Leave
    # extra room for logs, directory growth and metadata, without counting
    # on deletion of earlier layers. The upgrader log has no fixed limit.
    block, available, inodes = before
    require(all(type(n) is int for n in before) and block == 4096, "Expected 4096-byte userdata blocks")
    budget = [*sizes, BOOT_SIZE, max(removed, block), block, block]
    blocks = sum((n + block - 1) // block for n in budget) + CACHE_MARGIN // block
    required = len(budget) + INODE_MARGIN
    require(available >= blocks, f"Insufficient cache space: budget {blocks * block} bytes")
    require(inodes >= required, f"Insufficient free inodes: budget {required}")
    return {"transfer_bytes": sum(sizes), "budget_bytes": blocks * block, "budget_inodes": required}


def audit(metadata, cache, channel, target, base, before):
    metadata, cache = metadata.resolve(), cache.resolve()
    require(channel in CHANNELS, "Unsupported S10e channel")
    for name in ("ubuntu_command.applying", "command"):
        require(not (cache / name).exists() and not (cache / name).is_symlink(),
                f"Interrupted or conflicting command: {name}")
    with tempfile.TemporaryDirectory() as temporary:
        signer, excluded = signing_key(metadata, cache, Path(temporary))
        channels = metadata / "channels.json"
        verify(channels, signer, excluded)
        record = json.loads(channels.read_bytes())[channel]
        require("alias" not in record and "redirect" not in record, "Unexpected channel redirection")
        devices = record["devices"]
        require(DEVICE in devices, f"{DEVICE} absent from signed channel {channel}")
        prefix = f"/{channel}/{DEVICE}"
        require(devices[DEVICE] == {"index": prefix + "/index.json"},
                "Unexpected index, alias or device-specific keyring; review the channel")
        index = metadata / "index.json"
        verify(index, signer, excluded)
        image, files = select(json.loads(index.read_bytes())["images"], target, base, prefix)
        names = [Path(f["path"]).name for f in files]
        command = cache / "ubuntu_command"
        require(size(command) <= 16 * 1024, "Unexpected command size")
        check_command(command.read_bytes(), names, base is None)
        transfer = [command, *(cache / (name + suffix)
                               for name in (MASTER, SIGNING, *names) for suffix in ("", ".asc"))]
        for extra in set(cache.iterdir()).difference(transfer):
            require(extra.name in ("log", "last_log") and stat.S_ISREG(extra.lstat().st_mode),
                    f"Unexpected cache entry: {extra.name}")
        sizes = [size(path) for path in transfer]
        space_budget(sizes, before, 0)
        for item, name in zip(files, names):
            path = cache / name
            require(size(path) == item["size"], f"Wrong size: {name}")
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            require(digest == item["checksum"], f"Wrong checksum: {name}")
            verify(path, signer, excluded)
        check_version(cache / names[-1], channel, image)
        check_root_layer(cache / names[-2], metadata)
        payload = inventory((name.partition("-")[0], cache / name) for name in names)
        budget = space_budget(sizes, before, payload["max_removed_bytes"])
        return {"device": DEVICE, "channel": channel, "version": target, "base": base,
                "type": image["type"], "layers": len(names), **payload, **budget}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("metadata", type=Path, help="directory with signed channel, index and trust metadata")
    parser.add_argument("cache", type=Path, help="local copy of a completed transfer")
    parser.add_argument("channel")
    parser.add_argument("target", type=int)
    parser.add_argument("--base", type=int, help="installed revision for a single delta (default: full)")
    parser.add_argument("--cache-before", type=int, nargs=3, required=True,
                        metavar=("BLOCK_SIZE", "AVAILABLE_BLOCKS", "FREE_INODES"))
    args = parser.parse_args()
    try:
        print(json.dumps(audit(args.metadata, args.cache, args.channel, args.target, args.base, args.cache_before)))
    except (OSError, EOFError, ValueError, KeyError, TypeError, configparser.Error, tarfile.TarError, lzma.LZMAError,
            subprocess.SubprocessError) as error:
        sys.exit(f"Staging check failed: {error}")
