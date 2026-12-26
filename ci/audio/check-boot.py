"""Verify the Android audio service and exercise the PM helper on fake files."""

import hashlib
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile


overlay = Path(sys.argv[1])
rc = (overlay / "vendor/etc/init/android.hardware.audio.service.rc").read_text()
# Halium #1378's stock init.disabled.rc overrides vendor.audio-hal with a
# stub. The system overlay must be present, too, with no such definition.
disabled = (overlay / "system/etc/init/init.disabled.rc").read_text()
assert not re.search(r"^\s*service\s+vendor\.audio-hal\s", disabled, re.M)
stock = rc[rc.index("service vendor.audio-hal "):].split("\n\n", 1)[0] + "\n"
assert stock.count("    disabled\n") == 1
# The rest of the service must match the phone's G970FXXSGHWC1 vendor rc.
digest = hashlib.sha256(stock.replace("    disabled\n", "").encode()).hexdigest()
assert digest == "a49f4abea24a69345804310f7e22fda115af1f2ebd1c91959ea756f6420f45c6"
ready = "on property:vendor.ut.abox.prime=active && property:init.svc.ut-abox-prime=running"
stopped = "on property:init.svc.ut-abox-prime=stopped"
assert [line for line in rc.splitlines() if line.startswith("on ")] == ["on boot", ready, stopped]
assert "on boot\n    setprop vendor.ut.abox.prime starting\n    start ut-abox-prime\n" in rc
for event in (ready, stopped):
    assert f"{event}\n    start vendor.audio-hal\n" in rc
assert "    disabled\n    oneshot\n    user root\n" in rc
line = rc[rc.index("service ut-abox-prime "):].split("\n    disabled\n", 1)[0]
prefix = ["service", "ut-abox-prime", "/system/bin/sh", "-c"]
args = shlex.split(line)
assert args[:-1] == prefix
assert line == ' '.join(prefix) + ' "' + args[-1] + '"'
command = args[-1].replace("/sys/devices/platform/18c50000.abox/power", ".")
images = ("calliope_sram.bin", "calliope_dram.bin", "calliope_sram_2.bin", "calliope_dram_2.bin",
          "calliope2.dt")
for image in images:
    command = command.replace("/vendor/firmware/" + image, image)
if "/" in command or "$" in command:
    sys.exit("Unexpected path or init property in ABOX fixture")

# Trace the exact order of the PM writes, notification to init and hold.
# A real setprop must never be reached even if a test runs on Android.
mock = r"""
setprop() {
    [ "$1" = vendor.ut.abox.prime ] || exit 99
    printf '%s\n' "$2" >> trace
    if [ "$next" = fail_active ] && [ "$2" = active ]; then return 1; fi
}
sleep() {
    printf 'wait:%s\n' "$1" >> trace
    if [ "$1" = 0.5 ] && [ "$next" = settled ]; then printf 'suspended\n' > runtime_status; fi
    case "$next" in
        fail_hold) return 1 ;;
        signal_*)
            kill -s "${next#signal_}" "$$"
            printf 'missed-signal\n' >> trace
            ;;
    esac
}
echo() {
    printf '%s\n' "$1" >> trace
    [ "$next" != "fail_$1" ] || return 1
    if [ "$next" = "ignore_$1" ]; then printf 'unknown\n'; return 0; fi
    printf '%s\n' "$1"
    if [ "$1" = on ]; then
        if [ "$next" = error ]; then printf 'error\n'; else printf 'active\n'; fi > runtime_status
    fi
}
"""
success = "requesting on active wait:10 auto"
interrupted = "requesting on active wait:10 auto interrupted"
cases = [
    ("auto", "suspended", "active", success, 0),
    ("auto", "suspended", "error", "requesting on resume_failed auto", 1),
    ("auto", "suspended", "fail_on", "requesting on write_failed auto", 1),
    ("auto", "suspended", "ignore_on", "requesting on on_unverified auto", 1),
    ("auto", "suspended", "fail_auto", success + " restore_failed", 1),
    ("auto", "suspended", "ignore_auto", success + " restore_unverified", 1),
    ("auto", "suspended", "fail_active", "requesting on active notify_failed auto", 1),
    ("auto", "suspended", "fail_hold", "requesting on active wait:10 hold_failed auto", 1),
    ("auto", "suspended", "signal_HUP", interrupted, 1),
    ("auto", "suspended", "signal_INT", interrupted, 1),
    ("auto", "suspended", "signal_TERM", interrupted, 1),
    *(("auto", "suspended", "enter_" + sig, interrupted, 1) for sig in ("HUP", "INT", "TERM")),
    *(("auto", "suspended", "cleanup_" + sig, success, 0) for sig in ("HUP", "INT", "TERM")),
    ("auto", "suspended", "double_TERM", interrupted, 1),
    ("auto", "active", "active", "already_active", 0),
    ("auto", "suspended", "no_pm", "no_pm", 1),
    ("auto", "resuming", "busy", "wait:0.5 not_suspended", 1),
    ("auto", "suspending", "settled", "wait:0.5 " + success, 0),
    *(("auto", "suspended", fault + image, "no_firmware", 1)
      for image in images for fault in ("missing_", "empty_")),
    ("on", "active", "active", "already_active", 0),
    ("on", "suspended", "active", "skip_policy", 0),
    ("unexpected", "suspended", "active", "policy_failed", 1),
    (None, "suspended", "active", "policy_failed", 1),
]
for policy, status, next_status, trace, code in cases:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        if policy is not None:
            (root / "control").write_text(policy + "\n")
        (root / "runtime_status").write_text(status + "\n")
        for image in images:
            if next_status != "missing_" + image:
                (root / image).write_bytes(b"" if next_status == "empty_" + image else b"fixture")
        probe = command.replace("cd . ", "cd missing ") if next_status == "no_pm" else command
        if next_status.startswith(("enter_", "cleanup_", "double_")):
            # Interrupt EXIT both before and after the mask takes effect.
            # mksh does not run EXIT twice if a signal handler calls exit.
            sig = next_status.split("_")[1]
            point = "trap '' HUP INT TERM" if next_status.startswith("enter_") else "echo auto > control"
            assert point in probe
            probe = probe.replace(point, f"kill -s {sig} $$; {point}", 1)
            if next_status == "double_TERM":
                next_status = "signal_TERM"
        result = subprocess.run(["/bin/sh", "-c", mock + probe], cwd=root, capture_output=True,
                                env={"PATH": "/usr/bin:/bin", "next": next_status}, timeout=3)
        actual = (root / "trace").read_text().splitlines()
        assert actual == trace.split(), (next_status, trace, actual, result.stderr)
        if policy is None:
            assert not (root / "control").exists()
        elif next_status not in ("fail_auto", "ignore_auto"):
            assert (root / "control").read_text().strip() == policy
        # Android mksh R59 can report the EXIT trap's successful status
        # after a signal. In either case check the exact trace and policy.
        allowed = (0, 1) if next_status.startswith(("signal_", "enter_")) else (code,)
        assert result.returncode in allowed, (trace, result.stderr)
print(f"ABOX: vendor service, boot trigger and {len(cases)} PM policy checks passed")
