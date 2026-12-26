"""Observe one USB disconnect/reconnect cycle without requesting suspend."""

import errno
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
LOGIN = "org.freedesktop.login1"
SUPPLY = Path("/sys/class/power_supply")
SOURCES = ("battery", "usb", "ac", "wireless", "otg", "ps")
STATS = Path("/sys/power/suspend_stats")
ABOX = Path("/sys/devices/platform/18c50000.abox/power")
UDC = Path("/sys/class/udc/10c00000.dwc3")
NETLINK_KOBJECT_UEVENT = 15
USB_ONLINE = SUPPLY / "usb/online"
JOURNAL_LIMIT = 44 * 1024  # Leave room below journald's default LineMax=48K.
STAMP = re.compile(r"^\[\s*([0-9]+(?:\.[0-9]+)?)\] (.*)")
USB_EVENT = re.compile(
    r"(?:ccic|manager) notify:\s+id=ID_USB src=\w+ dest=USB status=(?:ATTACH_\w+|DETACH)|"
    r"VBUS_(?:SESSION|PULLUP)_(?:EN|DIS) : \w+|CONNECTED|DISCONNECTED|CONFIGURED|"
    r"vbus(?:_power)? (?:enabled|enabling|disabled|disabling)"
)
OTG_STATE = r"(?:undefined|a_idle|a_host|b_idle|b_peripheral)"
USB_MESSAGE = re.compile(
    r"\b(?:disconnect completion timeout|Turn (?:on|off) gadget|vbus (?:dis)?connect failed|"
    r"OTG SM: (?:cannot (?:start|stop) (?:gadget|host)|invalid state|"
    rf"{OTG_STATE} => (?:{OTG_STATE}|\(no change\)))|intr_sync:|Wakeup pending|"
    r"otg_notify_state\+ event=vbus\([0-9]{1,10}\), enable=(?:off|on)|"
    r"otg_notify_state- event=vbus, cable=(?:none|vbus)|"
    r"otg_notify_state usb notify is blocked(?=\. cause\b)|"
    r"dwc3_otg_phy_enable phy control=-?[0-9]{1,10} owner=0 \(usb:0 dp:1\) on=0)(?![\w(-])", re.I
)
FREEZE_MESSAGE = re.compile(
    r"Freezing of tasks|tasks refusing to freeze|"
    r"Freezing (?:user space processes|remaining freezable tasks|processes) (?:failed|aborted)\b|"
    r"(?<![\w.-])(?:audio\.service\s+D|task:audio\.service\s+state:D)\b|"
    r"Workqueue: pm |\b(?:pm_runtime_work|abox_ctl_get|abox_register_control|abox_runtime_resume|snd_ctl_add)\+"
)
WAKE_SOURCE = re.compile(r"(?:last )?active wakeup source: [\w.:-]+")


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


def clocks():
    # Bracket MONOTONIC with BOOTTIME. A suspend or a long preemption
    # between the reads widens the bracket; retry on the *new* side.
    for _ in range(3):
        first = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        mono = time.monotonic_ns()
        real = time.time_ns()
        last = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        if last - first < 50_000:
            break
    return {"monotonic_ns": mono, "boottime_ns": (first + last) // 2,
            "realtime_ns": real, "span_ns": last - first}


def suspended_ns(point):
    return point["boottime_ns"] - point["monotonic_ns"]


def slept(before, after):
    # Only flag growth above 1 ms plus both uncertainty intervals. Wall
    # time can step at NTP sync and has no bearing on the result.
    uncertainty = (before["span_ns"] + after["span_ns"] + 1) // 2
    return suspended_ns(after) - suspended_ns(before) > 1_000_000 + uncertainty


def observe_input():
    # sysfs can be read on the other side of a suspend from the timestamp.
    # Publish only a reading bracketed on the same side, timed at completion.
    for _ in range(3):
        before = clocks()
        usb = read(USB_ONLINE)
        after = clocks()
        if max(before["span_ns"], after["span_ns"]) < 1_000_000 and not slept(before, after):
            return after, usb
    return after, None


def emit(record):
    # Never let journald split one JSON object. Preserve the time and USB
    # boundaries even if a vendor service returns unusually large tables.
    record = dict(record)
    while True:
        line = json.dumps(record, separators=(",", ":"))
        if len(line) <= JOURNAL_LIMIT:
            print(line, flush=True)
            return
        key = max((k for k in record if k != "omitted"), key=lambda k: len(json.dumps(record[k])))
        diag = record.get("suspend_control", {})
        if key == "lock_stats" and diag.get("header") and not diag.get("duplicate_rows"):
            # Keep as many complete rows as fit. The original row count
            # and truncation flag distinguish a shortened table from loss
            # of a source between samples. Never mutate the caller's table.
            rows = record.pop(key)
            record["lock_stats_truncated"] = True
            record["suspend_control"] = dict(diag, status="partial")
            room = JOURNAL_LIMIT - len(json.dumps(dict(record, lock_stats=[]), separators=(",", ":")))
            kept = []
            for row in rows:
                room -= len(json.dumps(row, separators=(",", ":"))) + bool(kept)
                if room < 0:
                    break
                kept.append(row)
            if kept:
                record[key] = kept
                continue
        record.setdefault("omitted", []).append(key)
        record.pop(key, None)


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
            keys = ("State", "Percentage", "WarningLevel", "UpdateTime", "Energy", "EnergyEmpty",
                    "EnergyFull", "EnergyFullDesign", "EnergyRate", "Voltage", "Capacity")
            info[name] = {k: props[k] for k in keys if k in props}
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
    return {**status, **usb_events(since)}


def usb_events(since):
    # Samsung keeps a separate ring of attach, VBUS and gadget events. Do
    # not log partner details, device identifiers or the other sections.
    status = {}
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
    # S10e runs Android one PID namespace below Ubuntu. Binder thread
    # names can repeat and give neither the caller nor the worker TID.
    tgid, tid = (fields.get(k, "").split() for k in ("NStgid", "NSpid"))
    leader = task.parent.parent.name if task.parent.name == "task" else task.name
    if (len(tgid) == len(tid) == 2 and (tgid[0], tid[0]) == (leader, task.name)
            and all(re.fullmatch(r"[1-9][0-9]*", v) for v in (tgid[1], tid[1]))
            and (leader == task.name) == (tgid[1] == tid[1])):
        info.update(ns_pid=tgid[1], ns_tid=tid[1])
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
        # Linux prints milliseconds with six fractional digits. Keep exact
        # nanoseconds to compare even workers that run for less than 1 ms.
        if match := re.fullmatch(r"se\.sum_exec_runtime\s*:\s*([0-9]+)\.([0-9]{6})", line):
            info["exec_runtime_ns"] = str(int(match[1] + match[2]))
    return info


def abox_power():
    # Read the driver's existing counters only. ABOX can accrue runtime
    # active time while resuming, without servicing a single DSP interrupt.
    result = {k: read(ABOX / k) for k in ("control", "runtime_active_time", "runtime_suspended_time")}
    result["irq"] = None
    lines = (read("/proc/interrupts") or "").splitlines()
    if not lines:
        return result
    cpus = lines[0].split()
    # /proc/interrupts reports online CPUs only. Retain the columns to
    # detect hotplug and counter resets hidden by a rising total.
    hits = [line.split() for line in lines[1:] if line.endswith("18cf1000.abox-gic")]
    if (len(hits) == 1 and cpus and len(set(cpus)) == len(cpus)
            and all(re.fullmatch(r"CPU[0-9]+", cpu) for cpu in cpus)):
        irq, *fields = hits[0]
        counts = fields[:len(cpus)]
        if (re.fullmatch(r"[0-9]+:", irq) and fields[len(cpus):len(cpus) + 1] == ["GIC-0"]
                and all(counter(value) for value in counts)):
            result.update(irq=str(sum(map(int, counts))), irq_cpus=dict(zip(cpus, counts)))
    return result


def suspend_pids():
    return [pid for pid in output("pgrep", "-x", r"suspend@1\.0-ser") if re.fullmatch(r"[1-9][0-9]*", pid)]


def suspend_sample():
    # Several threads can have the same Binder name. Keep their TIDs; a
    # worker blocked in the kernel may never update Android's attempt count.
    threads = {}
    before = suspend_pids()
    for pid in before:
        for task in (Path("/proc") / pid / "task").glob("[0-9]*"):
            if info := task_info(task):
                threads[task.name] = info
    result = suspend_control()
    after = suspend_pids()
    # PID reuse or a service restart during dumpsys invalidates the association
    # between the thread list and the Android counters, even if they increased.
    service = {"status": "unavailable"}
    if len(before) > 1 or len(after) > 1:
        service["status"] = "ambiguous"
    elif before and after:
        pid = before[0]
        old = threads.get(pid, {})
        new = task_info(Path("/proc") / after[0]) or {}
        if before != after:
            service["status"] = "changed"
        elif (old.get("Name") == new.get("Name") == "suspend@1.0-ser"
              and old.get("start_ticks") and new.get("start_ticks")):
            if (old["start_ticks"] == new["start_ticks"] and
                    not (old.get("ns_pid") and new.get("ns_pid") and old["ns_pid"] != new["ns_pid"])):
                service.update(status="matched", pid=pid, start_ticks=old["start_ticks"])
                if old.get("ns_pid") and new.get("ns_pid"):
                    service["ns_pid"] = old["ns_pid"]
            else:
                service["status"] = "changed"
    result["suspend_control"]["service"] = service
    result["suspend_threads"] = threads
    return result


def freezer():
    # Observe the userspace and workqueue waits seen in the ABOX stacks.
    # A worker's PF_NOFREEZE does not exempt work queued on a freezable queue.
    result = {"timeout_ms": read("/sys/power/pm_freeze_timeout")}
    lines = output("ps", "-eLo", "pid=,tid=,ppid=,stat=,comm=")
    if not lines:
        return result
    # Binder workers have their own comm. The leader can appear after a
    # blocked worker in the same ps sample. Prefer userspace waits if capped.
    rows = [f for line in lines if len(f := line.split(maxsplit=4)) == 5
            and all(value.isdecimal() for value in f[:3])]
    if not rows:
        return result
    services = ("audio.service", "main_abox", "pulseaudio")
    shells = ("sh", "mksh")
    children = ("grep", "sleep", "setprop", "toybox", "toolbox")
    leaders = {pid: name for pid, tid, _, _, name in rows if pid == tid}
    blocked = result["blocked"] = {}
    waiting = [row for row in rows if row[3].startswith("D")]
    for pid, tid, parent, _, name in sorted(waiting, key=lambda row: row[4].startswith("kworker/")):
        leader = leaders.get(pid)
        helper = None
        if leader not in services and name not in services and not name.startswith("kworker/"):
            if name in shells:
                helper = pid
            elif name in children and leaders.get(parent) in shells:
                helper = parent
            else:
                continue
            # As in the early root snapshot, identify only the PM helper.
            # Never include the contents of any process's command line.
            cmd = read(f"/proc/{helper}/cmdline")
            if not cmd:
                result["helper_cmdline_unavailable"] = True
                continue
            if ("cd /sys/devices/platform/18c50000.abox/power " not in cmd
                    or "setprop vendor.ut.abox.prime requesting" not in cmd):
                continue
        info = task_info(Path("/proc") / pid / "task" / tid)
        if not info or info["Name"] != name or not (info["State"] or "").startswith("D"):
            result["changed_or_unreadable"] = result.get("changed_or_unreadable", 0) + 1
            continue
        if len(blocked) >= 12:
            result["truncated"] = True
            break
        if helper:
            info.update(service="ut-abox-prime", helper_pid=helper)
        elif leader in services and tid != pid:
            info["service"] = leader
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

    kind = "kernel" if group == 1 else "udev"

    def increment(totals):
        source = totals.setdefault(kind, {})
        source[name] = source.get(name, 0) + 1

    increment(counts if action == "change" else counts.setdefault(action, {}))
    # A bare "change" write to sysfs adds SYNTH_UUID=0 on build-5. Count
    # marked changes separately, without logging any event identifiers.
    point = clocks()
    event = {"source": kind, "action": action, "name": name,
             "monotonic_ns": point["monotonic_ns"], "boottime_ns": point["boottime_ns"]}
    if action == "change" and any(f.startswith(b"SYNTH_UUID=") for f in fields):
        increment(counts.setdefault("synthetic", {}))
        event["synthetic"] = True
    for field in fields:
        key, _, value = field.partition(b"=")
        if key == b"POWER_SUPPLY_ONLINE" and re.fullmatch(rb"[0-9]{1,3}", value):
            event["online"] = value.decode()
        elif key == b"POWER_SUPPLY_STATUS" and value in (
                b"Charging", b"Discharging", b"Not charging", b"Full", b"Unknown"):
            event["status"] = value.decode()
    recent = counts.setdefault("recent", [])
    recent.append(event)
    if len(recent) > 24:
        del recent[0]
        counts["older"] = counts.get("older", 0) + 1
    return True


LOCK_HEADER = ("NAME|PID|TYPE|STATUS|ACTIVE COUNT|TOTAL TIME|MAX TIME|EVENT COUNT|"
               "WAKEUP COUNT|EXPIRE COUNT|PREVENT SUSPEND TIME|LAST CHANGE").split("|")
SUSPEND_COUNTERS = ("suspend attempts", "failed suspends", "short suspends", "total suspend time")
SUSPEND_EXTRA = ("short suspend time", "suspend overhead", "failed suspend overhead",
                 "new backoffs", "backoff continuations", "total sleep time between suspends")
SUSPEND_MS = ("total suspend time", "short suspend time", "suspend overhead",
              "failed suspend overhead", "total sleep time between suspends")


def counter(value, bits=64):
    # AIDL uses signed long counters and signed int PIDs, including PID 0.
    return bool(re.fullmatch(r"[0-9]{1,19}", value)) and int(value) < 1 << (bits - 1)


def suspend_summary(lines, result):
    diag = result["suspend_control"]
    if "Suspend Info:" not in lines:
        diag["summary"] = "missing"
        return
    if lines.count("Suspend Info:") != 1:
        diag["summary"] = "duplicate"
        return
    seen = set()
    for line in lines[lines.index("Suspend Info:") + 1:]:
        if line in ("Wakeups:", "----- Suspend Stats -----"):
            break
        key, sep, value = line.partition(":")
        if not sep or key not in SUSPEND_COUNTERS + SUSPEND_EXTRA:
            continue
        value = value.strip()
        number = value
        if key in SUSPEND_MS:
            number = value.removesuffix("ms").rstrip() if value.endswith("ms") else ""
        if key in seen or not counter(number):
            diag["summary" if key in SUSPEND_COUNTERS else "extended"] = "invalid"
            result.pop(key, None)
        else:
            result[key] = number + " ms" if key in SUSPEND_MS else value
        seen.add(key)
    diag.setdefault("summary", "ok" if seen.issuperset(SUSPEND_COUNTERS) else "partial")
    diag.setdefault("extended", "ok" if seen.issuperset(SUSPEND_EXTRA) else
                    "missing" if seen.isdisjoint(SUSPEND_EXTRA) else "partial")


def suspend_control():
    locks, rows = {}, []
    diag = {"status": "error"}
    result = {"locks": locks, "lock_stats": rows, "suspend_control": diag}
    try:
        # A full dump takes suspend_stats_lock to read the kernel counters.
        # We already read those separately from /sys/power/suspend_stats.
        text = subprocess.check_output(
            ("/system/bin/dumpsys", "suspend_control_internal", "--wakelocks", "--suspend_controls"),
            text=True, errors="replace", timeout=5, stderr=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        diag["error"] = "timeout"
        return result
    except subprocess.CalledProcessError as error:
        diag.update(error="exit", returncode=error.returncode)
        return result
    except OSError as error:
        diag.update(error="os", errno=error.errno)
        return result

    if not text.strip():
        diag["status"] = "no_output"
        return result

    # Never infer column positions from Active/Inactive alone. Only interpret
    # the first table; wakeup reasons below it can contain arbitrary text.
    lines = [line.strip() for line in text.splitlines()]
    suspend_summary(lines, result)
    diag.update(header=False, rows=0)
    names = {}
    collisions = set()
    keys = set()
    invalid_keys = set()
    for line in lines:
        if line in ("Wakeups:", "----- Suspend Stats -----", "Suspend Info:"):
            break
        if not line or not line.strip("-"):
            continue
        fields = [part.strip() for part in line.split("|")]
        if not diag["header"]:
            if fields == ["", *LOCK_HEADER, ""]:
                diag["header"] = True
            continue
        if len(fields) != len(LOCK_HEADER) + 2 or fields[0] or fields[-1]:
            if not fields[0] and len(fields) >= 4:
                invalid_keys.add((fields[1][:48], fields[2], fields[3]))
            diag["invalid"] = diag.get("invalid", 0) + 1
            continue
        (name, pid, kind, state, count, total, maximum, events,
         wakeups, expires, prevent, last) = fields[1:-1]
        native = kind == "Native"
        times = (total, maximum, last) if native else (total, maximum, prevent, last)
        numbers = (count,) if native else (count, events, wakeups, expires)
        missing = (events, wakeups, expires, prevent) if native else (pid,)
        valid_units = all(t.endswith("ms") for t in times)
        if not valid_units:
            diag["bad_units"] = True
        if (not valid_units or not name or kind not in ("Kernel", "Native")
                or state not in ("Active", "Inactive")
                or not all(counter(t[:-2]) for t in times) or not all(map(counter, numbers))
                or (native and not counter(pid, 32))
                or any(n != "---" for n in missing)):
            invalid_keys.add((name[:48], pid, kind))
            diag["invalid"] = diag.get("invalid", 0) + 1
            continue
        if state == "Active":
            locks[name] = state
        elif name in ("repowerd", "19030000.decon_f"):
            locks.setdefault(name, state)
        # A repeated name (e.g. client-interface) is normal across PIDs.
        short = name[:48]
        if name != short:
            diag["names_truncated"] = True
        if names.setdefault(short, name) != name:
            collisions.add(short)
        key = short, pid, kind
        if key in keys:
            diag["duplicate_rows"] = diag.get("duplicate_rows", 0) + 1
        keys.add(key)
        diag["rows"] += 1
        if len(rows) < 128:
            rows.append([short, pid, kind, state, count, total, wakeups])
        else:
            result["lock_stats_truncated"] = True
    else:
        if diag["header"]:
            diag["incomplete"] = True

    if diag.get("invalid"):
        # A broken row may share a key with an otherwise valid row, even
        # past the output cap. Never publish the malformed fields.
        original = len(rows)
        rows[:] = [row for row in rows if tuple(row[:3]) not in invalid_keys]
        diag["invalid_duplicates"] = original - len(rows)
    if collisions:
        diag["collisions"] = len(collisions)
    if not diag["header"]:
        diag["status"] = "bad_header"
    elif (diag.get("invalid") or diag.get("incomplete") or diag.get("duplicate_rows")
          or collisions or result.get("lock_stats_truncated")):
        diag["status"] = "partial"
    else:
        diag["status"] = "ok" if rows else "empty"
    return result


def collect(bus, since):
    result = {
        "gauge": {k: read(SUPPLY / "battery" / k) for k in
                  ("status", "online", "capacity", "charge_counter", "charge_now",
                   "charge_full", "charge_full_design", "batt_read_raw_soc",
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
        "abox": read(ABOX / "runtime_status"),
        "abox_power": abox_power(),
        "mem_sleep": read("/sys/power/mem_sleep"),
        "pm_test": read("/sys/power/pm_test"),
        "stats": {p.name: read(p) for p in STATS.glob("*")},
        "resume": read("/sys/kernel/wakeup_reasons/last_resume_reason"),
        "last_suspend_time": read("/sys/kernel/wakeup_reasons/last_suspend_time"),
        "wakeup_irq": read("/sys/power/pm_wakeup_irq"),
        "usb": usb_status(since),
        "freezer": freezer(),
    }
    try:
        result["upower"] = power(bus)
    except dbus.DBusException as error:
        result["upower_error"] = error.get_dbus_name()

    result.update(suspend_sample())

    # Older Android kernels do not expose all wakeup sources under /sys/class/wakeup.
    # Never read /sys/power/wakeup_count: its read can block until the cable is removed.
    matches = []
    usb_messages = []
    freeze_messages = []
    for line in output("dmesg"):
        match = STAMP.match(line)
        if not match or float(match[1]) < since:
            continue
        if marker := USB_MESSAGE.search(match[2]):
            # Drop the device prefix, gadget name and disable_state_cmd
            # following "cause". Keep the original printk time.
            usb_messages.append(line[:match.start(2)] + marker[0])
        if FREEZE_MESSAGE.search(match[2]):
            freeze_messages.append(line[:180])
        if WAKE_SOURCE.fullmatch(match[2]) or re.search(
            r"PM: (?:suspend|resume|[Ff]reez|Wakeup pending, aborting suspend)|"
            r"[Ff]reezing (?:of tasks|user space|remaining)|"
            r"failed to suspend|\bwq_busy=[01]\b|Abort: |Resume caused by |"
            r"Enter Suspend scenario|early wakeup!", match[2]
        ):
            matches.append(line[:180])
    for section, key, lines, limit in ((result, "pm_log", matches, 12),
                                       (result["freezer"], "kernel", freeze_messages, 12),
                                       (result["usb"], "kernel", usb_messages, 16)):
        section[key] = lines[-limit:]
        if len(lines) > limit:
            section[key + "_truncated"] = len(lines) - limit
    return result


def snapshot(bus, label, since, events=None, *, begin=None, usb=None, reconnect_baseline=None, **context):
    if begin is None:
        begin, usb = observe_input()
    head = {"event": label, "boot_id": read("/proc/sys/kernel/random/boot_id"),
            "clock": begin, "usb_before": usb, **context}
    if events is not None:
        # A long collection can itself be frozen. Flush the observed edge
        # before querying D-Bus, Android, the task table or the kernel log.
        emit({**head, "event": "boundary", "sample": label})
    result = collect(bus, since)
    end_usb = read(USB_ONLINE)
    end = clocks()
    result.update(head, end_clock=end, usb_after=end_usb,
                  uptime_s=round(begin["boottime_ns"] / 1e9, 3),
                  monotonic_s=round(begin["monotonic_ns"] / 1e9, 3),
                  suspended_s=round(max(0, suspended_ns(begin)) / 1e9, 3),
                  suspend_during_ns=suspended_ns(end) - suspended_ns(begin))
    result["mixed"] = (slept(begin, end) or usb not in ("0", "1")
                       or usb != result["online"].get("usb") or usb != end_usb
                       or max(begin["span_ns"], end["span_ns"]) >= 1_000_000)
    if reconnect_baseline is not None:
        # The Samsung log can catch up during collection. The boundary
        # already went to the journal, so preserve the later finding separately.
        _, completed = attachments(result["usb"].get("events"))
        if completed is not None and completed > reconnect_baseline:
            result.update(late_cable_break=True, mixed=True)
    if events is not None:
        result["uevents"] = events
    emit(result)
    return result


def cable_cycle(events):
    detached = complete = False
    for line in events:
        if "id=ID_USB " in line:
            if line.endswith("status=DETACH"):
                detached = True
                complete = False
            elif detached and line.endswith("status=ATTACH_UFP"):
                complete = True
            else:
                detached = complete = False
    return complete


def attachments(events):
    # An ATTACH followed by another DETACH can be queued entirely while
    # asleep. Compare timestamps within the Samsung ring only. Duplicated
    # DETACH lines from CCIC and manager refer to the same attachment.
    if events is None:
        return None, None
    attached = completed = -1
    for line in events:
        if "id=ID_USB " in line and (match := STAMP.match(line)):
            if "status=ATTACH_" in line:
                attached = float(match[1])
            elif line.endswith("status=DETACH"):
                completed = attached
    return attached, completed


class Monitor:
    def __init__(self, bus):
        self.bus = bus
        self.loop = GLib.MainLoop()
        self.start = time.monotonic()
        self.online = "1"
        self.last = clocks()
        self.interval = self.sequence = self.retries = 0
        self.timers = {}
        self.counts = {"kernel": {}, "udev": {}}
        self.login1 = {"status": "unavailable"}
        self.hint = False
        self.offline_seen = False
        self.offline_baseline = None
        self.confirm = self.due = None

    def schedule(self, name, seconds):
        if name in self.timers:
            GLib.source_remove(self.timers[name])
        self.timers[name] = GLib.timeout_add_seconds(seconds, self.timeout, name)

    def cancel(self):
        for source in self.timers.values():
            GLib.source_remove(source)
        self.timers.clear()

    def timeout(self, name):
        self.timers.pop(name)
        self.observe(name)
        return GLib.SOURCE_REMOVE

    def sample(self, label, trigger, point, **context):
        self.sequence += 1
        baseline = self.offline_baseline if self.confirm == "reconnected_settled" else None
        result = snapshot(self.bus, label, self.start, self.counts, begin=point,
                          usb=self.online, seq=self.sequence, interval=self.interval,
                          trigger=trigger, login1=dict(self.login1), reconnect_baseline=baseline, **context)
        if result.get("late_cable_break"):
            self.offline_baseline, _ = attachments(result["usb"]["events"])
        # The sample already reports sleep during collection. Only a later
        # increase should produce a separate resume event.
        self.last = result["end_clock"]
        if result["mixed"]:
            observed = (result["online"].get("usb"), result["usb_after"])
            if self.online == "0" and "1" in observed:
                # The measured offline interval has already ended. If the
                # cable bounces back before verify, start a new interval.
                self.cancel()
                self.online = None
            elif self.online == "1" and "0" in observed:
                # This is a direct sysfs reading. Even if it was too brief
                # to time, it carries more evidence than a delayed signal.
                self.offline_seen = True
                self.hint = True
            # The next check is independent of netlink and UPower delivery.
            self.schedule("verify", 1)
        return result

    def observe(self, trigger, offline_hint=False):
        # The events may already be stale when the process thaws. Only
        # current sysfs can establish a measured unplugged interval.
        if "finish" in self.timers:
            # A ready source can still run after quit() in this iteration.
            # Include late udev records in a fresh confirmation instead.
            GLib.source_remove(self.timers.pop("finish"))
        point, usb = observe_input()
        self.hint |= offline_hint
        if usb not in ("0", "1"):
            self.counts["usb_read_errors"] = self.counts.get("usb_read_errors", 0) + 1
            if trigger in ("settled", "idle", "verify"):
                self.due = trigger
            if self.retries < 3 and "retry" not in self.timers:
                self.schedule("retry", 2)
                self.retries += 1
            return
        resumed = slept(self.last, point)
        self.last = point
        self.retries = 0
        hint, self.hint = self.hint, False
        due, self.due = self.due, None
        verify = trigger == "verify" or due == "verify"
        interrupted = False
        if usb == "0" or self.online == "0":
            # Take the baseline before the slow part of the first snapshot.
            # A single delayed DETACH for an older attachment must not
            # split this interval; require a *new* complete pair.
            latest, completed = attachments(usb_events(self.start).get("events"))
            interrupted = (self.online == "0" and self.offline_baseline is not None
                           and completed is not None and completed > self.offline_baseline)
            if self.online != "0" or interrupted or self.offline_baseline is None:
                self.offline_baseline = latest
        if usb != self.online or interrupted:
            self.cancel()
            self.online = usb
            self.confirm = None
            if usb == "0":
                self.interval += 1
                label = "unplugged"
                self.schedule("settled", 6)
                self.schedule("idle", 75)
            else:
                label = "reconnected"
                self.confirm = "reconnected_settled"
        elif trigger in ("settled", "idle"):
            label = trigger
        elif due in ("settled", "idle"):
            label = due
        elif resumed:
            label = "resume_online" if usb == "1" else "resume_offline"
            if usb == "1" and not self.confirm:
                self.confirm = "online_settled"
        elif trigger == "finish":
            self.cancel()
            self.loop.quit()
            return
        elif usb == "1" and not self.confirm and (
                hint or ((trigger == "guard" or verify) and cable_cycle(usb_events(self.start).get("events", [])))):
            label = "queued_offline"
            self.confirm = "online_settled"
        elif verify and usb == "0":
            label = "verified_offline"
        elif trigger == self.confirm:
            label = trigger
        else:
            # A failed read at a confirmation deadline needs a fresh
            # interval of stable input before ending the measurement.
            if self.confirm and self.confirm not in self.timers:
                self.schedule(self.confirm, 6)
            return
        result = self.sample(label, trigger, point, **({"cable_break": True} if interrupted else {}))
        if self.confirm:
            if label == self.confirm and not result["mixed"]:
                # With no direct offline reading, require Samsung's own
                # detach/attach pair. A suspend alone says nothing about USB.
                if self.interval or self.offline_seen or cable_cycle(result["usb"].get("events", [])):
                    self.timers["finish"] = GLib.idle_add(self.timeout, "finish")
                else:
                    self.confirm = None
            else:
                self.schedule(self.confirm, 6)

    def guard(self):
        # Monotonic timeouts pause in suspend. Recover even if both signal
        # paths go quiet after the idle sample or while still armed.
        self.observe("guard")
        return GLib.SOURCE_CONTINUE

    def changed(self, interface, values, invalidated, path=None):
        if {"OnBattery", "State", "Online"} & (set(values) | set(invalidated)):
            hint = ((interface == UP and bool(values.get("OnBattery")))
                    or (path in (ROOT + "/devices/battery_battery", ROOT + "/devices/DisplayDevice")
                        and values.get("State") == 2)
                    or (path == ROOT + "/devices/line_power_usb" and not values.get("Online", True)))
            self.observe("upower", hint)

    def prepare_for_sleep(self, entering):
        # This is the time the bus signal was dispatched. Binder autosuspend
        # can bypass logind entirely. Never delay sleep or request an inhibitor.
        key = "enter" if entering else "leave"
        self.login1[key] += 1
        self.login1["last_" + key] = clocks()
        if not entering:
            self.observe("login1")
        elif "finish" in self.timers:
            # Keep the late notification for the next confirmation, without
            # doing a synchronous collection when logind is preparing sleep.
            GLib.source_remove(self.timers.pop("finish"))
            self.schedule(self.confirm, 6)

    def uevent(self, fd, condition):
        try:
            packet, _, flags, (_, group) = self.netlink.recvmsg(32768)
        except BlockingIOError:
            return GLib.SOURCE_CONTINUE
        except OSError as error:
            if error.errno == errno.ENOBUFS:
                self.counts["overflow"] = self.counts.get("overflow", 0) + 1
                self.observe("overflow")
                return GLib.SOURCE_CONTINUE
            self.counts["error"] = error.strerror
            self.observe("netlink_error")
            return GLib.SOURCE_REMOVE
        if flags & socket.MSG_TRUNC:
            self.counts["truncated"] = self.counts.get("truncated", 0) + 1
            self.observe("truncated")
        elif record_uevent(self.counts, packet, group):
            event = self.counts["recent"][-1]
            hint = ((event["name"] == "usb" and event.get("online") == "0")
                    or (event["name"] == "battery" and event.get("status") == "Discharging"))
            self.observe(event["source"], hint)
        return GLib.SOURCE_CONTINUE


def monitor(bus):
    session = Monitor(bus)
    try:
        bus.add_signal_receiver(session.prepare_for_sleep, "PrepareForSleep", LOGIN + ".Manager",
                                bus_name=LOGIN, path="/org/freedesktop/login1")
        session.login1 = {"status": "subscribed", "enter": 0, "leave": 0}
    except dbus.DBusException as error:
        session.login1["error"] = error.get_dbus_name()
    bus.add_signal_receiver(session.changed, "PropertiesChanged", PROPS, bus_name=UP, path_keyword="path")
    # Listen independently of UPower: the USB change event itself may be
    # missing even though Samsung reports the new state on the battery.
    netlink = None
    try:
        try:
            netlink = socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, NETLINK_KOBJECT_UEVENT)
            netlink.bind((0, 3))  # kernel and post-udev multicast groups
            netlink.setblocking(False)
            session.netlink = netlink
            GLib.io_add_watch(netlink.fileno(), GLib.PRIORITY_DEFAULT,
                              GLib.IO_IN | GLib.IO_ERR, session.uevent)
        except OSError as error:
            session.counts["error"] = error.strerror
        point, usb = observe_input()
        if usb != "1":
            raise SystemExit("Connect USB before starting the monitor.")
        session.sample("armed", "start", point)
        GLib.timeout_add_seconds(90, session.guard)
        session.loop.run()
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
