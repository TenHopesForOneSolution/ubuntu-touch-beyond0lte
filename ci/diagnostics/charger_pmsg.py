"""Summarize known Samsung Health events in one boot's inherited pmsg ring."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import struct
import subprocess


# Android 12L liblog: packed pmsg header, log header and first payload byte.
HEADER = struct.Struct("<cHHHBHIIB")
RING_BYTES = 0x8000 // 2 - 12  # S10e log_pstore split, excluding the persistent RAM header.
HEALTH = b"android.hardware.health@2.1-service-samsung"
PORT = b"/devices/platform/15d60000.hsi2c/i2c-13/13-0066/max77705-usbc/typec/port0"
THERMAL = b"vendor.samsung.hardware.thermal@1.0::ISehThermal/default"
MARKERS = {
    (HEALTH, 4, b"start ISehThermal::getService()"): "thermal_lookup",
    (HEALTH, 6, b"ISehThermal::getService() fail"): "thermal_missing",
    (b"hwservicemanager", 4, b"Since " + THERMAL +
     b" is not registered, trying to start it as a lazy HAL."): "thermal_unregistered",
    (b"hwservicemanager", 4, b"Tried to start " + THERMAL +
     b" as a lazy service, but was unable to. Usually this happens when a service is not installed, "
     b"but if the service is intended to be used as a lazy service, then it may be configured incorrectly."):
        "thermal_start_failed",
}
for message, event in ((b"change@" + PORT, "port_change"),
                       (b"remove@" + PORT + b"/port0-partner", "partner_remove"),
                       (b"change@/devices/platform/battery/power_supply/battery", "battery_change"),
                       (b"libudev", "udev")):
    MARKERS[b"BatteryDump", 3, b"wait_for_battery_event : occurred : " + message] = event


def summarize(data):
    # A full circular buffer can begin midway through a message. Require a
    # continuous chain ending exactly at EOF. Never skip a gap in the middle.
    by_end = {}
    partial_payload = None
    for candidate in re.finditer(b"l", data):
        offset = candidate.start()
        if offset + HEADER.size > len(data):
            break
        _, length, uid, pid, log_id, tid, sec, nsec, priority = HEADER.unpack_from(data, offset)
        end = offset + length
        # Android 12L write_to_log rejects KERNEL. EVENTS, STATS and
        # SECURITY start with a 32-bit binary tag instead of a priority.
        binary = log_id in (2, 5, 6)
        if (not HEADER.size < length <= HEADER.size - 1 + 4068
                or log_id >= 7 or nsec >= 1_000_000_000
                or (binary and length < HEADER.size - 1 + 4)
                or (not binary and not 2 <= priority <= 7)):
            continue
        if end > len(data):
            if partial_payload is None:
                partial_payload = offset + HEADER.size
            continue
        marker = None
        if log_id == 0 and uid == 1000 and data[end - 1] == 0:
            tag, sep, body = data[offset + HEADER.size:end - 1].partition(b"\0")
            if sep:
                marker = MARKERS.get((tag, priority, body.rstrip(b" \n")))
        item = offset, sec * 1_000_000_000 + nsec, pid, tid, marker
        by_end[end] = item if end not in by_end else None

    cursor = len(data)
    records = []
    while item := by_end.get(cursor):
        cursor = item[0]
        records.append(item)
    ambiguous = cursor in by_end
    if records and partial_payload is not None and partial_payload <= cursor:
        # A clipped outer record could contain the entire apparent suffix.
        # An embedded header in an already parsed record cannot do that.
        ambiguous = True
        records.clear()
        cursor = len(data)
    records.reverse()
    result = {"bytes": len(data), "unparsed_prefix_bytes": cursor, "records": len(records),
              "ambiguous_boundary": ambiguous,
              "backsteps": sum(a[1] > b[1] for a, b in zip(records, records[1:])),
              "counts": Counter(), "events": []}
    for _, stamp, pid, tid, marker in records:
        if marker:
            result["counts"][marker] += 1
            result["events"].append({"event": marker, "realtime_ns": stamp, "pid": pid, "tid": tid})
    return result


def collect(collector):
    if not re.fullmatch(r"[a-f0-9]{32}", collector):
        raise ValueError("Expected the collecting journal's 32-digit boot ID")
    # The FILE field can contain unrelated logs. Parse it on the phone and
    # return only counters, fixed labels and numeric fields of matching rows.
    cmd = ["journalctl", "--system", "--no-pager", "-q", "-a", "-r", "-n", "2", "-o", "json",
           "--output-fields=FILE", r"--grep=^PStore pmsg-ramoops-0(?: moved to |\.$)",
           "_BOOT_ID=" + collector, "_UID=0", "SYSLOG_IDENTIFIER=systemd-pstore"]
    proc = subprocess.run(cmd, capture_output=True, timeout=10)
    if proc.returncode == 1 and not proc.stdout and not proc.stderr:
        return {"collector": collector, "status": "not_found"}
    proc.check_returncode()
    rows = proc.stdout.splitlines()
    if len(rows) != 1:
        raise ValueError("Expected exactly one inherited pmsg ring")
    row = json.loads(rows[0])
    if not isinstance(row, dict) or row.get("_BOOT_ID") != collector:
        raise ValueError("Unexpected journal record")
    raw = row.get("FILE")
    if (not isinstance(raw, list) or not 0 < len(raw) <= RING_BYTES
            or not all(type(v) is int and 0 <= v <= 255 for v in raw)):
        raise ValueError("Invalid S10e pmsg data")
    result = summarize(bytes(raw))
    return {"collector": collector, "status": "parsed" if result["records"] else "no_suffix", **result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collector", default=Path("/proc/sys/kernel/random/boot_id").read_text().strip().replace("-", ""))
    try:
        print(json.dumps(collect(parser.parse_args().collector), indent=2))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        # Do not expose subprocess output or binary input in error reports.
        parser.exit(1, f"Could not inspect pmsg: {type(error).__name__}\n")
