#!/bin/sh
# Exercise the real udev rule with disposable sysfs and udev state.
set -eu
rules=$(realpath -e "$(dirname "$0")/../../overlay/system/usr/lib/udev/rules.d/72-beyond0lte-power.rules")
exec bwrap --unshare-all --die-with-parent --clearenv \
    --ro-bind /usr /usr --ro-bind /lib /lib --ro-bind-try /lib64 /lib64 \
    --symlink usr/bin /bin --proc /proc --dev /dev --tmpfs /sys --tmpfs /run \
    --tmpfs /usr/lib/udev/rules.d --dir /run/udev/data \
    --ro-bind "$rules" /etc/udev/rules.d/72-beyond0lte-power.rules \
    --setenv PATH /usr/bin:/bin --setenv SYSTEMD_DEVICE_VERIFY_SYSFS 0 \
    --setenv SYSTEMD_LOG_COLOR 0 --setenv SYSTEMD_LOG_LEVEL debug \
    /usr/bin/python3 -B - <<'PY'
from pathlib import Path
import re
import subprocess

assert not list(Path("/sys").iterdir())
base = Path("/sys/devices/platform/battery/power_supply")
subsystem = Path("/sys/class/power_supply")
subsystem.mkdir(parents=True)
db = Path("/run/udev/data/+power_supply:battery")
inputs = ("usb", "ac", "wireless")
for name in (*inputs, "battery"):
    path = base / name
    path.mkdir(parents=True)
    (subsystem / name).symlink_to(path)
    (path / "subsystem").symlink_to(subsystem)
    (path / "uevent").write_text(f"POWER_SUPPLY_NAME={name}\n")
    (path / "online").write_text("1\n" if name == "usb" else "0\n")


def event(*expected, source="battery", action="change"):
    result = subprocess.run(["udevadm", "test", "-N", "never", "--action=" + action,
                             str(base / source)], capture_output=True, text=True, check=True)
    # Noble's udev 255 logs the assignments. Newer versions list them in
    # stdout and leave the database untouched in test mode.
    seen = re.findall(r"ATTR '[^']*/power_supply/(\w+)/uevent' writing 'change'", result.stderr)
    if "Written sysfs attributes:" in result.stdout:
        seen = re.findall(r"\.\./(\w+)/uevent : change", result.stdout)
    assert sorted(seen) == sorted(expected), (source, seen, expected, result.stderr[-900:])
    if source == "battery" and action == "change":
        saved = re.findall(r"^\s*(S10E_\w+_ONLINE=[01])$", result.stdout, re.M)
        assert len(saved) == len(inputs), saved
        db.write_text("".join(f"E:{prop}\n" for prop in saved) + "V:1\n")


event(action="add")
event(*inputs)
event()
for line in inputs:
    for value in ("0", "1", "0") if line == "usb" else ("1", "0"):
        (base / line / "online").write_text(value + "\n")
        event(line)
        event(source=line)
        event()
(base / "wireless/online").unlink()
(base / "usb/online").write_text("unknown\n")
event()
print("Power inputs: transitions, repeated events and invalid readings passed")
PY
