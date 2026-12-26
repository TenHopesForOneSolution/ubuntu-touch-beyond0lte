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
INIT = ("ueventd", "system_suspend", "ut-abox-prime", "vendor.audio-hal", "abox",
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


def units(user, names):
    scope = "user" if user else "system"
    ctl = ["systemctl", "--no-pager", "--no-ask-password", "--" + scope]
    fields = "Id,LoadState,ActiveState,SubState,Result,MainPID,NRestarts,ExecMainStatus"
    fields += ",ExecMainStartTimestampMonotonic,ActiveEnterTimestampMonotonic"
    if user:
        fields += ",StartLimitIntervalUSec,StartLimitBurst,TimeoutStartUSec,TimeoutStopUSec"
        fields += ",Listen,Triggers,DropInPaths"
    lines = run(scope, *ctl, "show", "-p", fields, *names)
    result = {}
    for block in "\n".join(lines).split("\n\n"):
        props = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if "Id" in props:
            name = props.pop("Id")
            if not name.startswith("pulseaudio."):
                props = {k: v for k, v in props.items() if k in
                         ("LoadState", "ActiveState", "SubState", "Result", "NRestarts",
                          "ExecMainStatus", "ExecMainStartTimestampMonotonic")}
            result[name] = props
    failed = run(scope + "_failed", *ctl, "list-units", "--failed", "--no-legend", "--plain")
    result["failed"] = [line.split()[0] for line in failed if line.strip()]
    return result


def android():
    props = {}
    for line in run("getprop", "getprop"):
        match = re.fullmatch(r"\[([^]]+)\]: \[(.*)\]", line)
        if match:
            props[match[1]] = match[2]
    # Do not dump unrelated properties (including device identifiers).
    result = {k: props.get(k) for k in ("ro.vendor.build.version.incremental",
              "ro.build.version.sdk", "ro.bootmode", "sys.boot_completed", "vendor.ut.abox.prime",
              "service.adb.root", "sys.usb.config", "sys.usb.configfs", "persist.sys.usb.config")}
    result["services"] = {name: {"state": props.get("init.svc." + name),
                                 "started_ns": props.get("ro.boottime." + name)} for name in INIT}
    result["restarting"] = [k[9:] for k, v in props.items()
                            if k.startswith("init.svc.") and v == "restarting"]
    # Inspect the Android init mount namespace, not just Ubuntu's /android.
    for pid in run("init", "pgrep", "-x", "init"):
        task = Path("/proc") / pid
        if not re.search(r"^NSpid:\s+\d+\s+1$", read(task / "status") or "", re.M):
            continue
        if "/lxc.payload.android" not in (read(task / "cgroup") or ""):
            continue
        info = read(task / "mountinfo")
        if info:
            mounts = {line.split()[4]: line.split() for line in info.splitlines()}
            result["binds"] = {name: "/" + name in mounts and
                               mounts["/" + name][3] == str(OVERLAY / name) for name in MOUNTS}
            result["sys_mount"] = mounts["/sys"][5] if "/sys" in mounts else None
            result["merged_hw"] = "halium-overlay-hw" in mounts.get("/system/lib64/hw", [])
        break
    return result


def irq_total(line):
    # Count the per-CPU columns only. The GIC identifier also contains numbers.
    match = re.match(r"^\s*\d+:\s*((?:\d+\s+)+)\S+.*\babox-gic\b", line)
    return sum(map(int, match[1].split())) if match else None


def early_audio(lines):
    snapshots = []
    current = None
    for line in lines:
        if line.startswith("S10e audio snapshot: uptime="):
            current = {"uptime": line.partition("=")[2], "blocked": []}
            snapshots.append(current)
        elif line.startswith("ABOX runtime PM:"):
            if current is None or "runtime" in current:  # Older snapshots lack the uptime header.
                current = {"blocked": []}
                snapshots.append(current)
            current["runtime"] = line.partition(": ")[2]
        elif current is None:
            continue
        elif line.startswith(("ABOX power policy: ", "ABOX first resume result: ")):
            key, _, value = line.partition(": ")
            current[key] = value
        elif (irq := irq_total(line)) is not None:
            current["irq"] = irq
        elif line.startswith("SystemSuspend pid="):
            current["suspend_fds"] = line
        elif line.startswith("Blocked: "):
            current["blocked"].append({"task": line[9:], "stack": []})
        elif current["blocked"] and (m := re.match(r"^\[<[0-9a-f]+>\] (\w+)\+", line)):
            current["blocked"][-1]["stack"].append(m[1])
    return snapshots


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
    tasks = run("ps", "ps", "-eLo", "pid=,tid=,stat=,comm=")
    result["blocked_now"] = [line.split() for line in tasks if re.match(
        r"^\s*\d+\s+\d+\s+D\S*\s+(?:audio\.service|pulseaudio|main_abox|kworker/[\w:.-]+)$", line)]
    log = ["journalctl", "--no-pager", "-b", "-o", "cat"]
    early = run("snapshots", *log, "-u", "beyond0lte-audio.service", "-n", "600")
    result["early"] = early_audio(early)
    pulse = run("pulse", *log, "--user-unit=pulseaudio.service", "--user-unit=pulseaudio.socket",
                "-g", r"^(Starting |Started )?pulseaudio\.(service|socket)", "-n", "20000")
    result["pulse_log"] = {key: sum(text in line for line in pulse) for key, text in (
        ("starts", "Starting pulseaudio.service"), ("ready", "Started pulseaudio.service"),
        ("timeouts", "start operation timed out"), ("service_limit", "result 'start-limit-hit'"),
        ("socket_limit", "result 'unit-start-limit-hit'"))}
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


def boot():
    errors.clear()
    mono = time.monotonic()
    now = time.clock_gettime(time.CLOCK_BOOTTIME)
    report = {"boot_id": read("/proc/sys/kernel/random/boot_id"), "kernel": os.uname().release,
              "monotonic_s": round(mono, 3), "uptime_s": round(now, 3), "android": android()}
    report["system"] = units(False, ["lxc-android-config.service", "systemd-tmpfiles-setup.service",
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
    tmpfiles = run("tmpfiles", "journalctl", "-b", "-u", "systemd-tmpfiles-setup.service",
                   "--no-pager", "-o", "cat", "-n", "200")
    report["readonly_errors"] = [line for line in tmpfiles if "Read-only file system" in line]
    # The kernel ring is bounded. An empty counter cannot exclude earlier crashes.
    lines = run("dmesg", "dmesg")
    report["dmesg_first"] = lines[0].partition("]")[0].lstrip("[ ") if lines else None
    signal = re.compile(r"init: Service '(adbd|storaged|vold|ut-abox-prime|vendor\.audio-hal)' "
                        r".*received signal (\d+)")
    report["android_signals"] = Counter(f"{m[1]}:{m[2]}" for line in lines if (m := signal.search(line)))
    report["unavailable"] = errors.copy()
    return report


if __name__ == "__main__":
    print(json.dumps(boot(), indent=2))
