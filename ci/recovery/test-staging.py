"""Exercise the offline S10e transfer check with small, local fixtures."""

import copy
import hashlib
import io
import json
import lzma
from pathlib import Path
import struct
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import staging as s


CHANNEL = "24.04-2.x/arm64/android9plus/daily"
PREFIX = f"/{CHANNEL}/{s.DEVICE}"
DETAIL = "tag=24.04-2.x,rootfs=200,device=1378,boot=14,keyring=archive-master,version=2"
PROFILE = f"system/etc/deviceinfo/devices/{s.DEVICE}.yaml"
FREE = (4096, 27542287, 7064571)


def archive(entries):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:xz", preset=0) as tar:
        for name, value in entries:
            item = tarfile.TarInfo(name)
            if value is None:
                item.type = tarfile.DIRTYPE
            elif isinstance(value, str):
                item.type, item.linkname = tarfile.SYMTYPE, value
            elif isinstance(value, tuple):
                item.type, item.linkname = value
            else:
                item.size = len(value)
            tar.addfile(item, io.BytesIO(value) if item.isfile() else None)
    return buffer.getvalue()


def keyring(role, **settings):
    info = json.dumps({"type": role, **settings}).encode()
    return archive([("keyring.json", info), ("keyring.gpg", role.encode())])


def boot():
    data = bytearray(6144)
    struct.pack_into("<8s9I", data, 0, b"ANDROID!", 1024, 0x10008000, 256, 0x11000000,
                     0, 0, 0x10000100, 2048, 1)
    struct.pack_into("<512s", data, 64, b"systempart=/dev/disk/by-partlabel/system")
    struct.pack_into("<IQI", data, 1632, 0, 0, 1648)
    return bytes(data)


def command(names, full=True, installer=False):
    keys = [f"load_keyring {k} {k}.asc" for k in (s.MASTER, s.SIGNING)]
    start = keys + (["format system"] if full else []) + ["mount system"]
    if installer:
        start = ["format system", *keys, "mount system", ""]
    return "\n".join([*start, *(f"update {n} {n}.asc" for n in names), "unmount system", ""]).encode()


def revision(version, layers, base=None):
    result = {"version": version, "type": "delta" if base else "full", "files": [],
              "version_detail": DETAIL.removesuffix("2") + str(version), "si_compat_level": 2}
    if base:
        result["base"] = base
    for role, data in layers.items():
        name = f"{role}-" + "a" * 64
        if role == "rootfs":
            name = role + "-" + ("a" if version == 2 else "b") * 64
            if base:
                name += ".delta-rootfs-" + "b" * 64
        path = f"{PREFIX}/version-{version}.tar.xz" if role == "version" else f"/pool/{name}.tar.xz"
        result["files"].append({"order": len(result["files"]), "path": path, "signature": path + ".asc",
                                "size": len(data), "checksum": hashlib.sha256(data).hexdigest()})
    return result


class StagingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.meta = Path(tmp.name) / "meta"
        self.cache = Path(tmp.name) / "cache"
        self.meta.mkdir()
        self.cache.mkdir()
        self.channels = {CHANNEL: {"devices": {s.DEVICE: {"index": PREFIX + "/index.json"}}}}
        self.config = (f"[service]\nbase: system-image.ubports.com\nhttp_port: 80\nhttps_port: 443\n"
                       f"channel: {CHANNEL}\ndevice: {s.DEVICE}\nbuild_number: 2\nversion_detail: {DETAIL}\n")
        self.version = [("system/etc/ubuntu-build", b"2\n"), (s.SERVICE + "channel.ini", self.config.encode()),
                        (s.SERVICE + "config.d", None), (s.SERVICE + "config.d/00_default.ini", "../client.ini"),
                        (s.SERVICE + "config.d/01_channel.ini", "../channel.ini")]
        self.model = [("partitions", None), ("partitions/boot.img", boot()), (PROFILE, b"beyond0lte: &s10e\n")]
        root = keyring("archive-master")
        self.full = {"rootfs": archive([("system/./etc", None)]), "device": archive([("partitions", None)]),
                     "boot": archive(self.model), "keyring": archive([(s.ROOT_PATH, root),
                                                                      (s.ROOT_PATH + ".asc", b"sig")]),
                     "version": archive(self.version)}
        self.removed = b"system/var/lib/lxc/android/android-rootfs.img\n"
        self.delta = {k: v for k, v in self.full.items() if k != "device"}
        self.delta["rootfs"] = archive([("removed", self.removed), ("system/./etc", None)])
        self.index = [revision(1, self.full), revision(2, self.full), revision(2, self.delta, 1)]
        for directory, name, data in [
                (self.meta, "archive-master.tar.xz", root), (self.meta, "blacklist.tar.xz", keyring("blacklist")),
                (self.cache, s.MASTER, keyring("image-master")),
                (self.cache, s.SIGNING, keyring("image-signing", expiry=2**32))]:
            (directory / name).write_bytes(data)
            (directory / (name + ".asc")).write_bytes(b"sig")
        # Model only GnuPG's status protocol. Production has no alternate
        # trust anchor, device override or switch to disable verification.
        self.status = b"[GNUPG:] GOODSIG x Name\n[GNUPG:] VALIDSIG sub date time 0 4 0 1 8 00 primary\n"
        self.excluded = b"blocked"
        self.checked = []
        self.enterContext(patch.object(s, "ROOT_SHA256", hashlib.sha256(b"archive-master").hexdigest()))
        self.enterContext(patch.object(s.subprocess, "run", side_effect=self.gpg))
        self.stage()

    def gpg(self, argv, **kwargs):
        if argv[0] == "gpg":
            return subprocess.CompletedProcess(argv, 0, b"fpr:::::::::" + self.excluded + b":\n")
        self.assertEqual(argv[0], "gpgv")
        self.checked.append((argv[-1].name, argv[argv.index("--keyring") + 1].stem))
        return subprocess.CompletedProcess(argv, int(argv[-2].read_bytes() != b"sig"), self.status)

    def stage(self, base=None):
        self.base = base
        data = self.full if base is None else self.delta
        files = self.index[1 if base is None else 2]["files"]
        self.names = [Path(row["path"]).name for row in files]
        for name, content in zip(self.names, data.values(), strict=True):
            (self.cache / name).write_bytes(content)
            (self.cache / (name + ".asc")).write_bytes(b"sig")
        (self.cache / "ubuntu_command").write_bytes(command(self.names, base is None))
        for name, obj in (("channels", self.channels), ("index", {"images": self.index})):
            (self.meta / (name + ".json")).write_text(json.dumps(obj))
            (self.meta / (name + ".json.asc")).write_bytes(b"sig")

    def audit(self):
        return s.audit(self.meta, self.cache, CHANNEL, 2, self.base, FREE)

    def test_full_and_delta(self):
        for base in (None, 1):
            if base:
                for name in self.names[:2]:
                    for suffix in ("", ".asc"):
                        (self.cache / (name + suffix)).unlink()
                self.stage(base)
            self.checked.clear()
            before = {p: p.read_bytes() for d in (self.meta, self.cache) for p in d.iterdir()}
            result = self.audit()
            self.assertEqual(before, {p: p.read_bytes() for d in (self.meta, self.cache) for p in d.iterdir()})
            self.assertEqual(result["transfer_bytes"], sum(p.stat().st_size for p in self.cache.iterdir()))
            self.assertEqual(result["budget_inodes"], 33 if base else 35)
            self.assertEqual(result["max_removed_bytes"], len(self.removed) if base else 0)
            self.assertEqual(result["boot_sha256"], hashlib.sha256(boot()).hexdigest())
            self.assertEqual(self.checked, [("archive-master.tar.xz", "archive-master"), (s.MASTER, "archive-master"),
                                           ("blacklist.tar.xz", "image-master"), (s.SIGNING, "image-master"),
                                           *((n, "image-signing") for n in ("channels.json", "index.json", *self.names))])

    def test_commands(self):
        full = command(self.names)
        installer = command(self.names, installer=True)
        s.check_command(installer, self.names, True)
        for bad in (full[:-1], installer[:-1], full + full, full.replace(b"\n", b"\r\n"),
                    full.replace(b"mount system\n", b"mount system\nformat data\n", 1),
                    full.replace(b"format system\n", b""), command(self.names[::-1]), command(self.names[:-1])):
            with self.subTest(command=bad), self.assertRaises(ValueError):
                s.check_command(bad, self.names, True)
        with self.assertRaises(ValueError):
            s.check_command(full, self.names, False)

    def test_index(self):
        for index, key, wrong in ((1, "version", 2.0), (2, "base", True), (2, "si_compat_level", 3),
                                  (2, "si_compat_level", True), (2, "version_detail", DETAIL + "0")):
            images = copy.deepcopy(self.index)
            images[index][key] = wrong
            with self.subTest(key=key), self.assertRaises(ValueError):
                s.select(images, 2, 1, PREFIX)
        for index, key, wrong in ((0, "order", False), (1, "order", 0), (1, "size", 0), (1, "size", 1.0),
                                  (1, "size", True), (1, "checksum", "c" * 64), (2, "checksum", "x" * 64),
                                  (0, "signature", "/pool/bad"), (3, "path", PREFIX + "/version-1.tar.xz")):
            images = copy.deepcopy(self.index)
            images[2]["files"][index][key] = wrong
            with self.subTest(key=key), self.assertRaises(ValueError):
                s.select(images, 2, 1, PREFIX)
        for rows in (self.index[1:], self.index[:2], self.index + self.index[:1]):
            with self.assertRaises(ValueError):
                s.select(rows, 2, 1, PREFIX)

    def test_pool_ids(self):
        path = self.index[2]["files"][0]["path"]
        for bad in (path.replace("a", "f", 1), path.replace("b", "c"), path.replace(".delta-rootfs", ".delta-device"),
                    self.index[1]["files"][0]["path"], path.replace("/pool/", "/other/"), path.replace("aaa", "a")):
            images = copy.deepcopy(self.index)
            images[2]["files"][0].update(path=bad, signature=bad + ".asc")
            with self.assertRaises(ValueError):
                s.select(images, 2, 1, PREFIX)

    def test_channel(self):
        for record in ({"devices": {}}, {**self.channels[CHANNEL], "alias": "test"},
                       {"devices": {s.DEVICE: {"index": PREFIX + "/index.json", "keyring": {}}}}):
            (self.meta / "channels.json").write_text(json.dumps({CHANNEL: record}))
            with self.assertRaises(ValueError):
                self.audit()

    def test_version(self):
        bad = [self.version[:3] + self.version[4:], self.version + [(s.SERVICE + "config.d/20_extra.ini", b"x")],
               self.version[:-1] + [(self.version[-1][0], "../other")],
               self.version[:-1] + [(self.version[-1][0], (tarfile.LNKTYPE, "../channel.ini"))],
               [("system/etc/ubuntu-build", b"3\n"), *self.version[1:]]]
        for old, new in (("443", "0"), ("80\n", "443\n"), ("beyond0lte", "beyond0"),
                         ("build_number: 2", "build_number: 1"), ("daily", "stable"),
                         ("version=2", "version=3"), ("[service]", "[extra]\n[service]")):
            bad.append([self.version[0], (self.version[1][0], self.config.replace(old, new).encode()),
                        *self.version[2:]])
        path = self.cache / self.names[-1]
        for entries in bad:
            path.write_bytes(archive(entries))
            with self.assertRaises(ValueError):
                s.check_version(path, CHANNEL, self.index[1])

    def test_boot_and_partitions(self):
        path = self.cache / self.names[2]
        for extra in ("partitions/dtbo.img", "partitions/recovery.img", "data/file", "partitions/boot.img",
                      "system/../removed", "removed", "/system/etc/config", s.SERVICE + "config.d/20_custom.ini"):
            path.write_bytes(archive([*self.model, (extra, b"x")]))
            with self.subTest(entry=extra), self.assertRaises(ValueError):
                s.inventory([("boot", path)])
        for entries in (self.model[1:2], self.model[:1] + self.model[2:],
                        [*self.model[:2], (PROFILE.replace(s.DEVICE, "beyond1lte"), b"beyond1lte: &s10\n")],
                        [*self.model[:2], (PROFILE, b"beyond1lte: &s10\n")]):
            path.write_bytes(archive(entries))
            with self.assertRaises(ValueError):
                s.inventory([("boot", path)])
        for offset in (0, 12, 20, 24, 32, 36, 40, 64, 608, 1632, 1644):
            data = bytearray(boot())
            data[offset] ^= 1
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                s.boot_image(io.BytesIO(data), len(data))
        for length in (32, 4096, s.BOOT_SIZE + 1):
            with self.assertRaises(ValueError):
                s.boot_image(io.BytesIO(boot()), length)

    def test_removed(self):
        path = self.cache / "rootfs-x.delta-rootfs-y.tar.xz"
        model = self.cache / self.names[2]
        for bad in (b"system/../etc\n", b"data/home\n", b"/system/test\n", b"system\n", b"system/*\n",
                    b"system/dir name\n", b"system/dir\x00\n", b"system/config"):
            path.write_bytes(archive([("removed", bad)]))
            with self.subTest(line=bad), self.assertRaises(ValueError):
                s.inventory([("rootfs", path), ("boot", model)])

    def test_removed_layers(self):
        boot_layer = ("boot", self.cache / self.names[2])
        patches = [(role, self.cache / f"{role}-x.delta-{role}-y.tar.xz") for role in ("rootfs", "device")]
        for first, second in ((self.removed, b"system/etc/old\n"), (b"", self.removed), (b"", b"")):
            for (_, path), data in zip(patches, (first, second)):
                path.write_bytes(archive([("removed", data)]))
            result = s.inventory([*patches, boot_layer])
            self.assertEqual(result["max_removed_bytes"], max(len(first), len(second)))

        entry = ("removed", self.removed)
        for i, (role, patch_path) in enumerate(patches):
            full = self.cache / self.names[i]
            full.write_bytes(archive([entry]))
            with self.subTest(full=role), self.assertRaisesRegex(ValueError, "outside SYSTEM"):
                s.inventory([(role, full), boot_layer])
            for entries in ([entry, entry], [("removed", None)], [("removed", "system/etc/list")],
                            [("removed", (tarfile.LNKTYPE, "system/etc/list"))]):
                patch_path.write_bytes(archive(entries))
                with self.subTest(delta=role, entries=entries), self.assertRaises(ValueError):
                    s.inventory([(role, patch_path), boot_layer])

    def test_xz_stream(self):
        path = self.cache / self.names[2]
        # Keep the XZ footer beyond tarfile's read-ahead at the tar end marker.
        raw = lzma.decompress(self.full["boot"]) + bytes(512 * 1024)
        data = lzma.compress(raw, preset=0)
        path.write_bytes(data)
        self.assertEqual(s.inventory([("boot", path)])["boot_bytes"], len(boot()))
        for offset in (0, -12, -1):
            damaged = bytearray(data)
            damaged[offset] ^= 1
            path.write_bytes(damaged)
            with self.subTest(corrupt=offset), self.assertRaises((lzma.LZMAError, tarfile.ReadError)):
                s.inventory([("boot", path)])
        for cut in (len(data) // 2, 12, 1):
            path.write_bytes(data[:-cut])
            with self.subTest(truncated=cut), self.assertRaises((EOFError, tarfile.ReadError)):
                s.inventory([("boot", path)])

    def test_system_links(self):
        path = self.cache / self.names[0]
        layers = [("rootfs", path), ("boot", self.cache / self.names[2])]
        entries = [("system/usr/bin/tool", b"tool"), ("system/bin", "usr/bin"),
                   ("system/etc/mtab", "/proc/mounts")]
        alias = "system/usr/bin/alias"
        path.write_bytes(archive([*entries, (alias, (tarfile.LNKTYPE, "system/./usr/bin/tool"))]))
        self.assertEqual(s.inventory(layers)["boot_bytes"], len(boot()))
        for target in ("partitions/boot.img", "/system/usr/bin/tool", "system/../removed"):
            path.write_bytes(archive([*entries, (alias, (tarfile.LNKTYPE, target))]))
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "Hard link outside SYSTEM"):
                s.inventory(layers)

    def test_model_entries_must_be_regular(self):
        path = self.cache / self.names[2]
        for index in (1, 2):
            for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                entries = self.model.copy()
                name, data = entries[index]
                entries[index] = (name, (kind, "system/copy"))
                path.write_bytes(archive([("system/copy", data), *entries]))
                with self.subTest(name=name, kind=kind), self.assertRaises(ValueError):
                    s.inventory([("boot", path)])

    def test_cache(self):
        (self.cache / "last_log").touch()
        self.audit()
        for name in ("ubuntu_command.applying", "command", "temporary", "log"):
            path = self.cache / name
            path.symlink_to("missing")
            with self.assertRaises(ValueError):
                self.audit()
            path.unlink()
        for change in (None, b"", b"bad", b"sig"):
            path = self.cache / (self.names[0] + ".asc")
            path.unlink(missing_ok=True)
            if change == b"sig":
                path.symlink_to(self.names[-1] + ".asc")
            elif change is not None:
                path.write_bytes(change)
            with self.assertRaises((ValueError, FileNotFoundError)):
                self.audit()

    def test_checksum(self):
        path = self.cache / self.names[0]
        data = path.read_bytes()
        for changed in (data[:-1], data[:-1] + b"!"):
            path.write_bytes(changed)
            with self.assertRaisesRegex(ValueError, "Wrong size|Wrong checksum"):
                self.audit()

    def test_signing(self):
        for self.excluded in (b"sub", b"primary"):
            with self.assertRaisesRegex(ValueError, "Blacklisted"):
                self.audit()
        self.excluded = b"blocked"
        ok = self.status
        for self.status in (b"", ok * 2, ok.replace(b"GOODSIG", b"EXPKEYSIG"), ok.splitlines()[0]):
            with self.assertRaisesRegex(ValueError, "Signature check failed"):
                self.audit()
        self.status = ok
        for lifetime in ({}, {"expiry": 1}, {"expiry": True}, {"expiry": 2**32 + 0.1}):
            (self.cache / s.SIGNING).write_bytes(keyring("image-signing", **lifetime))
            with self.assertRaisesRegex(ValueError, "lifetime"):
                self.audit()
        with patch.object(s, "ROOT_SHA256", "0" * 64), self.assertRaisesRegex(ValueError, "archive master"):
            self.audit()

    def test_budget(self):
        sizes = [1, 4097, 8192]
        blocks = 5 + s.BOOT_SIZE // 4096 + 2 + 2 + s.CACHE_MARGIN // 4096
        inodes = 3 + 4 + s.INODE_MARGIN
        self.assertEqual(s.space_budget(sizes, (4096, blocks, inodes), 4097)["budget_bytes"], 4096 * blocks)
        for before in ((4096, blocks - 1, inodes), (4096, blocks, inodes - 1), (8192, blocks, inodes)):
            with self.assertRaises(ValueError):
                s.space_budget(sizes, before, 4097)


if __name__ == "__main__":
    unittest.main()
