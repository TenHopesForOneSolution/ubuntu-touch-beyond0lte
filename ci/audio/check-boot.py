"""Verify the Android audio service and exercise the PM helper on fake files."""

import hashlib
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile


overlay = Path(sys.argv[1])
rc = (overlay / "vendor/etc/init/android.hardware.audio.service.rc").read_text()
stock = rc[rc.index("service vendor.audio-hal "):].split("\n\n", 1)[0] + "\n"
assert stock.count("    disabled\n") == 1
# The rest of the service must match the phone's G970FXXSGHWC1 vendor rc.
digest = hashlib.sha256(stock.replace("    disabled\n", "").encode()).hexdigest()
assert digest == "a49f4abea24a69345804310f7e22fda115af1f2ebd1c91959ea756f6420f45c6"
assert [line for line in rc.splitlines() if line.startswith("on ")] == [
    "on boot", "on property:init.svc.ut-abox-prime=stopped"
]
assert "on boot\n    start ut-abox-prime\n" in rc
assert "on property:init.svc.ut-abox-prime=stopped\n    start vendor.audio-hal\n" in rc
assert "    disabled\n    oneshot\n    user root\n" in rc
line, = (line for line in rc.splitlines() if line.startswith("service ut-abox-prime "))
prefix = ["service", "ut-abox-prime", "/system/bin/sh", "-c"]
args = shlex.split(line)
assert args[:-1] == prefix
command = args[-1].replace("/sys/devices/platform/18c50000.abox/power", ".")
command = command.replace("/vendor/firmware/calliope_sram.bin", "firmware")
if "/" in command or "$" in command:
    sys.exit("Unexpected path or init property in ABOX fixture")

# Record both writes and mimic the synchronous PM transition on the first.
mock = r"""
echo() {
    printf '%s\n' "$1" >> writes
    printf '%s\n' "$1"
    if [ "$1" = on ]; then printf '%s\n' "$next" > runtime_status; fi
}
"""
for policy, status, firmware, next_status, writes in [
    ("auto", "suspended", True, "active", ["on", "auto"]),
    ("auto", "suspended", True, "error", ["on", "auto"]),
    ("auto", "resuming", True, "active", []),
    ("auto", "suspended", False, "active", []),
    ("on", "active", True, "active", []),
]:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "control").write_text(policy + "\n")
        (root / "runtime_status").write_text(status + "\n")
        (root / "writes").touch()
        if firmware:
            (root / "firmware").write_bytes(b"fixture")
        result = subprocess.run(["/bin/sh", "-c", mock + command], cwd=root,
                                env={"PATH": "/usr/bin:/bin", "next": next_status}, timeout=3)
        assert (root / "writes").read_text().splitlines() == writes
        assert (root / "control").read_text().strip() == policy
        assert (result.returncode == 0) == (bool(writes) and next_status == "active")
print("ABOX: vendor service, boot trigger and PM policy checks passed")
