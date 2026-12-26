"""Compare saved idle.py JSON lines from one boot, in observation order."""

import argparse
import json
import math
from pathlib import Path
import re


OFFLINE = ("unplugged", "settled", "idle", "resume_offline", "verified_offline")
ONLINE = ("armed", "queued_offline", "resume_online", "online_settled",
          "reconnected", "reconnected_settled")
COUNTERS = ("suspend attempts", "failed suspends", "short suspends", "total suspend time")
EXTRA = ("short suspend time", "suspend overhead", "failed suspend overhead",
         "new backoffs", "backoff continuations", "total sleep time between suspends")
MILLISECONDS = ("total suspend time", "short suspend time", "suspend overhead",
                "failed suspend overhead", "total sleep time between suspends")
KERNEL = ("success", "fail", "failed_freeze")
SOURCES = ("usb", "ac", "wireless", "otg", "ps")
NS = 10**9


def records(paths):
    for path in paths:
        with path.open(encoding="utf-8") as stream:
            for n, line in enumerate(stream, 1):
                if line.strip():
                    try:
                        yield json.loads(line)
                    except ValueError:
                        raise ValueError(f"{path}:{n}: expected one complete idle.py JSON line") from None


def clock(row):
    # Older captures rounded the offset separately, sometimes without
    # monotonic_s. Their BOOTTIME and MONOTONIC reads were not bracketed.
    if "clock" not in row:
        boot, sleep = row["uptime_s"], row["suspended_s"]
        if not all(type(v) in (float, int) and math.isfinite(v) and v >= 0 for v in (boot, sleep)):
            raise ValueError("Invalid legacy timestamp")
        return round(boot * NS), round(sleep * NS), None
    point = row["clock"]
    boot, mono, width = (point[k] for k in ("boottime_ns", "monotonic_ns", "span_ns"))
    if not all(type(v) is int and v >= 0 for v in (boot, mono, width)):
        raise ValueError("Invalid clock reading")
    return boot, boot - mono, width


def timing(a, b):
    boot, sleep, width = clock(a)
    end, total, last = clock(b)
    elapsed, growth = end - boot, total - sleep
    if elapsed < 0:
        raise ValueError("BOOTTIME went backwards; pass snapshots in capture order")
    precision = observed = None
    quality = "legacy"
    if width is None or last is None:
        # A modern endpoint may have a sub-microsecond negative offset.
        # Do not imply nanosecond precision for a millisecond legacy pair.
        elapsed = round(elapsed / 1_000_000) * 1_000_000
        growth = round(growth / 1_000_000) * 1_000_000
    else:
        precision = (width + last + 1) // 2
        if growth < -precision or elapsed < growth:
            quality = "inconsistent"
        elif max(width, last) >= 1_000_000:
            quality = "wide"
        else:
            quality = "bracketed"
            observed = growth > 1_000_000 + precision
    return {"elapsed_s": elapsed / NS, "awake_s": (elapsed - growth) / NS,
            "sleep_delta_s": growth / NS, "uncertainty_ns": precision,
            "clock_quality": quality, "sleep_increased": observed}


def samples(rows):
    # Preserve a lone boundary as a clock/USB observation, never fill in
    # its counters from the next full snapshot.
    points = []
    losses = {}
    for source in rows:
        if not isinstance(source, dict) or not re.fullmatch(
                r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", source.get("boot_id", "")):
            raise ValueError("Missing or invalid boot_id")
        if points and points[0]["boot_id"] != source["boot_id"]:
            raise ValueError("Cannot compare different boots")
        boundary = source["event"] == "boundary"
        label = source["sample"] if boundary else source["event"]
        if label not in (*ONLINE, *OFFLINE, "now"):
            raise ValueError("Unexpected idle.py event")
        row = dict(source, event=label)
        seq = row.get("seq")
        problems = row["_issues"] = []
        if boundary or seq is not None:
            if (type(seq) is not int or seq < 1 or type(row.get("interval")) is not int
                    or row["interval"] < 0 or "clock" not in row or label == "now"):
                raise ValueError("Invalid sequence or interval")
            if points and seq == points[-1].get("seq") and "boundary_only" in points[-1]["_issues"]:
                if boundary or any(points[-1].get(k) != row.get(k) for k in
                                   ("event", "clock", "interval", "usb_before", "trigger", "cable_break", "login1")):
                    raise ValueError("Conflicting boundary and snapshot")
                points.pop()
            else:
                problems.append("boundary_only" if boundary else "missing_boundary")
            previous = points[-1].get("seq", 0) if points else 0
            if seq <= previous:
                raise ValueError("Repeated sequence; select one _SYSTEMD_INVOCATION_ID")
            if seq != previous + 1:
                problems.append("sequence_gap")
        elif label != "now" and "clock" in row:
            problems.append("missing_sequence")
        if label == "armed" and points:
            raise ValueError("Multiple runs; select one _SYSTEMD_INVOCATION_ID")
        if points and points[-1]["event"] == "now" and label != "now":
            raise ValueError("Independent now snapshots must come last")
        if points:
            previous = points[-1]
            if "end_clock" in previous and clock(row)[0] < clock({"clock": previous["end_clock"]})[0]:
                raise ValueError("Overlapping samples; take now after the monitor has finished")
            end = {"clock": previous["end_clock"]} if "end_clock" in previous else previous
            if timing(end, row)["clock_quality"] == "inconsistent":
                problems.append("inconsistent_clocks")
        if clock(row)[2] is None:
            problems.append("legacy")
        elif not boundary:
            usb = row.get("usb_before")
            if (row.get("mixed") is not False or usb not in ("0", "1")
                    or usb != row.get("usb_after") or usb != row.get("online", {}).get("usb")):
                problems.append("mixed")
            if "end_clock" in row:
                window = timing(row, {"clock": row["end_clock"]})
                offset = clock({"clock": row["end_clock"]})[1] - clock(row)[1]
                if window["clock_quality"] == "inconsistent" or row.get("suspend_during_ns", offset) != offset:
                    problems.append("inconsistent_clocks")
                    window.update(clock_quality="inconsistent", sleep_increased=None)
                row["_collection"] = window
                if window["clock_quality"] != "bracketed" or window["sleep_increased"]:
                    problems.append("collection_clock")
            else:
                problems.append("missing_end")
        if label != "now" and usb_value(row) != ("0" if label in OFFLINE else "1"):
            problems.append("usb_mismatch")
        if row.get("omitted"):
            problems.append("omitted")
        net = row.get("uevents", {})
        # Loss counters are cumulative over the monitor run. Do not mark
        # every future cycle when an earlier one overflowed.
        current = {k: net.get(k, 0) for k in ("overflow", "truncated", "usb_read_errors")}
        if ("error" in net or row.get("trigger") in ("overflow", "truncated", "netlink_error")
                or (net and any(v != losses.get(k, 0) for k, v in current.items()))):
            problems.append("event_loss_possible")
        if net:
            losses = current
        points.append(row)
    if not points:
        raise ValueError("No idle.py records")
    return points


def number(value, suffix=""):
    if not isinstance(value, str) or not value.endswith(suffix):
        return None
    digits = value.removesuffix(suffix)
    if re.fullmatch(r"[0-9]{1,19}", digits) and int(digits) < 1 << 63:
        return int(digits)
    return None


def reading(row, key):
    raw = row.get(key)
    if key in MILLISECONDS:
        return number(raw[:-2].rstrip()) if isinstance(raw, str) and raw.endswith("ms") else None
    return number(raw)


def delta(readings, key, resets=None):
    start = previous = reading(readings[0], key)
    for row in readings[1:]:
        current = reading(row, key)
        if current is None:
            continue
        if previous is not None and current < previous:
            if resets is not None:
                resets.append(key)
            return None
        previous = current
    if start is None or reading(readings[-1], key) is None:
        return None
    return previous - start


def service_identity(rows):
    # New samples bracket dumpsys. Old ones sometimes include an earlier
    # leader reading: it can reveal a restart, but cannot rule one out.
    pids, starts, ns_pids, states = set(), set(), set(), []
    for row in rows:
        service = row.get("suspend_control", {}).get("service")
        state = "legacy" if service is None else service.get("status", "unavailable")
        tasks = row.get("suspend_threads", {})
        ns_pid = None
        if state == "matched":
            pid, ticks = number(service.get("pid")), number(service.get("start_ticks"))
            ns_pid = number(service.get("ns_pid"))
            if not pid or ticks is None:
                state = "unavailable"
            else:
                # The per-task reading can retain the first NS ID even
                # when the second status read lacked namespace fields.
                leader = tasks.get(str(pid), {})
                if observed := number(leader.get("ns_pid")):
                    ns_pids.add(observed)
                if (observed := number(leader.get("start_ticks"))) is not None:
                    starts.add(observed)
        else:
            pid = ticks = None
            leaders = [(tid, t.get("start_ticks"), t.get("ns_pid")) for tid, t in tasks.items()
                       if t.get("Name") == "suspend@1.0-ser"]
            if len(leaders) > 1:
                if state != "changed":
                    state = "ambiguous"
            elif leaders:
                pid, ticks, ns_pid = map(number, leaders[0])
        states.append(state)
        if pid:
            pids.add(pid)
            if ns_pid:
                ns_pids.add(ns_pid)
            if ticks is not None:
                starts.add(ticks)
    if len(pids) > 1 or len(starts) > 1 or len(ns_pids) > 1 or "changed" in states:
        return "changed"
    if "ambiguous" in states:
        return "ambiguous"
    endpoints = {states[0], states[-1]}
    if endpoints - {"matched", "legacy"}:
        return "unavailable"
    if "legacy" in endpoints:
        return "legacy"
    # Equal PID and start ticks on both sides still identify the same
    # service across a missing middle sample. Preserve this distinction.
    return "partial" if any(s != "matched" for s in states) else "matched"


def suspend_deltas(rows):
    stats = [r.get("stats", {}) for r in rows]
    pm_resets, android_resets = [], []
    kernel = {k: delta(stats, k, pm_resets) for k in KERNEL}
    android = {k: delta(rows, k, android_resets) for k in COUNTERS + EXTRA}
    service = service_identity(rows)
    # Android 12L updates all ten counters in the same process under one
    # mutex. A regression can hide a restart behind other rising counters.
    if android_resets or service not in ("matched", "partial", "legacy"):
        android = dict.fromkeys(android)
    quality = {"service": service, "kernel_resets": pm_resets, "android_resets": android_resets,
               "interior_unverified": {
                   "kernel": sum(any(reading(s, k) is None for k in KERNEL) for s in stats[1:-1]),
                   "android": sum(r.get("suspend_control", {}).get("summary") != "ok"
                                  or any(reading(r, k) is None for k in COUNTERS) for r in rows[1:-1]),
                   "extended": sum(r.get("suspend_control", {}).get("extended") != "ok"
                                   or any(reading(r, k) is None for k in EXTRA) for r in rows[1:-1])}}
    return kernel, android, quality


def lock_table(row):
    diag = row.get("suspend_control", {})
    stats = row.get("lock_stats")
    quality = diag.get("status", "legacy")
    if (not stats or quality not in ("legacy", "ok", "partial")
            or "lock_stats" in row.get("omitted", []) or (diag and not diag.get("header"))):
        return {}, "unavailable"
    if (row.get("lock_stats_truncated") or (diag and diag.get("rows") != len(stats))
            or any(diag.get(k) for k in ("incomplete", "invalid", "collisions", "duplicate_rows", "bad_units"))):
        quality = "partial"
    # Older collectors didn't check for collisions with malformed rows
    # or with a key beyond the table cap.
    if ((row.get("lock_stats_truncated") and ("rows" not in diag or diag.get("duplicate_rows")))
            or (diag.get("invalid") and "invalid_duplicates" not in diag)):
        return {}, "ambiguous"
    table, rejected = {}, set()
    for fields in stats:
        if not isinstance(fields, list) or len(fields) != 7 or not all(isinstance(s, str) for s in fields):
            if isinstance(fields, list) and len(fields) >= 3 and all(isinstance(s, str) for s in fields[:3]):
                rejected.add(tuple(fields[:3]))
            quality = "partial"
            continue
        name, pid, kind, status, count, total, wakeups = fields
        key = name, pid, kind
        native = kind == "Native"
        counts = number(count), number(total, "ms"), 0 if native else number(wakeups)
        if (key in table or not name or len(name) > 48
                or (len(name) == 48 and (not diag or diag.get("names_truncated")))
                or kind not in ("Native", "Kernel") or status not in ("Active", "Inactive")
                or (native and (number(pid) is None or int(pid) >= 1 << 31 or wakeups != "---"))
                or (not native and pid != "---") or None in counts):
            rejected.add(key)
            quality = "partial"
        table[key] = counts
    return {k: v for k, v in table.items() if k not in rejected}, quality


def wakelocks(a, b, middle=(), *, exclude_native=False):
    before, after = lock_table(a), lock_table(b)
    interior = [lock_table(row) for row in middle]
    old, new = before[0], after[0]
    changed = []
    resets = disappeared = excluded = 0
    totals = {"Kernel": None, "Native": None}
    for key in sorted(old.keys() & new.keys()):
        if any(key not in table and quality == "ok" for table, quality in interior):
            disappeared += 1
            continue
        history = [old[key], *(table[key] for table, _ in interior if key in table), new[key]]
        if any(y < x for left, right in zip(history, history[1:]) for x, y in zip(left, right)):
            resets += 1
            continue
        if exclude_native and key[2] == "Native":
            # Native totals belong to this instance of SystemSuspend. Kernel
            # totals come from sysfs and can survive a userspace restart.
            excluded += 1
            continue
        diff = [y - x for x, y in zip(old[key], new[key])]
        name, pid, kind = key
        totals[kind] = (totals[kind] or 0) + diff[1]
        if any(diff):
            changed.append({"name": name, "pid": pid, "type": kind, "active_count": diff[0],
                            "total_ms": diff[1], "wakeup_count": diff[2] if kind == "Kernel" else None})
    return {"quality": [before[1], after[1]], "interior_unverified": sum(q != "ok" for _, q in interior),
            "disappeared": disappeared, "native_excluded": excluded,
            "matched": len(old.keys() & new.keys()) - resets - disappeared - excluded,
            "unmatched": len(old.keys() ^ new.keys()), "resets": resets, "total_ms": totals,
            "changes": sorted(changed, key=lambda x: -x["total_ms"])}


def threads(old, new, middle=()):
    if old is None or new is None:
        return None
    result = {}
    for tid in old.keys() | new.keys():
        a, b = old.get(tid, {}), new.get(tid, {})
        ticks = number(a.get("start_ticks"))
        readings = [a, *(t[tid] for t in middle if t and tid in t), b]
        ids = {(t["ns_pid"], t["ns_tid"]) for t in readings if t.get("ns_pid") and t.get("ns_tid")}
        if (ticks is None or len(ids) > 1
                or any(number(t.get("start_ticks")) != ticks or a.get("pid") != t.get("pid") for t in readings)):
            result[tid] = {"identity": "unmatched"}
            continue
        result[tid] = {"start_ticks": ticks, "name": b.get("service", b.get("Name")),
                       "voluntary": delta(readings, "voluntary_ctxt_switches"),
                       "involuntary": delta(readings, "nonvoluntary_ctxt_switches"),
                       "exec_runtime_ns": delta(readings, "exec_runtime_ns"),
                        "sleep_start_ms": [a.get("sleep_start_ms"), b.get("sleep_start_ms")],
                        "block_start_ms": [a.get("block_start_ms"), b.get("block_start_ms")]}
        if ids and all(a.get(k) == b.get(k) and a.get(k) for k in ("ns_pid", "ns_tid")):
            result[tid].update(ns_pid=a["ns_pid"], ns_tid=a["ns_tid"])
    return result


def usb_value(row):
    return row.get("usb_before", row.get("online", {}).get("usb"))


def abox_irqs(samples):
    # A missing CPU can hide increments on the others, even if the total
    # stays unchanged. Also reject per-CPU resets and partial old reports.
    columns = [sample.get("irq_cpus") for sample in samples]
    if not columns[0] or any(not row or row.keys() != columns[0].keys() for row in columns):
        return None
    for sample, row in zip(samples, columns):
        values = [number(v) for v in row.values()]
        if None in values or sum(values) != number(sample.get("irq")):
            return None
    diffs = [delta(columns, cpu) for cpu in columns[0]]
    return sum(diffs) if None not in diffs else None


def status(row):
    power = row.get("upower", {})
    display = power.get("DisplayDevice", {})
    lines = power.get("line_online", {})
    inputs = row.get("online", {})
    discrepancies = []
    for key in SOURCES:
        value = lines.get("line_power_" + key)
        if inputs.get(key) in ("0", "1") and type(value) is bool and value != (inputs[key] == "1"):
            discrepancies.append(key)
    if display.get("State") == 2 and power.get("on_battery") is False:
        discrepancies.append("discharging_with_OnBattery=false")
    report = {key: row[key] for key in ("event", "seq", "interval", "trigger", "cable_break", "late_cable_break", "mixed",
              "suspend_during_ns", "usb_after", "online", "gauge", "brightness_target", "abox", "abox_power",
              "mem_sleep", "pm_test", "upower", "login1",
              "upower_error", "battery_record", "supply_last_ms", "last_suspend_time", "resume", "wakeup_irq",
              "locks", "suspend_control", "omitted", "lock_stats_truncated") if key in row}
    report.update(issues=row["_issues"], uptime_s=clock(row)[0] / NS, usb=usb_value(row),
                  discrepancies=discrepancies if power and inputs else None, collection=row.get("_collection"))
    if "uevents" in row:
        report["uevents"] = {k: v for k, v in row["uevents"].items() if k != "recent"}
    if "freezer" in row:
        report["freezer"] = {k: v for k, v in row["freezer"].items() if k != "kernel"}
    if "stats" in row:
        # These survive a later success. Keep them with the original reading,
        # separate from the per-interval counters and any driver names.
        report["stats"] = {k: v for k, v in row["stats"].items() if k in
                           (*KERNEL, "last_failed_step", "last_failed_errno")}
    if any(k in row for k in COUNTERS + EXTRA):
        report["android"] = {k: reading(row, k) for k in COUNTERS + EXTRA}
    if "usb" in row:
        report["controller"] = {k: v for k, v in row["usb"].items() if k not in ("events", "kernel")}
    return report


def interval(points, first, last):
    a, b = points[first], points[last]
    rows = points[first:last + 1]
    middle = rows[1:-1]
    issues = sorted({flag for row in rows for flag in row["_issues"]})
    if any(row.get("cable_break") for row in points[first + 1:last + 1]):
        issues.append("cable_break")
    if any(row.get("late_cable_break") for row in rows):
        issues.append("late_cable_break")
    clock_delta = timing(a, b)
    if "inconsistent_clocks" in issues:
        clock_delta.update(clock_quality="inconsistent", sleep_increased=None)
    gap = None
    if not middle and "end_clock" in a:
        gap = timing({"clock": a["end_clock"]}, b)
    supplies = [r.get("supply_wakeups", {}) for r in rows]
    abox = [r.get("abox_power", {}) for r in rows]
    kernel, android, quality = suspend_deltas(rows)
    # success is a completed PM operation, not a duration. For example an
    # s2idle attempt can increment it even when MONOTONIC kept advancing.
    # The clocks and counters are also sampled at different instants.
    observation = None
    # A suspend inside either endpoint can put its stats and timestamp
    # on opposite sides of the event. Report it under collection instead.
    if (None not in kernel.values() and not quality["interior_unverified"]["kernel"]
            and all(r.get("_collection", {}).get("sleep_increased") is False for r in (a, b))):
        if kernel["success"] and clock_delta["sleep_increased"] is False:
            observation = "success_without_clock_growth"
        elif kernel["success"] == 0 and clock_delta["sleep_increased"] is True:
            observation = "clock_growth_without_success"
    return {"from": first, "to": last, "issues": issues, **clock_delta, "after_collection": gap,
            "kernel": kernel, "clock_observation": observation,
            "android": android, "counter_quality": quality,
            "abox_delta": {"irq": abox_irqs(abox), "runtime_active_ms": delta(abox, "runtime_active_time"),
                           "runtime_suspended_ms": delta(abox, "runtime_suspended_time")},
            "summary": [x.get("suspend_control", {}).get("summary", "unverified") for x in (a, b)],
            "wakelocks": wakelocks(a, b, middle, exclude_native=bool(quality["android_resets"])
                                   or quality["service"] not in ("matched", "partial", "legacy")),
            "suspend_threads": threads(a.get("suspend_threads"), b.get("suspend_threads"),
                                       [r.get("suspend_threads") for r in middle]),
            "blocked": threads(a.get("freezer", {}).get("blocked"), b.get("freezer", {}).get("blocked"),
                               [r.get("freezer", {}).get("blocked") for r in middle]),
            "runtime_suspended_ms": {k: delta([r.get("usb", {}).get(k, {}) for r in rows],
                                              "runtime_suspended_time") for k in ("dwc3", "exynos")},
            "supply_wakeups": {k: delta(supplies, k) for k in ("battery", *SOURCES)}}


def evidence(points):
    # The same ring excerpt appears repeatedly. Keep unique, timestamped
    # markers; neither ring is a complete history of an interval.
    found = set()
    markers = re.compile(
        r"status=(?:DETACH|ATTACH_[A-Z]+)|vbus(?:_power)? disabl\w+|DISCONNECTED|"
        r"disconnect completion timeout|Turn (?:on|off) gadget|vbus (?:dis)?connect failed|"
        r"\botg_notify_state\+ event=vbus\([0-9]{1,10}\), enable=(?:off|on)\b|"
        r"\botg_notify_state- event=vbus, cable=(?:none|vbus)(?![\w(-])|"
        r"\botg_notify_state usb notify is blocked\b|"
        r"\bdwc3_otg_phy_enable phy control=-?[0-9]{1,10} owner=0 \(usb:0 dp:1\) on=0\b|"
        r"OTG SM: (?:cannot (?:start|stop) (?:gadget|host)|invalid state)\b|"
        r"Freezing (?:of tasks|user space processes|remaining freezable tasks|processes) (?:failed|aborted)\b|"
        r"\bwq_busy=[01]\b|PM: Wakeup pending, aborting suspend\b|Workqueue: pm |"
        r"\b(?:pm_runtime_work|abox_ctl_get|abox_register_control|abox_runtime_resume|snd_ctl_add)\b|"
        r"PM: suspend (?:entry|exit)|Enter Suspend scenario|early wakeup!", re.I)
    task = re.compile(r"(?<![\w.-])(?:audio\.service\s+D|task:audio\.service\s+state:D)\b")
    source = re.compile(r"(?:last )?active wakeup source: [\w.:-]+")
    for row in points:
        usb = row.get("usb", {})
        for lines in (usb.get("events", []), usb.get("kernel", []), row.get("pm_log", []),
                      row.get("freezer", {}).get("kernel", [])):
            for line in lines:
                if match := re.match(r"^\[\s*(\d+(?:\.\d+)?)\]\s+(.*)", line):
                    stamp, body = float(match[1]), match[2]
                    if source.fullmatch(body):
                        found.add((stamp, body))
                    if task.search(body):
                        found.add((stamp, "audio.service D"))
                    for marker in markers.findall(body):
                        found.add((stamp, " ".join(marker.split())))
    return sorted(found)


def compare(rows):
    points = samples(rows)
    last = len(points) - 1
    coverage = None
    if "end_clock" in points[-1]:
        # Include sleep during the final collection without attributing it
        # to an earlier USB interval or to counters sampled before it ended.
        coverage = timing(points[0], {"clock": points[-1]["end_clock"]})
        if any("inconsistent_clocks" in row["_issues"] for row in points):
            coverage.update(clock_quality="inconsistent", sleep_increased=None)
    report = {"boot_id": points[0]["boot_id"], "samples": [status(p) for p in points],
              "coverage": coverage,
              "evidence": evidence(points), "overall": interval(points, 0, last) if last else None,
              "steps": [interval(points, i, i + 1) for i in range(last)], "offline": []}
    start = None
    for i, row in enumerate(points):
        if start is not None:
            if row["event"] == "unplugged" or row.get("cable_break"):
                report["offline"].append({"from": start, "to": None, "status": "interrupted"})
                start = None
            elif row["event"] == "reconnected" and row.get("interval") == points[start].get("interval"):
                window = interval(points, start, i)
                # ENOBUFS or a late attach/detach may only be discovered
                # after the first online reading. A missing confirmation
                # could have contained either. Keep the original timestamps.
                for later in points[i + 1:]:
                    if later["event"] == "now":
                        break
                    confirming = (later["event"] in ("resume_online", "reconnected_settled")
                                  and later.get("interval") == row.get("interval"))
                    # The next unplug can itself expose an overflow or a
                    # gap *before* that boundary. Don't carry errors from
                    # collecting the new interval back across it.
                    flags = ("sequence_gap", "event_loss_possible")
                    if confirming:
                        flags += ("late_cable_break", "boundary_only", "missing_sequence", "missing_boundary")
                    for flag in flags:
                        if (flag in later["_issues"] or later.get(flag)) and flag not in window["issues"]:
                            window["issues"].append(flag)
                    if not confirming:
                        break
                measured = not window["issues"] and window["clock_quality"] == "bracketed"
                window["status"] = "observed" if measured else "uncertain"
                report["offline"].append(window)
                start = None
            elif row["event"] not in OFFLINE or row.get("interval") != points[start].get("interval"):
                report["offline"].append({"from": start, "to": None, "status": "open"})
                start = None
        if row["event"] == "unplugged":
            start = i
    if start is not None:
        report["offline"].append({"from": start, "to": None, "status": "open"})
    return report


def text(report):
    yield f'Boot {report["boot_id"]}'
    for i, sample in enumerate(report["samples"]):
        power = sample.get("upower", {})
        display = power.get("DisplayDevice", {})
        usb = power.get("line_online", {}).get("line_power_usb")
        notes = sample["issues"] + (sample["discrepancies"] or [])
        if sample.get("cable_break"):
            notes.append("cable_break")
        if sample.get("late_cable_break"):
            notes.append("late_cable_break")
        collection = sample["collection"]
        if collection and collection["sleep_increased"] is not False:
            notes.append(f'collection sleep Δ={collection["sleep_delta_s"]:.6f}s ({collection["clock_quality"]})')
        if logind := sample.get("login1"):
            if logind.get("status") == "subscribed":
                notes.append(f'login1 enter/leave={logind["enter"]}/{logind["leave"]}')
            else:
                notes.append("login1 unavailable")
        if sample.get("mem_sleep"):
            notes.append(f'mem_sleep={sample["mem_sleep"]}')
        if sample.get("abox"):
            notes.append(f'ABOX={sample["abox"]}')
        yield (f'{i}: {sample["event"]}  {sample["uptime_s"]:.3f}s  USB={sample["usb"]} '
               f'UPower.USB={usb} OnBattery={power.get("on_battery")} State={display.get("State")} '
               f'{", ".join(notes)}').rstrip()
    if not report["offline"]:
        yield "No measured unplugged interval."
    if coverage := report["coverage"]:
        yield (f'Through final collection: {coverage["elapsed_s"]:.3f}s, '
               f'sleep Δ={coverage["sleep_delta_s"]:.6f}s ({coverage["clock_quality"]}), '
               f'increase={coverage["sleep_increased"]}')
    for span in [report["overall"], *report["offline"]]:
        if not span:
            continue
        label = "overall (sample starts)" if span is report["overall"] else "offline " + span["status"]
        if span["to"] is None:
            yield f'{label} from {span["from"]}: no usable end'
            continue
        yield (f'{label} {span["from"]} → {span["to"]}: {span["elapsed_s"]:.3f}s, '
               f'sleep Δ={span["sleep_delta_s"]:.6f}s ({span["clock_quality"]}), '
               f'increase={span["sleep_increased"]}')
        if span["issues"]:
            yield "  " + ", ".join(span["issues"])
        if span["clock_observation"]:
            yield "  " + span["clock_observation"]
        yield ("  " + " ".join(f"{k}={v}" for k, v in span["kernel"].items())
                + f' attempts={span["android"]["suspend attempts"]} summary={span["summary"]}')
        quality = span["counter_quality"]
        yield (f'  SystemSuspend={quality["service"]} resets: kernel={quality["kernel_resets"]} '
               f'android={quality["android_resets"]} interior_unverified={quality["interior_unverified"]}')
        if any(span["android"][k] is not None for k in EXTRA):
            yield "  " + ", ".join(f"{k}={span['android'][k]}" for k in EXTRA)
        locks = span["wakelocks"]
        yield (f'  locks {locks["quality"]} matched={locks["matched"]} unmatched={locks["unmatched"]} '
               f'resets={locks["resets"]} disappeared={locks["disappeared"]} '
               f'native_excluded={locks["native_excluded"]} Δms={locks["total_ms"]}')
        if locks["changes"]:
            yield "  " + " ".join(f'{r["name"]}/{r["pid"]}={r["total_ms"]}ms' for r in locks["changes"][:5])
        for group in ("suspend_threads", "blocked"):
            items = span[group]
            if items is not None:
                yield f"  {group} Δswitches: " + " ".join(
                    f'{tid}@{t["start_ticks"]}={t["voluntary"]}+{t["involuntary"]}' if "start_ticks" in t
                    else f"{tid}=?" for tid, t in sorted(items.items()))
        yield f'  runtime suspended Δms={span["runtime_suspended_ms"]}'
        if any(v is not None for v in span["abox_delta"].values()):
            yield f'  ABOX Δ={span["abox_delta"]}'
    for stamp, marker in report["evidence"]:
        yield f"  [{stamp:.6f}] {marker}"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path, help="journalctl -o cat JSONL, then optional now.json")
    parser.add_argument("--json", action="store_true", help="include all deltas and individual readings")
    args = parser.parse_args()
    try:
        output = compare(records(args.files))
        print(json.dumps(output, indent=2, allow_nan=False, sort_keys=True) if args.json else "\n".join(text(output)))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as error:
        parser.exit(1, f"Could not compare idle snapshots: {error}\n")
