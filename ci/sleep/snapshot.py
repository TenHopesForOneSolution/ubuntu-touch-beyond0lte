"""Run with adb shell python3 -B - < ci/sleep/snapshot.py."""

import ctypes as c
from pathlib import Path
import subprocess
import time


def read(path):
    try:
        return Path(path).read_text().strip()
    except OSError as error:
        return f"unavailable ({error.strerror})"


def query(*args, empty_ok=False):
    try:
        result = subprocess.run(args, timeout=6, text=True, capture_output=True)
        if empty_ok and result.returncode == 1 and not result.stderr.strip():
            return []
        result.check_returncode()
        return result.stdout.splitlines()
    except (OSError, subprocess.SubprocessError) as error:
        print(error)
        return []


def lookup():
    # Same default service manager as repowerd; no calls on returned objects.
    lib = c.CDLL("libgbinder.so.1")
    new = lib.gbinder_servicemanager_new
    new.argtypes = [c.c_char_p]
    new.restype = c.c_void_p
    get = lib.gbinder_servicemanager_get_service_sync
    get.argtypes = [c.c_void_p, c.c_char_p, c.POINTER(c.c_int)]
    get.restype = c.c_void_p
    for device, name in [
        (b"/dev/binder", b"suspend_control_internal"),
        (b"/dev/binder", b"android.hardware.power.IPower/default"),
        (b"/dev/hwbinder", b"android.system.suspend@1.0::ISystemSuspend/default"),
    ]:
        manager = new(device)
        if not manager:
            print(device.decode(), "no service manager")
            continue
        status = c.c_int()
        found = get(manager, name, c.byref(status))
        print("libgbinder", name.decode(), bool(found), "status", status.value)


monotonic = time.monotonic()
boot = time.clock_gettime(time.CLOCK_BOOTTIME)
print(f"uptime_s={boot:.3f} suspended_s={boot - monotonic:.3f}")
for path in [
    "/proc/sys/kernel/random/boot_id",
    "/sys/power/mem_sleep",
    "/sys/power/pm_wakeup_irq",
    "/sys/kernel/wakeup_reasons/last_suspend_time",
    "/sys/kernel/wakeup_reasons/last_resume_reason",
    "/sys/class/sec/pm/sleep_count",
    "/sys/class/sec/pm/sleep_time_sec",
    "/sys/class/sec/pm/pwr_on_off_src",
    "/sys/class/power_supply/usb/online",
    "/sys/devices/platform/18c50000.abox/power/runtime_status",
    "/sys/devices/platform/18c50000.abox/power/control",
    *Path("/sys/class/backlight").glob("*/brightness"),
    *Path("/sys/class/backlight").glob("*/actual_brightness"),
    *sorted(Path("/sys/power/suspend_stats").glob("*")),
    *(f"/sys/class/power_supply/battery/{key}" for key in
      ("status", "capacity", "batt_read_raw_soc", "charge_counter", "charge_now",
       "charge_full", "charge_full_design",
       "voltage_now", "batt_current_ua_avg", "current_now", "temp")),
]:
    print(path, read(path))

for key in ("ro.build.version.sdk", "init.svc.system_suspend", "init.svc.adbd",
            "init.svc.storaged", "init.svc.vold", "init.svc.ut-abox-prime",
            "vendor.ut.abox.prime", "init.svc.vendor.audio-hal"):
    print(key, *query("getprop", key))
print(*query("/system/bin/service", "check", "suspend_control_internal"))
for line in query("/system/bin/dumpsys", "suspend_control_internal", "--wakelocks", "--suspend_controls"):
    line = line.strip()
    fields = [part.strip() for part in line.split("|")]
    if len(fields) > 9 and (fields[4] == "Active" or fields[1] in
                           ("NAME", "repowerd", "19030000.decon_f", "wlan_rx_wake", "wlan_txfl_wake")):
        print(" | ".join(fields[1:10]))
    elif line.startswith(("suspend attempts:", "failed suspends:", "short suspends:", "total suspend time:",
                          "short suspend time:", "suspend overhead:", "failed suspend overhead:",
                          "new backoffs:", "backoff continuations:", "total sleep time between suspends:")):
        print(line)

for line in query("journalctl", "-b", "-u", "repowerd", "--no-pager",
                  "-o", "short-monotonic", "-g", "suspend", "-n", "10", empty_ok=True):
    print(line)
events = query("journalctl", "-b", "-o", "cat", "--no-pager", "--since=-60s",
               "_COMM=bluebinder", empty_ok=True)
for state in ("on", "off"):
    print("bluebinder last 60s", state, events.count("Turning bluetooth " + state))
try:
    lookup()
except (OSError, AttributeError) as error:
    print(error)
