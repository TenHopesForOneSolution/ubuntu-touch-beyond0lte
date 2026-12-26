"""Observe one USB disconnect/reconnect cycle without requesting suspend."""

import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import time

import dbus
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib


UP = "org.freedesktop.UPower"
ROOT = "/org/freedesktop/UPower"
PROPS = "org.freedesktop.DBus.Properties"
SUPPLY = Path("/sys/class/power_supply")
SOURCES = ("battery", "usb", "ac", "wireless", "otg", "ps")
STATS = Path("/sys/power/suspend_stats")
UDC = Path("/sys/class/udc/10c00000.dwc3")
NETLINK_KOBJECT_UEVENT = 15
STAMP = re.compile(r"^\[\s*([0-9]+(?:\.[0-9]+)?)\] (.*)")
USB_EVENT = re.compile(
    r"(?:ccic|manager) notify:\s+id=ID_USB src=\w+ dest=USB status=(?:ATTACH_\w+|DETACH)|"
    r"VBUS_(?:SESSION|PULLUP)_(?:EN|DIS) : \w+|CONNECTED|DISCONNECTED|CONFIGURED|"
    r"vbus(?:_power)? (?:enabled|enabling|disabled|disabling)"
)
USB_MESSAGE = re.compile(
    r"disconnect completion timeout|Turn (?:on|off) gadget|vbus (?:dis)?connect failed|"
    r"OTG SM:|intr_sync:|Wakeup pending", re.I
)


def read(path):
    try:
        return Path(path).read_text(errors="replace").strip()
    except OSError:
        return None


def output(*args):
    try:
        return subprocess.check_output(
            args, text=True, errors="replace", timeout=5, stderr=subprocess.DEVNULL
        ).splitlines()
    except (OSError, subprocess.SubprocessError):
        return []


def power(bus):
    def obj(path):
        return bus.get_object(UP, path, introspect=False)

    root = obj(ROOT)
    paths = root.EnumerateDevices(dbus_interface=UP, timeout=3)
    info = {"on_battery": bool(root.Get(UP, "OnBattery", dbus_interface=PROPS, timeout=3)),
            "line_online": {}, "line_updated": {}}
    for path in [*paths, ROOT + "/devices/DisplayDevice"]:
        props = obj(path).GetAll(UP + ".Device", dbus_interface=PROPS, timeout=3)
        name = path.rsplit("/", 1)[-1]
        if props["Type"] == 1:
            info["line_online"][name] = bool(props["Online"])
            info["line_updated"][name] = int(props["UpdateTime"])
        elif props["Type"] == 2:
            info[name] = {k: props[k] for k in ("State", "Percentage", "WarningLevel", "UpdateTime")}
    return info


def battery_record():
    # Keep only values stored by the S10e rule. sysfs and UPower may
    # disagree with this record; do not infer one from another.
    record = {}
    for line in output("udevadm", "info", "--query=property", str(SUPPLY / "battery")):
        key, sep, value = line.partition("=")
        if sep and key in ("S10E_USB_ONLINE", "S10E_AC_ONLINE", "S10E_WIRELESS_ONLINE",
                           "S10E_CAPACITY", "S10E_DISCHARGING") and value.isdecimal():
            record[key] = value
    return record


def usb_status(since):
    status = {name: read(UDC / name) for name in ("state", "current_speed")}
    for key, path in (("dwc3", UDC / "device"), ("exynos", "/sys/devices/platform/10c00000.usb")):
        status[key] = {name: read(Path(path) / "power" / name) for name in
                       ("runtime_status", "runtime_active_time", "runtime_suspended_time")}
    # Samsung keeps a separate ring of attach, VBUS and gadget events. Do
    # not log partner details, device identifiers or the other sections.
    log = read("/proc/usblog")
    if log is not None:
        # The ring groups CCIC, gadget and VBUS lines by section, not time.
        # Retain physical cable transitions ahead of gadget reconfiguration.
        events = [(int("id=ID_USB " in m[2]), float(m[1]), line[:160])
                  for line in log.splitlines()
                  if (m := STAMP.match(line)) and float(m[1]) >= since
                  and USB_EVENT.fullmatch(m[2])]
        if len(events) > 32:
            status["events_truncated"] = len(events) - 32
            events = sorted(events)[-32:]
        status["events"] = [line for _, _, line in sorted(events, key=lambda e: e[1])]
    return status


def task_info(task):
    status = read(task / "status")
    if not status:
        return None
    fields = dict(line.split(":\t", 1) for line in status.splitlines() if ":\t" in line)
    info = {k: fields.get(k) for k in ("Name", "State", "voluntary_ctxt_switches",
                                       "nonvoluntary_ctxt_switches")}
    # Fields 9 (flags) and 22 (starttime) follow the parenthesized comm.
    # Compare starttime as well as TID: init can restart services mid-cycle.
    stat = (read(task / "stat") or "").rpartition(") ")[2].split()
    if len(stat) > 19 and stat[6].isdecimal() and stat[19].isdecimal():
        info.update(flags=hex(int(stat[6])), start_ticks=stat[19])
    # CONFIG_SCHEDSTATS exposes the start of the current wait in milliseconds.
    for line in (read(task / "sched") or "").splitlines():
        match = re.fullmatch(r"se\.statistics\.(sleep|block)_start\s*:\s*([0-9.]+)", line)
        if match:
            info[match[1] + "_start_ms"] = match[2]
    return info


def suspend_threads():
    # Several threads can have the same Binder name. Keep their TIDs; a
    # worker blocked in the kernel may never update Android's attempt count.
    threads = {}
    for pid in output("pgrep", "-x", r"suspend@1\.0-ser"):
        for task in (Path("/proc") / pid / "task").glob("[0-9]*"):
            if info := task_info(task):
                threads[task.name] = info
    return threads


def freezer():
    # Observe the userspace and workqueue waits seen in the ABOX stacks.
    # A worker's PF_NOFREEZE does not exempt work queued on a freezable queue.
    result = {"timeout_ms": read("/sys/power/pm_freeze_timeout")}
    lines = output("ps", "-eLo", "pid=,tid=,stat=,comm=")
    if not lines:
        return result
    # Binder workers have their own comm. The leader can appear after a
    # blocked worker in the same ps sample. Prefer userspace waits if capped.
    rows = [f for line in lines if len(f := line.split(maxsplit=3)) == 4
            and f[0].isdecimal() and f[1].isdecimal()]
    services = ("audio.service", "main_abox", "pulseaudio")
    leaders = {pid: name for pid, tid, _, name in rows if pid == tid and name in services}
    blocked = result["blocked"] = {}
    waiting = [row for row in rows if row[2].startswith("D")]
    for pid, tid, _, name in sorted(waiting, key=lambda row: row[0] not in leaders):
        if pid not in leaders and name not in services and not name.startswith("kworker/"):
            continue
        info = task_info(Path("/proc") / pid / "task" / tid)
        if info and info["Name"] == name and (info["State"] or "").startswith("D"):
            if len(blocked) >= 12:
                result["truncated"] = True
                break
            if pid in leaders and tid != pid:
                info["service"] = leaders[pid]
            blocked[tid] = {"pid": pid, **info}
    return result


def record_uevent(counts, packet, group):
    fields = packet.split(b"\0")
    if group not in (1, 2) or b"SUBSYSTEM=power_supply" not in fields:
        return False
    action = next((a for a in ("change", "add", "remove")
                   if b"ACTION=" + a.encode() in fields), None)
    name = next((f.partition(b"=")[2] for f in fields if f.startswith(b"POWER_SUPPLY_NAME=")), None)
    if not name:
        name = next((f.rsplit(b"/", 1)[-1] for f in fields if f.startswith(b"DEVPATH=")), b"")
    name = name.decode(errors="replace")
    if not action or name not in SOURCES:
        return False

    def increment(totals):
        source = totals.setdefault("kernel" if group == 1 else "udev", {})
        source[name] = source.get(name, 0) + 1

    increment(counts if action == "change" else counts.setdefault(action, {}))
    # A bare "change" write to sysfs adds SYNTH_UUID=0 on build-5. Count
    # marked changes separately, without logging any event identifiers.
    if action == "change" and any(f.startswith(b"SYNTH_UUID=") for f in fields):
        increment(counts.setdefault("synthetic", {}))
    return True


def snapshot(bus, label, since, events=None):
    mono = time.monotonic()
    boot = time.clock_gettime(time.CLOCK_BOOTTIME)
    result = {
        "event": label, "boot_id": read("/proc/sys/kernel/random/boot_id"),
        "uptime_s": round(boot, 3), "monotonic_s": round(mono, 3),
        "suspended_s": round(boot - mono, 3),
        "gauge": {k: read(SUPPLY / "battery" / k) for k in
                  ("status", "online", "capacity", "charge_counter", "batt_read_raw_soc",
                   "batt_current_ua_avg", "voltage_now", "temp")},
        "online": {p.parent.name: read(p) for p in SUPPLY.glob("*/online")
                   if p.parent.name != "battery"},
        "samsung_pm": {k: read(Path("/sys/class/sec/pm") / k) for k in
                       ("sleep_count", "sleep_time_sec")},
        "supply_wakeups": {k: read(SUPPLY / k / "power/wakeup_active_count")
                           for k in SOURCES},
        "supply_last_ms": {k: read(SUPPLY / k / "power/wakeup_last_time_ms")
                           for k in SOURCES},
        "battery_record": battery_record(),
        "brightness_target": read("/sys/class/backlight/panel/brightness"),
        "brightness": read("/sys/class/backlight/panel/actual_brightness"),
        "abox": read("/sys/devices/platform/18c50000.abox/power/runtime_status"),
        "stats": {p.name: read(p) for p in STATS.glob("*")},
        "resume": read("/sys/kernel/wakeup_reasons/last_resume_reason"),
        "last_suspend_time": read("/sys/kernel/wakeup_reasons/last_suspend_time"),
        "wakeup_irq": read("/sys/power/pm_wakeup_irq"),
        "usb": usb_status(since),
        "suspend_threads": suspend_threads(),
        "freezer": freezer(),
        "locks": {},
        "lock_stats": [],
    }
    if events is not None:
        result["uevents"] = events
    try:
        result["upower"] = power(bus)
    except dbus.DBusException as error:
        result["upower_error"] = error.get_dbus_name()

    for line in output("/system/bin/dumpsys", "suspend_control_internal"):
        fields = [part.strip() for part in line.split("|")]
        if len(fields) > 9 and fields[4] in ("Active", "Inactive"):
            if fields[4] == "Active":
                result["locks"][fields[1]] = "Active"
            elif fields[1] in ("repowerd", "19030000.decon_f"):
                result["locks"].setdefault(fields[1], "Inactive")
            # Keep duplicate names and inactive sources for interval deltas.
            # Bound the JSON line for systemd-journald's stream limit.
            if len(result["lock_stats"]) < 128:
                result["lock_stats"].append([fields[1][:48], *fields[2:7], fields[9]])
            else:
                result["lock_stats_truncated"] = True
        if line.startswith(("suspend attempts:", "failed suspends:", "short suspends:",
                            "total suspend time:")):
            key, value = line.split(":", 1)
            result[key] = value.strip()

    # Older Android kernels do not expose all wakeup sources under /sys/class/wakeup.
    # Never read /sys/power/wakeup_count: its read can block until the cable is removed.
    matches = []
    usb_messages = []
    freeze_messages = []
    for line in output("dmesg"):
        match = STAMP.match(line)
        if not match or float(match[1]) < since:
            continue
        if USB_MESSAGE.search(match[2]):
            usb_messages.append(line[:180])
        if re.search(r"Freezing of tasks|tasks refusing to freeze|Freezing processes failed|"
                     r"audio\.service\s+D\b|Workqueue: pm |pm_runtime_work\+|"
                     r"abox_(?:ctl_get|register_control|runtime_resume)\+|snd_ctl_add\+", match[2]):
            freeze_messages.append(line[:180])
        if re.search(
            r"active wakeup source:|PM: (?:suspend|resume|[Ff]reez)|"
            r"[Ff]reezing (?:of tasks|user space|remaining)|"
            r"failed to suspend|wq_busy=|Abort: |Resume caused by ", match[2]
        ):
            matches.append(line[:180])
    result["pm_log"] = matches[-12:]
    result["freezer"]["kernel"] = freeze_messages[-12:]
    result["usb"]["kernel"] = usb_messages[-16:]
    print(json.dumps(result), flush=True)


def monitor(bus):
    loop = GLib.MainLoop()
    start = time.monotonic()
    online = "1"
    timers = {}
    counts = {"kernel": {}, "udev": {}}

    def sample(label):
        snapshot(bus, label, start, counts)

    def observe_usb(timer=None):
        nonlocal online
        if timer:
            timers.pop(timer)
        # Use the USB supply itself as the reference: OnBattery is under test.
        # Recheck at each deadline too: a missed edge must not become "idle".
        usb = read(SUPPLY / "usb/online")
        if usb not in ("0", "1"):
            if timer == "reconnected_settled":
                # Require a fresh confirmation on the next valid notification.
                online = None
            return GLib.SOURCE_REMOVE
        if usb != online:
            for source in timers.values():
                GLib.source_remove(source)
            timers.clear()
            online = usb
            sample("unplugged" if usb == "0" else "reconnected")
            # A bounce starts a new interval. These are monotonic timers;
            # they do not wake the device from suspend.
            delays = {"settled": 6, "idle": 75} if usb == "0" else {"reconnected_settled": 6}
            for label, seconds in delays.items():
                timers[label] = GLib.timeout_add_seconds(seconds, observe_usb, label)
        elif timer:
            sample(timer)
            if timer == "reconnected_settled":
                loop.quit()
        return GLib.SOURCE_REMOVE

    def changed(interface, values, invalidated):
        if {"OnBattery", "State", "Online"} & (set(values) | set(invalidated)):
            observe_usb()

    def uevent(fd, condition):
        try:
            packet, (_, group) = netlink.recvfrom(16384)
        except BlockingIOError:
            return GLib.SOURCE_CONTINUE
        except OSError as error:
            counts["error"] = error.strerror
            return GLib.SOURCE_REMOVE
        if record_uevent(counts, packet, group):
            observe_usb()
        return GLib.SOURCE_CONTINUE

    bus.add_signal_receiver(changed, "PropertiesChanged", PROPS, bus_name=UP)
    # Listen independently of UPower: the USB change event itself may be
    # missing even though Samsung reports the new state on the battery.
    netlink = None
    try:
        try:
            netlink = socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, NETLINK_KOBJECT_UEVENT)
            netlink.bind((0, 3))  # kernel and post-udev multicast groups
            netlink.setblocking(False)
            GLib.io_add_watch(netlink.fileno(), GLib.PRIORITY_DEFAULT, GLib.IO_IN, uevent)
        except OSError as error:
            counts["error"] = error.strerror
        if read(SUPPLY / "usb/online") != "1":
            raise SystemExit("Connect USB before starting the monitor.")
        sample("armed")
        loop.run()
    finally:
        if netlink:
            netlink.close()


if __name__ == "__main__":
    DBusGMainLoop(set_as_default=True)
    system_bus = dbus.SystemBus()
    if sys.argv[1:] == ["--monitor"]:
        monitor(system_bus)
    else:
        snapshot(system_bus, "now", time.monotonic() - 120)
