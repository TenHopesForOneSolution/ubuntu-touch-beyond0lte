"""Replay USB transitions without a phone, D-Bus connection or netlink socket."""

import contextlib
import errno
import io
import json
import subprocess
import unittest
from unittest.mock import Mock, patch

import idle


DETACH = "[   50.464906] ccic notify:    id=ID_USB src=CCIC dest=USB status=DETACH"
ATTACH = "[   51.956979] ccic notify:    id=ID_USB src=CCIC dest=USB status=ATTACH_UFP"
CHANGE = b"ACTION=change\0SUBSYSTEM=power_supply\0POWER_SUPPLY_NAME=usb\0POWER_SUPPLY_ONLINE="
HEADER = (" | NAME | PID | TYPE | STATUS | ACTIVE COUNT | TOTAL TIME | MAX TIME | EVENT COUNT |"
          " WAKEUP COUNT | EXPIRE COUNT | PREVENT SUSPEND TIME | LAST CHANGE | ")
NATIVE = "| repowerd | 0 | Native | Inactive | 110 | 1837129ms | 324876ms | --- | --- | --- | --- | 30207863ms |"
KERNEL = "| wlan_rx_wake | --- | Kernel | Active | 4218 | 2307940ms | 21013ms | 11767 | 9 | 4217 | 0ms | 30497502ms |"
SUMMARY = ("Suspend Info:", "suspend attempts: 3", "failed suspends: 2", "short suspends: 1",
           "total suspend time: 123 ms")
EXTRA = ("short suspend time: 123 ms", "suspend overhead: 321 ms", "failed suspend overhead: 40009 ms",
         "new backoffs: 1", "backoff continuations: 1", "total sleep time between suspends: 700 ms")


class SuspendControlTest(unittest.TestCase):
    def dump(self, *lines, error=None):
        with patch.object(subprocess, "check_output", return_value="\n".join(lines),
                          side_effect=error) as query:
            result = idle.suspend_control()
        query.assert_called_once_with(("/system/bin/dumpsys", "suspend_control_internal",
                                       "--wakelocks", "--suspend_controls"),
                                      text=True, errors="replace", timeout=5, stderr=subprocess.DEVNULL)
        return result

    def test_errors(self):
        for error, expected in (
                (subprocess.TimeoutExpired("cmd", 5, output=b"PRIVATE"), {"error": "timeout"}),
                (subprocess.CalledProcessError(1, "cmd", output="PRIVATE"), {"error": "exit", "returncode": 1}),
                (OSError(errno.ENOENT, "PRIVATE"), {"error": "os", "errno": errno.ENOENT})):
            result = self.dump(error=error)
            self.assertEqual(result["suspend_control"], {"status": "error", **expected})
            self.assertEqual(result["lock_stats"], [])
            self.assertNotIn("PRIVATE", json.dumps(result))

    def test_header(self):
        self.assertEqual(self.dump("  ")["suspend_control"]["status"], "no_output")
        for header in ("", "Permission Denial", HEADER.replace("WAKEUP COUNT", "EVENT COUNT")):
            result = self.dump(header, KERNEL, "suspend attempts: 7")
            self.assertEqual(result["suspend_control"], {"status": "bad_header", "header": False, "rows": 0,
                                                        "summary": "missing"})
            self.assertEqual(result["locks"], {})
            self.assertNotIn("suspend attempts", result)
        self.assertEqual(self.dump(HEADER, " ---- ", "Wakeups:", KERNEL)["suspend_control"],
                         {"status": "empty", "header": True, "rows": 0, "summary": "missing"})
        self.assertEqual(self.dump(HEADER, KERNEL)["suspend_control"],
                         {"status": "partial", "header": True, "rows": 1, "summary": "missing", "incomplete": True})

    def test_summary_is_separate(self):
        extra = ["Wakeups:", "suspend attempts: 9", "----- Suspend Stats -----", "failed suspends: 8"]
        no_summary = self.dump(HEADER, KERNEL, *extra)
        self.assertEqual(no_summary["suspend_control"]["summary"], "missing")
        self.assertNotIn("suspend attempts", no_summary)
        self.assertNotIn("failed suspends", no_summary)
        good = self.dump(HEADER, KERNEL, *extra, *SUMMARY)
        self.assertEqual(good["suspend attempts"], "3")
        self.assertEqual(good["failed suspends"], "2")
        self.assertEqual(self.dump(HEADER, KERNEL, *SUMMARY[:-1])["suspend_control"]["summary"], "partial")
        repeated = self.dump(HEADER, KERNEL, *SUMMARY, "suspend attempts: 7", "suspend attempts: 8")
        self.assertNotIn("suspend attempts", repeated)
        self.assertEqual(repeated["suspend_control"]["summary"], "invalid")
        self.assertEqual(repeated["suspend_control"]["status"], "ok")
        repeated = self.dump(HEADER, KERNEL, *SUMMARY, *SUMMARY)
        self.assertEqual(repeated["suspend_control"]["summary"], "duplicate")
        self.assertFalse(any(key in repeated for key in idle.SUSPEND_COUNTERS))
        self.assertEqual(self.dump("bad header", *SUMMARY)["suspend attempts"], "3")

    def test_suspend_details(self):
        for n in range(len(EXTRA) + 1):
            result = self.dump(HEADER, NATIVE, *SUMMARY, *EXTRA[:n])
            self.assertEqual(result["suspend_control"]["summary"], "ok")
            self.assertEqual(result["suspend_control"]["extended"],
                             "missing" if not n else "ok" if n == len(EXTRA) else "partial")
            self.assertEqual({k: result[k] for k in idle.SUSPEND_EXTRA if k in result},
                             dict(item.split(": ") for item in EXTRA[:n]))
        for value in ("123  ms", "123ms", "123\tms"):
            result = self.dump(HEADER, NATIVE, *SUMMARY[:-1], "total suspend time: " + value,
                               "short suspend time: " + value, *EXTRA[1:])
            self.assertEqual(result["total suspend time"], "123 ms")
            self.assertEqual(result["short suspend time"], "123 ms")
        repeated = self.dump(HEADER, KERNEL, *SUMMARY, *EXTRA, "Suspend Info:")
        self.assertFalse(any(key in repeated for key in idle.SUSPEND_EXTRA))

    def test_invalid_details(self):
        for item in EXTRA:
            key, value = item.split(": ")
            unit = " ms" if value.endswith(" ms") else ""
            for bad in ("-1" + unit, str(1 << 63) + unit, "99 s", "5" if unit else "99 ms", "PRIVATE", None):
                with self.subTest(key=key, bad=bad):
                    lines = [field for field in EXTRA if field != item]
                    lines.extend([item, item] if bad is None else [f"{key}: {bad}"])
                    result = self.dump(HEADER, KERNEL, *SUMMARY, *lines)
                    self.assertNotIn(key, result)
                    self.assertEqual(result["suspend_control"]["summary"], "ok")
                    self.assertEqual(result["suspend_control"]["status"], "ok")
                    self.assertEqual(result["suspend_control"]["extended"], "invalid")
                    self.assertNotIn("PRIVATE", json.dumps(result))

    def test_service_identity_around_dumpsys(self):
        from pathlib import Path
        leader = {"Name": "suspend@1.0-ser", "start_ticks": "545"}
        worker = {"Name": "Binder:61_2", "start_ticks": "34060"}
        for before, after, end, status in (
                (["4495"], ["4495"], leader, "matched"),
                (["4495"], ["4495"], dict(leader, start_ticks="600"), "changed"),
                (["4495"], ["4502"], leader, "changed"),
                (["4495"], ["4495"], None, "unavailable"),
                (["4495"], ["4495"], worker, "unavailable"),
                (["4495"], ["4495"], {"Name": leader["Name"]}, "unavailable"),
                ([], ["4495"], leader, "unavailable"),
                (["4495"], [], leader, "unavailable"),
                (["4495"], ["4495", "7000"], leader, "ambiguous"),
                (["4495", "7000"], ["4495"], leader, "ambiguous")):
            calls = []

            def tasks(path):
                if path.parent.name == "task":
                    return worker if path.name == "8562" else leader
                return end

            def lookup(*args):
                calls.append(args[0])
                return before if len(calls) == 1 else after

            def dump():
                calls.append("dumpsys")
                return {"suspend_control": {"summary": "ok"}}

            with self.subTest(before=before, after=after, end=end), \
                    patch.object(idle, "output", side_effect=lookup), \
                    patch.object(idle.Path, "glob", return_value=[Path("task/8562"), Path("task/4495")]), \
                    patch.object(idle, "task_info", side_effect=tasks), \
                    patch.object(idle, "suspend_control", side_effect=dump):
                result = idle.suspend_sample()
                self.assertEqual(calls, ["pgrep", "dumpsys", "pgrep"])
                service = result["suspend_control"]["service"]
                self.assertEqual(service["status"], status)
                if status == "matched":
                    self.assertEqual(service, {"status": "matched", "pid": "4495", "start_ticks": "545"})
                    self.assertEqual(result["suspend_threads"]["8562"], worker)
                else:
                    self.assertNotIn("pid", service)

    def test_service_namespace_around_dumpsys(self):
        leader = {"Name": "suspend@1.0-ser", "start_ticks": "545", "ns_pid": "61", "ns_tid": "61"}
        for ns, status in (("61", "matched"), ("75", "changed"), (None, "matched")):
            after = {k: v for k, v in leader.items() if not k.startswith("ns_")}
            if ns:
                after.update(ns_pid=ns, ns_tid=ns)
            with self.subTest(ns=ns), patch.object(idle, "suspend_pids", return_value=["4495"]), \
                    patch.object(idle.Path, "glob", return_value=[idle.Path("task/4495")]), \
                    patch.object(idle, "task_info", side_effect=[leader, after]), \
                    patch.object(idle, "suspend_control", return_value={"suspend_control": {}}):
                result = idle.suspend_sample()
                service = result["suspend_control"]["service"]
                self.assertEqual(service["status"], status)
                self.assertEqual(service.get("ns_pid"), ns if status == "matched" else None)
                self.assertEqual(result["suspend_threads"]["4495"]["ns_pid"], "61")

    def test_aidl_ranges(self):
        for value in (str(1 << 63), str(1 << 64), "-1", "3.2"):
            result = self.dump(HEADER, KERNEL.replace("2307940", value), *SUMMARY[:-1],
                               f"total suspend time: {value} ms")
            self.assertEqual(result["suspend_control"]["invalid"], 1)
            self.assertEqual(result["suspend_control"]["summary"], "invalid")
            self.assertNotIn("total suspend time", result)
        result = self.dump(HEADER, NATIVE.replace(" 0 ", " 2147483648 "),
                           KERNEL.replace("4218", str((1 << 63) - 1)), *SUMMARY)
        self.assertEqual(result["suspend_control"]["rows"], 1)
        self.assertEqual(result["lock_stats"][0][4], "9223372036854775807")

    def test_rows(self):
        result = self.dump(" | WAKELOCK STATS | ", HEADER, "-----", NATIVE, KERNEL,
                           NATIVE.replace(" 0 ", " 115 ").replace("Inactive", "Active"), *SUMMARY)
        self.assertEqual(result["suspend_control"], {"status": "ok", "header": True, "rows": 3,
                                                    "summary": "ok", "extended": "missing"})
        self.assertEqual(result["locks"], {"repowerd": "Active", "wlan_rx_wake": "Active"})
        self.assertEqual(result["lock_stats"][0], ["repowerd", "0", "Native", "Inactive", "110", "1837129ms", "---"])
        self.assertEqual(result["lock_stats"][1], ["wlan_rx_wake", "---", "Kernel", "Active", "4218", "2307940ms", "9"])
        self.assertEqual(result["lock_stats"][2][1], "115")
        self.assertEqual([result[k] for k in idle.SUSPEND_COUNTERS], ["3", "2", "1", "123 ms"])

    def test_invalid(self):
        result = self.dump(HEADER, NATIVE, KERNEL.replace("2307940ms", "2307940us"),
                           KERNEL.replace(" 9 ", " --- "), KERNEL[:-3], "Suspend Info:", "total suspend time: 9 s")
        self.assertEqual(result["suspend_control"], {"status": "partial", "header": True, "rows": 1,
                                                    "invalid": 3, "invalid_duplicates": 0,
                                                    "bad_units": True, "summary": "invalid",
                                                    "extended": "missing"})
        self.assertEqual(result["locks"], {"repowerd": "Inactive"})
        self.assertNotIn("total suspend time", result)
        self.assertEqual(len(result["lock_stats"]), 1)
        self.assertEqual(self.dump(HEADER, NATIVE.replace("ms", "s"))["suspend_control"]["status"], "partial")

    def test_invalid_duplicate(self):
        other = NATIVE.replace(" 0 ", " 115 ")
        for bad in (KERNEL[:-21], KERNEL.replace("2307940ms", "PRIVATE"), KERNEL.replace(" 9 ", " --- ")):
            for pair in ((KERNEL, bad), (bad, KERNEL)):
                sample = self.dump(HEADER, *pair, NATIVE, other, *SUMMARY)
                self.assertEqual(sample["suspend_control"]["invalid_duplicates"], 1)
                self.assertEqual(sample["suspend_control"]["rows"], 3)
                self.assertEqual([x[1] for x in sample["lock_stats"]], ["0", "115"])
                self.assertNotIn("PRIVATE", json.dumps(sample))
        many = [NATIVE.replace(" 0 ", f" {i} ") for i in range(1, 129)]
        sample = self.dump(HEADER, NATIVE, *many, NATIVE[:-4], *SUMMARY)
        self.assertTrue(sample["lock_stats_truncated"])
        self.assertEqual(sample["suspend_control"]["invalid_duplicates"], 1)
        self.assertEqual(len(sample["lock_stats"]), 127)
        self.assertNotIn("0", [row[1] for row in sample["lock_stats"]])

    def test_collision_after_cap(self):
        prefix = "x" * 48
        row = NATIVE.replace("repowerd", prefix)
        long_row = row.replace(prefix, prefix + "2")
        repeated = self.dump(HEADER, long_row, long_row, *SUMMARY)
        self.assertEqual(repeated["lock_stats"][0][0], prefix)
        self.assertNotIn("collisions", repeated["suspend_control"])
        self.assertEqual(repeated["suspend_control"]["duplicate_rows"], 1)
        result = self.dump(HEADER, *([row] * 128), long_row, row.replace(prefix, prefix + "3"), *SUMMARY)
        self.assertEqual(result["suspend_control"], {"status": "partial", "header": True, "rows": 130,
                                                    "collisions": 1, "names_truncated": True,
                                                    "duplicate_rows": 129, "summary": "ok", "extended": "missing"})
        self.assertTrue(result["lock_stats_truncated"])
        self.assertEqual(len(result["lock_stats"]), 128)
        self.assertLess(len(json.dumps(result)), idle.JOURNAL_LIMIT)

    def test_large_table(self):
        row = NATIVE.replace("repowerd", "Я" * 48).replace("1837129", "1" * 19)
        result = self.dump(HEADER, *([row] * 128), *SUMMARY)
        raw = io.StringIO()
        with contextlib.redirect_stdout(raw):
            idle.emit(dict(result, event="idle", pm_log=["A" * 180] * 12))
        self.assertLessEqual(len(raw.getvalue().strip().encode()), idle.JOURNAL_LIMIT)
        sample = json.loads(raw.getvalue())
        self.assertEqual(sample["omitted"], ["lock_stats"])
        self.assertEqual(sample["suspend_control"]["rows"], 128)

    def test_keep_complete_rows_under_journal_limit(self):
        rows = [NATIVE.replace("repowerd", "Я" * 45 + f"{i:03d}").replace("1837129", "1" * 19)
                for i in range(128)]
        result = self.dump(HEADER, *rows, *SUMMARY, *EXTRA)
        raw = io.StringIO()
        with contextlib.redirect_stdout(raw):
            idle.emit(dict(result, event="idle", pm_log=["A" * 180] * 12))
        self.assertLessEqual(len(raw.getvalue().strip().encode()), idle.JOURNAL_LIMIT)
        emitted = json.loads(raw.getvalue())
        self.assertNotIn("omitted", emitted)
        self.assertTrue(emitted["lock_stats_truncated"])
        self.assertEqual(emitted["suspend_control"]["rows"], 128)
        self.assertEqual(emitted["suspend_control"]["status"], "partial")
        self.assertEqual(emitted["suspend_control"]["summary"], "ok")
        self.assertEqual(emitted["suspend_control"]["extended"], "ok")
        n = len(emitted["lock_stats"])
        self.assertTrue(100 < n < 128)
        self.assertEqual(emitted["lock_stats"], result["lock_stats"][:n])
        self.assertEqual(result["suspend_control"]["status"], "ok")
        emitted["lock_stats"].append(result["lock_stats"][n])
        self.assertGreater(len(json.dumps(emitted, separators=(",", ":"))), idle.JOURNAL_LIMIT)


class IdleTest(unittest.TestCase):
    def replay(self, *steps, stop=True, login1=True):
        usb = "1"
        during = {}
        sleep = 0
        real_adjust = 0
        active = 100
        cable = []
        journal = io.StringIO()
        pending = {}
        bus, loop, netlink = Mock(), Mock(), Mock()
        if not login1:
            bus.add_signal_receiver.side_effect = [
                idle.dbus.DBusException("PRIVATE", name="org.freedesktop.DBus.Error.AccessDenied"), None]
        glib = Mock(SOURCE_REMOVE=False, SOURCE_CONTINUE=True, IO_IN=1, IO_ERR=8)
        glib.MainLoop.return_value = loop

        def clock():
            return {"monotonic_ns": active * 10**9, "boottime_ns": (active + sleep) * 10**9,
                    "realtime_ns": (1800000000 + active + sleep + real_adjust) * 10**9, "span_ns": 2000}

        def schedule(seconds, callback, label=None):
            if label is None:
                self.assertEqual(seconds, 90)
                self.guard = callback
                return "guard"
            self.assertNotIn(label, pending)
            self.assertEqual(seconds, {"idle": 75, "verify": 1, "retry": 2, "finish": 0}.get(label, 6))
            pending[label] = callback
            return label

        def collect(bus, since):
            nonlocal usb, sleep
            # The edge must have reached the journal *before* any slow query.
            self.assertEqual(json.loads(journal.getvalue().splitlines()[-1])["event"], "boundary")
            value = during.pop("middle", usb)
            usb = during.pop("usb", usb)
            sleep += during.pop("sleep", 0)
            cable.extend(during.pop("cable", []))
            return {"online": {"usb": value}, "usb": {"events": cable}}

        def run():
            nonlocal usb, sleep, real_adjust, active
            watch, update = bus.add_signal_receiver.call_args_list
            self.assertEqual(watch.args[1:], ("PrepareForSleep", "org.freedesktop.login1.Manager"))
            self.assertEqual(watch.kwargs, {"bus_name": "org.freedesktop.login1", "path": "/org/freedesktop/login1"})
            notify = update.args[0]
            receive = glib.io_add_watch.call_args.args[-1]
            for event, value in steps:
                self.assertFalse(loop.quit.called)
                active += 1
                if event == "sleep":
                    sleep += value
                    continue
                if event == "ntp":
                    real_adjust += value
                    continue
                if event == "cable":
                    cable.extend(value)
                    continue
                if event == "during":
                    during.update(value)
                    continue
                if event == "packet":
                    netlink.recvmsg.side_effect = [value]
                    removed = (isinstance(value, OSError) and value.errno != errno.ENOBUFS
                               and not isinstance(value, BlockingIOError))
                    self.assertEqual(receive(0, glib.IO_IN), not removed)
                    continue
                if event == "signal":
                    notify(*value)
                    continue
                if event == "login1":
                    watch.args[0](value)
                    continue
                usb = value
                if event == "notify":
                    notify(idle.UP, {"OnBattery": usb == "0"}, [])
                elif event == "guard":
                    self.assertTrue(self.guard())
                else:
                    self.assertFalse(pending.pop(event)(event))
            if stop:
                if "finish" in pending:
                    self.assertFalse(pending.pop("finish")("finish"))
                loop.quit.assert_called_once_with()
                self.assertFalse(pending)
            else:
                loop.quit.assert_not_called()
            self.pending = list(pending)

        glib.timeout_add_seconds.side_effect = schedule
        glib.idle_add.side_effect = lambda callback, name: schedule(0, callback, name)
        glib.source_remove.side_effect = pending.pop
        loop.run.side_effect = run
        with patch.object(idle, "GLib", glib), patch.object(idle, "collect", collect), \
                patch.object(idle, "read", lambda path: usb if path == idle.USB_ONLINE else "boot"), \
                patch.object(idle, "clocks", clock), patch.object(idle.socket, "socket", return_value=netlink), \
                patch.object(idle, "usb_events", return_value={"events": cable}), \
                contextlib.redirect_stdout(journal):
            idle.monitor(bus)
        netlink.close.assert_called_once_with()
        records = [json.loads(row) for row in journal.getvalue().splitlines()]
        self.assertEqual(len(records) % 2, 0)
        self.samples = records[1::2]
        for i, (edge, sample) in enumerate(zip(records[::2], self.samples), 1):
            self.assertEqual(edge["event"], "boundary")
            self.assertEqual(edge["sample"], sample["event"])
            self.assertEqual(edge["seq"], i)
            self.assertEqual(edge["boot_id"], "boot")
            for key in ("usb_before", "boot_id", "seq", "interval", "trigger", "clock", "cable_break", "login1"):
                self.assertEqual(edge.get(key), sample.get(key))
            offline = sample["event"] in ("unplugged", "settled", "idle", "resume_offline", "verified_offline")
            self.assertEqual(sample["usb_before"], "0" if offline else "1")
        return [s["event"] for s in self.samples]

    def test_idle(self):
        labels = self.replay(("notify", "0"), ("notify", "0"), ("settled", "0"),
                             ("idle", "0"), ("notify", "1"), ("reconnected_settled", "1"))
        self.assertEqual(labels, ["armed", "unplugged", "settled", "idle",
                                  "reconnected", "reconnected_settled"])
        self.assertEqual([s["interval"] for s in self.samples], [0, 1, 1, 1, 1, 1])

    def test_missed_reconnect(self):
        for delay in ("settled", "idle"):
            steps = [("settled", "0")] if delay == "idle" else []
            labels = self.replay(("notify", "0"), *steps, (delay, "1"), ("reconnected_settled", "1"))
            self.assertNotIn(delay, labels)
            self.assertEqual(labels[-2:], ["reconnected", "reconnected_settled"])

    def test_bounce(self):
        for source in ("notify", "reconnected_settled"):
            labels = self.replay(("notify", "0"), ("notify", "1"), (source, "0"),
                                 ("settled", "0"), ("notify", "1"), ("reconnected_settled", "1"))
            self.assertEqual(labels, ["armed", "unplugged", "reconnected", "unplugged",
                                      "settled", "reconnected", "reconnected_settled"])
            self.assertEqual([s["interval"] for s in self.samples], [0, 1, 1, 2, 2, 2, 2])

    def test_missing_sysfs(self):
        labels = self.replay(("notify", "0"), ("settled", None), ("notify", "1"),
                             ("reconnected_settled", None), ("notify", "1"),
                             ("reconnected_settled", "1"))
        self.assertEqual(labels, ["armed", "unplugged", "reconnected", "reconnected_settled"])
        self.assertEqual(self.samples[-1]["uevents"]["usb_read_errors"], 2)

    def test_bounded_sysfs_retry(self):
        self.replay(("notify", None), ("retry", ""), ("retry", None), ("retry", "2"), stop=False)
        self.assertFalse(self.pending)
        self.replay(("notify", None), ("retry", "0"), ("notify", "1"),
                    ("reconnected_settled", None), ("retry", "1"), ("reconnected_settled", "1"))
        self.assertEqual(self.samples[1]["trigger"], "retry")

    def test_deadline_retry(self):
        labels = self.replay(("notify", "0"), ("settled", None), ("retry", "0"),
                             ("idle", None), ("retry", "0"), ("notify", "1"),
                             ("reconnected_settled", "1"))
        self.assertEqual(labels[2:4], ["settled", "idle"])
        self.assertEqual([s["trigger"] for s in self.samples[2:4]], ["retry", "retry"])

    def test_deep_sleep_before_settled(self):
        labels = self.replay(("notify", "0"), ("sleep", 240), ("notify", "1"),
                             ("reconnected_settled", "1"))
        self.assertEqual(labels, ["armed", "unplugged", "reconnected", "reconnected_settled"])
        self.assertEqual(self.samples[-1]["suspended_s"], 240)
        self.assertEqual(self.samples[-1]["login1"], {"status": "subscribed", "enter": 0, "leave": 0})

    def test_prepare_for_sleep(self):
        labels = self.replay(("notify", "0"), ("login1", True), ("sleep", 30), ("login1", False),
                             ("login1", False), ("notify", "1"), ("reconnected_settled", "1"))
        self.assertEqual(labels, ["armed", "unplugged", "resume_offline", "reconnected", "reconnected_settled"])
        self.assertEqual(self.samples[2]["trigger"], "login1")
        observed = self.samples[2]["login1"]
        self.assertEqual((observed["enter"], observed["leave"]), (1, 1))
        self.assertEqual(idle.suspended_ns(observed["last_leave"]) - idle.suspended_ns(observed["last_enter"]),
                         30 * 10**9)
        self.assertEqual(self.samples[-1]["login1"]["leave"], 2)
        labels = self.replay(("login1", True), ("login1", False), ("notify", "0"),
                             ("notify", "1"), ("reconnected_settled", "1"))
        self.assertNotIn("resume_online", labels)

    def test_login1_unavailable(self):
        labels = self.replay(("notify", "0"), ("notify", "1"), ("reconnected_settled", "1"), login1=False)
        self.assertEqual(labels, ["armed", "unplugged", "reconnected", "reconnected_settled"])
        self.assertEqual(self.samples[-1]["login1"], {"status": "unavailable",
                                                    "error": "org.freedesktop.DBus.Error.AccessDenied"})
        self.assertNotIn("PRIVATE", json.dumps(self.samples))

    def test_enter_queued_at_finish(self):
        labels = self.replay(("notify", "0"), ("notify", "1"), ("reconnected_settled", "1"),
                             ("login1", True), ("sleep", 42), ("login1", False), ("reconnected_settled", "1"))
        self.assertEqual(labels[-3:], ["reconnected_settled", "resume_online", "reconnected_settled"])
        self.assertEqual(self.samples[-1]["login1"]["enter"], 1)
        self.assertEqual(self.samples[-1]["login1"]["leave"], 1)
        self.assertEqual(self.samples[-1]["suspended_s"], 42)
        self.replay(("notify", "0"), ("notify", "1"), ("reconnected_settled", "1"),
                    ("login1", True), ("reconnected_settled", "1"))
        self.assertEqual(self.samples[-1]["login1"]["enter"], 1)
        self.assertEqual(self.samples[-1]["login1"]["leave"], 0)

    def test_battery_energy(self):
        bus, root, battery, display = Mock(), Mock(), Mock(), Mock()
        root.EnumerateDevices.return_value = [idle.ROOT + "/devices/battery_battery"]
        root.Get.return_value = True
        battery.GetAll.return_value = {"Type": 2, "State": 2, "Percentage": 1.1, "WarningLevel": 5,
                                       "Capacity": 90.6452, "Energy": 0.111276, "EnergyRate": 0.16,
                                       "EnergyFull": 10.116, "EnergyFullDesign": 11.16, "Voltage": 3.6,
                                       "UpdateTime": 1700000000, "Serial": "PRIVATE"}
        display.GetAll.return_value = {"Type": 2, "State": 2, "Percentage": 1.1, "WarningLevel": 5,
                                       "EnergyEmpty": 0, "UpdateTime": 1700000000}
        bus.get_object.side_effect = [root, battery, display]
        result = idle.power(bus)
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertEqual(result["battery_battery"], {k: v for k, v in battery.GetAll.return_value.items()
                                                   if k not in ("Type", "Serial")})
        self.assertNotIn("Energy", result["DisplayDevice"])
        self.assertEqual(result["DisplayDevice"]["EnergyEmpty"], 0)

    def test_queued_detach_attach(self):
        for pause in (0, 240):
            labels = self.replay(("sleep", pause), ("cable", [DETACH, ATTACH]),
                                 ("packet", (CHANGE + b"0\0", [], 0, (0, 1))),
                                 ("packet", (CHANGE + b"1\0", [], 0, (0, 1))),
                                 ("online_settled", "1"))
            self.assertEqual(labels, ["armed", "resume_online" if pause else "queued_offline",
                                      "online_settled"])
            self.assertEqual(self.samples[-1]["interval"], 0)
            self.assertEqual(self.samples[-1]["suspended_s"], pause)
            self.assertEqual([e["online"] for e in self.samples[-1]["uevents"]["recent"]], ["0", "1"])

    def test_queued_attach_detach(self):
        returned = "[   70.000000] manager notify: id=ID_USB src=CCIC dest=USB status=DETACH"
        for pause in (0, 240):
            labels = self.replay(("cable", [DETACH]), ("notify", "0"), ("settled", "0"), ("idle", "0"),
                                 ("sleep", pause), ("cable", [ATTACH, returned]),
                                 ("packet", (CHANGE + b"1\0", [], 0, (0, 1))),
                                 ("packet", (CHANGE + b"0\0", [], 0, (0, 1))),
                                 ("cable", [returned.replace("70.", "71.")]),
                                 ("settled", "0"), ("idle", "0"), ("notify", "1"),
                                 ("reconnected_settled", "1"))
            self.assertEqual(labels[4:7], ["unplugged", "settled", "idle"])
            self.assertEqual([s["interval"] for s in self.samples], [0, 1, 1, 1, 2, 2, 2, 2, 2])
            self.assertEqual([s["seq"] for s in self.samples if s.get("cable_break")], [5])
            self.assertEqual(self.samples[4]["suspended_s"], pause)
        # If both the interruption and the final connection reached the
        # ring before the next notification, flag the old interval as well.
        self.replay(("notify", "0"), ("cable", [ATTACH, returned, ATTACH.replace("51.", "72.")]),
                    ("notify", "1"), ("reconnected_settled", "1"))
        self.assertTrue(self.samples[2]["cable_break"])

    def test_old_ring_and_delayed_packet(self):
        self.replay(("cable", [ATTACH, DETACH.replace("50.", "60.")]), ("notify", "0"),
                    ("packet", (CHANGE + b"1\0", [], 0, (0, 1))), ("idle", "0"),
                    ("notify", "1"), ("reconnected_settled", "1"))
        self.assertEqual([s["interval"] for s in self.samples], [0, 1, 1, 1, 1])
        self.assertFalse(any(s.get("cable_break") for s in self.samples))
        self.assertEqual(idle.attachments(None), (None, None))
        self.replay(("cable", [ATTACH]), ("notify", "0"),
                    ("cable", [DETACH.replace("50.", "60.")]), ("settled", "0"),
                    ("notify", "1"), ("reconnected_settled", "1"))
        self.assertFalse(any(s.get("cable_break") for s in self.samples))

    def test_interruption_during_first_sample(self):
        labels = self.replay(("during", {"cable": [ATTACH, DETACH.replace("50.", "60.")]}),
                             ("notify", "0"), ("settled", "0"), ("settled", "0"),
                             ("notify", "1"), ("reconnected_settled", "1"))
        self.assertEqual(labels[1:4], ["unplugged", "unplugged", "settled"])
        self.assertTrue(self.samples[2]["cable_break"])
        self.assertEqual(self.samples[2]["interval"], 2)

    def test_ring_catches_up_after_online_boundary(self):
        returned = DETACH.replace("50.", "70.")
        final = ATTACH.replace("51.", "72.")
        delayed = ("during", {"cable": [ATTACH, returned, final]})
        for event in ("reconnected", "reconnected_settled"):
            online = ("notify", "1")
            settled = ("reconnected_settled", "1")
            steps = (delayed, online) if event == "reconnected" else (online, delayed, settled)
            self.replay(("notify", "0"), ("sleep", 30), *steps, ("verify", "1"), settled)
            self.assertEqual([s["event"] for s in self.samples if s.get("late_cable_break")], [event])
            self.assertTrue(self.samples[-2]["mixed"])
            self.assertFalse(self.samples[-1]["mixed"])
        # A late duplicate of the original unplug is not a new attached period.
        self.replay(("cable", [ATTACH]), ("notify", "0"), ("during", {"cable": [returned, final]}),
                    ("notify", "1"), ("reconnected_settled", "1"))
        self.assertFalse(any(s.get("late_cable_break") for s in self.samples))

    def test_no_invented_detach(self):
        labels = self.replay(("sleep", 80), ("notify", "1"), ("online_settled", "1"),
                             ("notify", "0"), ("notify", "1"), ("reconnected_settled", "1"))
        self.assertEqual(labels, ["armed", "resume_online", "online_settled",
                                  "unplugged", "reconnected", "reconnected_settled"])
        self.assertFalse(idle.cable_cycle([ATTACH, DETACH, "[   90.000000] CONFIGURED"]))

    def test_do_not_confirm_a_stale_cycle(self):
        self.assertFalse(idle.cable_cycle([DETACH, ATTACH, DETACH]))
        self.assertFalse(idle.cable_cycle([DETACH, ATTACH, ATTACH.replace("_UFP", "_DFP")]))
        self.assertTrue(idle.cable_cycle([DETACH, DETACH, ATTACH, ATTACH]))
        self.replay(("cable", [DETACH, ATTACH]), ("guard", "1"), ("cable", [DETACH]),
                    ("online_settled", "1"), ("guard", "1"), stop=False)
        self.assertEqual(self.pending, [])

    def test_lost_reconnect_after_idle(self):
        labels = self.replay(("notify", "0"), ("settled", "0"), ("idle", "0"),
                             ("guard", "1"), ("reconnected_settled", "1"))
        self.assertEqual(labels[-2:], ["reconnected", "reconnected_settled"])
        self.assertEqual(self.samples[-2]["trigger"], "guard")
        labels = self.replay(("guard", "1"), ("cable", [DETACH, ATTACH]), ("guard", "1"),
                             ("online_settled", "1"))
        self.assertEqual(labels, ["armed", "queued_offline", "online_settled"])

    def test_late_udev_after_kernel(self):
        labels = self.replay(("notify", "0"), ("notify", "1"),
                             ("packet", (CHANGE + b"0\0", [], 0, (33, 2))),
                             ("packet", (CHANGE + b"1\0", [], 0, (33, 2))),
                             ("reconnected_settled", "1"))
        self.assertEqual(labels, ["armed", "unplugged", "reconnected", "reconnected_settled"])
        self.assertEqual(self.samples[-1]["uevents"]["udev"], {"usb": 2})

    def test_upower_queue_after_thaw(self):
        for path, data in [("", {"OnBattery": True}), ("/devices/DisplayDevice", {"State": 2}),
                           ("/devices/battery_battery", {"State": 2}),
                           ("/devices/line_power_usb", {"Online": 0})]:
            interface = idle.UP + (".Device" if path else "")
            labels = self.replay(("cable", [DETACH, ATTACH]),
                                 ("signal", (interface, data, [], idle.ROOT + path)),
                                 ("notify", "1"), ("online_settled", "1"))
            self.assertEqual(labels, ["armed", "queued_offline", "online_settled"])
            self.assertEqual(self.samples[1]["trigger"], "upower")

    def test_bounce_during_offline_sample(self):
        labels = self.replay(("notify", "0"), ("during", {"usb": "1"}), ("settled", "0"),
                             ("verify", "0"), ("idle", "0"), ("notify", "1"),
                             ("reconnected_settled", "1"))
        self.assertEqual(labels[2:5], ["settled", "unplugged", "idle"])
        self.assertEqual([s["interval"] for s in self.samples[2:5]], [1, 2, 2])
        self.assertTrue(self.samples[2]["mixed"])

    def test_second_detach_before_loop_quit(self):
        for trigger in ("notify", "finish"):
            labels = self.replay(("notify", "0"), ("notify", "1"),
                                 ("reconnected_settled", "1"), (trigger, "0"),
                                 ("notify", "1"), ("reconnected_settled", "1"))
            self.assertEqual(labels[3:], ["reconnected_settled", "unplugged", "reconnected",
                                          "reconnected_settled"])
            self.assertEqual(self.samples[-1]["interval"], 2)
        self.replay(("notify", "0"), ("notify", "1"), ("reconnected_settled", "1"),
                    ("packet", (CHANGE + b"1\0", [], 0, (33, 2))), ("reconnected_settled", "1"))
        self.assertEqual(self.samples[-1]["uevents"]["udev"], {"usb": 1})

    def test_netlink_overflow(self):
        labels = self.replay(("packet", OSError(errno.ENOBUFS, "queue full")),
                             ("packet", (CHANGE + b"0\0", [], idle.socket.MSG_TRUNC, (0, 1))),
                             ("packet", BlockingIOError()), ("notify", "0"),
                             ("packet", (CHANGE + b"0\0", [], 0, (0, 1))),
                             ("notify", "1"), ("reconnected_settled", "1"))
        self.assertEqual(labels, ["armed", "unplugged", "reconnected", "reconnected_settled"])
        counts = self.samples[-1]["uevents"]
        self.assertEqual(counts["overflow"], 1)
        self.assertEqual(counts["truncated"], 1)
        self.assertEqual(counts["kernel"], {"usb": 1})

    def test_netlink_error_before_finish(self):
        for err, key in ((errno.ENOBUFS, "overflow"), (errno.EIO, "error")):
            labels = self.replay(("notify", "0"), ("notify", "1"), ("reconnected_settled", "1"),
                                 ("packet", OSError(err, "queue error")), ("reconnected_settled", "1"))
            self.assertEqual(labels[-2:], ["reconnected_settled"] * 2)
            self.assertNotIn(key, self.samples[-2]["uevents"])
            self.assertIn(key, self.samples[-1]["uevents"])

    def test_suspend_during_snapshot(self):
        self.replay(("during", {"sleep": 240, "usb": "1"}), ("notify", "0"),
                    ("verify", "1"), ("reconnected_settled", "1"))
        sample = self.samples[1]
        self.assertTrue(sample["mixed"])
        self.assertEqual(sample["suspend_during_ns"], 240 * 10**9)
        self.assertEqual(sample["usb_after"], "1")
        self.assertEqual(self.samples[2]["trigger"], "verify")

    def test_sleep_already_reported_by_mixed_sample(self):
        steps = [("notify", "0"), ("during", {"sleep": 5}), ("settled", "0")]
        labels = self.replay(*steps, ("verify", "0"), ("notify", "1"), ("reconnected_settled", "1"))
        self.assertEqual(self.samples[2]["suspend_during_ns"], 5 * 10**9)
        self.assertEqual(labels[3], "verified_offline")
        self.assertNotIn("resume_offline", labels)
        labels = self.replay(*steps, ("sleep", 6), ("verify", "0"), ("notify", "1"),
                             ("reconnected_settled", "1"))
        self.assertEqual(labels.count("resume_offline"), 1)
        self.assertEqual(self.samples[3]["suspended_s"], 11)

    def test_verify_after_failed_read(self):
        labels = self.replay(("notify", "0"), ("settled", "0"), ("during", {"sleep": 40}),
                             ("idle", "0"), ("verify", None), ("retry", "0"), ("guard", "0"),
                             ("notify", "1"), ("reconnected_settled", "1"))
        self.assertEqual(labels[3:5], ["idle", "verified_offline"])
        self.assertEqual(self.samples[4]["trigger"], "retry")
        self.assertFalse(self.samples[4]["mixed"])
        self.replay(("during", {"sleep": 50}), ("notify", "0"), ("verify", None),
                    ("retry", "1"), ("reconnected_settled", "1"))
        self.assertEqual(self.samples[2]["event"], "reconnected")

    def test_short_offline_read_without_ring(self):
        for change in ({"middle": "0"}, {"usb": "0"}):
            labels = self.replay(("sleep", 30), ("during", change), ("notify", "1"),
                                 ("verify", "1"), ("online_settled", "1"))
            self.assertEqual(labels, ["armed", "resume_online", "online_settled"])
            self.assertTrue(self.samples[1]["mixed"])
            self.assertEqual(self.samples[-1]["interval"], 0)

    def test_usb_changes_during_final_sample(self):
        for change in ({"middle": "0"}, {"usb": "0"}, {"sleep": 40}):
            labels = self.replay(("notify", "0"), ("notify", "1"), ("during", change),
                                 ("reconnected_settled", "1"), ("verify", "1"),
                                 ("reconnected_settled", "1"))
            self.assertTrue(self.samples[3]["mixed"])
            self.assertEqual(labels.count("reconnected_settled"), 2)
            self.assertFalse(self.samples[-1]["mixed"])

    def test_ntp_step(self):
        labels = self.replay(("ntp", 8 * 86400), ("notify", "1"), ("notify", "0"),
                             ("ntp", -3600), ("notify", "0"), ("notify", "1"),
                             ("reconnected_settled", "1"))
        self.assertEqual(labels, ["armed", "unplugged", "reconnected", "reconnected_settled"])
        self.assertEqual(self.samples[-1]["suspended_s"], 0)

    def test_multiple_suspends(self):
        labels = self.replay(("notify", "0"), ("sleep", 2), ("notify", "0"),
                             ("sleep", 70), ("notify", "0"), ("sleep", 15),
                             ("notify", "1"), ("reconnected_settled", "1"))
        self.assertEqual(labels.count("resume_offline"), 2)
        self.assertEqual(self.samples[-1]["suspended_s"], 87)

    def test_suspend_between_clock_reads(self):
        pause = 240 * 10**9
        with patch.object(idle.time, "clock_gettime_ns",
                          side_effect=[1000, pause + 1200, pause + 1400, pause + 1800]), \
                patch.object(idle.time, "monotonic_ns", side_effect=[1100, 1600]):
            point = idle.clocks()
        self.assertEqual(idle.suspended_ns(point), pause)
        self.assertEqual(point["span_ns"], 400)
        self.assertFalse(idle.slept(point, {**point, "boottime_ns": pause + 1_000_000}))
        self.assertFalse(idle.slept(point, {**point, "boottime_ns": 2 * pause, "span_ns": 2 * pause}))

    def test_suspend_during_usb_read(self):
        before = {"boottime_ns": 100 * 10**9, "monotonic_ns": 100 * 10**9, "span_ns": 500}
        after = {**before, "boottime_ns": 340 * 10**9}
        with patch.object(idle, "clocks", side_effect=[before, after, after, after]), \
                patch.object(idle, "read", side_effect=["1", "0"]):
            self.assertEqual(idle.observe_input(), (after, "0"))
        with patch.object(idle, "clocks", side_effect=[before, after] * 3), \
                patch.object(idle, "read", return_value="0") as read:
            self.assertEqual(idle.observe_input(), (after, None))
            self.assertEqual(read.call_count, 3)

    def test_journal_limit(self):
        raw = io.StringIO()
        record = {"event": "settled", "usb_before": "0", "usb_after": "0",
                  "lock_stats": [["Я" * 48] * 7] * 128, "pm_log": ["A" * 180] * 12}
        with contextlib.redirect_stdout(raw):
            idle.emit(record)
        self.assertLess(len(raw.getvalue().encode()), 48 * 1024)
        result = json.loads(raw.getvalue())
        self.assertEqual(result["event"], "settled")
        self.assertEqual(result["omitted"], ["lock_stats"])
        self.assertEqual(len(record["lock_stats"]), 128)

    def test_suspend_messages(self):
        log = ["[    9.000000] Enter Suspend scenario",
               "[   10.000000] exynos-pm: Enter Suspend scenario",
               "[   11.000000] exynos-pm: Sequence early wakeup!",
               "[   12.000000] Resume caused by RTC alarm"]
        with patch.object(idle, "output", side_effect=lambda *a: log if a[0] == "dmesg" else []), \
                patch.object(subprocess, "check_output", return_value=""), \
                patch.object(idle, "read", return_value=None), patch.object(idle, "power", return_value={}), \
                patch.object(idle.Path, "glob", return_value=[]):
            self.assertEqual(idle.collect(None, 10)["pm_log"], log[1:])
            log.extend(f"[  {n}.000000] Freezing of tasks failed" for n in range(20, 40))
            result = idle.collect(None, 10)
            self.assertEqual(result["pm_log_truncated"], 11)
            self.assertEqual(result["freezer"]["kernel_truncated"], 8)

    def test_freezer_and_wakeup_formats(self):
        log = [
            "[  9.000000] Freezing of tasks failed",
            "[ 10.001000] active wakeup source: dwc3-otg",
            "[ 10.002000] last active wakeup source: usb_notify",
            "[ 11.368374] PM: suspend entry (s2idle)",
            "[ 11.373659] Freezing user space processes",
            "[ 31.376444] Freezing user space processes failed after 20.002 seconds "
            "(1 tasks refusing to freeze, wq_busy=0):",
            "[ 31.377222] task:audio.service   state:D stack:0     pid:86    tgid:86    ppid:1",
            "[ 31.379421] PM: suspend exit",
            "[ 32.000000] Freezing of tasks failed after 20.000 seconds (0 tasks refusing to freeze, wq_busy=1):",
            "[ 32.001000] audio.service   D    0 4715 4055",
            "[ 32.002000] [<1234>] snd_ctl_add+0x30/0x80",
            "[ 33.000000] PM: Wakeup pending, aborting suspend",
            "[ 33.001000] Freezing of tasks aborted after 0.001 seconds",
            "[ 34.000000] Freezing remaining freezable tasks aborted",
            "[ 34.001000] Freezing user space processes failed",
            "[ 34.002000] task:audio.service   state:S",
            "[ 34.003000] myaudio.service D",
            "[ 34.004000] unexpected active wakeup source: PRIVATE",
            "[ 34.005000] active wakeup source: dwc3-otg PRIVATE",
            "[ 34.006000] wq_busy=10",
        ]
        with patch.object(idle, "output", side_effect=lambda *a: log if a[0] == "dmesg" else []), \
                patch.object(subprocess, "check_output", return_value=""), \
                patch.object(idle, "read", return_value=None), patch.object(idle, "power", return_value={}), \
                patch.object(idle.Path, "glob", return_value=[]):
            result = idle.collect(None, 10)
        self.assertEqual(result["freezer"]["kernel"], [log[i] for i in (5, 6, 8, 9, 10, 12, 13, 14)])
        self.assertEqual(result["pm_log"], [log[i] for i in (1, 2, 3, 4, 5, 7, 8, 11, 12, 13, 14)])
        self.assertNotIn("PRIVATE", json.dumps(result))

    def test_usb_release_messages(self):
        begin = "otg_notify_state+ event=vbus(1), enable=off"
        end = "otg_notify_state- event=vbus, cable=none"
        blocked = "otg_notify_state usb notify is blocked"
        phy = "dwc3_otg_phy_enable phy control=1 owner=0 (usb:0 dp:1) on=0"
        messages = [begin, end, blocked + ". cause PRIVATE", "Turn off gadget PRIVATE", phy,
                    "disconnect completion timeout", "vbus disconnect failed",
                    "OTG SM: b_peripheral => b_idle", "OTG SM: cannot stop gadget",
                    begin.replace("vbus", "vbus(virtual)"), "other_" + begin, end + "(virtual)",
                    begin + "line", phy.replace("owner=0", "owner=1"), phy[:-1] + "1", phy + "1",
                    end.replace("none", "PRIVATE"), blocked + ". PRIVATE"]
        log = ["[   9.400000] " + end] + [f"[  {n}.400000] PRIVATE: {msg}" for n, msg in enumerate(messages, 10)]
        with patch.object(idle, "output", side_effect=lambda *a: log if a[0] == "dmesg" else []), \
                patch.object(subprocess, "check_output", return_value=""), \
                patch.object(idle, "read", return_value=None), patch.object(idle, "power", return_value={}), \
                patch.object(idle.Path, "glob", return_value=[]):
            result = idle.collect(None, 10)
            expected = [begin, end, blocked, "Turn off gadget", *messages[4:9]]
            self.assertEqual(result["usb"]["kernel"],
                             [f"[  {n}.400000] {msg}" for n, msg in enumerate(expected, 10)])
            self.assertNotIn("PRIVATE", json.dumps(result))
            log.extend(f"[  {n}.000000] {end}" for n in range(50, 70))
            result = idle.collect(None, 10)
            self.assertEqual(result["usb"]["kernel_truncated"], len(expected) + 4)
            self.assertEqual(result["usb"]["kernel"], log[-16:])

    def test_section_order_and_truncation(self):
        log = [DETACH, ATTACH,
               "[   50.469102] VBUS_SESSION_DIS : S", "[   50.446257] vbus_power disabled",
               "[   10.000000] CONNECTED", "[   95.000000] unrelated"]
        with patch.object(idle, "read", lambda path: "\n".join(log) if path == "/proc/usblog" else None):
            self.assertEqual(idle.usb_status(50)["events"], [log[3], DETACH, log[2], log[1]])
            log.extend(f"[  {i}.000000] DISCONNECTED" for i in range(100, 140))
            status = idle.usb_status(50)
            self.assertEqual(status["events_truncated"], 12)
            self.assertEqual(len(status["events"]), 32)
            self.assertEqual(status["events"][:2], log[:2])

    def test_uevents(self):
        counts = {}
        fields = b"ACTION=change\0SUBSYSTEM=power_supply\0DEVPATH=/devices/power_supply/usb\0"
        self.assertTrue(idle.record_uevent(counts, fields, 1))
        self.assertTrue(idle.record_uevent(counts, fields + b"SYNTH_UUID=0\0", 2))
        self.assertFalse(idle.record_uevent(counts, fields, 3))
        self.assertFalse(idle.record_uevent(counts, fields.replace(b"usb", b"other"), 1))
        events = counts.pop("recent")
        self.assertEqual([e["source"] for e in events], ["kernel", "udev"])
        self.assertTrue(events[-1]["synthetic"])
        self.assertEqual(counts, {"kernel": {"usb": 1}, "udev": {"usb": 1},
                                  "synthetic": {"udev": {"usb": 1}}})

    def test_event_history(self):
        counts = {}
        packet = CHANGE.replace(b"usb", b"battery") + b"4\0POWER_SUPPLY_STATUS=Full\0SYNTH_UUID=PRIVATE\0"
        for _ in range(25):
            idle.record_uevent(counts, packet, 1)
        idle.record_uevent(counts, CHANGE + b"PRIVATE\0POWER_SUPPLY_STATUS=PRIVATE\0", 2)
        self.assertEqual(len(counts["recent"]), 24)
        self.assertEqual(counts["older"], 2)
        self.assertEqual(counts["recent"][0]["online"], "4")
        self.assertEqual(counts["recent"][0]["status"], "Full")
        self.assertNotIn("PRIVATE", json.dumps(counts))

    def test_battery_record(self):
        props = ["S10E_USB_ONLINE=0", "S10E_DISCHARGING=1", "S10E_CAPACITY=2",
                 "S10E_AC_ONLINE=unknown", "S10E_OTHER=0", "POWER_SUPPLY_STATUS=Discharging"]
        with patch.object(idle, "output", return_value=props):
            self.assertEqual(idle.battery_record(), {"S10E_USB_ONLINE": "0", "S10E_DISCHARGING": "1",
                                                     "S10E_CAPACITY": "2"})

    def test_freezer_binder_workers(self):
        rows = ["101 101 2 D kworker/0:1", "4715 4901 12 D<l HwBinder:129_1", "4715 4715 12 Sl audio.service",
                "5210 5210 1 S unrelated", "5210 5221 1 D Binder:300_1", "5122 5122 12 S main_abox",
                "5122 5123 12 D worker", "5122 5124 12 D gone", "5122 5125 12 D running", "5122 5126 12 D renamed",
                "6810 6810 1 D pulseaudio", "bad input", "- - - D kworker/0:2"]
        current = {"101": "kworker/0:1", "4901": "HwBinder:129_1", "5221": "Binder:300_1",
                   "5123": "worker", "5125": "running", "5126": "other", "6810": "pulseaudio"}

        def info(task):
            if task.name in current:
                return {"Name": current[task.name], "State": "S" if task.name == "5125" else "D"}
            return None

        with patch.object(idle, "output", return_value=rows), patch.object(idle, "read", return_value="20000"), \
                patch.object(idle, "task_info", info):
            result = idle.freezer()
            self.assertEqual(set(result["blocked"]), {"101", "4901", "5123", "6810"})
            self.assertEqual(result["blocked"]["4901"], {"pid": "4715", "Name": "HwBinder:129_1",
                                                         "State": "D", "service": "audio.service"})
            self.assertEqual(result["blocked"]["5123"]["service"], "main_abox")
            self.assertEqual(result["changed_or_unreadable"], 3)
            self.assertNotIn("truncated", result)
            for tid in range(120, 133):
                current[str(tid)] = f"kworker/0:{tid}"
                rows.insert(0, f"{tid} {tid} 2 D kworker/0:{tid}")
            result = idle.freezer()
            self.assertTrue(result["truncated"])
            self.assertEqual(len(result["blocked"]), 12)
            self.assertTrue({"4901", "5123", "6810"} <= result["blocked"].keys())
            rows.clear()
            self.assertNotIn("blocked", idle.freezer())

    def test_freezer_prime_child(self):
        rows = ["101 101 99 D grep", "102 102 98 D setprop", "103 103 1 D sh",
                "99 99 1 S mksh", "98 98 1 S sh", "100 100 1 D mksh"]
        script = ("sh\0-c\0cd /sys/devices/platform/18c50000.abox/power || exit 1\n"
                  "setprop vendor.ut.abox.prime requesting\nPRIVATE")
        files = {"/proc/99/cmdline": script, "/proc/100/cmdline": script, "/proc/98/cmdline": "PRIVATE"}
        names = {"100": "mksh", "101": "grep"}
        with patch.object(idle, "output", return_value=rows), patch.object(idle, "read", files.get), \
                patch.object(idle, "task_info", lambda p: {"State": "D", "Name": names[p.name]}):
            result = idle.freezer()
            self.assertTrue(result["helper_cmdline_unavailable"])
            self.assertEqual(set(result["blocked"]), set(names))
            self.assertEqual(result["blocked"]["101"]["helper_pid"], "99")
            self.assertEqual(result["blocked"]["100"]["service"], "ut-abox-prime")
            self.assertNotIn("PRIVATE", json.dumps(result))

    def test_runtime_counters(self):
        task = idle.Path("/proc/4495/task/8562")
        files = {task / "status": "Name:\tBinder:61_2\nState:\tS (sleeping)",
                 task / "sched": "se.sum_exec_runtime                   :  0.672577\n",
                 idle.ABOX / "control": "auto", idle.ABOX / "runtime_suspended_time": "15440",
                 "/proc/interrupts": "  CPU0 CPU1 CPU5\n 185:  1 0 2  GIC-0 78 Edge 18cf1000.abox-gic\n"}
        with patch.object(idle, "read", files.get):
            self.assertEqual(idle.task_info(task)["exec_runtime_ns"], "672577")
            self.assertEqual(idle.abox_power(), {"control": "auto", "runtime_suspended_time": "15440",
                                                 "runtime_active_time": None, "irq": "3",
                                                 "irq_cpus": {"CPU0": "1", "CPU1": "0", "CPU5": "2"}})
            original = files["/proc/interrupts"]
            for bad in ("CPU0 CPU1", "CPU0 CPU1 CPU5 CPU7", "CPU1 CPU1 CPU5", "other", ""):
                files["/proc/interrupts"] = original.replace("CPU0 CPU1 CPU5", bad)
                self.assertIsNone(idle.abox_power()["irq"])
            files["/proc/interrupts"] = original
            files["/proc/interrupts"] *= 2
            self.assertIsNone(idle.abox_power()["irq"])
            files.clear()
            self.assertIsNone(idle.abox_power()["irq"])

    def test_namespace_ids(self):
        for path, group, thread, expected in (
                ("4495/task/8562", "4495\t61", "8562\t1472", ("61", "1472")),
                ("4495/task/4501", "4495\t61", "4501\t67", ("61", "67")),
                ("4495", "4495\t61", "4495\t61", ("61", "61")),
                ("4495", "4495\t61", "4495\t62", None),
                ("4495/task/8562", "4495\t61", "8562\t61", None),
                ("4495/task/8562", "4495\t61", "4501\t67", None),
                ("4495/task/8562", "4501\t61", "8562\t1472", None),
                ("4495/task/8562", "4495\t61\t1", "8562\t1472\t2", None),
                ("4495/task/8562", "4495\t61", "8562\tPRIVATE", None),
                ("4495/task/8562", "4495", "8562", None)):
            task = idle.Path("/proc") / path
            files = {task / "status": f"Name:\tBinder:61_2\nNStgid:\t{group}\nNSpid:\t{thread}\n"}
            with self.subTest(path=path, group=group, thread=thread), patch.object(idle, "read", files.get):
                result = idle.task_info(task)
                self.assertEqual((result.get("ns_pid"), result.get("ns_tid")), expected or (None, None))
                self.assertNotIn("PRIVATE", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
