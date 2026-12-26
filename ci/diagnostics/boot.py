"""Read an S10e boot over ADB without connecting audio clients or starting HALs."""

from collections import Counter
import errno
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time


ABOX = Path("/sys/devices/platform/18c50000.abox/power")
FIRMWARE = ("calliope_sram.bin", "calliope_dram.bin", "calliope_sram_2.bin",
            "calliope_dram_2.bin", "calliope2.dt")
OVERLAY = Path("/opt/halium-overlay")
GADGET = Path("/sys/kernel/config/usb_gadget/g1")
PTP = "/usr/lib/aarch64-linux-gnu/gstreamer1.0/gstreamer-1.0/gst-ptp-helper"
INIT = ("ueventd", "apexd-bootstrap", "logd", "servicemanager", "hwservicemanager",
        "vndservicemanager", "system_suspend", "charger", "health-hal-2-1-samsung", "sec-thermal-1-0",
        "ut-abox-prime", "vendor.audio-hal", "abox",
        "adbd", "vendor.usb-hal-1-3", "vold", "storaged", "minimedia", "nfc_hal_service")
MASKS = ("vendor/etc/init/init.exynos9820.usb.rc", "vendor/etc/init/init.recovery.exynos9820.rc")
MOUNTS = (*MASKS, "vendor/etc/init/android.hardware.audio.service.rc",
          "system/etc/init/storaged.rc", "system/etc/init/init.disabled.rc")
RUNTIME = f"/run/user/{os.getuid()}"
ENV = {**os.environ, "LC_ALL": "C", "XDG_RUNTIME_DIR": RUNTIME,
       "DBUS_SESSION_BUS_ADDRESS": f"unix:path={RUNTIME}/bus"}
errors = {}


def read(path):
    try:
        return Path(path).read_text(errors="replace").strip()
    except OSError:
        return None


def run(label, *cmd):
    try:
        return subprocess.check_output(cmd, env=ENV, text=True, errors="replace",
                                       stderr=subprocess.DEVNULL, timeout=6).splitlines()
    except (OSError, subprocess.SubprocessError) as error:
        errors[label] = type(error).__name__
        return []


def journal(label, *args, limit=200):
    lines = run(label, "journalctl", "--no-pager", "-b", "-o", "cat", "-n", str(limit), *args)
    if not lines:
        errors.setdefault(label, "no visible journal entries")
        return None
    return lines


def units(user, names):
    scope = "user" if user else "system"
    ctl = ["systemctl", "--no-pager", "--no-ask-password", "--" + scope]
    fields = "Id,LoadState,ActiveState,SubState,Result,MainPID,NRestarts,ExecMainStatus"
    fields += ",ExecMainStartTimestampMonotonic,ActiveEnterTimestampMonotonic"
    if user:
        fields += ",StartLimitIntervalUSec,StartLimitBurst,TimeoutStartUSec,TimeoutStopUSec"
        fields += ",Listen,Triggers,DropInPaths"
    else:
        fields += ",NextElapseUSecMonotonic,LastTriggerUSecMonotonic"
    lines = run(scope, *ctl, "show", "-p", fields, *names)
    result = {}
    for block in "\n".join(lines).split("\n\n"):
        props = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if "Id" in props:
            name = props.pop("Id")
            if not name.startswith("pulseaudio.") and not name.endswith(".timer"):
                props = {k: v for k, v in props.items() if k in
                         ("LoadState", "ActiveState", "SubState", "Result", "NRestarts",
                          "ExecMainStatus", "ExecMainStartTimestampMonotonic")}
            result[name] = props
    failed = run(scope + "_failed", *ctl, "list-units", "--failed", "--no-legend", "--plain")
    result["failed"] = None if scope + "_failed" in errors else [
        line.split()[0] for line in failed if line.strip()]
    return result


def service_processes(parent, props):
    # ro.boottime.* is only set on the first start. The debug PID is in
    # Android's namespace and may be stale while a service is restarting.
    # Use it only to correlate a running process, never to act on a PID.
    selected = {props["init.svc_debug_pid." + name]: name for name in INIT
                if props.get("init.svc." + name) == "running"
                and re.fullmatch(r"[1-9]\d*", props.get("init.svc_debug_pid." + name, ""))}
    if not selected:
        return None
    children = run("android_children", "ps", "--ppid", parent, "-o", "pid=")
    if not children:
        return None
    processes = {}
    for pid in map(str.strip, children):
        if not pid.isdecimal():
            continue
        task = Path("/proc") / pid
        ns = re.search(r"^NSpid:\s+(\d+)\s+(\d+)$", read(task / "status") or "", re.M)
        if not ns or ns[1] != pid or ns[2] not in selected:
            continue
        # /proc/PID/stat: read the parent (4) and start (22) after comm.
        fields = (read(task / "stat") or "").rpartition(") ")[2].split()
        if len(fields) > 19 and fields[1] == parent and fields[19].isdecimal():
            processes[selected[ns[2]]] = {"pid": pid, "android_pid": ns[2], "start_ticks": fields[19]}
    return processes


def boot_reason(cause):
    if not cause or re.fullmatch(
            r"(?:reboot|shutdown|cold|warm|hard|watchdog|kernel_panic|charger|usb|unknown|powerkey|rtc)"
            r"(?:,charger|,usb|,battery|,thermal|,powerkey|,ota|,factory_reset)?", cause):
        return cause
    return "other"


def boot_reasons(lines):
    # This property spans up to four lines in a single getprop listing.
    # Preserve Android's order across wall-clock corrections. Exclude free
    # text such as panic details, and never search adjacent properties.
    prefix = "[persist.sys.boot.reason.history]: ["
    start = next((i for i, line in enumerate(lines) if line.startswith(prefix)), None)
    if start is None:
        return None
    value = lines[start][len(prefix):]
    for line in lines[start + 1:start + 5]:
        if value.endswith("]") or re.match(r"^\[[\w.-]+\]: \[", line):
            break
        value += "\n" + line
    if not value.endswith("]") or len(value) > 513:
        return None
    entries = []
    for line in value[:-1].splitlines()[:4]:
        cause, _, stamp = line.rpartition(",")
        if not cause or not re.fullmatch(r"[0-9]{1,12}", stamp):
            continue
        entries.append({"reason": boot_reason(cause), "realtime_s": int(stamp)})
    return entries


def android():
    props = {}
    lines = run("getprop", "getprop")
    for line in lines:
        match = re.fullmatch(r"\[([^]]+)\]: \[(.*)\]", line)
        if match:
            props[match[1]] = match[2]
    if not props.get("ro.build.version.sdk"):
        errors.setdefault("getprop", "no Android SDK property")
    # Do not dump unrelated properties (including device identifiers).
    result = {k: props.get(k) for k in ("ro.vendor.build.version.incremental",
              "ro.build.version.sdk", "ro.boot.mode", "ro.bootmode", "ro.boot.bootreason",
              "hwservicemanager.ready", "apexd.status", "ro.vndk.version",
              "sys.boot.reason", "sys.bootstat.first_boot_completed", "sys.boot_from_charger_mode",
              "ro.persistent_properties.ready",
              "ro.enable_boot_charger_mode", "ro.product.charger.unplugged_shutdown_time",
              "ro.charger.no_ui", "ro.charger.enable_suspend", "ro.charger.disable_init_blank",
              "sys.boot_completed", "vendor.ut.abox.prime",
              "service.adb.root", "sys.usb.config", "sys.usb.configfs", "persist.sys.usb.config")}
    for key in ("sys.boot.reason", "ro.boot.bootreason"):
        result[key] = boot_reason(result[key])
    result["boot_history"] = boot_reasons(lines)
    result["services"] = {name: {"state": props.get("init.svc." + name),
                                 "started_ns": props.get("ro.boottime." + name)} for name in INIT}
    result["restarting"] = [k[9:] for k, v in props.items()
                            if k.startswith("init.svc.") and v == "restarting"]
    # Inspect the Android init mount namespace, not just Ubuntu's /android.
    for pid in run("init", "pgrep", "-x", "init"):
        task = Path("/proc") / pid
        if not re.search(r"^NSpid:\s+\d+\s+1$", read(task / "status") or "", re.M):
            continue
        if not re.search(r":/lxc\.payload\.android(?:/|$)", read(task / "cgroup") or "", re.M):
            continue
        result["ticks_per_second"] = os.sysconf("SC_CLK_TCK")
        result["processes"] = service_processes(pid, props)
        info = read(task / "mountinfo")
        mounts = {f[4]: f for line in (info or "").splitlines()
                  if len(f := line.split()) >= 10 and "-" in f[6:]}
        if "/sys" not in mounts:
            errors["android_mounts"] = "missing or incomplete init mountinfo"
            break
        failures = {}
        for name in MOUNTS:
            target = mounts.get("/" + name)
            if not target:
                failures[name] = "no bind mount"
            elif target[3] != str(OVERLAY / name):
                failures[name] = "unexpected mount root"
        result["binds"] = {name: name not in failures for name in MOUNTS}
        result["bind_failures"] = failures
        result["sys_mount"] = mounts["/sys"][5]
        # Multiple tmpfs and bind mounts can cover the same directory.
        # This reports mount roots only; it cannot prove the config is usable.
        result["linkerconfig_roots"] = [f[3] for line in info.splitlines()
                                         if len(f := line.split()) >= 10 and f[4] == "/linkerconfig"
                                         and f[3] in ("/", "/bootstrap", "/default")]
        result["merged_hw"] = "halium-overlay-hw" in mounts.get("/system/lib64/hw", [])
        break
    else:
        errors["android_mounts"] = "Android init not visible"
    return result


def irq_total(line):
    # Count the per-CPU columns only. The GIC identifier also contains numbers.
    match = re.match(r"^\s*\d+:\s*((?:\d+\s+)+)\S+.*\babox-gic\b", line)
    return sum(map(int, match[1].split())) if match else None


CORE = r"calliope_(?:sram|dram)(?:_2)?\.bin"
CALLIOPE = re.compile(
    r"abox_enable|abox_disable|wakeup from WFI|Failed to download firmware|"
    r"Invalid calliope state: -?[0-9]+|Calliope is not compatible with the driver|"
    r"Calliope is ready to sing \(version:[a-zA-Z0-9_.-]{4}\)|"
    rf"abox_core_download_firmware: download {CORE}|{CORE} isn't loaded yet|"
    rf"Direct firmware load for {CORE} failed with error -?[0-9]+|"
    r"new extra firmware calliope2\.dt|calliope2\.dt is loaded|component register failed:-?[0-9]+")


def calliope_marker(line):
    # Older standalone releases logged raw kernel messages. Apply the same
    # restrictions as the new root filter, including for mixer control names.
    prefix = re.match(r"\[ *[0-9]+\.[0-9]+\] samsung-abox(?: 18c50000\.abox|-core 18c55000\.abox-core): ", line)
    if not prefix:
        return None
    msg = line[prefix.end():]
    if CALLIOPE.fullmatch(msg):
        return line[:180]
    if re.match(r"Calliope is ready to sing(?: |$)", msg):
        return prefix[0] + "Calliope is ready to sing"
    if failed := re.fullmatch(r"(abox_register_(?:void_component|component_work_func|component)): .+"
                              r" (register fail(?:ed \(-?[0-9]+\))?)", msg):
        return prefix[0] + failed[1] + ": control " + failed[2]
    return None


def suspend_field(snapshot, key, value):
    if snapshot.setdefault(key, value) != value:
        snapshot["suspend_conflict"] = True


def finish_snapshot(snapshot, uptime, count):
    if "uptime" not in snapshot:
        snapshot.update(complete=False, header_missing=True, tasks_complete=False)
    elif snapshot.get("format") != 3:
        snapshot["complete"] = uptime is None
    elif uptime != snapshot["uptime"]:
        snapshot.update(complete=False, footer_mismatch=True, tasks_complete=False)
    else:
        blocked = snapshot["blocked"] or []
        lost = int(count) != len(blocked) or any("start_ticks" not in t for t in blocked)
        if lost:
            snapshot.update(tasks_complete=False, blocked_incomplete=True)
        for prefix, limit in (("suspend", 16), ("hal", 48)):
            status = snapshot.get(prefix + "_log")
            seen = len(snapshot.get(prefix + "_events", ()))
            expected = snapshot.get(prefix + "_event_count", 0)
            if (seen != expected or seen > limit or (status in ("read", "truncated")) != bool(seen)
                    or (status == "truncated" and seen < (4 if prefix == "suspend" else limit))):
                snapshot[prefix + "_log_incomplete"] = True
                lost = True
        required = ("dmesg", "task_scan", "properties", "suspend_fds", "suspend_log", "hal_log", "end_uptime")
        snapshot["complete"] = (not lost and all(k in snapshot for k in required)
                                and float(snapshot["end_uptime"][:-1]) >= float(uptime[:-1]))


def check_suspend_scan(snapshot):
    """Keep individual readings, but mark which can be associated with one leader."""
    fds = snapshot.get("suspend_fds", "")
    if snapshot.get("format") != 3 and "=no" in fds:
        # Older collectors skipped failed readlinks and compared literal
        # paths. A missing match, even among visible FDs, is inconclusive.
        snapshot["suspend_fd_unverified"] = True
    scan = snapshot.get("suspend_scan")
    threads = snapshot.get("suspend_threads", {})
    if snapshot.pop("suspend_conflict", False):
        snapshot["suspend_scan"] = {"status": "inconsistent"}
    elif not scan:
        if snapshot.get("format") == 3:
            status = fds.split(": ")[1] if fds.startswith("SystemSuspend: ") and not threads else "incomplete"
            snapshot["suspend_scan"] = {"status": status}
    elif scan["status"] == "matched":
        pid = scan["pid"]
        leader = threads.get(pid, {})
        fd_ticks = snapshot.get("suspend_fd_start_ticks")
        views = snapshot.get("suspend_pm_view", {})
        # A miss is definitive only after both paths and every descriptor
        # were visible. A positive match can survive an unrelated failure.
        bad_miss = any(f" {key}=no" in fds and (snapshot.get("suspend_fd_errors")
                       or snapshot.get("suspend_fd_repeat") == "different"
                       or " visible_fds=0 " in fds or views.get(key) == "unknown")
                       for key in ("state", "wakeup_count"))
        ns_pids = {t["ns_pid"] for t in threads.values() if "ns_pid" in t}
        ns_tids = [t["ns_tid"] for t in threads.values() if "ns_tid" in t]
        if ((fds and not fds.startswith("SystemSuspend pid=" + pid + " "))
                or bad_miss or fd_ticks not in (None, scan["start_ticks"])
                or (" visible_fds=0 " in fds and "=yes" in fds)
                or leader.get("start_ticks") not in (None, scan["start_ticks"])
                or any(t["pid"] != pid for t in threads.values())
                or len(ns_pids) > 1 or len(ns_tids) != len(set(ns_tids))
                or any((tid == pid) != (t["ns_pid"] == t["ns_tid"])
                       for tid, t in threads.items() if "ns_pid" in t)):
            scan["status"] = "inconsistent"
        elif (not snapshot.get("complete") or not leader.get("start_ticks") or not fds
              or "suspend_fd_errors" not in snapshot or "logd_same_pidns" not in snapshot
              or (snapshot.get("format") == 3 and (not fd_ticks or not views or "suspend_fd_repeat" not in snapshot
                  or snapshot.get("suspend_tasks_inspected") != len(threads)))):
            scan["status"] = "incomplete"
    if snapshot.get("suspend_scan", {}).get("status") != "matched" and "logd_same_pidns" in snapshot:
        snapshot["logd_same_pidns"] = "unknown"


def early_audio(lines):
    snapshots = []
    current = None
    for line in lines:
        if current is None and line.startswith(("SystemSuspend ", "SystemSuspend:", "S10e blocked task scan:",
                                                "S10e audio snapshot: end_uptime=", "Blocked: audio.service ",
                                                "Blocked: pulseaudio ", "Blocked: main_abox ", "Blocked: kworker/",
                                                "Blocked: abox", "Blocked: ut-abox-prime")):
            # journalctl can start in the middle of a collection.
            current = {"blocked": None, "complete": False, "header_missing": True, "tasks_complete": False}
            snapshots.append(current)
        if m := re.fullmatch(r"S10e audio snapshot: uptime=(\d+(?:\.\d+)?s)(?: format=(\d+))?", line):
            current = {"uptime": m[1], "blocked": None}
            if m[2] in ("2", "3"):
                current.update(format=int(m[2]), complete=False, tasks_complete=False)
            snapshots.append(current)
        elif line.startswith("ABOX runtime PM:"):
            if current is None or "runtime" in current:  # Older snapshots lack the uptime header.
                current = {"blocked": None}
                snapshots.append(current)
            current["runtime"] = line.partition(": ")[2]
        elif current is None:
            continue
        elif m := re.fullmatch(r"S10e RTC cleared: ([01])", line):
            current["rtc_cleared"] = m[1] == "1"
        elif m := re.fullmatch(r"S10e dmesg: (read|empty|incomplete|unavailable)", line):
            current["dmesg"] = m[1]
        elif m := re.fullmatch(r"S10e dmesg first: (\d+\.\d+)", line):
            current["dmesg_first"] = m[1]
        elif m := re.fullmatch(r"ABOX init action: (\d+\.\d+) (boot|active|stopped)", line):
            current.setdefault("prime_actions", []).append({"time_s": m[1], "action": m[2]})
        elif line == "ABOX init: truncated":
            current["init_truncated"] = True
        elif line == "SystemSuspend init: truncated":
            current["suspend_init_truncated"] = True
        elif m := re.fullmatch(r"S10e blocked task scan: (complete|cmdline_unavailable|unavailable)", line):
            if current.get("format") == 3:
                current["task_scan"] = m[1]
            if m[1] == "complete" and "uptime" in current:
                current.update(tasks_complete=True, blocked=current["blocked"] or [])
            elif m[1] == "cmdline_unavailable":
                current.update(tasks_complete=False, helper_cmdline_unavailable=True)
        elif m := re.fullmatch(r"ABOX properties: (unavailable|partial|read)", line):
            if current.get("format") == 3:
                current["properties"] = m[1]
            if m[1] != "read":
                current["properties_" + m[1]] = True
        elif m := re.fullmatch(r"Audio module: (\d+) (/[\w@./-]+\.so)", line):
            entry = current.setdefault("hal_maps", {}).setdefault(m[1], {"status": None, "modules": []})
            entry["modules"].append(m[2])
        elif m := re.fullmatch(r"Audio maps: (\d+) (read|unavailable)", line):
            entry = current.setdefault("hal_maps", {}).setdefault(m[1], {"modules": []})
            entry["status"] = m[2]
        elif m := re.fullmatch(r"Audio event: (-?\d+\.\d+) (\d+) (\d+) ([a-z_]+)", line):
            current.setdefault("hal_events", []).append({
                "time_s": m[1], "pid": m[2], "tid": m[3], "event": m[4]})
        elif m := re.fullmatch(r"(Audio|SystemSuspend) log: (read|truncated|no_matches|unavailable)"
                               r"(?: events=(\d{1,2}))?", line):
            prefix = "hal" if m[1] == "Audio" else "suspend"
            suspend_field(current, prefix + "_log", m[2])
            if m[3] and current.get("format") == 3:
                suspend_field(current, prefix + "_event_count", int(m[3]))
        elif m := re.fullmatch(r"SystemSuspend event: (-?\d+\.\d+) (\d+) (\d+) "
                               r"(wakeup_count_open_failed|state_open_failed|autosuspend_enabled|"
                               r"autosuspend_already_started)(?: errno=(2|13))?", line):
            event = {"time_s": m[1], "pid": m[2], "tid": m[3], "event": m[4]}
            if m[5] and m[4].endswith("_open_failed"):
                event["errno"] = int(m[5])
            current.setdefault("suspend_events", []).append(event)
        elif m := re.fullmatch(r"S10e audio snapshot: end_uptime=(\d+\.\d+s)", line):
            current["end_uptime"] = m[1]
        elif m := re.fullmatch(r"S10e audio snapshot: complete(?: uptime=(\d+(?:\.\d+)?s) blocked=(\d+))?", line):
            finish_snapshot(current, m[1], m[2])
            current = None
        elif line.startswith(("ABOX power policy: ", "ABOX first resume result: ")):
            key, _, value = line.partition(": ")
            current[key] = value
        elif m := re.fullmatch(r"(ut-abox-prime|vendor\.audio-hal|abox): (\w*) started_ns=(\d*)", line):
            current.setdefault("services", {})[m[1]] = {"state": m[2] or None, "started_ns": m[3] or None}
        elif m := re.match(r"^\[\s*[\d.]+\] init: (?:starting service|Service) "
                           r"'(?:ut-abox-prime|vendor\.audio-hal|abox|system_suspend|(?:hw|vnd)?servicemanager)'"
                           r"(?:\.\.\.| \(pid \d+\) (?:received signal|exited with status) \d+)", line):
            # The init and kernel filters overlap for lines containing "abox".
            if m[0][:160] not in current.setdefault("init", []):
                current["init"].append(m[0][:160])
        elif marker := calliope_marker(line):
            # Keep the original monotonic stamps. A successful runtime PM
            # request does not prove that the DSP loaded firmware or started.
            current.setdefault("calliope", []).append(marker)
        elif (irq := irq_total(line)) is not None:
            current["irq"] = irq
        elif m := re.fullmatch(r"(SystemSuspend(?: pid=[1-9]\d* visible_fds=\d+ state=(?:yes|no|unknown)"
                               r" wakeup_count=(?:yes|no|unknown)|: (?:unavailable|not_found|ambiguous)))"
                               r"(?: start_ticks=(\d+|unknown))?", line):
            if m[2]:
                suspend_field(current, "suspend_fd_start_ticks", m[2] if m[2].isdecimal() else None)
            if current.setdefault("suspend_fds", m[1]) != m[1]:
                current["suspend_fds"] = "SystemSuspend: ambiguous"
        elif m := re.fullmatch(r"SystemSuspend fd errors: (\d+)(?: repeat=(same|different))?", line):
            suspend_field(current, "suspend_fd_errors", int(m[1]))
            if m[2]:
                suspend_field(current, "suspend_fd_repeat", m[2])
        elif m := re.fullmatch(r"SystemSuspend PM view: state=(same|different|unknown) "
                               r"wakeup_count=(same|different|unknown)", line):
            suspend_field(current, "suspend_pm_view", {"state": m[1], "wakeup_count": m[2]})
        elif m := re.fullmatch(r"SystemSuspend tasks inspected: (\d+)", line):
            suspend_field(current, "suspend_tasks_inspected", int(m[1]))
        elif m := re.fullmatch(r"SystemSuspend logd pidns: (yes|no|unknown)", line):
            suspend_field(current, "logd_same_pidns", m[1])
        elif m := re.fullmatch(r"SystemSuspend scan: matched pid=([1-9]\d*) start_ticks=(\d+)", line):
            suspend_field(current, "suspend_scan", {"status": "matched", "pid": m[1], "start_ticks": m[2]})
        elif m := re.fullmatch(r"SystemSuspend scan: (unavailable|changed)", line):
            suspend_field(current, "suspend_scan", {"status": m[1]})
        elif m := re.fullmatch(r"SystemSuspend task=([1-9]\d*)/([1-9]\d*) start_ticks=(\d+|unknown) stack=([\w,]+)"
                               r"(?: ns_pid=([1-9]\d*) ns_tid=([1-9]\d*))?", line):
            task = {"pid": m[1], "start_ticks": m[3] if m[3].isdecimal() else None,
                    "stack": m[4].split(",") if m[4] != "unavailable" else None}
            if m[5]:
                task.update(ns_pid=m[5], ns_tid=m[6])
            if current.setdefault("suspend_threads", {}).setdefault(m[2], task) != task:
                current["suspend_conflict"] = True
        elif m := re.fullmatch(r"Suspend stats: (success|fail|failed_freeze)=(\d+)", line):
            current.setdefault("suspend_stats", {})[m[1]] = int(m[2])
        elif re.fullmatch(r"\[\s*[\d.]+\] active wakeup source: [\w.:-]+", line):
            current.setdefault("active_sources", []).append(line[:160])
        elif line.startswith("Blocked: "):
            if current["blocked"] is None:
                current["blocked"] = []
            current["blocked"].append({"task": line[9:], "stack": []})
        elif current["blocked"] and (m := re.fullmatch(r"ABOX helper PID: (\d+)", line)):
            current["blocked"][-1]["helper_pid"] = m[1]
        elif current["blocked"] and (m := re.fullmatch(r"Blocked details: start_ticks=(\d+|unknown) stack=([\w,]+)", line)):
            current["blocked"][-1].update(start_ticks=m[1] if m[1].isdecimal() else None,
                                          stack=m[2].split(",") if m[2] != "unavailable" else None)
        elif current["blocked"] and line.startswith("Wait channel:"):
            current["blocked"][-1]["wchan"] = line.partition(":")[2].strip() or None
        elif current["blocked"] and (m := re.match(r"^\[<[0-9a-f]+>\] (\w+)\+", line)):
            if current["blocked"][-1]["stack"] is not None:
                current["blocked"][-1]["stack"].append(m[1])
    for snapshot in snapshots:
        check_suspend_scan(snapshot)
        # logcat converts wall time to a monotonic stamp using the current
        # offset. Keep the event even when the clocks have clearly shifted.
        end = float(snapshot["end_uptime"][:-1]) + 0.01 if "end_uptime" in snapshot else float("inf")
        if any(not 0 <= float(e["time_s"]) <= end for key in ("hal_events", "suspend_events")
               for e in snapshot.get(key, ())):
            snapshot["logcat_time_out_of_range"] = True
    return snapshots


def blocked_tasks(lines):
    blocked = []
    rows = [fields for line in lines if len(fields := line.split(maxsplit=4)) == 5
            and all(value.isdecimal() for value in fields[:3])]
    leaders = {pid: name for pid, tid, _, _, name in rows if pid == tid}
    services = ("audio.service", "pulseaudio", "main_abox")
    shells = ("sh", "mksh")
    children = ("grep", "setprop", "sleep", "toybox", "toolbox")
    for pid, tid, parent, state, name in rows:
        if not state.startswith("D"):
            continue
        if leaders.get(pid) in services:
            name = leaders[pid]
        elif name in shells or (name in children and leaders.get(parent) in shells):
            # The shell may be waiting for a blocked child. Never print argv.
            owner = pid if name in shells else parent
            cmd = read(f"/proc/{owner}/cmdline")
            if not cmd:
                errors["helper_cmdline"] = "cannot identify every blocked shell or child"
                continue
            if ("cd /sys/devices/platform/18c50000.abox/power " not in cmd
                    or "setprop vendor.ut.abox.prime requesting" not in cmd):
                continue
            name = "ut-abox-prime" + (":" + name if owner != pid else "")
        elif not name.startswith(("kworker/", "abox")):
            continue
        blocked.append([pid, tid, state, name])
    return blocked if blocked or (rows and "helper_cmdline" not in errors) else None


def droid_messages():
    # Keep PulseAudio messages separate from service manager state. A missing
    # candidate XML is normal when the next search path contains the policy.
    limit = 512
    lines = run("pulse_messages", "journalctl", "--no-pager", "-b", "--user-unit=pulseaudio.service",
                "SYSLOG_IDENTIFIER=pulseaudio", "-o", "json", "--output-fields=MESSAGE", "-n", str(limit))
    if not lines:
        return None
    patterns = {
        "config_failed": r"Failed to parse any configuration\.",
        "profile_failed": r"Failed to find a working profile\.",
        "hw_open_failed": r"Failed to open audio hw device : [^\n]+ \(-?\d+\)\.",
        "output_open_failed": r"Failed to open output stream(?:\.|: -?\d+)",
        "input_open_failed": r"Failed to open input stream\.|Could not open input stream and no suggested "
                             r"changes received, bailing out\.",
        "input_retry": r"Could not open input stream, trying with defaults\.",
        "output_patch_failed": r'Failed to create output audio patch "[^"\n]*"->"[^"\n]*" \(-?\d+\)|'
                               r"Failed to update output stream audio patch \(-?\d+\)",
        "input_patch_failed": r'Failed to create input audio patch "[^"\n]*"<-"[^"\n]*" \(-?\d+\)',
        "input_route_failed": r"input_stream_set_route\([^\n)]+\) failed",
        "speaker_patch": r'Created output audio patch "primary-out"->"Speaker"',
        "builtin_patch": r'Created input audio patch "primary-in"<-"Built-In Mic"',
        "back_patch": r'Created input audio patch "primary-in"<-"Built-In Back Mic"',
        "headset_patch": r'Created input audio patch "primary-in"<-"Wired Headset Mic"',
    }
    events = Counter()
    invalid = 0
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        if not isinstance(row, dict) or not isinstance(row.get("MESSAGE"), str):
            invalid += 1
            continue
        for key, pattern in patterns.items():
            if re.fullmatch(pattern, row["MESSAGE"]):
                events[key] += 1
                break
    return {"entries": len(lines), "at_limit": len(lines) == limit, "invalid": invalid, "events": events}


def audio(pid):
    result = {k: read(ABOX / k) for k in ("runtime_status", "control", "autosuspend_delay_ms",
                                           "runtime_active_time", "runtime_suspended_time")}
    result["irq"] = next((irq for line in (read("/proc/interrupts") or "").splitlines()
                          if (irq := irq_total(line)) is not None), None)
    try:
        result["primary"] = os.path.realpath("/system/lib64/hw/audio.primary.exynos9820.so", strict=True)
    except OSError:
        result["primary"] = None
    result["firmware_bytes"] = {}
    for name in FIRMWARE:
        try:
            result["firmware_bytes"][name] = (Path("/vendor/firmware") / name).stat().st_size
        except OSError:
            result["firmware_bytes"][name] = None
    maps = read(f"/proc/{pid}/maps") if pid and pid.isdecimal() and int(pid) else None
    if maps:
        result["pulse_modules"] = sorted(set(re.findall(
            r"/((?:audio\.(?:primary|hidl_compat)|libaudiohal|module-droid)[\w.@-]*\.so)$", maps, re.M)))
    tasks = run("ps", "ps", "-eLo", "pid=,tid=,ppid=,stat=,comm=")
    result["blocked_now"] = blocked_tasks(tasks) if tasks else None
    early = journal("snapshots", "-u", "beyond0lte-audio.service", limit=1600)
    result["early"] = early_audio(early) if early else None
    pulse = journal("pulse", "--user-unit=pulseaudio.service", "--user-unit=pulseaudio.socket",
                    "-g", r"^(Starting |Started )?pulseaudio\.(service|socket)", limit=20000)
    result["pulse_log"] = None if not pulse else {key: sum(text in line for line in pulse) for key, text in (
        ("starts", "Starting pulseaudio.service"), ("ready", "Started pulseaudio.service"),
        ("timeouts", "start operation timed out"), ("service_limit", "result 'start-limit-hit'"),
        ("socket_limit", "result 'unit-start-limit-hit'"))}
    result["droid_log"] = droid_messages()
    return result


def metadata(path, *attributes):
    try:
        st = os.lstat(path)
    except OSError as error:
        return {"error": error.strerror}
    result = {"mode": stat.filemode(st.st_mode), "uid": st.st_uid, "gid": st.st_gid}
    for key in attributes:
        try:
            result[key] = os.getxattr(path, key, follow_symlinks=False).hex()
        except OSError as error:
            result[key] = None if error.errno == errno.ENODATA else error.strerror
    return result


def usb():
    config = read("/etc/default/adbd")
    result = {"socket": metadata("/dev/socket/adbd"), "udc": read(GADGET / "UDC"),
              "secure_config": re.findall(r"^ADBD_SECURE=(\d+)$", config, re.M) if config else None}
    result["functions"] = sorted(p.name for p in (GADGET / "configs/c.1").glob("*") if p.is_symlink())
    result["masks"] = {}
    for name in MASKS:
        rc = read("/" + name)
        result["masks"][name] = None if not rc else not re.search(r"^[ \t]*[^#\s]", rc, re.M)
    return result


def current_messages(lines):
    # Charger replays up to 32 KiB of a previous boot. Ignore it for both
    # service crashes and boot decisions, including a ring starting mid-replay.
    current = []
    replay = False
    for line in lines:
        if "LAST KMSG" in line and re.fullmatch(r"\[\s*[\d.]+\] charger: \*+ (?:END )?LAST KMSG \*+\s*", line):
            if not replay and "END LAST KMSG" in line:
                current.clear()
            replay = "END LAST KMSG" not in line
        elif not replay:
            current.append(line)
    return current


def health_marker(text):
    # The same diagnostic may reach logd or the kernel log. Never copy
    # unfiltered logcat messages into the boot report.
    for marker in ("Waited for hwservicemanager.ready for a second",
                   "Waited for hwservicemanager, but got nullptr", "Opening '/dev/hwbinder' failed",
                   "Mmapping /dev/hwbinder failed", 'Failed to set "hwservicemanager.ready"',
                   'CANNOT LINK EXECUTABLE "/system/bin/charger"',
                   'CANNOT LINK EXECUTABLE "/vendor/bin/hw/android.hardware.health@2.1-service-samsung"',
                   "sehGetHealthInfo_2_1() on the health HAL implementation failed",
                   "Cannot call getHealthInfo_2_1:",
                   "getHealthInfo_2_1() on the health HAL implementation failed",
                   "update() on the health HAL implementation failed"):
        if marker in text:
            return marker
    if re.search(r"(?:Waited one second for|Waiting one second for|getService: Trying again for) "
                  r"android\.hardware\.health@2\.1::IHealth/default\b", text):
        return "waiting for IHealth 2.1/default"
    if text.endswith("ISehThermal::getService() fail"):
        return "ISehThermal lookup failed"
    if "vendor.samsung.hardware.thermal@1.0::ISehThermal/default is not registered," in text:
        return "ISehThermal unregistered"
    return None


def charger_logcat():
    lines = run("charger_logcat", "/system/bin/logcat", "-d", "-b", "main", "-b", "system",
                "-t", "512", "-v", "brief", "HidlServiceManagement:V", "hwservicemanager:I",
                "hw-ProcessState:W", "charger:I", "healthd:I", "linker:E",
                "android.hardware.health@2.1-service-samsung:E", "*:S")
    if not lines:
        return None
    return Counter(marker for line in lines if (marker := health_marker(line)))


def charger_events(lines):
    # Keep only the first timestamp for each known event in this boot.
    events = {}
    for line in lines:
        match = re.match(r"^\[\s*(\d+\.\d+)\] (initrd|sec_bat_is_lpm_check|init|charger|healthd|"
                          r"HealthLoop|hwservicemanager|HidlServiceManagement|hw-ProcessState|linker|"
                          r"android\.hardware\.health@2\.1-service-samsung): (.*)", line)
        if not match:
            continue
        stamp, source, text = match.groups()
        if source in ("initrd", "sec_bat_is_lpm_check"):
            if re.fullmatch(r"Low power charging mode: [01]|Android system image API level is \d+|"
                            r"Android 8\+ device detected! Charging is to be handled by rootfs, continue boot normally|"
                            r"boot mode: (?:halium|android)", text):
                events.setdefault(source + ": " + text, stamp)
            continue
        if marker := health_marker(text):
            events.setdefault(marker, stamp)
        if source == "init":
            event = re.match(r"processing action \((?:charger|late-init)\)|"
                             r"starting service '(?:apexd-bootstrap|hwservicemanager|charger|health-hal-2-1-samsung|"
                             r"sec-thermal-1-0)'",
                             text)
            if event:
                events.setdefault(event[0], stamp)
            continue
        if source not in ("charger", "healthd", "HealthLoop"):
            continue
        if source == "charger" and (event := re.fullmatch(r"\[\d+\] (shutting down|rebooting)", text)):
            events.setdefault(event[1], stamp)
        for marker in ("STARTING CHARGER MODE", "Charger uses health HAL service.",
                       "Charger uses system defaults.", "wait for battery capacity ready",
                       "Initialization failed, exiting", "Main loop terminated, exiting", "uevent_open_socket failed",
                       "wakealarm_init: timerfd_create failed", "register for uevent events failed",
                       "BatteryCapacityPath not found", "BatteryStatusPath not found",
                       "No battery devices found", "animation missing or unknown battery status",
                       "Could not open animation description", "Could not parse animation description",
                       "battery_scale image has unexpected frame count", "Cannot load built in battery_fail image",
                       "Could not load percent font", "Cannot load battery_scale image", "cannot open fb0",
                       "failed to get fb0 info", "failed to mmap framebuffer", "ioctl(): blank",
                       "gr_init: Only 4-byte pixel formats supported", "gr_init: gr_draw becomes nullptr after gr_flip",
                       "gr_init failed", "drawing percent", "leave screen off", "Charging, level unknown",
                       "device unplugged: shutting down", "device plugged in: shutdown cancelled",
                       "ignore power-button press, battery level less than minimum", "booting from charger mode"):
            if marker in text:
                events.setdefault(marker, stamp)
    return events


def charger(lines):
    def arguments(path):
        text = read(path)
        if text is None:
            return None
        # Match complete arguments only. A quoted value can contain words
        # that look like boot parameters. Never follow android_dt_dir.
        selected = (r'(?:androidboot\.(?:mode|bootreason|android_dt_dir)|systemd\.unit)'
                    r'[ \t]*=[ \t]*("?)([\w/.,:+-]{1,128})\1')
        if path == "/proc/cmdline":
            selected += r'|halium_no_avoid_android_mode|charging_mode=(?:0x[0-9a-fA-F]+|\d+)'
            if text.count('"') % 2 or "'" in text or "\\" in text:
                return None
            tokens = re.findall(r'(?:[^\s"]|"[^"]*")+', text)
        else:
            tokens = [line.strip() for line in text.splitlines()]
        result = []
        for token in tokens:
            if not (match := re.fullmatch(selected, token)):
                continue
            if token.startswith("androidboot.bootreason"):
                token = token[:match.start(2)] + boot_reason(match[2]) + token[match.end(2):]
            result.append(token)
        return result

    dt = Path("/proc/device-tree/firmware/android")
    android_dt = {k: v.rstrip("\0") if (v := read(dt / k)) is not None else None
                  for k in ("compatible", "mode", "bootreason")}
    android_dt["bootreason"] = boot_reason(android_dt["bootreason"])
    default = run("default_target", "systemctl", "get-default")
    supply = Path("/sys/class/power_supply")
    return {
        "default_target": default[0] if default else None,
        "cmdline": arguments("/proc/cmdline"),
        "bootconfig": arguments("/proc/bootconfig"),
        "default_android_dt": android_dt,
        "rtc": {k: read(Path("/sys/class/rtc/rtc0") / k) for k in ("name", "hctosys", "since_epoch")},
        "timekeeper_offset": metadata("/data/time/timekeep"),
        "property_socket": metadata("/dev/socket/property_service"),
        "battery": {k: read(supply / "battery" / k) for k in
                    ("status", "health", "capacity", "charge_counter", "charge_now", "charge_full",
                     "charge_full_design", "voltage_now", "temp", "online", "batt_lp_charging",
                     "charging_type", "charge_type", "hv_charger_status")},
        "online": {k: read(supply / k / "online") for k in ("usb", "ac", "wireless")},
        "kernel": charger_events(lines) if lines else None,
    }


def boot():
    errors.clear()
    mono = time.monotonic()
    now = time.clock_gettime(time.CLOCK_BOOTTIME)
    report = {"boot_id": read("/proc/sys/kernel/random/boot_id"), "kernel": os.uname().release,
              "monotonic_s": round(mono, 3), "uptime_s": round(now, 3), "android": android()}
    report["system"] = units(False, ["charger.target", "graphical.target",
                                     "lxc-android-config.service", "mount-halium-overlay.service",
                                     "timekeeper.service", "systemd-timesyncd.service", "systemd-pstore.service",
                                    "systemd-tmpfiles-setup.service",
                                    "repowerd.service", "upower.service", "beyond0lte-audio.timer",
                                    "beyond0lte-audio.service", "usb-moded.service",
                                    "adbd-prepare.service", "adbd.socket", "adbd.service"])
    report["user"] = units(True, ["pulseaudio.service", "pulseaudio.socket", "media-hub.service",
                                  "audiosystem-passthrough-af.service", "adbd-approver.service",
                                  "mtp-server-usb-moded-watcher.service", "mtp-server.service"])
    report["audio"] = audio(report["user"].get("pulseaudio.service", {}).get("MainPID"))
    report["usb"] = usb()
    paths = ("/var", "/var/lib", "/etc/default/locale", "/etc/locale.conf",
             "/usr/lib/udev/rules.d/72-beyond0lte-power.rules")
    files = {path: metadata(path) for path in paths}
    for path in ("/usr/bin/ping", PTP):
        files[path] = metadata(path, "security.capability")
    files["/var/log/journal"] = metadata("/var/log/journal", "system.posix_acl_access",
                                         "system.posix_acl_default")
    report["files"] = files
    rules = (read("/usr/lib/tmpfiles.d/debian.conf") or "").splitlines()
    report["locale_rule"] = next((line for line in rules if re.match(
        r"^L\+?\s+/etc/default/locale\s", line)), None)
    tmpfiles = journal("tmpfiles", "-u", "systemd-tmpfiles-setup.service")
    report["readonly_errors"] = None if not tmpfiles else [
        line for line in tmpfiles if "Read-only file system" in line]
    overlay = journal("overlay", "-u", "mount-halium-overlay.service")
    report["overlay_warnings"] = None if not overlay else [
        line[:240] for line in overlay if line.startswith(("WARNING:", "No Halium overlay"))]
    # udev can update the battery's database even if the corresponding
    # write to another supply's uevent file failed.
    udev = journal("udev", "-u", "systemd-udevd.service", limit=600)
    report["power_relay_errors"] = None if not udev else [
        line[:240] for line in udev if "72-beyond0lte-power.rules:" in line and "Failed to write ATTR" in line]
    # The kernel ring is bounded. An empty counter cannot exclude earlier crashes.
    lines = current_messages(run("dmesg", "dmesg"))
    report["dmesg_first"] = lines[0].partition("]")[0].lstrip("[ ") if lines else None
    report["charger"] = charger(lines)
    service = report["android"].get("services", {}).get("charger", {})
    if report["charger"]["default_target"] == "charger.target" or service.get("started_ns"):
        report["charger"]["logcat"] = charger_logcat()
    signal = re.compile(r"init: Service '(adbd|storaged|vold|system_suspend|ut-abox-prime|vendor\.audio-hal|"
                        r"apexd-bootstrap|(?:hw|vnd)?servicemanager|charger|health-hal-2-1-samsung|sec-thermal-1-0)' "
                        r".*received signal (\d+)")
    report["android_signals"] = None if not lines else Counter(
        f"{m[1]}:{m[2]}" for line in lines if (m := signal.search(line)))
    report["unavailable"] = errors.copy()
    report["end_monotonic_s"] = round(time.monotonic(), 3)
    report["end_uptime_s"] = round(time.clock_gettime(time.CLOCK_BOOTTIME), 3)
    return report


if __name__ == "__main__":
    print(json.dumps(boot(), indent=2))
