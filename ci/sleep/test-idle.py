"""Replay USB transitions without a phone, D-Bus connection or netlink socket."""

import contextlib
import errno
import io
import json
import unittest
from unittest.mock import Mock, patch

import idle


DETACH = "[   50.464906] ccic notify:    id=ID_USB src=CCIC dest=USB status=DETACH"
ATTACH = "[   51.956979] ccic notify:    id=ID_USB src=CCIC dest=USB status=ATTACH_UFP"
CHANGE = b"ACTION=change\0SUBSYSTEM=power_supply\0POWER_SUPPLY_NAME=usb\0POWER_SUPPLY_ONLINE="


class IdleTest(unittest.TestCase):
    def replay(self, *steps, stop=True):
        usb = "1"
        during = {}
        sleep = 0
        real_adjust = 0
        active = 100
        cable = []
        journal = io.StringIO()
        pending = {}
        bus, loop, netlink = Mock(), Mock(), Mock()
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
            return {"online": {"usb": value}, "usb": {"events": cable}}

        def run():
            nonlocal usb, sleep, real_adjust, active
            notify = bus.add_signal_receiver.call_args.args[0]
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
                    self.assertTrue(receive(0, glib.IO_IN))
                    continue
                if event == "signal":
                    notify(*value)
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
                patch.object(idle, "usb_status", return_value={"events": cable}), \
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
            for key in ("usb_before", "boot_id", "seq", "interval", "trigger", "clock"):
                self.assertEqual(edge[key], sample[key])
            offline = sample["event"] in ("unplugged", "settled", "idle", "resume_offline")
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

    def test_no_invented_detach(self):
        labels = self.replay(("sleep", 80), ("notify", "1"), ("online_settled", "1"),
                             ("notify", "0"), ("notify", "1"), ("reconnected_settled", "1"))
        self.assertEqual(labels, ["armed", "resume_online", "online_settled",
                                  "unplugged", "reconnected", "reconnected_settled"])
        self.assertFalse(idle.cable_cycle([ATTACH, DETACH, "[   90.000000] CONFIGURED"]))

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

    def test_suspend_during_snapshot(self):
        self.replay(("during", {"sleep": 240, "usb": "1"}), ("notify", "0"),
                    ("verify", "1"), ("reconnected_settled", "1"))
        sample = self.samples[1]
        self.assertTrue(sample["mixed"])
        self.assertEqual(sample["suspend_during_ns"], 240 * 10**9)
        self.assertEqual(sample["usb_after"], "1")
        self.assertEqual(self.samples[2]["trigger"], "verify")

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
                patch.object(idle, "read", return_value=None), patch.object(idle, "power", return_value={}), \
                patch.object(idle.Path, "glob", return_value=[]):
            self.assertEqual(idle.collect(None, 10)["pm_log"], log[1:])
            log.extend(f"[  {n}.000000] Freezing of tasks failed" for n in range(20, 40))
            result = idle.collect(None, 10)
            self.assertEqual(result["pm_log_truncated"], 11)
            self.assertEqual(result["freezer"]["kernel_truncated"], 8)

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
        rows = ["101 101 D kworker/0:1", "4715 4901 D<l HwBinder:129_1", "4715 4715 Sl audio.service",
                "5210 5210 S unrelated", "5210 5221 D Binder:300_1", "5122 5122 S main_abox",
                "5122 5123 D worker", "5122 5124 D gone", "5122 5125 D running", "5122 5126 D renamed",
                "6810 6810 D pulseaudio", "bad input", "- - D kworker/0:2"]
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
            self.assertNotIn("truncated", result)
            for tid in range(120, 133):
                current[str(tid)] = f"kworker/0:{tid}"
                rows.insert(0, f"{tid} {tid} D kworker/0:{tid}")
            result = idle.freezer()
            self.assertTrue(result["truncated"])
            self.assertEqual(len(result["blocked"]), 12)
            self.assertTrue({"4901", "5123", "6810"} <= result["blocked"].keys())
            rows.clear()
            self.assertNotIn("blocked", idle.freezer())


if __name__ == "__main__":
    unittest.main()
