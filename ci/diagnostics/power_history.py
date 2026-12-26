"""Read selected power and clock events, grouping strictly by journal boot ID."""

import json
from itertools import groupby
from operator import itemgetter
from pathlib import Path
import re
import subprocess


UNITS = ("charger.target", "graphical.target", "systemd-journal-flush.service",
         "console-setup.service", "network-pre.target", "ufw.service",
         "systemd-sysext.socket", "systemd-rfkill.socket",
         "lxc-android-config.service", "timekeeper.service", "systemd-timesyncd.service", "repowerd.service",
         "upower.service", "poweroff.target", "systemd-poweroff.service", "shutdown.target")
JOBS = {
    "7d4958e842da4a758f6c1cdc7b36dcc5": "starting",
    "39f53479d3a045ac8e11786248231fbf": "started",
    "be02cf6855d2428ba40df7e9d022f03d": "start_failed",
    "de5b426a63be47a7b6ac3eaac82e2f6f": "stopping",
    "9d1aaa27d60140bd96365438aad20286": "stopped",
    "7ad2d189f7e94e70a38c781354912448": "deactivated",
    "d9b373ed55a64feb8242e02dbe79a49c": "unit_failed",
    "0e4284a0caca4bfc81c0bb6786972673": "skipped",
    "5eb03494b6584870a536b337290809b3": "restart_scheduled",
}
CLOCK = {"7db73c8af0d94eeb822ae04323fe6ab6": "clock_restored",
         "7c8a41f37b764941a0e1780b1be2f037": "clock_synced"}
LOGIN = {"8d45620c1a4348dbb17410da57c60c66": "session_start",
          "3354939424b4456d9802ca8333ed424a": "session_stop",
          "9e7066279dc8403da79ce4b1a69064b2": "shutdown_notice",
          "249f6fb9e6e2428c96f3f0875681ffa3": "shutdown_canceled",
          "98268866d1d54a499c4e98921d93bc40": "shutdown_request"}
TIMEKEEPER = {"Cannot create data directory!": "create_failed",
              "Failed to write offset file!": "store_failed",
              "Failed to read epoch_since": "rtc_read_failed",
              "Failed to set time! are you root?": "restore_failed"}
JOURNAL_USAGE = "ec387f577b844b8fa948f33cad9a75e6"
EARLY = re.compile(r"S10e boot: generator=(?P<generator>charger|other|none) "
                   r"cmd_mode=(?P<cmd_mode>charger|prefix|contains|other|multiple|absent|unknown) "
                   r"cmd_usb=(?P<cmd_usb>yes|no|unknown) lp=(?P<lp>1|empty|unknown) rtc=(?P<rtc>0|1|unknown)")
LIMIT = 1500
# repowerd's syslog sink emits "tag: message"; its console sink adds a
# wall-clock prefix and severity. Neither timestamp is used for ordering.
REPOWERD = re.compile(r"(?:\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{6}\] )?"
                     r"(?:(UPowerPowerSourceAndLid|LogindSystemPowerControl): )?"
                     r"(?:(INFO|WARNING): )?([^\n]+)\n?")


def event(row):
    source = row.get("SYSLOG_IDENTIFIER")
    key = row.get("MESSAGE_ID")
    text = row.get("MESSAGE")
    if not isinstance(key, str):  # journalctl can return arrays for repeated fields.
        key = None
    if source == "systemd" and row.get("_PID") == "1" and row.get("UNIT") in UNITS and key in JOBS:
        label = JOBS[key]
        # systemd 255 job.c: an unmet condition also completes JOB_START
        # with JOB_DONE. JOB_STOP gets UNIT_STOPPED even on failure.
        if label in ("started", "stopped") and row.get("JOB_RESULT") not in (None, "done"):
            label = "start_failed" if label == "started" else "stop_failed"
        elif label == "started":
            if not isinstance(text, str) or not text:
                label = "start_uncertain"
            elif " was skipped because " in text:
                label = "skipped"
        return f'{row["UNIT"]}:{label}'
    if source == "systemd-timesyncd" and key in CLOCK:
        return CLOCK[key]
    if source == "systemd-journald" and key == JOURNAL_USAGE and row.get("JOURNAL_NAME") == "System Journal":
        return "journal_usage"
    if source == "systemd-logind" and key in LOGIN:
        label = LOGIN[key]
        if label.startswith("session_"):
            return label
        verb = row.get("SHUTDOWN" if label == "shutdown_request" else "ACTION")
        if verb in ("poweroff", "power-off", "reboot", "halt"):
            return f"{label}:{verb}"
    if not isinstance(text, str):
        return None
    if row.get("_SYSTEMD_UNIT") == "lxc-android-config.service" and EARLY.fullmatch(text):
        return "early_boot"
    if source == "systemd" and row.get("_PID") == "1" and text == "Shutting down.":
        return "systemd:shutting_down"
    if source == "systemd-pstore":
        # A record belongs to the boot that collected it. Exclude the FILE
        # field entirely: it can contain unrelated binary Android logs.
        match = re.match(r"PStore (pmsg|dmesg|console)-ramoops-\d+(?:\.enc\.z)?(?: moved to |\.$)", text)
        if match:
            return "pstore:" + match[1]
    if source == "repowerd" and (match := REPOWERD.fullmatch(text)):
        tag, level, message = match.groups()
        if tag in (None, "UPowerPowerSourceAndLid"):
            if level != "WARNING" and re.fullmatch(
                    r"Battery energy percentage is at critical level \d{1,3}[.,]\d%", message):
                return "repowerd:critical"
            if level != "INFO" and message.startswith("is_using_battery_power() failed, assuming true,"):
                return "repowerd:on_battery_read_failed"
        if (tag in (None, "LogindSystemPowerControl") and level != "INFO"
                and message.startswith("dbus_power_off() failed:")):
            return "repowerd:poweroff_failed"
    if source in ("shutdown", "systemctl", "repowerd") and text.startswith("Call to PowerOff failed:"):
        return "systemctl:poweroff_failed"
    if source == "systemd-logind":
        if text.startswith("Error during inhibitor-delayed operation"):
            return "logind:delayed_action_failed"
        if text == "Running in dry run, suppressing action.":
            return "logind:dry_run"
        if text.startswith("Scheduled shutdown to ") and " failed:" in text:
            return "logind:scheduled_action_failed"
    if source == "timekeeper" and text in TIMEKEEPER:
        return "timekeeper:" + TIMEKEEPER[text]
    return None


def ordered(entries):
    # Ties can span multiple queries. Reorder only the positions occupied by
    # the same journal stream. Other streams have independent sequence IDs.
    clock = itemgetter("monotonic_us")
    for _, group in groupby(sorted(entries, key=clock), key=clock):
        batch = list(group)
        streams = {}
        for i, entry in enumerate(batch):
            if "seqnum_id" in entry:
                streams.setdefault(entry["seqnum_id"], []).append(i)
        for indices in streams.values():
            if len(indices) > 1:
                tied = sorted((batch[i] for i in indices), key=lambda e: e["seqnum"])
                for i, entry in zip(indices, tied):
                    batch[i] = entry
        yield from batch


def timeline(rows):
    boots = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid journal record")
        label = event(row)
        if not label:
            continue
        boot = row.get("_BOOT_ID")
        if not isinstance(boot, str) or not re.fullmatch("[0-9a-f]{32}", boot):
            raise ValueError("Invalid journal boot ID")
        for field in ("__MONOTONIC_TIMESTAMP", "__REALTIME_TIMESTAMP"):
            if not isinstance(row.get(field), str) or not re.fullmatch("[0-9]{1,20}", row[field]):
                raise ValueError("Invalid journal timestamp")
        entry = {"event": label, "monotonic_us": int(row["__MONOTONIC_TIMESTAMP"]),
                 "realtime_us": int(row["__REALTIME_TIMESTAMP"])}
        # A new journal can inherit a sequence counter while changing its ID.
        # Retain both for inspection; never use numbers to sort across boots.
        seq, stream = row.get("__SEQNUM"), row.get("__SEQNUM_ID")
        if (isinstance(seq, str) and re.fullmatch("[0-9]{1,20}", seq)
                and isinstance(stream, str) and re.fullmatch("[0-9a-f]{32}", stream)):
            entry.update(seqnum=int(seq), seqnum_id=stream)
        if label == "early_boot":
            entry.update(EARLY.fullmatch(row["MESSAGE"]).groupdict())
        if label == "journal_usage":
            size = row.get("CURRENT_USE")
            if isinstance(size, str) and re.fullmatch("[0-9]{1,20}", size):
                entry["used_bytes"] = int(size)
        if label in ("clock_restored", "clock_synced"):
            # The daemon reports the target timestamp separately from the
            # time at which journald received the notification.
            target = row.get("REALTIME_USEC")
            if isinstance(target, str) and re.fullmatch("[0-9]{1,20}", target):
                entry["target_realtime_us"] = int(target)
        boots.setdefault(boot, []).append(entry)
    # timekeeper can set the clock back years between starting and finishing.
    return {boot: list(ordered(entries)) for boot, entries in boots.items()}


def history():
    # -u systemd-pstore.service alone misses messages with no _SYSTEMD_UNIT.
    # Keep unit messages separate: only PID 1's selected jobs need the text
    # to identify skipped conditions. Don't fetch session names or operators.
    jobs = ["_PID=1", *("UNIT=" + unit for unit in UNITS)]
    structured = ["SYSLOG_IDENTIFIER=systemd-timesyncd", *("MESSAGE_ID=" + key for key in CLOCK),
                  "+", "SYSLOG_IDENTIFIER=systemd-logind", *("MESSAGE_ID=" + key for key in LOGIN),
                  "+", "SYSLOG_IDENTIFIER=systemd-journald", "MESSAGE_ID=" + JOURNAL_USAGE,
                  "JOURNAL_NAME=System Journal"]
    markers = [r"--grep=^S10e boot: |^Shutting down\.$|^PStore |Battery energy percentage is at critical level|"
                r"is_using_battery_power\(\) failed, assuming true,|dbus_power_off\(\) failed:|"
                r"^Call to PowerOff failed:|^Error during inhibitor-delayed operation|"
                "^Running in dry run, suppressing action|^Scheduled shutdown to .* failed:|"
                "^Cannot create data directory|^Failed to (write offset file|read epoch_since|set time)",
               *("SYSLOG_IDENTIFIER=" + name for name in ("systemd-pstore", "repowerd", "timekeeper",
                                                          "systemd-logind", "shutdown", "systemctl")),
               "+", "_SYSTEMD_UNIT=lxc-android-config.service", "+", "_PID=1"]
    result = {"current": Path("/proc/sys/kernel/random/boot_id").read_text().strip().replace("-", ""),
              "limited": [], "unavailable": {}, "boots": {}}
    for label, args, fields in (("structured", structured,
                                 "MESSAGE_ID,ACTION,SHUTDOWN,JOURNAL_NAME,CURRENT_USE,REALTIME_USEC"),
                                ("jobs", jobs, "_PID,UNIT,MESSAGE_ID,JOB_RESULT,MESSAGE"),
                                ("markers", markers, "_PID,_SYSTEMD_UNIT,MESSAGE")):
        # On 255 a forward -n seek across a clock rollback dropped the exact
        # timekeeper completion record. Read backwards, then sort by boot.
        cmd = ["journalctl", "--system", "--no-pager", "-q", "-o", "json", "-r", "-n", str(LIMIT + 1),
               "--output-fields=_BOOT_ID,SYSLOG_IDENTIFIER," + fields, *args]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=10)
            # journalctl --grep returns 1 for no matches.
            if not (label == "markers" and proc.returncode == 1 and not proc.stdout and not proc.stderr):
                proc.check_returncode()
            lines = proc.stdout.splitlines()
            if len(lines) > LIMIT:
                result["limited"].append(label)
            # Reverse each query first: adjacent writes to one journal stream
            # sometimes have identical timestamps. Keep that stream's order.
            groups = timeline(json.loads(line) for line in reversed(lines[:LIMIT]))
            for boot, entries in groups.items():
                result["boots"].setdefault(boot, []).extend(entries)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            result["unavailable"][label] = type(error).__name__
    for boot, entries in result["boots"].items():
        result["boots"][boot] = list(ordered(entries))
    return result


if __name__ == "__main__":
    print(json.dumps(history(), indent=2))
