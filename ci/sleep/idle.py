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
STATS = Path("/sys/power/suspend_stats")
NETLINK_KOBJECT_UEVENT = 15


def read(path):
    try:
        return Path(path).read_text().strip()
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


def snapshot(bus, label, since, events=None):
    mono = time.monotonic()
    boot = time.clock_gettime(time.CLOCK_BOOTTIME)
    result = {
        "event": label, "boot_id": read("/proc/sys/kernel/random/boot_id"),
        "uptime_s": round(boot, 3), "suspended_s": round(boot - mono, 3),
        "gauge": {k: read(SUPPLY / "battery" / k) for k in
                  ("status", "online", "capacity", "charge_counter", "batt_read_raw_soc",
                   "batt_current_ua_avg", "voltage_now", "temp")},
        "online": {p.parent.name: read(p) for p in SUPPLY.glob("*/online")
                   if p.parent.name != "battery"},
        "samsung_pm": {k: read(Path("/sys/class/sec/pm") / k) for k in
                       ("sleep_count", "sleep_time_sec")},
        "supply_wakeups": {k: read(SUPPLY / k / "power/wakeup_active_count")
                           for k in ("battery", "usb", "ac", "wireless")},
        "brightness_target": read("/sys/class/backlight/panel/brightness"),
        "brightness": read("/sys/class/backlight/panel/actual_brightness"),
        "abox": read("/sys/devices/platform/18c50000.abox/power/runtime_status"),
        "stats": {p.name: read(p) for p in STATS.glob("*")},
        "resume": read("/sys/kernel/wakeup_reasons/last_resume_reason"),
        "locks": {},
    }
    if events is not None:
        result["uevents"] = events
    try:
        result["upower"] = power(bus)
    except dbus.DBusException as error:
        result["upower_error"] = error.get_dbus_name()

    for line in output("/system/bin/dumpsys", "suspend_control_internal"):
        fields = [part.strip() for part in line.split("|")]
        if len(fields) > 9 and (fields[4] == "Active" or
                               fields[1] in ("repowerd", "19030000.decon_f")):
            result["locks"][fields[1]] = fields[4]
        if line.startswith(("suspend attempts:", "failed suspends:", "short suspends:",
                            "total suspend time:")):
            key, value = line.split(":", 1)
            result[key] = value.strip()

    # Older Android kernels do not expose all wakeup sources under /sys/class/wakeup.
    # Never read /sys/power/wakeup_count: its read can block until the cable is removed.
    matches = []
    for line in output("dmesg"):
        match = re.match(r"^\[\s*([0-9.]+)\] (.*)", line)
        if match and float(match[1]) >= since and re.search(
            r"active wakeup source:|PM: (?:suspend|resume|[Ff]reez)|"
            r"[Ff]reezing (?:of tasks|user space|remaining)|"
            r"failed to suspend|wq_busy=|Abort: ", match[2]
        ):
            matches.append(line[:180])
    result["pm_log"] = matches[-12:]
    print(json.dumps(result), flush=True)


def monitor(bus):
    loop = GLib.MainLoop()
    start = time.monotonic()
    disconnected = False
    reconnect_timer = None
    counts = {"kernel": {}, "udev": {}}

    def sample(label):
        if label in ("settled", "idle") and reconnect_timer is not None:
            return GLib.SOURCE_REMOVE
        snapshot(bus, label, start, counts)
        return GLib.SOURCE_REMOVE

    def finish():
        nonlocal reconnect_timer
        reconnect_timer = None
        if read(SUPPLY / "usb/online") == "1":
            sample("reconnected_settled")
            loop.quit()
        return GLib.SOURCE_REMOVE

    def observe_usb():
        nonlocal disconnected, reconnect_timer
        # Use the USB supply itself as the reference: OnBattery is under test.
        usb = read(SUPPLY / "usb/online")
        if not disconnected and usb == "0":
            disconnected = True
            sample("unplugged")
            # GLib uses monotonic timers, which do not wake the device from suspend.
            GLib.timeout_add_seconds(6, sample, "settled")
            GLib.timeout_add_seconds(75, sample, "idle")
        elif disconnected and usb == "1" and reconnect_timer is None:
            # The first kernel event can precede both udev and UPower.
            sample("reconnected")
            reconnect_timer = GLib.timeout_add_seconds(6, finish)
        elif usb == "0" and reconnect_timer is not None:
            GLib.source_remove(reconnect_timer)
            reconnect_timer = None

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
        fields = packet.split(b"\0")
        if group in (1, 2) and b"SUBSYSTEM=power_supply" in fields:
            action = next((a for a in ("change", "add", "remove")
                           if b"ACTION=" + a.encode() in fields), None)
            name = next((f.split(b"=", 1)[1] for f in fields
                         if f.startswith(b"POWER_SUPPLY_NAME=")), None)
            if not name:
                name = next((f.rsplit(b"/", 1)[-1] for f in fields if f.startswith(b"DEVPATH=")), b"")
            name = name.decode(errors="replace")
            if action and name in ("battery", "usb", "ac", "wireless", "otg", "ps"):
                totals = counts if action == "change" else counts.setdefault(action, {})
                source = totals.setdefault("kernel" if group == 1 else "udev", {})
                source[name] = source.get(name, 0) + 1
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
