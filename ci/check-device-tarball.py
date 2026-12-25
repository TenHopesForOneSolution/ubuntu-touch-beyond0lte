"""Compare the serialized UBports boot layer with the standalone staging tree."""

import hashlib
from pathlib import Path
import stat
import sys
import tarfile


archive, system, release, *selection = sys.argv[1:]
root = Path(system)
expected = {"partitions": None, "partitions/boot.img": Path("out/boot.img")}
module_dir = f"usr/lib/modules/{release}"
for item in selection:
    rel = Path(item)
    if (not rel.parts or rel.parts[0] not in ("etc", "opt", "usr") or ".." in rel.parts
            or rel.is_relative_to("etc/system-image")):
        sys.exit(f"Unexpected device layer path: {item}")
    path = root / rel
    if path.is_dir() and item not in ("opt/halium-overlay", module_dir):
        sys.exit(f"Unexpected recursive selection: {item}")
    sources = (path, *path.rglob("*")) if path.is_dir() else (path,)
    for source in sources:
        relative = source.relative_to(root)
        for part in (relative, *relative.parents):
            expected[str(Path("system") / part)] = root / part

overlay = "system/opt/halium-overlay/"
hw = overlay + "system/lib64/hw/"
config = "system/usr/share/repowerd/device-configs/"
links = {
    hw + "audio.primary.exynos9820.so": "audio.hidl_compat.default.so",
    config + "config-beyond0lte.xml": "config-beyond0.xml",
}
required = {
    *links, hw + ".halium-overlay-dir", config + "config-beyond0.xml",
    f"system/{module_dir}/modules.dep", f"system/{module_dir}/modules.dep.bin",
    "system/etc/deviceinfo/devices/beyond0lte.yaml",
    "system/usr/lib/udev/rules.d/72-beyond0lte-power.rules",
    overlay + "system/etc/init/init.disabled.rc",
    overlay + "system/etc/init/storaged.rc",
    overlay + "vendor/etc/init/init.exynos9820.usb.rc",
    overlay + "vendor/etc/init/init.recovery.exynos9820.rc",
    overlay + "vendor/etc/init/android.hardware.audio.service.rc",
}
if missing := required - expected.keys():
    sys.exit(f"Missing from the S10e adaptation: {sorted(missing)}")

modules = root / module_dir
files = {str(f.relative_to(modules)) for f in modules.rglob("*.ko*") if f.is_file()}
indexed = []
for line in (modules / "modules.dep").read_text().splitlines():
    module, sep, dependencies = line.partition(":")
    if not sep or not set(dependencies.split()) <= files:
        sys.exit(f"Invalid module dependency: {line}")
    indexed.append(module)
if not files or sorted(files) != sorted(indexed):
    sys.exit(f"modules.dep does not match the modules for {release}")

# Stream once without extracting the archive or following the audio link,
# which resolves only inside the merged Halium directory.
with tarfile.open(archive, "r|xz") as tar:
    for member in tar:
        name = member.name
        if name not in expected:
            sys.exit(f"Unexpected or duplicate archive entry: {name}")
        source = expected.pop(name)
        if member.uid or member.gid:
            sys.exit(f"Expected root ownership: {name}")
        if source is None:
            if not member.isdir() or member.mode != 0o755:
                sys.exit("Invalid partitions directory")
            continue
        mode = source.lstat().st_mode
        if member.mode != stat.S_IMODE(mode):
            sys.exit(f"Changed mode: {name}")
        if name in links:
            if not member.issym() or member.linkname != links[name] or str(source.readlink()) != links[name]:
                sys.exit(f"Incorrect device symlink: {name}")
        elif member.isfile() and stat.S_ISREG(mode):
            with tar.extractfile(member) as packed, source.open("rb") as staged:
                digest = hashlib.file_digest(packed, "sha256").digest()
                if digest != hashlib.file_digest(staged, "sha256").digest():
                    sys.exit(f"Changed contents: {name}")
        elif not (member.isdir() and stat.S_ISDIR(mode)):
            sys.exit(f"Unexpected file type: {name}")
if expected:
    sys.exit(f"Missing from the archive: {sorted(expected)}")
print(f"Verified the S10e boot layer, both symlinks and {len(files)} modules for {release}")
