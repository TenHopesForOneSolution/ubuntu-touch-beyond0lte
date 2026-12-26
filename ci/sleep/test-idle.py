"""Replay USB transitions without a phone, D-Bus connection or netlink socket."""

import unittest
from unittest.mock import Mock, patch

import idle


class IdleTest(unittest.TestCase):
    def replay(self, *steps):
        usb = "1"
        samples = []
        pending = {}
        bus, loop = Mock(), Mock()
        glib = Mock(SOURCE_REMOVE=False)
        glib.MainLoop.return_value = loop

        def schedule(seconds, callback, label):
            self.assertNotIn(label, pending)
            self.assertEqual(seconds, 75 if label == "idle" else 6)
            pending[label] = callback
            return label

        def run():
            nonlocal usb
            notify = bus.add_signal_receiver.call_args.args[0]
            for event, usb in steps:
                self.assertFalse(loop.quit.called)
                if event == "notify":
                    notify(idle.UP, {"State": 2}, [])
                else:
                    self.assertFalse(pending.pop(event)(event))
            loop.quit.assert_called_once_with()
            self.assertFalse(pending)

        def sample(bus, label, start, counts):
            samples.append((label, usb))

        glib.timeout_add_seconds.side_effect = schedule
        glib.source_remove.side_effect = pending.pop
        loop.run.side_effect = run
        with patch.object(idle, "GLib", glib), patch.object(idle, "snapshot", sample), \
                patch.object(idle, "read", lambda path: usb), patch.object(idle.socket, "socket"):
            idle.monitor(bus)
        for label, value in samples:
            self.assertEqual(value, "0" if label in ("unplugged", "settled", "idle") else "1")
        return [label for label, _ in samples]

    def test_idle(self):
        labels = self.replay(("notify", "0"), ("notify", "0"), ("settled", "0"),
                             ("idle", "0"), ("notify", "1"), ("reconnected_settled", "1"))
        self.assertEqual(labels, ["armed", "unplugged", "settled", "idle",
                                  "reconnected", "reconnected_settled"])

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

    def test_missing_sysfs(self):
        labels = self.replay(("notify", "0"), ("settled", None), ("notify", "1"),
                             ("reconnected_settled", None), ("notify", "1"),
                             ("reconnected_settled", "1"))
        self.assertEqual(labels, ["armed", "unplugged", "reconnected",
                                  "reconnected", "reconnected_settled"])

    def test_section_order_and_truncation(self):
        detach = "[   50.464906] ccic notify:    id=ID_USB src=CCIC dest=USB status=DETACH"
        log = [detach, "[   51.956979] ccic notify:    id=ID_USB src=CCIC dest=USB status=ATTACH_UFP",
               "[   50.469102] VBUS_SESSION_DIS : S", "[   50.446257] vbus_power disabled",
               "[   10.000000] CONNECTED", "[   95.000000] unrelated"]
        with patch.object(idle, "read", lambda path: "\n".join(log) if path == "/proc/usblog" else None):
            self.assertEqual(idle.usb_status(50)["events"], [log[3], detach, log[2], log[1]])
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
        self.assertEqual(counts, {"kernel": {"usb": 1}, "udev": {"usb": 1},
                                  "synthetic": {"udev": {"usb": 1}}})

    def test_battery_record(self):
        props = ["S10E_USB_ONLINE=0", "S10E_DISCHARGING=1", "S10E_CAPACITY=2",
                 "S10E_AC_ONLINE=unknown", "S10E_OTHER=0", "POWER_SUPPLY_STATUS=Discharging"]
        with patch.object(idle, "output", return_value=props):
            self.assertEqual(idle.battery_record(), {"S10E_USB_ONLINE": "0", "S10E_DISCHARGING": "1",
                                                     "S10E_CAPACITY": "2"})


if __name__ == "__main__":
    unittest.main()
