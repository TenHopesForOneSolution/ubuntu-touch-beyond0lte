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
noble = subprocess.check_output(["udevadm", "--version"]).strip() == b"255"
inputs = ("usb", "ac", "wireless")
for name in (*inputs, "battery"):
    path = base / name
    path.mkdir(parents=True)
    (subsystem / name).symlink_to(path)
    (path / "subsystem").symlink_to(subsystem)
    (path / "uevent").write_text(f"POWER_SUPPLY_NAME={name}\n")
    (path / "online").write_text("1\n" if name == "usb" else "0\n")
capacity = base / "battery/capacity"
capacity.write_text("60\n")
status = base / "battery/status"
status.write_text("Charging\n")


def event(*expected, source="battery", action="change", saved_level=None, remembered=inputs):
    if noble:
        for item in inputs:
            (base / item / "uevent").write_text(f"POWER_SUPPLY_NAME={item}\n")
    result = subprocess.run(["udevadm", "test", "-N", "never", "--action=" + action,
                             str(base / source)], capture_output=True, text=True, check=True)
    # Noble's udev 255 logs the assignments. Newer versions list them in
    # stdout and leave the database untouched in test mode.
    seen = re.findall(r"ATTR '[^']*/power_supply/(\w+)/uevent' writing 'change'", result.stderr)
    if "Written sysfs attributes:" in result.stdout:
        seen = re.findall(r"\.\./(\w+)/uevent : change", result.stdout)
    assert "Failed to write ATTR" not in result.stderr, result.stderr[-1600:]
    assert sorted(seen) == sorted(expected), (source, seen, expected, result.stderr[-900:])
    if noble:
        written = {k for k in inputs if (base / k / "uevent").read_text().startswith("change")}
        assert written == set(expected), (written, expected)
    if source == "battery" and action == "change":
        saved = re.findall(r"^\s*(S10E_\w+=[0-9]+)$", result.stdout, re.M)
        assert {prop.partition("=")[0] for prop in saved if "_ONLINE=" in prop} == {
            f"S10E_{line.upper()}_ONLINE" for line in remembered}, saved
        assert "S10E_CAPACITY=" + (saved_level or capacity.read_text().strip()) in saved
        if noble:
            actual = [line[2:] for line in db.read_text().splitlines() if line.startswith("E:S10E_")]
            assert sorted(saved) == sorted(actual), (saved, actual)
        else:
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
# A native usb/change can reach UPower without updating the battery record.
# When the next disconnect has only battery/change, both samples are zero.
(base / "usb/online").write_text("1\n")
event(source="usb")
(base / "usb/online").write_text("0\n")
event()
for level in (5, 4, 3, 2, 1, 0, 4, 2):
    capacity.write_text(f"{level}\n")
    event(*(inputs if level <= 3 else ()))
    event()
# The input can go offline first; repeat once when discharging starts at
# the same critical percentage, including zero. Ignore unknown samples.
for level in (2, 1, 0, 3, 4):
    changed = int(capacity.read_text()) != level
    capacity.write_text(f"{level}\n")
    event(*(inputs if changed and level <= 3 else ()))
    for previous in ("Charging", "Not charging", "Full"):
        status.write_text(previous + "\n")
        event()
        status.write_text("Discharging\n")
        event(*(inputs if level <= 2 else ()))
        event()
        status.write_text("Unknown\n")
        event()
        status.write_text("Discharging\n")
        event()
    if level <= 2:
        for invalid in ("", "unknown", "2x", "101", "-1"):
            capacity.write_text(invalid + "\n")
            event(saved_level=str(level))
            capacity.write_text(f"{level}\n")
            event()
(base / "ac/online").write_text("1\n")
capacity.write_text("1\n")
event(*inputs)
event()
(base / "wireless/online").unlink()
(base / "usb/online").write_text("unknown\n")
event()
# A forced refresh must forget missing inputs. Restoring those files to
# the previous values must generate exactly one change without a new edge.
capacity.write_text("2\n")
event("ac", remembered=("ac",))
event(remembered=("ac",))
(base / "usb/online").write_text("0\n")
event("usb", remembered=("usb", "ac"))
event(remembered=("usb", "ac"))
(base / "wireless/online").write_text("0\n")
event("wireless")
event()
print("Power inputs: transitions, low battery resync, repeated events and invalid readings passed")
PY
