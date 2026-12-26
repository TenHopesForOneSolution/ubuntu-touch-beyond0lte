"""Replay monitor and old single-shot reports using the standard library only."""

import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import compare


BOOT = "9665fd37-6e0e-491d-982f-a3a77e2e38d1"
NS = 10**9


def stamp(active, slept=0):
    return {"monotonic_ns": active * NS, "boottime_ns": (active + slept) * NS,
            "realtime_ns": (1700000000 + active + slept) * NS, "span_ns": 2000}


def packet(label, active, seq, slept=0, interval=1):
    usb = "0" if label in compare.OFFLINE else "1"
    base = dict(boot_id=BOOT, seq=seq, interval=interval, trigger="kernel",
                clock=stamp(active, slept), usb_before=usb)
    sample = dict(base, event=label, mixed=False, usb_after=usb, online={"usb": usb},
                  end_clock=stamp(active + 1, slept), stats={"success": "0", "fail": "0", "failed_freeze": "0"},
                  usb={"dwc3": {"runtime_suspended_time": "12"}}, suspend_threads={}, freezer={"blocked": {}})
    if label == "now":
        return [{k: v for k, v in sample.items() if k not in ("seq", "interval", "trigger")}]
    return [dict(base, event="boundary", sample=label), sample]


def now(active):
    return packet("now", active, None)[0]


def legacy(event, boot, sleep, usb):
    return dict(boot_id=BOOT, event=event, uptime_s=boot, suspended_s=sleep, online={"usb": usb})


def lock(pid, total, name="client-interface"):
    return [name, pid, "Kernel" if pid == "---" else "Native", "Inactive",
            "20", f"{total}ms", "2" if pid == "---" else "---"]


def table(*rows, **extra):
    return {"lock_stats": list(rows),
            "suspend_control": {"header": True, "status": "ok", "rows": len(rows), **extra}}


def android_sample(at, attempts=0, pid="4495", ticks="545"):
    row = now(at)
    row.update(table(lock("0", at, "repowerd"), lock("---", 3 * at, "usb"), summary="ok", extended="ok",
                     service={"status": "matched", "pid": pid, "start_ticks": ticks}))
    row.update({key: "0 ms" if key in compare.MILLISECONDS else "0" for key in compare.COUNTERS + compare.EXTRA})
    row["suspend attempts"] = str(attempts)
    row["suspend_threads"] = {pid: {"Name": "suspend@1.0-ser", "start_ticks": ticks}}
    return row


class CompareTest(unittest.TestCase):
    def test_one_run(self):
        data = (packet("armed", 10, 1, interval=0) + packet("unplugged", 20, 2)
                + packet("settled", 26, 3) + packet("idle", 95, 4)
                + packet("reconnected", 110, 5, 210) + packet("reconnected_settled", 116, 6, 210)
                + packet("now", 130, None, 210))
        data[8]["clock"]["realtime_ns"] -= 7 * 86400 * NS
        data[9]["stats"]["success"] = "2"
        data[9]["usb"]["dwc3"]["runtime_suspended_time"] = "72500"
        with patch.object(Path, "open", return_value=io.StringIO("\n".join(map(json.dumps, data)))):
            report = compare.compare(compare.records([Path("journal")]))
        self.assertEqual(len(report["samples"]), 7)
        self.assertEqual(len(report["steps"]), 6)
        self.assertEqual(report["overall"]["elapsed_s"], 330)
        window, = report["offline"]
        self.assertEqual((window["from"], window["to"], window["status"]), (1, 4, "observed"))
        self.assertEqual(window["elapsed_s"], 300)
        self.assertEqual(window["sleep_delta_s"], 210)
        self.assertEqual(window["awake_s"], 90)
        self.assertTrue(window["sleep_increased"])
        self.assertEqual(window["kernel"]["success"], 2)
        self.assertEqual(window["runtime_suspended_ms"], {"exynos": None, "dwc3": 72488})
        self.assertIn("offline observed", "\n".join(compare.text(report)))

    def test_legacy_to_now(self):
        a = legacy("armed", 14706.214, 0, "1")
        b = now(31767)
        b["clock"]["boottime_ns"] -= 800
        report = compare.compare([a, b])
        self.assertFalse(report["offline"])
        self.assertEqual(report["overall"]["sleep_delta_s"], 0)
        self.assertIsNone(report["overall"]["sleep_increased"])
        self.assertIsNone(report["overall"]["uncertainty_ns"])
        self.assertIsNone(report["overall"]["blocked"])
        self.assertIn("legacy", report["overall"]["issues"])
        a = legacy("unplugged", 12.01, 0, "0")
        b = legacy("reconnected", 123.011, 100.11, "1")
        window, = compare.compare([a, b])["offline"]
        self.assertEqual(window["status"], "uncertain")
        self.assertAlmostEqual(window["sleep_delta_s"], 100.11)

    def test_no_invented_endpoints(self):
        for label in ("resume_online", "queued_offline"):
            rows = packet("armed", 10, 1, interval=0) + packet(label, 12, 2, 220, 0)
            report = compare.compare(rows)
            self.assertTrue(report["overall"]["sleep_increased"])
            self.assertFalse(report["offline"])
        start = packet("unplugged", 12, 1)
        for rows in [start, start + [now(50)], start + packet("reconnected", 50, 2, interval=2)]:
            window, = compare.compare(rows)["offline"]
            self.assertEqual(window, {"from": 0, "to": None, "status": "open"})
        self.assertIsNone(compare.compare(start)["overall"])

    def test_interrupted(self):
        start = packet("unplugged", 12, 1)
        next_start = packet("unplugged", 20, 2, 50, 2)
        for r in next_start:
            r["cable_break"] = True
        first, second = compare.compare(start + next_start + packet("reconnected", 28, 3, 60, 2))["offline"]
        self.assertEqual(first["status"], "interrupted")
        self.assertNotIn("sleep_delta_s", first)
        self.assertEqual(second["status"], "observed")
        self.assertEqual(second["sleep_delta_s"], 10)
        reconnect = packet("reconnected", 35, 2)
        for r in reconnect:
            r["cable_break"] = True
        self.assertEqual(compare.compare(start + reconnect)["offline"][0]["status"], "interrupted")

    def test_boundaries_and_gaps(self):
        a, b = packet("unplugged", 12, 1), packet("reconnected", 20, 2, 60)
        for rows, reason in ((a[:1] + b, "boundary_only"), (a[1:] + b, "missing_boundary"),
                             (a + b[:1], "boundary_only"), (a + packet("reconnected", 20, 5, 60), "sequence_gap")):
            window, = compare.compare(rows)["offline"]
            self.assertIn(reason, window["issues"])
            self.assertEqual(window["status"], "uncertain")
            self.assertEqual(window["sleep_delta_s"], 60)
            if reason == "boundary_only":
                self.assertIsNone(window["kernel"]["success"])
        for attr, value in (("usb_before", "0"), ("trigger", "guard"), ("event", "idle"),
                            ("clock", stamp(21)), ("interval", 2), ("cable_break", True)):
            with self.assertRaisesRegex(ValueError, "Conflicting"):
                compare.compare([*a, b[0], {**b[1], attr: value}])

    def test_separate_runs_and_bad_order(self):
        armed = legacy("armed", 11.1, 0, "1")
        for invalid in ([], [now(12), now(10)], [now(12), now(12)], [armed, armed],
                        [now(10), {**now(12), "boot_id": "aaaa" + BOOT[4:]}],
                        [{"event": "now"}], [dict(armed, uptime_s=float("nan"))],
                        [dict(now(11), clock={**stamp(11), "span_ns": False})],
                        packet("armed", 11, 1) + packet("unplugged", 12, 1)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                compare.compare(invalid)
        with patch.object(Path, "open", return_value=io.StringIO('{"event":"PRIVATE"')):
            with self.assertRaisesRegex(ValueError, r"journal:1: expected"):
                compare.compare(compare.records([Path("journal")]))

    def test_clock_uncertainty(self):
        a, b = now(12), now(18)
        b["clock"]["span_ns"] = 2001
        b["clock"]["boottime_ns"] += 1_002_001
        self.assertEqual(compare.timing(a, b)["uncertainty_ns"], 2001)
        self.assertIs(compare.timing(a, b)["sleep_increased"], False)
        b["clock"]["boottime_ns"] += 1
        self.assertIs(compare.timing(a, b)["sleep_increased"], True)
        b["clock"]["span_ns"] = 1_000_000
        self.assertIsNone(compare.timing(a, b)["sleep_increased"])
        a["clock"] = stamp(12, 3)
        self.assertEqual(compare.timing(a, b)["clock_quality"], "inconsistent")

    def test_mixed_and_missing_readings(self):
        start = packet("unplugged", 10, 1)
        start[1].update(end_clock=stamp(11, 5), mixed=True, usb_after="1",
                        omitted=["lock_stats"], uevents={"overflow": 1})
        window, = compare.compare(start + packet("reconnected", 12, 2, 5))["offline"]
        self.assertEqual(window["status"], "uncertain")
        self.assertEqual(set(window["issues"]), {"mixed", "collection_clock", "event_loss_possible", "omitted"})
        self.assertEqual(window["sleep_delta_s"], 5)
        self.assertEqual(window["wakelocks"]["quality"], ["unavailable", "unavailable"])
        self.assertEqual(window["wakelocks"]["total_ms"], {"Kernel": None, "Native": None})
        self.assertEqual(window["after_collection"]["sleep_delta_s"], 0)
        self.assertIs(window["after_collection"]["sleep_increased"], False)

    def test_loss_before_second_cycle(self):
        rows = (packet("armed", 10, 1, interval=0) + packet("unplugged", 12, 2)
                + packet("reconnected", 20, 3) + packet("unplugged", 23, 4, interval=2)
                + packet("reconnected", 40, 5, interval=2))
        for sample in rows[5::2]:
            sample["uevents"] = {"overflow": 1, "truncated": 1, "usb_read_errors": 1}
        first, second = compare.compare(rows)["offline"]
        self.assertIn("event_loss_possible", first["issues"])
        self.assertEqual(second["status"], "observed")
        for sample in rows[5::2]:
            sample["uevents"]["error"] = "disconnected"
        self.assertEqual(compare.compare(rows)["offline"][1]["status"], "uncertain")

    def test_late_confirmation(self):
        for value, flag in (({"uevents": {"overflow": 1}}, "event_loss_possible"),
                            ({"uevents": {"truncated": 1}}, "event_loss_possible"),
                            ({"late_cable_break": True, "mixed": True}, "late_cable_break")):
            rows = (packet("unplugged", 10, 1) + packet("reconnected", 20, 2, 30)
                    + packet("reconnected_settled", 26, 3, 30) + packet("reconnected_settled", 33, 4, 30))
            rows[-1].update(value)
            report = compare.compare(rows)
            window, = report["offline"]
            self.assertEqual(window["status"], "uncertain")
            self.assertEqual(window["issues"], [flag])
            self.assertEqual(window["elapsed_s"], 40)
            self.assertEqual(window["sleep_delta_s"], 30)
            self.assertIn(flag, "\n".join(compare.text(report)))
        rows[3].update(late_cable_break=True, mixed=True)
        self.assertEqual(compare.compare(rows[:4])["offline"][0]["status"], "uncertain")

    def test_missing_confirmation(self):
        start = packet("unplugged", 10, 1) + packet("reconnected", 20, 2, 30)
        end = packet("reconnected_settled", 33, 4, 30)
        for label in ("resume_online", "reconnected_settled"):
            middle = packet(label, 26, 3, 30)
            for keep, issue in ((middle[:1], "boundary_only"), (middle[1:], "missing_boundary"),
                                ([], "sequence_gap")):
                window, = compare.compare(start + keep + end)["offline"]
                self.assertEqual(window["status"], "uncertain")
                self.assertEqual(window["issues"], [issue])
                self.assertEqual((window["elapsed_s"], window["sleep_delta_s"]), (40, 30))
        # A lost confirmation can precede a second unplug. The sequence
        # gap is visible only at the start of the new interval.
        following = packet("unplugged", 40, 4, 30, interval=2)
        first, second = compare.compare(start + following)["offline"]
        self.assertEqual((first["status"], second["status"]), ("uncertain", "open"))
        self.assertEqual(first["issues"], ["sequence_gap"])
        self.assertEqual((first["elapsed_s"], first["sleep_delta_s"]), (40, 30))

    def test_loss_at_next_unplug(self):
        start = packet("unplugged", 10, 1) + packet("reconnected", 20, 2)
        for trigger in ("overflow", "truncated", "netlink_error", "retry"):
            following = packet("unplugged", 23, 3, interval=2)
            for entry in following:
                entry["trigger"] = trigger
            following[-1]["uevents"] = {"usb_read_errors": 1} if trigger == "retry" else {trigger: 1}
            for entries in (following, following[:1] if trigger != "retry" else following[1:]):
                first, second = compare.compare(start + entries)["offline"]
                self.assertEqual((first["status"], second["status"]), ("uncertain", "open"))
                self.assertEqual(first["issues"], ["event_loss_possible"])
        # No missing observations before the new boundary. Collection
        # problems *after* that point are local to the second cycle.
        following = packet("unplugged", 23, 3, interval=2)
        following[-1].update(mixed=True, omitted=["lock_stats"])
        later = packet("reconnected", 30, 4, interval=2)
        later[-1]["uevents"] = {"overflow": 1}
        for entries in (following, following[:1], following[1:]):
            first, second = compare.compare(start + entries + later)["offline"]
            self.assertEqual((first["status"], second["status"]), ("observed", "uncertain"))

    def test_final_collection(self):
        rows = packet("armed", 10, 1, interval=0) + packet("unplugged", 20, 2)
        rows[-1].update(end_clock=stamp(21, 30), mixed=True, suspend_during_ns=30 * NS)
        report = compare.compare(rows)
        self.assertFalse(report["overall"]["sleep_increased"])
        self.assertTrue(report["coverage"]["sleep_increased"])
        self.assertEqual(report["coverage"]["elapsed_s"], 41)
        self.assertEqual(report["coverage"]["sleep_delta_s"], 30)
        self.assertEqual(report["samples"][-1]["collection"]["sleep_delta_s"], 30)
        self.assertIn("collection sleep Δ=30.000000s", "\n".join(compare.text(report)))
        self.assertEqual(report["offline"][0]["status"], "open")
        self.assertIsNone(compare.compare(rows[:-1])["coverage"])
        self.assertTrue(compare.compare(rows[2:])["coverage"]["sleep_increased"])
        rows[-1]["suspend_during_ns"] = 0
        self.assertIsNone(compare.compare(rows)["coverage"]["sleep_increased"])

    def test_sleep_after_reconnect_is_separate(self):
        rows = packet("unplugged", 10, 1) + packet("reconnected", 20, 2)
        rows[-1].update(end_clock=stamp(21, 30), mixed=True, suspend_during_ns=30 * NS)
        report = compare.compare(rows)
        self.assertEqual(report["coverage"]["sleep_delta_s"], 30)
        self.assertEqual(report["offline"][0]["sleep_delta_s"], 0)
        self.assertEqual(report["offline"][0]["status"], "uncertain")

    def test_inconsistent_intermediate_clock(self):
        rows = packet("unplugged", 10, 1) + packet("settled", 20, 2, 20) + packet("reconnected", 55, 3, 5)
        report = compare.compare(rows)
        for window in (report["overall"], report["offline"][0]):
            self.assertEqual(window["clock_quality"], "inconsistent")
            self.assertIsNone(window["sleep_increased"])
            self.assertIn("inconsistent_clocks", window["issues"])

    def test_suspend_clock_observations(self):
        a = now(10)
        for slept, success, label in ((0, "1", "success_without_clock_growth"),
                                      (8, "0", "clock_growth_without_success"),
                                      (8, "1", None), (0, "0", None), (0, None, None)):
            b, = packet("now", 20, None, slept)
            b["stats"]["success"] = success
            report = compare.compare([a, b])
            self.assertEqual(report["overall"]["clock_observation"], label)
            if label:
                self.assertIn(label, "\n".join(compare.text(report)))
            b["clock"]["span_ns"] = 1_000_000
            self.assertIsNone(compare.compare([a, b])["overall"]["clock_observation"])

    def test_stats_across_collection(self):
        # A success may already be included in the sample's counters when
        # the clock at the start of the same sample still predates suspend.
        a, b = now(10), now(20)
        b.update(mixed=True, end_clock=stamp(21, 8), suspend_during_ns=8 * NS)
        b["stats"]["success"] = "1"
        c, = packet("now", 30, None, 8)
        c["stats"]["success"] = "1"
        report = compare.compare([a, b, c])
        self.assertTrue(report["coverage"]["sleep_increased"])
        self.assertTrue(report["samples"][1]["collection"]["sleep_increased"])
        for span in report["steps"]:
            self.assertIsNone(span["clock_observation"])
        self.assertIsNone(report["overall"]["clock_observation"])
        del b["end_clock"]
        self.assertIsNone(compare.compare([a, b])["overall"]["clock_observation"])

    def test_abox_power(self):
        a, b = now(10), now(20)
        self.assertEqual(compare.compare([a, b])["overall"]["abox_delta"],
                         {"irq": None, "runtime_active_ms": None, "runtime_suspended_ms": None})
        a.update(abox="resuming", mem_sleep="s2idle [deep]", pm_test="[none] core",
                 abox_power={"irq": "6", "irq_cpus": {"CPU0": "1", "CPU1": "5"}, "control": "auto",
                             "runtime_active_time": "1000", "runtime_suspended_time": "15440"})
        b.update(abox="active", abox_power={"irq": "9", "irq_cpus": {"CPU0": "3", "CPU1": "6"},
                                            "runtime_active_time": "11000", "runtime_suspended_time": "15440"})
        report = compare.compare([a, b])
        self.assertEqual(report["overall"]["abox_delta"],
                         {"irq": 3, "runtime_active_ms": 10000, "runtime_suspended_ms": 0})
        self.assertEqual(report["samples"][0]["pm_test"], "[none] core")
        self.assertEqual(report["samples"][0]["abox_power"]["control"], "auto")
        self.assertIn("mem_sleep=s2idle [deep], ABOX=resuming", "\n".join(compare.text(report)))
        b["abox_power"]["runtime_active_time"] = "0"
        self.assertIsNone(compare.compare([a, b])["overall"]["abox_delta"]["runtime_active_ms"])
        for irq, cpus in (("6", {"CPU0": "6"}), ("6", {"CPU0": "2", "CPU1": "4"}),
                          ("6", {"CPU0": "1", "CPU2": "5"}), ("6", None),
                          ("8", {"CPU0": "2", "CPU1": "5"}), ("10", {"CPU0": "2", "CPU1": "?"})):
            middle = now(15)
            middle["abox_power"] = {"irq": irq, "irq_cpus": cpus}
            result = compare.compare([a, middle, b])
            self.assertIsNone(result["overall"]["abox_delta"]["irq"])
            self.assertIsNone(result["steps"][0]["abox_delta"]["irq"])

    def test_intermediate_reset(self):
        rows = packet("unplugged", 10, 1) + packet("settled", 20, 2) + packet("reconnected", 55, 3)
        for row, value in zip(rows[1::2], (10, 1, 12)):
            row["stats"]["success"] = row["suspend attempts"] = str(value)
            row["supply_wakeups"] = {"usb": str(value)}
            row["usb"]["dwc3"]["runtime_suspended_time"] = str(value)
            row["suspend_threads"] = {"8": {"start_ticks": "5", "voluntary_ctxt_switches": str(value)}}
            row.update(table(lock("1", value), lock("2", 16)))
        rows[3].update(table(lock("1", 1)))
        report = compare.compare(rows)
        for window in (report["overall"], report["offline"][0]):
            self.assertIsNone(window["kernel"]["success"])
            self.assertIsNone(window["android"]["suspend attempts"])
            self.assertIsNone(window["supply_wakeups"]["usb"])
            self.assertIsNone(window["runtime_suspended_ms"]["dwc3"])
            self.assertIsNone(window["suspend_threads"]["8"]["voluntary"])
            self.assertEqual(window["wakelocks"]["resets"], 1)
            self.assertEqual(window["wakelocks"]["disappeared"], 1)
            self.assertEqual(window["wakelocks"]["matched"], 0)
        self.assertEqual(report["steps"][1]["kernel"]["success"], 11)

    def test_upower_lag(self):
        idle = packet("idle", 12, 1)
        idle[1]["upower"] = {"on_battery": False, "DisplayDevice": {"State": 2},
                             "line_online": {"line_power_usb": True}, "line_updated": {"line_power_usb": 123}}
        data = compare.compare(idle)["samples"][0]
        self.assertEqual(data["discrepancies"], ["usb", "discharging_with_OnBattery=false"])
        self.assertEqual(data["upower"]["line_updated"], {"line_power_usb": 123})
        idle[1]["upower"]["line_online"]["line_power_usb"] = False
        idle[1]["upower"]["on_battery"] = True
        self.assertEqual(compare.status(compare.samples(idle)[0])["discrepancies"], [])
        self.assertIsNone(compare.compare([now(18)])["samples"][0]["discrepancies"])

    def test_login1_evidence(self):
        rows = packet("unplugged", 10, 1) + packet("reconnected", 12, 2, 60)
        for r in rows[:2]:
            r["login1"] = {"status": "subscribed", "enter": 0, "leave": 0}
        for r in rows[2:]:
            r["login1"] = {"status": "subscribed", "enter": 1, "leave": 1, "last_leave": stamp(12, 60)}
        result = compare.compare(rows)
        self.assertEqual(result["samples"][1]["login1"], rows[-1]["login1"])
        self.assertIn("login1 enter/leave=1/1", "\n".join(compare.text(result)))
        self.assertTrue(result["offline"][0]["sleep_increased"])

    def test_kernel_evidence(self):
        row = now(12)
        fail = "[  2.123456] Freezing of tasks failed after 20s (wq_busy=0): PRIVATE"
        row["freezer"]["kernel"] = [fail, "[  3.000000] audio.service   D bla"]
        row["pm_log"] = [fail, "[   4.500123] Freezing of tasks aborted", "no timestamp"]
        row["usb"]["events"] = ["[   1.500100] ccic notify:    id=ID_USB src=CCIC dest=USB status=DETACH"]
        report = compare.compare([row])
        self.assertEqual(report["evidence"], [(1.5001, "status=DETACH"), (2.123456, "Freezing of tasks failed"),
                                              (2.123456, "wq_busy=0"), (3.0, "audio.service D"),
                                              (4.500123, "Freezing of tasks aborted")])
        self.assertNotIn("PRIVATE", json.dumps(report))

    def test_usb_release_evidence(self):
        a, b = now(50), now(90)
        expected = ["otg_notify_state+ event=vbus(1), enable=off", "otg_notify_state usb notify is blocked",
                    "otg_notify_state- event=vbus, cable=none", "Turn off gadget",
                    "dwc3_otg_phy_enable phy control=1 owner=0 (usb:0 dp:1) on=0",
                    "disconnect completion timeout", "vbus disconnect failed", "OTG SM: cannot stop gadget"]
        messages = [*expected, expected[0].replace("vbus", "vbus(virtual)"), expected[2] + "(virtual)",
                    expected[4].replace("owner=0", "owner=1"), expected[4][:-1] + "1", expected[4] + "1"]
        a["usb"]["kernel"] = [f"[ {i}.234000] {v}" for i, v in enumerate(messages)]
        b["usb"]["kernel"] = [s + ". cause PRIVATE" for s in a["usb"]["kernel"]]
        report = compare.compare([a, b])
        self.assertEqual(report["evidence"], [(float(f"{i}.234"), v) for i, v in enumerate(expected)])
        self.assertNotIn("PRIVATE", json.dumps(report))

    def test_freezer_evidence(self):
        row = now(50)
        failure = ("[ 31.376444] Freezing user space processes failed after 20.002 seconds "
                   "(1 tasks refusing to freeze, wq_busy=0):")
        row["freezer"]["kernel"] = [
            failure, "[ 31.377222] task:audio.service   state:D stack:0     pid:86    tgid:86    ppid:1",
            "[ 31.377223] task:audio.service   state:S",
            "[ 31.377224] myaudio.service D",
            "[ 31.377225] wq_busy=10",
            "[ 31.377226] [<1234>] snd_ctl_add+0x30/0x80 PRIVATE",
            "[ 34.123456] Freezing remaining freezable tasks aborted",
            "[ 40.123456] Freezing of tasks failed after 20.000 seconds (0 tasks refusing to freeze, wq_busy=1):",
        ]
        row["pm_log"] = [
            "[ 10.001000] active wakeup source: dwc3-otg",
            "[ 10.002000] last active wakeup source: usb_notify",
            "[ 10.003000] other active wakeup source: PRIVATE",
            "[ 10.004000] active wakeup source: usb_notify PRIVATE",
            "[ 11.368374] PM: suspend entry (s2idle)",
            "[ 11.373659] Freezing user space processes",
            failure, "[ 31.379421] PM: suspend exit",
            "[ 34.123450] PM: Wakeup pending, aborting suspend",
        ]
        row["usb"]["kernel"] = [row["pm_log"][-1]]
        report = compare.compare([row])
        self.assertEqual(report["evidence"], [
            (10.001, "active wakeup source: dwc3-otg"), (10.002, "last active wakeup source: usb_notify"),
            (11.368374, "PM: suspend entry"), (31.376444, "Freezing user space processes failed"),
            (31.376444, "wq_busy=0"), (31.377222, "audio.service D"), (31.377226, "snd_ctl_add"),
            (31.379421, "PM: suspend exit"), (34.12345, "PM: Wakeup pending, aborting suspend"),
            (34.123456, "Freezing remaining freezable tasks aborted"),
            (40.123456, "Freezing of tasks failed"), (40.123456, "wq_busy=1"),
        ])
        self.assertNotIn("PRIVATE", json.dumps(report))

    def test_success_preserves_previous_freeze_error(self):
        a, b, c = now(10), now(32), now(42)
        for sample in (b, c):
            sample["stats"].update(fail="1", failed_freeze="1", last_failed_step="freeze",
                                   last_failed_errno="-16", last_failed_dev="PRIVATE")
        c["stats"]["success"] = "1"
        report = compare.compare([a, b, c])
        self.assertEqual(report["steps"][0]["kernel"], {"success": 0, "fail": 1, "failed_freeze": 1})
        self.assertEqual(report["steps"][1]["kernel"], {"success": 1, "fail": 0, "failed_freeze": 0})
        self.assertEqual(report["samples"][2]["stats"]["last_failed_step"], "freeze")
        self.assertEqual(report["samples"][2]["stats"]["last_failed_errno"], "-16")
        self.assertNotIn("PRIVATE", json.dumps(report))

    def test_counters_independent(self):
        a, b = now(12), now(18)
        a.update({"suspend attempts": "2", "failed suspends": "1", "total suspend time": "9 ms"})
        b.update({"suspend attempts": "5", "total suspend time": "1000ms",
                  "suspend_control": {"status": "bad_header", "summary": "partial"}})
        a["stats"].update(success="3", fail=None)
        b["stats"].update(failed_freeze="1", fail="2")
        diff = compare.compare([a, b])["overall"]
        self.assertEqual(diff["android"], {"suspend attempts": 3, "failed suspends": None,
                                           "short suspends": None, "total suspend time": 991,
                                           **dict.fromkeys(compare.EXTRA)})
        self.assertEqual(diff["summary"], ["unverified", "partial"])
        self.assertEqual(diff["kernel"], {"failed_freeze": 1, "fail": None, "success": None})
        self.assertEqual(diff["counter_quality"]["service"], "legacy")

    def test_two_backoffs_then_success(self):
        a, b, c = android_sample(10), android_sample(52, 2), android_sample(64, 3)
        for row in (b, c):
            row["stats"].update(fail="2", failed_freeze="2")
            row.update({"failed suspends": "2", "new backoffs": "1", "backoff continuations": "1",
                        "failed suspend overhead": "40003  ms", "total sleep time between suspends": "300ms"})
        c["stats"]["success"] = "1"
        c["total sleep time between suspends"] = "700 ms"
        c["suspend_threads"]["8562"] = {"Name": "Binder:61_2", "start_ticks": "34060"}
        report = compare.compare([a, b, c])
        first, second = report["steps"]
        self.assertEqual(report["overall"]["counter_quality"]["service"], "matched")
        self.assertEqual(report["samples"][2]["android"]["total sleep time between suspends"], 700)
        self.assertEqual(first["android"]["failed suspend overhead"], 40003)
        self.assertEqual(first["android"]["new backoffs"], 1)
        self.assertEqual(first["android"]["backoff continuations"], 1)
        self.assertEqual(first["android"]["total sleep time between suspends"], 300)
        self.assertEqual(second["android"]["total sleep time between suspends"], 400)
        self.assertEqual(second["android"]["failed suspends"], 0)
        self.assertEqual(second["android"]["total suspend time"], 0)
        self.assertEqual(second["clock_observation"], "success_without_clock_growth")
        self.assertIn("new backoffs=1", "\n".join(compare.text(report)))

    def test_android_restart(self):
        a = android_sample(10, 2)
        for b in (android_sample(20, 5, pid="5073"), android_sample(20, 5, ticks="600")):
            for old in (False, True):
                if old:
                    del b["suspend_control"]["service"]
                b["stats"]["success"] = "1"
                for rows in ([a, b], [a, b, android_sample(30, 8)]):
                    span = compare.compare(rows)["overall"]
                    self.assertEqual(span["counter_quality"]["service"], "changed")
                    self.assertTrue(all(v is None for v in span["android"].values()))
                    self.assertIsNone(span["wakelocks"]["total_ms"]["Native"])
                    self.assertEqual(span["wakelocks"]["native_excluded"], 1)
                    self.assertGreater(span["wakelocks"]["total_ms"]["Kernel"], 0)
                    self.assertEqual(span["wakelocks"]["matched"], 1)
                self.assertEqual(compare.compare([a, b])["overall"]["kernel"]["success"], 1)

    def test_uncertain_android_identity(self):
        a, b = android_sample(10, 1), android_sample(20, 3)
        for state in ("ambiguous", "changed", "unavailable", "matched"):
            b["suspend_control"]["service"] = {"status": state}
            d = compare.compare([a, b])["overall"]
            self.assertEqual(d["counter_quality"]["service"], state if state != "matched" else "unavailable")
            self.assertIsNone(d["android"]["suspend attempts"])
        del b["suspend_control"]["service"]
        del b["suspend_threads"]["4495"]["start_ticks"]
        d = compare.compare([a, b])["overall"]
        self.assertEqual(d["counter_quality"]["service"], "legacy")
        self.assertEqual(d["android"]["suspend attempts"], 2)

    def test_legacy_pid_change_without_ticks(self):
        a = android_sample(10, 2)
        b = android_sample(20, 5, pid="5073")
        for row in (b, a):
            del row["suspend_control"]["service"]
            for leader in row["suspend_threads"].values():
                del leader["start_ticks"]
            diff = compare.compare([a, b])["overall"]
            self.assertEqual(diff["counter_quality"]["service"], "changed")
            self.assertIsNone(diff["android"]["suspend attempts"])
            self.assertEqual(diff["wakelocks"]["total_ms"], {"Kernel": 30, "Native": None})

    def test_missing_service_inside_matched_endpoints(self):
        a, b, c = android_sample(10, 2), now(20), android_sample(30, 5)
        for state in (None, "unavailable"):
            if state:
                b["suspend_control"] = {"service": {"status": state}}
            diff = compare.compare([a, b, c])["overall"]
            self.assertEqual(diff["counter_quality"]["service"], "partial")
            self.assertEqual(diff["counter_quality"]["interior_unverified"]["android"], 1)
            self.assertEqual(diff["android"]["suspend attempts"], 3)
            self.assertEqual(diff["wakelocks"]["total_ms"], {"Kernel": 60, "Native": 20})
        b["suspend_threads"] = {"5555": {"Name": "suspend@1.0-ser"}}
        diff = compare.compare([a, b, c])["overall"]
        self.assertEqual(diff["counter_quality"]["service"], "changed")
        self.assertIsNone(diff["android"]["suspend attempts"])
        self.assertEqual(diff["wakelocks"]["native_excluded"], 1)

    def test_android_reset_excludes_group(self):
        for key in compare.COUNTERS + compare.EXTRA:
            a, b, c = android_sample(10, 2), android_sample(20, 5), android_sample(30, 10)
            unit = " ms" if key in compare.MILLISECONDS else ""
            a[key], b[key], c[key] = "1" + unit, "0" + unit, "2" + unit
            c["stats"]["success"] = "1"
            for span in (compare.compare([a, b])["overall"], compare.compare([a, b, c])["overall"]):
                self.assertEqual(span["counter_quality"]["android_resets"], [key])
                self.assertEqual(span["android"], dict.fromkeys(compare.COUNTERS + compare.EXTRA))
                self.assertEqual(span["wakelocks"]["native_excluded"], 1)
            self.assertEqual(compare.compare([a, b, c])["overall"]["kernel"]["success"], 1)

    def test_pm_reset_and_missing_middle(self):
        a, b, c = android_sample(10, 2), android_sample(20, 3), android_sample(30, 5)
        a["stats"].update(success="5", fail="8")
        b["stats"].update(success=None, fail="0")
        c["stats"].update(success="6", fail="9")
        del b["suspend attempts"]
        b["suspend_control"].update(summary="invalid", extended="partial")
        diff = compare.compare([a, b, c])["overall"]
        self.assertEqual(diff["counter_quality"]["interior_unverified"], {"kernel": 1, "android": 1, "extended": 1})
        self.assertEqual(diff["counter_quality"]["kernel_resets"], ["fail"])
        self.assertEqual(diff["android"]["suspend attempts"], 3)
        self.assertIsNone(diff["clock_observation"])
        self.assertIsNone(diff["kernel"]["fail"])
        self.assertEqual(diff["kernel"]["success"], 1)

    def test_pm_observation_needs_all_counters(self):
        for field in compare.KERNEL:
            for index in range(3):
                rows = [now(10), now(20), now(30)]
                rows[-1]["stats"]["success"] = "1"
                del rows[index]["stats"][field]
                span = compare.compare(rows)["overall"]
                self.assertIsNone(span["clock_observation"])
                self.assertEqual(span["counter_quality"]["interior_unverified"]["kernel"], int(index == 1))
                if field != "success" or index == 1:
                    self.assertEqual(span["kernel"]["success"], 1)

    def test_tid_reuse(self):
        t = {"Name": "Binder:61_2", "start_ticks": "34060", "sleep_start_ms": "340676.126930",
             "voluntary_ctxt_switches": "2", "nonvoluntary_ctxt_switches": "0"}
        old = {"8562": t, "4501": {**t, "start_ticks": "546"}, "123": t}
        new = {"8562": t, "4501": {**t, "start_ticks": "550"}, "101": t}
        result = compare.threads(old, new)
        self.assertEqual(result["8562"]["voluntary"], 0)
        self.assertIsNone(result["8562"]["exec_runtime_ns"])
        old["8562"] = {**t, "exec_runtime_ns": "672577"}
        new["8562"] = {**t, "exec_runtime_ns": "673001"}
        self.assertEqual(compare.threads(old, new)["8562"]["exec_runtime_ns"], 424)
        middle = {"8562": {**t, "exec_runtime_ns": "121"}}
        self.assertIsNone(compare.threads(old, new, [middle])["8562"]["exec_runtime_ns"])
        self.assertEqual(result["8562"]["sleep_start_ms"], ["340676.126930"] * 2)
        for key in ("4501", "101", "123"):
            self.assertEqual(result[key], {"identity": "unmatched"})
        for item in ({**t, "start_ticks": None}, {**t, "pid": "111"}):
            self.assertEqual(compare.threads({"1": t}, {"1": item})["1"], {"identity": "unmatched"})
        self.assertIsNone(compare.threads({}, None))

    def test_namespace_identities(self):
        a = {"8562": dict(Name="Binder:61_2", start_ticks="34060", ns_pid="61", ns_tid="1472")}
        b = {"8562": dict(Name="Binder:61_2", start_ticks="34060")}
        self.assertNotIn("ns_tid", compare.threads(a, b)["8562"])
        self.assertEqual(compare.threads(a, a, [b])["8562"]["ns_tid"], "1472")
        for k in ("ns_tid", "ns_pid"):
            middle = {"8562": {**a["8562"], k: "555"}}
            self.assertEqual(compare.threads(a, a, [middle])["8562"], {"identity": "unmatched"})
        first, last = android_sample(10, 1), android_sample(20, 2)
        first["suspend_control"]["service"]["ns_pid"] = "61"
        self.assertEqual(compare.service_identity([first, last]), "matched")
        last["suspend_control"]["service"]["ns_pid"] = "75"
        self.assertEqual(compare.service_identity([first, last]), "changed")

    def test_namespace_missing_on_second_status_read(self):
        first, last = android_sample(10, 1), android_sample(20, 4)
        first["suspend_control"]["service"]["ns_pid"] = "61"
        first["suspend_threads"]["4495"].update(ns_pid="61", ns_tid="61")
        last["suspend_threads"]["4495"].update(ns_pid="75", ns_tid="75")
        last["stats"]["success"] = "1"
        for service_ns in (None, "61", "75"):
            if service_ns:
                last["suspend_control"]["service"]["ns_pid"] = service_ns
            span = compare.compare([first, last])["overall"]
            self.assertEqual(span["counter_quality"]["service"], "changed")
            self.assertEqual(span["suspend_threads"]["4495"], {"identity": "unmatched"})
            self.assertIsNone(span["android"]["suspend attempts"])
            self.assertEqual(span["wakelocks"]["total_ms"], {"Kernel": 30, "Native": None})
            self.assertEqual(span["kernel"]["success"], 1)


class LockTest(unittest.TestCase):
    def test_identity_and_active_time(self):
        a = table(lock("0", 10, "repowerd"), lock("115", 100), lock("160", 110), lock("---", 225, "usb"))
        b = table(lock("160", 120), lock("115", 400), lock("---", 230, "usb"), lock("0", 10, "repowerd"))
        b["lock_stats"][1][3] = "Active"
        diff = compare.wakelocks(a, b)
        self.assertEqual(diff["quality"], ["ok", "ok"])
        self.assertEqual(diff["matched"], 4)
        self.assertEqual(diff["total_ms"], {"Kernel": 5, "Native": 310})
        self.assertEqual([x["pid"] for x in diff["changes"]], ["115", "160", "---"])
        self.assertIsNone(diff["changes"][0]["wakeup_count"])

    def test_resets_and_missing(self):
        a = {"lock_stats": [lock("10", 50), lock("11", 60), lock("12", 10), lock("---", 80)]}
        b = table(lock("10", 49), lock("11", 70), lock("13", 8), lock("---", 81), status="partial")
        b["lock_stats"][1][4] = "0"
        b["lock_stats"][-1][6] = "1"
        diff = compare.wakelocks(a, b)
        self.assertEqual(diff["quality"], ["legacy", "partial"])
        self.assertEqual((diff["resets"], diff["unmatched"], diff["matched"]), (3, 2, 0))
        self.assertEqual(diff["changes"], [])

    def test_duplicate_and_invalid(self):
        a = table(lock("0", 11), lock("1", 10))
        for bad in [lock("0", 12), lock("0", 12)[:4], [*lock("0", 12)[:-1], None]]:
            b = table(lock("0", 13), lock("1", 12), bad)
            diff = compare.wakelocks(a, b)
            self.assertEqual(diff["matched"], 1)
            self.assertEqual(diff["total_ms"]["Native"], 2)
        for column, value in [(0, ""), (1, str(1 << 31)), (2, "BAD"), (3, "unknown"), (4, "-1"),
                              (5, "32us"), (5, str(1 << 63) + "ms"), (6, "1")]:
            invalid = lock("0", 15)
            invalid[column] = value
            self.assertEqual(compare.lock_table(table(invalid)), ({}, "partial"))

    def test_prefix_and_truncation(self):
        item = lock("0", 11, "a" * 48)
        self.assertTrue(compare.lock_table(table(item))[0])
        for row in (table(item, names_truncated=True), {"lock_stats": [item]},
                    {**table(item, duplicate_rows=1), "lock_stats_truncated": True}):
            self.assertFalse(compare.lock_table(row)[0])
        truncated = dict(table(item, rows=129), lock_stats_truncated=True)
        self.assertEqual(compare.lock_table(truncated)[1], "partial")

    def test_missing_duplicate_checks(self):
        a = table(lock("---", 10, "X"))
        row = lock("---", 20, "X")
        for b in ({"lock_stats": [row], "lock_stats_truncated": True},
                  table(row, status="partial", invalid=1)):
            diff = compare.wakelocks(a, b)
            self.assertEqual(diff["quality"], ["ok", "ambiguous"])
            self.assertEqual(diff["matched"], 0)
            self.assertIsNone(diff["total_ms"]["Kernel"])
        for b in (dict(table(row, status="partial", rows=129), lock_stats_truncated=True),
                  table(row, status="partial", invalid=1, invalid_duplicates=0),
                  table(row, status="partial", invalid=1, rows=2, invalid_duplicates=1)):
            diff = compare.wakelocks(a, b)
            self.assertEqual(diff["quality"], ["ok", "partial"])
            self.assertEqual(diff["matched"], 1)
            self.assertEqual(diff["total_ms"]["Kernel"], 10)


if __name__ == "__main__":
    unittest.main()
