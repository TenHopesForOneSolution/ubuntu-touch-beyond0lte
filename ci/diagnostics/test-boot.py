"""Exercise boot report parsing with offline S10e fixtures."""

import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import boot
import charger_pmsg
import power_history


class ChargerPmsgTest(unittest.TestCase):
    def packet(self, body=b"start ISehThermal::getService()", *, tag=charger_pmsg.HEALTH, uid=1000,
               log=0, sec=1792081518, nsec=2999298, priority=4, end=b"\0"):
        payload = bytes([priority]) + tag + b"\0" + body + end
        return (b"l" + struct.pack("<HHH", 18 + len(payload), uid, 44)
                + struct.pack("<BHII", log, 44, sec, nsec) + payload)

    def test_inherited_ring(self):
        prefix = b"PRIVATE (partial)\0"
        ring = prefix + self.packet() + self.packet(b"ISehThermal::getService() fail", priority=6, nsec=4017634)
        ring += self.packet(b"wait_for_battery_event : occurred : remove@" + charger_pmsg.PORT + b"/port0-partner ",
                            tag=b"BatteryDump", priority=3, nsec=27161413)
        report = charger_pmsg.summarize(ring)
        self.assertEqual(report["unparsed_prefix_bytes"], len(prefix))
        self.assertEqual(report["records"], 3)
        self.assertEqual(report["backsteps"], 0)
        self.assertFalse(report["ambiguous_boundary"])
        self.assertEqual(report["events"][0], {"pid": 44, "tid": 44, "event": "thermal_lookup",
                                               "realtime_ns": 1792081518002999298})
        self.assertEqual(report["counts"], {"thermal_lookup": 1, "thermal_missing": 1, "partner_remove": 1})
        self.assertNotIn("PRIVATE", json.dumps(report))

    def test_exact_markers_only(self):
        records = [self.packet(b"PRIVATE"), self.packet(uid=0), self.packet(tag=b"PRIVATE"),
                   self.packet(log=1), self.packet(priority=5), self.packet(end=b""),
                   self.packet(end=b"\0PRIVATE\0"), self.packet(log=2, priority=255, sec=123)]
        result = charger_pmsg.summarize(b"".join(records))
        self.assertEqual(result["records"], len(records))
        self.assertEqual(result["events"], [])
        self.assertEqual(result["backsteps"], 1)
        self.assertNotIn("PRIVATE", json.dumps(result))

    def test_binary_tags(self):
        valid = self.packet()
        for log in (2, 5, 6):
            binary = bytearray(self.packet(log=log))
            binary[18:] = struct.pack("<IBi", 256, 0, 1)
            struct.pack_into("<H", binary, 1, len(binary))
            report = charger_pmsg.summarize(valid + binary + valid)
            self.assertEqual(report["records"], 3)
            self.assertEqual(report["counts"], {"thermal_lookup": 2})
            struct.pack_into("<H", binary, 1, 21)
            self.assertEqual(charger_pmsg.summarize(valid + binary[:21])["records"], 0)

    def test_damaged_and_ambiguous_suffix(self):
        valid = self.packet()
        for invalid in (valid[:-1], b"PRIVATE", self.packet(log=7), self.packet(log=8), self.packet(nsec=10**9),
                        self.packet(priority=1), self.packet(priority=8), self.packet(b"x" * 4068)):
            report = charger_pmsg.summarize(valid + invalid + valid)
            self.assertEqual(report["records"], 1)
            self.assertEqual(report["unparsed_prefix_bytes"], len(valid + invalid))
        for i in range(len(valid)):
            self.assertEqual(charger_pmsg.summarize(valid[:i])["records"], 0)
        # A plausible embedded header with the same end offset is not a
        # trustworthy boundary. Only retain the following unambiguous record.
        overlap = self.packet(valid, end=b"")
        report = charger_pmsg.summarize(overlap + valid)
        self.assertTrue(report["ambiguous_boundary"])
        self.assertEqual((report["records"], report["unparsed_prefix_bytes"]), (1, len(overlap)))

    def test_clipped_outer_pmsg(self):
        valid = self.packet()
        for log in (0, 2, 5, 6):
            for body in (valid, valid + valid):
                clipped = self.packet(body, log=log)[:-1]
                report = charger_pmsg.summarize(clipped)
                self.assertTrue(report["ambiguous_boundary"])
                self.assertEqual(report["unparsed_prefix_bytes"], len(clipped))
                self.assertEqual((report["records"], report["events"]), (0, []))
        # A plausible, oversized nested header inside an otherwise complete
        # chain does not invalidate the records that establish its start.
        cut = self.packet(b"PRIVATE" * 100, log=2)[:charger_pmsg.HEADER.size + 5]
        result = charger_pmsg.summarize(self.packet(cut, log=2) + valid)
        self.assertFalse(result["ambiguous_boundary"])
        self.assertEqual(result["records"], 2)
        self.assertEqual(result["counts"], {"thermal_lookup": 1})

    def test_collect(self):
        boot = "a" * 32
        with patch.object(subprocess, "run") as run:
            with self.assertRaises(ValueError):
                charger_pmsg.collect("abc")
            run.assert_not_called()
            run.return_value = subprocess.CompletedProcess([], 1, b"", b"")
            self.assertEqual(charger_pmsg.collect(boot), {"collector": boot, "status": "not_found"})
            argv = run.call_args.args[0]
            for arg in ("--system", "--output-fields=FILE", "-a", "_BOOT_ID=" + boot,
                        "_UID=0", "SYSLOG_IDENTIFIER=systemd-pstore"):
                self.assertIn(arg, argv)
            self.assertEqual(run.call_args.kwargs["timeout"], 10)
            run.return_value = subprocess.CompletedProcess([], 1, b"", b"PRIVATE")
            with self.assertRaises(subprocess.CalledProcessError):
                charger_pmsg.collect(boot)
            record = {"_BOOT_ID": boot, "FILE": list(self.packet()), "MESSAGE": "PRIVATE"}
            full = [0] * (16372 - len(record["FILE"])) + record["FILE"]
            run.return_value = subprocess.CompletedProcess([], 0, json.dumps({**record, "FILE": full}).encode(), b"")
            self.assertEqual(charger_pmsg.collect(boot)["records"], 1)
            run.return_value = subprocess.CompletedProcess([], 0, json.dumps(record).encode(), b"")
            report = charger_pmsg.collect(boot)
            self.assertEqual((report["collector"], report["status"]), (boot, "parsed"))
            self.assertNotIn("PRIVATE", json.dumps(report))
            for data in (b"", b"[]", b"{}\n{}", json.dumps({**record, "_BOOT_ID": "b" * 32}).encode(),
                         *(json.dumps({**record, "FILE": v}).encode() for v in
                           (None, "PRIVATE", [], [False], [-1], [256], [[42]], [0] * 16373))):
                run.return_value = subprocess.CompletedProcess([], 0, data, b"")
                with self.assertRaises(ValueError):
                    charger_pmsg.collect(boot)
            run.return_value = subprocess.CompletedProcess([], 0, json.dumps({**record, "FILE": [0]}).encode(), b"")
            self.assertEqual(charger_pmsg.collect(boot)["status"], "no_suffix")


class PowerHistoryTest(unittest.TestCase):
    def test_pre_lxc_marker(self):
        helper = Path(__file__).with_name("beyond0lte-boot-mode").read_text()
        unit = Path(__file__).with_name("60-beyond0lte-boot.conf").read_text()
        self.assertIn("ExecStartPre=-/bin/sh /usr/libexec/beyond0lte-boot-mode\n", unit)
        paths = ("/run/systemd/generator.early/default.target", "/lib/systemd/system/charger.target",
                 "/proc/cmdline", "/sys/class/power_supply/battery/batt_lp_charging", "/sys/power/rtc_status")
        with tempfile.TemporaryDirectory() as work:
            target, charger, cmdline, lp, rtc = files = [Path(work) / Path(p).name for p in paths]
            for path, replacement in zip(paths, files):
                helper = helper.replace(path, f'"{replacement}"')
            charger.touch()

            def sample(command):
                cmdline.write_text("androidboot.serialno=PRIVATE " + command + "\n")
                line = subprocess.check_output(["/bin/sh", "-c", helper], text=True, timeout=2).strip()
                self.assertNotIn("PRIVATE", line)
                self.assertTrue(power_history.EARLY.fullmatch(line), line)
                row = {"_SYSTEMD_UNIT": "lxc-android-config.service", "_BOOT_ID": "f" * 32,
                       "__REALTIME_TIMESTAMP": "1792079893342999", "__MONOTONIC_TIMESTAMP": "4044509",
                       "MESSAGE": line}
                self.assertIsNone(power_history.event({**row, "MESSAGE": line + " PRIVATE"}))
                self.assertIsNone(power_history.event({**row, "_SYSTEMD_UNIT": "unrelated.service"}))
                entry, = power_history.timeline([row])["f" * 32]
                self.assertEqual(entry["event"], "early_boot")
                return [entry[k] for k in ("generator", "cmd_mode", "cmd_usb", "lp", "rtc")]

            self.assertEqual(sample("boot=halium"), ["none", "absent", "no", "unknown", "unknown"])
            target.symlink_to(charger)
            lp.write_text("1")
            rtc.write_text("1\n")
            self.assertEqual(sample("androidboot.mode=charger"), ["charger", "charger", "no", "1", "1"])
            self.assertEqual(sample("androidboot.bootreason=usb"), ["charger", "absent", "yes", "1", "1"])
            for quoted in ('androidboot.mode="charger"', 'note="abc androidboot.mode=charger def"',
                           "note='abc androidboot.bootreason=usb xyz'", r"note=a\ androidboot.mode=charger"):
                self.assertEqual(sample(quoted), ["charger", "unknown", "unknown", "1", "1"])
            lp.write_text("")
            rtc.write_text("0\n")
            for mode, expected in (("charger_debug", "prefix"), ("usbcharger", "contains"),
                                   ("PRIVATE", "other"), ("charger androidboot.mode=normal", "multiple")):
                self.assertEqual(sample("androidboot.mode=" + mode), ["charger", expected, "no", "empty", "0"])
            charger.unlink()
            rtc.write_text("PRIVATE")
            lp.write_text("PRIVATE\n")
            self.assertEqual(sample("androidboot.bootreason=usb2"), ["other", "absent", "no", "unknown", "unknown"])
            lp.unlink()
            lp.mkdir()  # A failed read differs from a successful zero-byte read.
            self.assertEqual(sample(""), ["other", "absent", "no", "unknown", "unknown"])

    def test_journal_evidence(self):
        row = {"SYSLOG_IDENTIFIER": "systemd-journald", "MESSAGE_ID": power_history.JOURNAL_USAGE,
               "_BOOT_ID": "e" * 32, "__REALTIME_TIMESTAMP": "1792079892635365",
               "__MONOTONIC_TIMESTAMP": "3336875", "__SEQNUM": "243553", "__SEQNUM_ID": "c" * 32,
               "JOURNAL_NAME": "System Journal", "CURRENT_USE": "222015488", "JOURNAL_PATH": "/PRIVATE"}
        self.assertIsNone(power_history.event({**row, "JOURNAL_NAME": "Runtime Journal"}))
        invalid = {**row, "__SEQNUM_ID": "PRIVATE", "CURRENT_USE": ["1", "2"]}
        entry, broken = power_history.timeline([row, invalid])["e" * 32]
        self.assertEqual(entry["event"], "journal_usage")
        self.assertEqual((entry["seqnum"], entry["seqnum_id"], entry["used_bytes"]), (243553, "c" * 32, 222015488))
        self.assertEqual(set(broken), {"event", "monotonic_us", "realtime_us"})
        self.assertNotIn("PRIVATE", str(entry))
        down = {"SYSLOG_IDENTIFIER": "systemd", "_PID": "1", "MESSAGE": "Shutting down."}
        self.assertEqual(power_history.event(down), "systemd:shutting_down")
        self.assertIsNone(power_history.event({**down, "_PID": "10"}))
        restore = {**row, "SYSLOG_IDENTIFIER": "systemd-timesyncd",
                   "MESSAGE_ID": "7db73c8af0d94eeb822ae04323fe6ab6", "REALTIME_USEC": "1792079892000001"}
        valid, bad = power_history.timeline([restore, {**restore, "REALTIME_USEC": ["BAD"]}])["e" * 32]
        self.assertEqual(valid["target_realtime_us"], 1792079892000001)
        self.assertNotIn("target_realtime_us", bad)

    def test_backward_time_step(self):
        boot_id = "a" * 32
        job = {"_BOOT_ID": boot_id, "_PID": "1", "SYSLOG_IDENTIFIER": "systemd", "UNIT": "timekeeper.service"}
        start = {**job, "MESSAGE_ID": "7d4958e842da4a758f6c1cdc7b36dcc5",
                 "__MONOTONIC_TIMESTAMP": "10673994", "__REALTIME_TIMESTAMP": "1792079899972484"}
        done = {**job, "MESSAGE_ID": "39f53479d3a045ac8e11786248231fbf", "MESSAGE": "Started timekeeper.",
                "__MONOTONIC_TIMESTAMP": "10684214", "__REALTIME_TIMESTAMP": "1546346234002490"}
        rows = [done, {**start, "_BOOT_ID": "b" * 32}, start, {**start, "_PID": "800"}]
        data = power_history.timeline(rows)
        self.assertEqual(len(data["b" * 32]), 1)
        self.assertEqual([x["event"] for x in data[boot_id]],
                         ["timekeeper.service:starting", "timekeeper.service:started"])
        self.assertLess(data[boot_id][1]["realtime_us"], data[boot_id][0]["realtime_us"])
        with self.assertRaises(ValueError):
            power_history.timeline([{**start, "_BOOT_ID": "missing"}])

    def test_fixed_labels_only(self):
        for source, text, label in [
                ("systemd-pstore", "PStore pmsg-ramoops-0 moved to /PRIVATE", "pstore:pmsg"),
                ("systemd-pstore", "PStore dmesg-ramoops-0.enc.z moved to /PRIVATE", "pstore:dmesg"),
                ("systemd-pstore", "PStore pmsg-ramoops-0.", "pstore:pmsg"),
                ("systemd-pstore", "PStore dmesg-ramoops-0.enc.z.", "pstore:dmesg"),
                ("systemd-pstore", "PStore pmsg-ramoops-0.private", None),
                ("systemd-pstore", "PStore PRIVATE moved to /PRIVATE", None),
                ("repowerd", "INFO: Battery energy percentage is at critical level 2.0%", "repowerd:critical"),
                ("repowerd", "WARNING: dbus_power_off() failed: PRIVATE", "repowerd:poweroff_failed"),
                ("repowerd", "Call to PowerOff failed: PRIVATE", "systemctl:poweroff_failed"),
                ("systemd-logind", "Error during inhibitor-delayed operation: PRIVATE", "logind:delayed_action_failed"),
                ("systemd-logind", "Running in dry run, suppressing action.", "logind:dry_run"),
                ("systemd-logind", "Scheduled shutdown to poweroff.target failed: PRIVATE",
                 "logind:scheduled_action_failed"),
                ("timekeeper", "Failed to write offset file!", "timekeeper:store_failed"),
                ("timekeeper", [1, 0, 7], None),
                ("unknown", "Call to PowerOff failed: PRIVATE", None)]:
            row = {"SYSLOG_IDENTIFIER": source, "MESSAGE": text, "FILE": [0, 22, 100], "MESSAGE_ID": []}
            self.assertEqual(power_history.event(row), label)
        logind = {"SYSLOG_IDENTIFIER": "systemd-logind", "MESSAGE_ID": "98268866d1d54a499c4e98921d93bc40"}
        self.assertEqual(power_history.event({**logind, "SHUTDOWN": "power-off"}), "shutdown_request:power-off")
        self.assertIsNone(power_history.event({**logind, "SHUTDOWN": "PRIVATE"}))
        notice = {**logind, "MESSAGE_ID": "9e7066279dc8403da79ce4b1a69064b2", "ACTION": "poweroff"}
        self.assertEqual(power_history.event(notice), "shutdown_notice:poweroff")
        canceled = {**notice, "MESSAGE_ID": "249f6fb9e6e2428c96f3f0875681ffa3"}
        self.assertEqual(power_history.event(canceled), "shutdown_canceled:poweroff")
        self.assertIsNone(power_history.event({**canceled, "ACTION": ["halt", "poweroff"]}))

    def test_job_result(self):
        job = {"SYSLOG_IDENTIFIER": "systemd", "_PID": "1", "UNIT": "repowerd.service"}
        for key, result, text, label in [
                ("39f53479d3a045ac8e11786248231fbf", "done",
                 "Service was skipped because of an unmet condition check (PRIVATE).", "skipped"),
                ("39f53479d3a045ac8e11786248231fbf", "done", "Started PRIVATE.", "started"),
                ("39f53479d3a045ac8e11786248231fbf", "done", None, "start_uncertain"),
                ("39f53479d3a045ac8e11786248231fbf", "done", [0, 1], "start_uncertain"),
                ("39f53479d3a045ac8e11786248231fbf", "timeout", None, "start_failed"),
                ("9d1aaa27d60140bd96365438aad20286", "timeout", "", "stop_failed"),
                ("9d1aaa27d60140bd96365438aad20286", "done", "", "stopped"),
                ("7ad2d189f7e94e70a38c781354912448", None, "", "deactivated"),
                ("be02cf6855d2428ba40df7e9d022f03d", "dependency", "", "start_failed"),
                ("d9b373ed55a64feb8242e02dbe79a49c", None, "", "unit_failed")]:
            row = {**job, "MESSAGE_ID": key, "MESSAGE": text, "JOB_RESULT": result}
            self.assertEqual(power_history.event(row), "repowerd.service:" + label)
            self.assertIsNone(power_history.event({**row, "UNIT": ["timekeeper.service", "repowerd.service"]}))

    def test_repowerd_power_source_evidence(self):
        boot = "c" * 32
        row = {"_BOOT_ID": boot, "SYSLOG_IDENTIFIER": "repowerd", "__REALTIME_TIMESTAMP": "1798270861781695"}
        fallback = "is_using_battery_power() failed, assuming true, more info: PRIVATE"
        critical = "Battery energy percentage is at critical level 2.0%"
        logged = "UPowerPowerSourceAndLid: "
        stamp = "[2026-12-26 07:41:01.780436] "
        for prefix, warning, info in (("", "", ""), (logged, "", ""), (stamp + logged, "WARNING: ", "INFO: ")):
            records = [{**row, "__MONOTONIC_TIMESTAMP": "713104", "MESSAGE": prefix + info + critical},
                       {**row, "__MONOTONIC_TIMESTAMP": "711845", "MESSAGE": prefix + warning + fallback}]
            events = power_history.timeline(records)[boot]
            self.assertEqual([e["event"] for e in events],
                             ["repowerd:on_battery_read_failed", "repowerd:critical"])
            self.assertNotIn("PRIVATE", str(events))
        fail = "dbus_power_off() failed: PRIVATE"
        self.assertEqual(power_history.event({**row, "MESSAGE": "LogindSystemPowerControl: " + fail}),
                         "repowerd:poweroff_failed")
        for text in ("previous: " + fail, "previous: Call to PowerOff failed: PRIVATE",
                     "previous: " + logged + critical, logged + fail, "LogindSystemPowerControl: " + fallback,
                     logged + "DEBUG: " + critical, logged + "INFO: " + fallback,
                     logged + critical + " PRIVATE", logged + "is_using_battery_power() => true"):
            self.assertIsNone(power_history.event({**row, "MESSAGE": text}))
        with patch.object(Path, "read_text", return_value=boot), \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"")) as run:
            power_history.history()
            grep, = [a for a in run.call_args.args[0] if a.startswith("--grep=")]
            self.assertRegex(logged + fallback, grep.removeprefix("--grep="))

    def test_equal_timestamps_and_broken_query(self):
        boot = "a" * 32
        stamp = {"_BOOT_ID": boot, "SYSLOG_IDENTIFIER": "timekeeper",
                 "__MONOTONIC_TIMESTAMP": "95936863", "__REALTIME_TIMESTAMP": "1797699000000000"}
        first = {**stamp, "MESSAGE": "Cannot create data directory!"}
        last = {**stamp, "MESSAGE": "Failed to write offset file!"}
        markers = "\n".join(map(json.dumps, (last, first))).encode()
        for invalid in (b"{", b"[]", json.dumps({**first, "__MONOTONIC_TIMESTAMP": ["1"]}).encode(),
                        json.dumps({**first, "_BOOT_ID": None}).encode()):
            with patch.object(Path, "read_text", return_value=boot), \
                    patch.object(subprocess, "run", side_effect=[
                        subprocess.CompletedProcess([], 0, b"", b""),
                        subprocess.CompletedProcess([], 0, json.dumps(last).encode() + b"\n" + invalid, b""),
                        subprocess.CompletedProcess([], 0, markers, b"")]):
                result = power_history.history()
            self.assertEqual(set(result["unavailable"]), {"jobs"})
            self.assertEqual([x["event"] for x in result["boots"][boot]],
                             ["timekeeper:create_failed", "timekeeper:store_failed"])

    def test_journal_limits(self):
        boot_id = "c" * 32
        row = {"_BOOT_ID": boot_id, "SYSLOG_IDENTIFIER": "systemd-timesyncd",
               "MESSAGE_ID": "7c8a41f37b764941a0e1780b1be2f037",
               "__REALTIME_TIMESTAMP": "1798228660748865", "__MONOTONIC_TIMESTAMP": "41551451"}
        record = (json.dumps(row) + "\n").encode()
        with patch.object(Path, "read_text", return_value=boot_id), patch.object(power_history, "LIMIT", 1), \
                patch.object(subprocess, "run", side_effect=[
                    subprocess.CompletedProcess([], 0, record * 2, b""),
                    subprocess.CompletedProcess([], 0, b"", b""),
                    subprocess.TimeoutExpired("journalctl", 10)]) as run:
            result = power_history.history()
        self.assertEqual(result["unavailable"], {"markers": "TimeoutExpired"})
        self.assertEqual(result["limited"], ["structured"])
        self.assertEqual([r["event"] for r in result["boots"][boot_id]], ["clock_synced"])
        for i, call in enumerate(run.call_args_list):
            args = call.args[0]
            self.assertIn("--system", args)
            self.assertIn("-r", args)
            self.assertEqual(args[args.index("-n") + 1], "2")
            fields, = [a for a in args if a.startswith("--output-fields=")]
            self.assertNotIn("FILE", fields)
            self.assertNotIn("SESSION_ID", fields)
            self.assertEqual("MESSAGE" in fields.split(","), i != 0)
            self.assertEqual("REALTIME_USEC" in fields.split(","), i == 0)
        self.assertIn("_PID=1", run.call_args_list[1].args[0])
        self.assertIn("SYSLOG_IDENTIFIER=systemd-pstore", run.call_args_list[2].args[0])

    def test_equal_clock_across_queries(self):
        boot = "a" * 32
        stamp = {"_BOOT_ID": boot, "__MONOTONIC_TIMESTAMP": "95936863", "__REALTIME_TIMESTAMP": "1797699000000000",
                 "__SEQNUM_ID": "b" * 32}
        job = {**stamp, "SYSLOG_IDENTIFIER": "systemd", "_PID": "1", "UNIT": "timekeeper.service",
               "MESSAGE_ID": "39f53479d3a045ac8e11786248231fbf", "MESSAGE": "Started timekeeper.", "__SEQNUM": "20"}
        marker = {**stamp, "SYSLOG_IDENTIFIER": "timekeeper", "MESSAGE": "Failed to write offset file!",
                  "__SEQNUM": "19"}
        other = {**marker, "__SEQNUM": "1", "__SEQNUM_ID": "c" * 32}
        with patch.object(Path, "read_text", return_value=boot), \
                patch.object(subprocess, "run", side_effect=[
                    subprocess.CompletedProcess([], 0, b"", b""),
                    subprocess.CompletedProcess([], 0, json.dumps(job).encode(), b""),
                    subprocess.CompletedProcess([], 0, "\n".join(map(json.dumps, [marker, other])).encode(), b"")]):
            events = power_history.history()["boots"][boot]
        self.assertEqual([x["seqnum"] for x in events], [19, 1, 20])

    def test_no_visible_markers(self):
        with patch.object(Path, "read_text", return_value="a" * 32), \
                patch.object(subprocess, "run", side_effect=[
                    subprocess.CompletedProcess([], 1, b"", b"permission denied"),
                    subprocess.CompletedProcess([], 0, b"", b""),
                    subprocess.CompletedProcess([], 1, b"", b"")]):
            result = power_history.history()
        self.assertEqual(result["boots"], {})
        self.assertEqual(result["unavailable"], {"structured": "CalledProcessError"})


class BootTest(unittest.TestCase):
    def setUp(self):
        boot.errors.clear()

    def test_rtc_status(self):
        for line, expected in (("", None), ("0", False), ("1", True), ("2", None), ("1 extra", None)):
            snapshot, = boot.early_audio(["S10e audio snapshot: uptime=35.1s format=2",
                                          "S10e RTC cleared: " + line, "ABOX runtime PM: suspended"])
            self.assertIs(snapshot.get("rtc_cleared"), expected)

    def test_android_boot_history(self):
        prefix = "[persist.sys.boot.reason.history]: ["
        self.assertIsNone(boot.boot_reasons([]))
        self.assertIsNone(boot.boot_reasons([prefix + "reboot,123", "[ro.serialno]: [PRIVATE]"]))
        self.assertEqual(boot.boot_reasons([prefix + "]"]), [])
        self.assertEqual(boot.boot_reasons([prefix + "reboot,111", "shutdown,battery,222",
                                            "kernel_panic,PRIVATE,333", "usb,444", "reboot,555]",
                                            "[ro.serialno]: [PRIVATE]"]),
                         [{"reason": "reboot", "realtime_s": 111},
                          {"reason": "shutdown,battery", "realtime_s": 222},
                          {"reason": "other", "realtime_s": 333},
                          {"reason": "usb", "realtime_s": 444}])
        self.assertEqual(boot.boot_reasons([prefix + "reboot,charger,1797898363]"]),
                         [{"reason": "reboot,charger", "realtime_s": 1797898363}])
        lines = [prefix + "reboot,123", "kernel_panic,[PRIVATE],124]",
                 "[sys.boot.reason]: [kernel_panic,PRIVATE]", "[ro.boot.bootreason]: [reboot,PRIVATE]"]
        with patch.object(boot, "run", side_effect=[lines, []]):
            result = boot.android()
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertEqual(result["sys.boot.reason"], "other")
        self.assertEqual(result["ro.boot.bootreason"], "other")
        self.assertEqual(result["boot_history"], [{"reason": "reboot", "realtime_s": 123},
                                                   {"reason": "other", "realtime_s": 124}])

    def filter_audio(self, lines, *args):
        source = Path(__file__).with_name("beyond0lte-audio-log.awk")
        return subprocess.check_output(["awk", *args, "-f", source], text=True,
                                       input="\n".join(lines) + "\n", timeout=5).splitlines()

    def filter_kernel(self, lines):
        source = Path(__file__).with_name("beyond0lte-audio-kernel.awk")
        return subprocess.check_output(["awk", "-f", source], text=True,
                                       input="\n".join(lines) + "\n", timeout=5).splitlines()

    def test_audio_init_triggers(self):
        origin = "from (/vendor/etc/init/android.hardware.audio.service.rc:123)"
        running = "init.svc.ut-abox-prime=running && vendor.ut.abox.prime=active"
        manager = "[    5.101000] init: starting service 'hwservicemanager'..."
        start = "[   10.950000] init: starting service 'ut-abox-prime'..."
        hal = "[   11.201000] init: starting service 'vendor.audio-hal'..."
        exit_line = "[   21.202000] init: Service 'ut-abox-prime' (pid 111) exited with status 0"
        lines = [
            manager,
            f"[   10.948100] init: processing action (boot) {origin}", start,
            f"[   11.200000] init: processing action ({running}) {origin}", hal,
            exit_line + " oneshot service took 10 seconds",
            f"[   21.204000] init: processing action (init.svc.ut-abox-prime=stopped) {origin}",
            f"[   21.205000] init: processing action (boot) {origin.replace('audio', 'PRIVATE')}",
            f"[   21.206000] init: processing action ({running} && PRIVATE) {origin}",
            "[   21.207000] init: Command 'setprop vendor.ut.abox.prime PRIVATE' failed",
            "[   21.208000] unrelated: abox PRIVATE",
        ]
        filtered = self.filter_kernel(lines)
        self.assertNotIn("PRIVATE", str(filtered))
        snapshot, = boot.early_audio(["ABOX runtime PM: active", *filtered])
        self.assertEqual(snapshot["dmesg"], "read")
        self.assertEqual(snapshot["dmesg_first"], "5.101000")
        self.assertEqual(snapshot["init"], [manager, start, hal, exit_line])
        self.assertEqual(snapshot["prime_actions"], [{"time_s": "10.948100", "action": "boot"},
                                                    {"time_s": "11.200000", "action": "active"},
                                                    {"time_s": "21.204000", "action": "stopped"}])
        self.assertEqual(self.filter_kernel([start] * 30).count(start), 24)
        self.assertIn("ABOX init: truncated", self.filter_kernel([manager] * 17))

    def test_suspend_restarts(self):
        begin = "[    5.450000] init: starting service 'system_suspend'..."
        signal = "[    5.860000] init: Service 'system_suspend' (pid 61) received signal 6"
        again = "[   10.468000] init: starting service 'system_suspend'..."
        lines = [begin, signal + " PRIVATE", again, signal.replace("'system_suspend'", "'system_suspend2'")]
        filtered = self.filter_kernel(lines)
        self.assertNotIn("PRIVATE", str(filtered))
        report, = boot.early_audio(["ABOX runtime PM: active", *filtered])
        self.assertEqual(report["init"], [begin, signal, again])
        many = [begin.replace("5.450000", f"5.{i:06}") for i in range(13)]
        manager = "[    5.450000] init: starting service 'hwservicemanager'..."
        cut = self.filter_kernel(many + [manager, signal])
        report, = boot.early_audio(["ABOX runtime PM: active", *cut])
        self.assertEqual(report["init"], [*many[:4], *many[-3:], manager, signal])
        self.assertTrue(report["init_truncated"] and report["suspend_init_truncated"])
        self.assertNotIn("SystemSuspend init: truncated", self.filter_kernel([manager] * 17))
        self.assertEqual(self.filter_kernel([begin] * 10 + ["[  5.500] charger: ***** END LAST KMSG *****", again]),
                         ["S10e dmesg: read", "S10e dmesg first: 10.468000", again])

    def test_early_kernel_quality(self):
        old = "[   3.101] init: starting service 'abox'..."
        start = "[   3.100] charger: ******** LAST KMSG ********"
        end = "[   3.102] charger: ******** END LAST KMSG ********"
        current = "[   4.000] samsung-abox 18c50000.abox: calliope2.dt is loaded"
        expected = ["S10e dmesg: read", "S10e dmesg first: 4.000", current]
        self.assertEqual(self.filter_kernel([start, old, end, current]), expected)
        self.assertEqual(self.filter_kernel([old, end, current]), expected)
        self.assertEqual(self.filter_kernel([]), ["S10e dmesg: empty"])
        self.assertEqual(self.filter_kernel([start, old]), ["S10e dmesg: incomplete"])
        self.assertEqual(self.filter_kernel([old, end]), ["S10e dmesg: incomplete"])
        self.assertEqual(self.filter_kernel([current, start, old]), ["S10e dmesg: incomplete", *expected[1:]])
        self.assertEqual(self.filter_kernel(["S10e dmesg failed"]), ["S10e dmesg: unavailable"])
        self.assertEqual(self.filter_kernel([current, "S10e dmesg failed"])[0], "S10e dmesg: unavailable")
        noise = [f"[   {n}.000] samsung-abox 18c50000.abox: pm qos aud: 295000kHz" for n in range(5, 245)]
        result = self.filter_kernel([current, *noise])
        self.assertEqual(result, expected + noise[-160:])

    def test_driver_markers(self):
        prefix = "[    5.000] samsung-abox 18c50000.abox: "
        good = ["Invalid calliope state: 0", "Calliope is not compatible with the driver",
                "Calliope is ready to sing (version:TEST)", "wakeup from WFI",
                "Failed to download firmware", "component register failed:-2",
                "new extra firmware calliope2.dt", "calliope2.dt is loaded",
                "abox_enable", "abox_disable"]
        good += ["abox_core_download_firmware: download " + name for name in boot.FIRMWARE[:4]]
        normal = [prefix + line for line in good]
        untrusted = [prefix + line for line in (
            "Calliope is ready to sing (version:PRIVATE)",
            "abox_register_void_component: PRIVATE register failed (-12)",
            "abox_register_component_work_func: PRIVATE register failed (-1)",
            "abox_register_component: PRIVATE register fail",
            "calliope PRIVATE", "new extra firmware PRIVATE.bin", "PRIVATE is loaded",
            "calliope2.dt is loaded PRIVATE", "Failed to download firmware PRIVATE")]
        untrusted += ["[  5.100] ASoC: PRIVATE", "[  5.201] samsung-abox-gic 18cf1000.abox-gic: PRIVATE"]
        expected = normal + [prefix + msg for msg in (
            "Calliope is ready to sing", "abox_register_void_component: control register failed (-12)",
            "abox_register_component_work_func: control register failed (-1)",
            "abox_register_component: control register fail")]
        filtered = self.filter_kernel(normal + untrusted)
        self.assertEqual(filtered[2:], expected)
        for records in (filtered, normal + untrusted):
            report, = boot.early_audio(["ABOX runtime PM: active", *records])
            self.assertEqual(report["calliope"], expected)
            self.assertNotIn("PRIVATE", str(report))

    def test_hal_log(self):
        lines = [
            "--------- beginning of main",
            "  10.985000  129  129 I audiohalservice: Start audio hal service",
            "  11.305400  129  129 V soundtrigger_hw_primary: set_mixer_ctrls: VTS Force Reset configured value: 1",
            "  16.555100    0 4421 V audio_hw_primary: adev_open: audio_hw_if",
            "  16.701001  129  129 I audio_hw_primary: proxy-getAudioDeviceInstance: created Audio HW Device Instance!",
            "  16.746500  129  129 I audio_hw_proxy_9820: proxy-proxy_set_mixercontrol: set Mixer Control(ABOX Tickle) to 1",
            "  16.747901  129  129 I audio_route: Num Mixer Controls = 854",
            '  16.810000  129  129 W audio_route: parser: Unable to find mixer "PRIVATE"',
            "  16.888000  129  129 I audio_hw_proxy_9820: proxy-proxy_init_route: opened Mixer & initialized audio route",
            "  16.890000  129  129 I audio_hw_primary: device-adev_open: opened Primary Audio HW Device(ref = 1)",
            "  23.890000  129  188 I audio_hw_proxy_9820: proxy-mixer_update_loop: Mixer Update Timeout, it will be destroyed",
            "  23.890101  129  188 I audio_hw_proxy_9820: proxy-mixer_update_loop: all mixer controls are found",
        ]
        noise = ["  24.000000  129  188 I unrelated: Start audio hal service",
                 "  25.000000  129  188 I audio_hw_primary: PRIVATE",
                 "  25.100000  129  188 I audio_hw_proxy_9820: failed to init audio route for USB Gain usb_card: 1",
                 "  25.200000  129  188 I soundtrigger_hw_primary: VTS Force Reset configured value: 10",
                 "PRIVATE 129 188 I audiohalservice: Start audio hal service"]
        report = self.filter_audio(lines + noise + lines)
        self.assertNotIn("PRIVATE", str(report))
        snapshot, = boot.early_audio(["ABOX runtime PM: active", *report])
        self.assertEqual(snapshot["hal_log"], "read")
        events = snapshot["hal_events"]
        self.assertEqual([x["event"] for x in events], [
            "hal_start", "vts_reset", "wrapper_open", "primary_allocated", "tickle_requested",
            "enumerating_controls", "unknown_control", "route_initialized", "primary_opened",
            "updater_timeout", "updater_finished"])
        self.assertEqual(events[2], {"time_s": "16.555100", "pid": "0", "tid": "4421", "event": "wrapper_open"})
        self.assertEqual(self.filter_audio(noise), ["SystemSuspend log: no_matches", "Audio log: no_matches"])
        repeated = [lines[1].replace("129  129", f"{pid}  {pid}") for pid in range(50)]
        capped = self.filter_audio(repeated)
        self.assertEqual(len(capped), 50)
        self.assertEqual(capped[-1], "Audio log: truncated events=48")

    def test_repeated_open_on_binder_worker(self):
        lines = [
            "16.500 0 4421 V audio_hw_primary: adev_open: audio_hw_if",
            "16.800 129 188 I audio_hw_primary: opened Primary Audio HW Device(ref = 1)",
            '16.801 129 188 W audio_route: Unable to find mixer "PRIVATE"',
            *[f'16.{i} 129 188 W audio_route: Unable to find mixer "PRIVATE"' for i in range(802, 903)],
            "17.500 0 4421 V audio_hw_primary: adev_open: audio_hw_if",
            "17.800 129 188 I audio_hw_primary: opened Primary Audio HW Device(ref = 1)",
            "17.801 129 188 I audio_hw_primary: opened existing Primary Audio HW Device(ref = 2)",
        ]
        filtered = self.filter_audio(lines + lines)
        self.assertNotIn("PRIVATE", str(filtered))
        self.assertEqual([x.split()[-1] for x in filtered], [
            "no_matches", "wrapper_open", "primary_opened", "unknown_control", "wrapper_open",
            "primary_opened", "primary_reused", "events=6"])

    def test_samsung_mixer_xml(self):
        examples = {
            "mixer_default": "audio_hw_primary: proxy-adev_init_route: no mixer_info or there is error, "
                             "will use default mixer file(/vendor/etc/mixer_paths.xml)",
            "mixer_specific": "audio_hw_primary: proxy-adev_init_route: there is mixer_info, "
                              "will use specific mixer file(/vendor/etc/PRIVATE.xml)",
            "regional_mixer": "audio_route: get_csc_xml_path: (/vendor/etc/mixer_paths_ABC.xml)",
            "mixer_opened": "audio_route: init: path (/vendor/etc/mixer_paths_ABC.xml)",
            "gains_opened": "audio_route: init: include path (/vendor/etc/mixer_gains.xml)",
            "mixer_control_skipped": "audio_route: Control 'PRIVATE' doesn't exist - skipping",
            "mixer_subpath_missing": "audio_route: unable to find sub path 'PRIVATE'",
            "mixer_path_missing": "audio_route: unable to find path 'PRIVATE'",
            "mixer_enum_unknown": "audio_route: unknown enum value string PRIVATE for ctl PRIVATE",
            "mixer_open_failed": "audio_route: Failed to open /vendor/etc/mixer_paths.xml: PRIVATE",
            "gains_open_failed": "audio_route: Failed to open /vendor/etc/mixer_gains_ABC.xml: PRIVATE",
            "mixer_xml_failed": "audio_route: Error in mixer xml (/system/etc/mixer_paths.xml)",
        }
        inputs = [f"11.{i:06} 129 188 I {line}" for i, line in enumerate(examples.values())]
        noise = [line.replace("audio_route:", "other:").replace("audio_hw_primary:", "other:") for line in inputs]
        noise += [line.replace(": ", ": previous: ", 1) for line in inputs]
        noise += ["11.0 129 188 I audio_route: " + s for s in (
            "init: path (/vendor/etc/mixer_usb_default.xml)", "init: path (/vendor/etc/mixer_gains.xml)",
            "init: path (/vendor/etc/mixer_paths_PRIVATE.xml)", "init: path (/vendor/etc/mixer_paths.xml) extra",
            "init: include path (/vendor/etc/mixer_paths.xml)", "update_csc_code: (PRIVATE : PRIVATE)",
            "Failed to open /vendor/etc/mixer_usb_gray.xml: PRIVATE", "Control 'PRIVATE' doesn't exist")]
        self.assertEqual(self.filter_audio(noise), ["SystemSuspend log: no_matches", "Audio log: no_matches"])
        for error in (examples["mixer_xml_failed"], "audio_route: Failed to create XML parser",
                      "audio_route: Failed to create XML ext_parser"):
            lines = [*inputs[:-1], "11.1 129 188 E " + error]
            output = self.filter_audio(lines + lines + noise)
            self.assertEqual([x.split()[-1] for x in output[1:-1]], list(examples))
            self.assertEqual(output[-1], "Audio log: read events=12")
            for name in ("PRIVATE", "ABC", ".xml"):
                self.assertNotIn(name, str(output))
        flood = [f"10.{i} 0 4421 V audio_hw_primary: adev_open: audio_hw_if" for i in range(90)]
        output = self.filter_audio(flood + inputs)
        self.assertEqual([x.split()[-1] for x in output[-13:-1]], list(examples))
        self.assertEqual(output[-1], "Audio log: truncated events=48")

    def test_failure_after_many_opens(self):
        controls = [f"16.{i} 129 188 I audio_route: Num Mixer Controls = 854" for i in range(100, 200)]
        failed = "19.900 129 188 E audio_hw_primary: failed to init Audio Proxy"
        self.assertEqual(self.filter_audio(controls + [failed]), [
            "SystemSuspend log: no_matches",
            "Audio event: 16.100 129 188 enumerating_controls",
            "Audio event: 19.900 129 188 primary_failed", "Audio log: read events=2"])
        opens = [f"17.{i} 0 4421 V audio_hw_primary: adev_open: audio_hw_if" for i in range(100, 200)]
        route = "20.000 129 188 E audio_hw_proxy_9820: failed to re-init audio route"
        result = self.filter_audio(controls + opens + [failed, route])
        self.assertEqual(len(result), 50)
        self.assertEqual(result[1], "Audio event: 16.100 129 188 enumerating_controls")
        self.assertEqual(result[-4:], ["Audio event: 17.144 0 4421 wrapper_open",
                                       "Audio event: 19.900 129 188 primary_failed",
                                       "Audio event: 20.000 129 188 route_failed", "Audio log: truncated events=48"])

    def test_hal_errors(self):
        lines = [
            "audiohalservice: Could not register Audio Core API",
            "audiohalservice: Could not register Soundtrigger API",
            "soundtrigger_hw_primary: stdev_open: VTS Force Reset configuration Failed",
            "soundtrigger_hw_primary: stdev_open: failed to open SoundTrigger HW Device",
            "audio_hw_primary: devicesFactoryHal->openDevice() error -1 loading module primary",
            "audio_hw_primary: failed to init Audio Proxy",
            "audio_hw_proxy_9820: failed to set Mixer Control(ABOX Tickle)",
            "audio_hw_proxy_9820: failed to init audio route for USB Gain usb_card: 1",
            "audio_hw_proxy_9820: failed to re-init audio route",
        ]
        report = self.filter_audio([f"11.{i}  129  188 E {line}" for i, line in enumerate(lines)])
        self.assertEqual([line.split()[-1] for line in report[1:-1]], [
            "hal_registration_failed", "soundtrigger_registration_failed", "vts_reset_failed",
            "vts_open_failed", "wrapper_failed", "primary_failed", "tickle_failed", "route_failed"])
        self.assertEqual(report[-2], "Audio event: 11.8 129 188 route_failed")

    def test_suspend_log(self):
        tag = "android.system.suspend@1.0-service:"
        lines = [
            f"     7.448573    80    80 E {tag} error opening /sys/power/wakeup_count: Permission denied",
            f"     8.253857    80    80 E {tag} error opening /sys/power/state: No such file or directory",
            f"    12.672668    80    82 I {tag} automatic system suspend enabled",
            f"    12.698535    80    82 E {tag} Autosuspend already started.",
            f"    14.600000    91    91 E {tag} error opening /sys/power/state: PRIVATE",
            "    16.800000     0  4421 V audio_hw_primary: adev_open: audio_hw_if",
        ]
        noise = [lines[0].replace("wakeup_count", "suspend_stats"), lines[0].replace("opening", "reading"),
                 lines[0].replace("wakeup_count:", "wakeup_count2:"), lines[0].replace(tag, "SystemSuspend:"),
                 lines[0].replace(" E ", " I "), lines[1].split(": No")[0] + ":",
                 lines[2].replace(" I ", " E "), lines[2] + " PRIVATE", lines[3][:-1],
                 lines[3].replace("80", "PRIVATE"), lines[3].replace("82", "1" * 1000)]
        self.assertEqual(self.filter_audio(noise), ["SystemSuspend log: no_matches", "Audio log: no_matches"])
        filtered = self.filter_audio(lines + noise + lines)
        self.assertNotIn("PRIVATE", str(filtered))
        self.assertNotIn("Permission", str(filtered))
        report, = boot.early_audio(["ABOX runtime PM: active", *filtered,
                                    "SystemSuspend event: 5.0 91 91 PRIVATE",
                                    "SystemSuspend event: 5.1 91 91 state_open_failed errno=PRIVATE",
                                    "SystemSuspend: PRIVATE"])
        self.assertNotIn("PRIVATE", str(report))
        self.assertEqual(report["suspend_log"], "read")
        self.assertEqual(report["hal_log"], "read")
        self.assertEqual(report["suspend_events"], [
            {"time_s": "7.448573", "pid": "80", "tid": "80", "event": "wakeup_count_open_failed", "errno": 13},
            {"time_s": "8.253857", "pid": "80", "tid": "80", "event": "state_open_failed", "errno": 2},
            {"time_s": "12.672668", "pid": "80", "tid": "82", "event": "autosuspend_enabled"},
            {"time_s": "12.698535", "pid": "80", "tid": "82", "event": "autosuspend_already_started"},
            {"time_s": "14.600000", "pid": "91", "tid": "91", "event": "state_open_failed"}])
        self.assertNotIn("logcat_time_out_of_range", report)
        self.assertEqual(report["hal_events"][0]["event"], "wrapper_open")

    def test_suspend_log_limits(self):
        tag = "android.system.suspend@1.0-service:"
        burst = [f"18.{i} 80 82 E {tag} Autosuspend already started." for i in range(1000)]
        opens = [f"16.{i} 0 4421 V audio_hw_primary: adev_open: audio_hw_if" for i in range(100)]
        error = f"21.001 90 90 E {tag} error opening /sys/power/wakeup_count: PRIVATE"
        lines = self.filter_audio(burst + opens + [error])
        self.assertNotIn("PRIVATE", str(lines))
        self.assertIn("SystemSuspend log: truncated events=5", lines)
        self.assertIn("Audio log: truncated events=48", lines)
        header = "S10e audio snapshot: uptime=35.1s format=2"
        truncated, full, absent, old = boot.early_audio([
            header, *lines[:3], header, *lines, "S10e audio snapshot: complete",
            header, "SystemSuspend log: unavailable", "Audio log: unavailable", header, "Audio log: read"])
        self.assertNotIn("suspend_log", truncated)
        self.assertFalse(truncated["complete"])
        self.assertEqual(len(truncated["suspend_events"]), 3)
        self.assertEqual(len(full["suspend_events"]), 5)
        self.assertEqual(full["suspend_events"][-1]["event"], "wakeup_count_open_failed")
        self.assertEqual(len(full["hal_events"]), 48)
        self.assertEqual(full["suspend_log"], "truncated")
        self.assertEqual(full["hal_log"], "truncated")
        self.assertTrue(full["complete"])
        self.assertEqual(absent["suspend_log"], "unavailable")
        self.assertNotIn("suspend_events", absent)
        self.assertNotIn("suspend_log", old)

    def test_logcat_clock_jump(self):
        for value in ("-329189.315242", "220752011.904057", "11.496898"):
            for message in ("80 80 E android.system.suspend@1.0-service: error opening /sys/power/state: Permission denied",
                            "0 4421 V audio_hw_primary: adev_open: audio_hw_if"):
                filtered = self.filter_audio([f"{value}   {message}"])
                report, = boot.early_audio(["S10e audio snapshot: uptime=35.12s format=2", *filtered,
                                            "S10e audio snapshot: end_uptime=35.50s", "S10e audio snapshot: complete"])
                event, = report.get("hal_events", report.get("suspend_events"))
                self.assertEqual(event["time_s"], value)
                self.assertEqual(report.get("logcat_time_out_of_range", False), value != "11.496898")

    def test_hal_maps(self):
        prefix = "ffff0000-ffff1000 r-xp 00001000 00:01 123 "
        rows = [prefix + path for path in ("/android/vendor/lib/vndk/libtinyalsa.so",
                                           "/vendor/lib/vndk/libtinyalsa.so",
                                           "/android/system/apex/com.android.vndk.current/lib/libaudioroute.so",
                                           "/android/apex/com.android.vndk.v31/lib/libtinyalsa.so",
                                           "/vendor/lib/hw/audio.primary.exynos9820.so",
                                           "/data/PRIVATE/libaudioproxy.so", "/vendor/lib/PRIVATE.so")]
        report = self.filter_audio(rows, "-v", "pid=4715")
        self.assertNotIn("PRIVATE", str(report))
        self.assertNotIn("ffff", str(report))
        first, second = boot.early_audio(["ABOX runtime PM: active", *report, "Audio maps: 4800 unavailable",
                                          "Audio log: unavailable", "ABOX runtime PM: suspended", report[0]])
        self.assertEqual(first["hal_maps"]["4715"], {"status": "read", "modules": [
            "/vendor/lib/vndk/libtinyalsa.so", "/system/apex/com.android.vndk.current/lib/libaudioroute.so",
            "/apex/com.android.vndk.v31/lib/libtinyalsa.so",
            "/vendor/lib/hw/audio.primary.exynos9820.so"]})
        self.assertEqual(first["hal_maps"]["4800"], {"status": "unavailable", "modules": []})
        self.assertEqual(first["hal_log"], "unavailable")
        self.assertIsNone(second["hal_maps"]["4715"]["status"])

    def test_audio_snapshots(self):
        irq = "185:  1  0  0  2  4  0  0  0  GIC-0  78 Edge      18cf1000.abox-gic"
        snapshots = boot.early_audio([
            "Starting beyond0lte-audio.service",
            "S10e audio snapshot: uptime=35.12s",
            "ABOX runtime PM: resuming",
            "ut-abox-prime: running started_ns=10948236000",
            "vendor.audio-hal:  started_ns=",
            "abox: running started_ns=11754735000",
            "ABOX first resume result: requesting",
            "[   10.948100] init: starting service 'ut-abox-prime'...",
            "[   10.948100] init: starting service 'ut-abox-prime'...",
            "Blocked: ut-abox-prime 111/111",
            "Wait channel: rpm_resume",
            "[<0000000000000000>] rpm_resume+0x188/0x6e8",
            "SystemSuspend pid=4495 visible_fds=15 state=yes wakeup_count=yes",
            "S10e audio snapshot: uptime=105.17s",
            "ABOX runtime PM: suspended",
            "ABOX power policy: auto",
            "ABOX first resume result: active",
            irq,
            "[   16.752671] samsung-abox-gic 18cf1000.abox-gic: abox_gic_init_gic",
        ])
        first, second = snapshots
        self.assertEqual(first["blocked"], [{"task": "ut-abox-prime 111/111", "wchan": "rpm_resume",
                                             "stack": ["rpm_resume"]}])
        self.assertEqual(first["services"]["ut-abox-prime"]["state"], "running")
        self.assertEqual(first["services"]["abox"]["started_ns"], "11754735000")
        self.assertEqual(first["services"]["vendor.audio-hal"], {"state": None, "started_ns": None})
        self.assertEqual(first["init"], ["[   10.948100] init: starting service 'ut-abox-prime'..."])
        self.assertEqual(first["ABOX first resume result"], "requesting")
        self.assertIn("wakeup_count=yes", first["suspend_fds"])
        self.assertEqual(second, {"uptime": "105.17s", "runtime": "suspended", "blocked": None,
                                  "ABOX power policy": "auto", "ABOX first resume result": "active",
                                  "irq": 7})
        self.assertIsNone(boot.irq_total(irq.replace("abox-gic", "other")))

    def test_legacy_boot(self):
        snapshot, = boot.early_audio([
            "ABOX runtime PM: resuming", "Blocked: audio.service 4715/4715",
            "[<0000000000000000>] abox_ctl_get+0x40/0x104",
        ])
        self.assertEqual(snapshot["blocked"][0]["stack"], ["abox_ctl_get"])
        self.assertNotIn("uptime", snapshot)
        self.assertNotIn("irq", snapshot)
        self.assertEqual(boot.early_audio([]), [])

    def test_partial_audio(self):
        header = "S10e audio snapshot: uptime=35.1s format=2"
        partial, interrupted, failed, clean = boot.early_audio([
            header, "ABOX runtime PM: resuming",
            "beyond0lte-audio.service: start operation timed out. Terminating.",
            header, "Blocked: main_abox 22/88", "Wait channel: rpm_resume",
            header, "S10e blocked task scan: unavailable", "SystemSuspend: unavailable",
            "S10e audio snapshot: complete",
            header, "S10e blocked task scan: complete", "SystemSuspend: not_found",
            "ABOX properties: unavailable", "S10e audio snapshot: complete",
            "Blocked: stale 1/1",
        ])
        self.assertFalse(partial["complete"])
        self.assertIsNone(partial["blocked"])
        self.assertFalse(interrupted["tasks_complete"])
        self.assertEqual(interrupted["blocked"][0]["task"], "main_abox 22/88")
        self.assertTrue(failed["complete"])
        self.assertFalse(failed["tasks_complete"])
        self.assertIsNone(failed["blocked"])
        self.assertEqual(clean, {"uptime": "35.1s", "format": 2, "complete": True, "tasks_complete": True,
                                  "blocked": [], "suspend_fds": "SystemSuspend: not_found",
                                  "properties_unavailable": True})

    def test_legacy_fd_visibility(self):
        header = "S10e audio snapshot: uptime=420.12s format=2"
        footer = "S10e audio snapshot: complete"
        for result in ("visible_fds=0 state=no wakeup_count=no", "visible_fds=9 state=yes wakeup_count=no"):
            line = "SystemSuspend pid=44 " + result
            previous, same, lost = boot.early_audio([
                header.removesuffix(" format=2"), line, header, line, footer, header, line])
            for report in (previous, same, lost):
                self.assertEqual(report["suspend_fds"], line)
                self.assertTrue(report["suspend_fd_unverified"])
                self.assertNotIn("suspend_scan", report)
            self.assertNotIn("format", previous)
            self.assertEqual(same["format"], 2)
            self.assertTrue(same["complete"])
            self.assertFalse(lost["complete"])
        good, = boot.early_audio([
            header, "SystemSuspend pid=44 visible_fds=9 state=yes wakeup_count=yes", footer])
        self.assertNotIn("suspend_fd_unverified", good)

    def test_incomplete_probe_identity(self):
        header = "S10e audio snapshot: uptime=35.10s format=2"
        first, second = boot.early_audio([
            header, "S10e dmesg: unavailable", "S10e blocked task scan: cmdline_unavailable",
            "ABOX properties: partial", "ut-abox-prime: running started_ns=10000000000",
            "S10e audio snapshot: end_uptime=35.28s", "S10e audio snapshot: complete",
            header, "Blocked: ut-abox-prime:grep 112/112", "ABOX helper PID: 111",
            "Wait channel: rpm_resume", "Blocked details: start_ticks=1100 stack=__switch_to,rpm_resume",
            "Blocked: kworker/0:1 101/101", "Blocked details: start_ticks=unknown stack=unavailable",
            "S10e blocked task scan: cmdline_unavailable", "ABOX init: truncated",
        ])
        self.assertEqual(first["dmesg"], "unavailable")
        self.assertTrue(first["complete"] and first["properties_partial"] and first["helper_cmdline_unavailable"])
        self.assertEqual(first["end_uptime"], "35.28s")
        self.assertFalse(first["tasks_complete"])
        self.assertIsNone(first["blocked"])
        self.assertEqual(first["services"]["ut-abox-prime"]["state"], "running")
        self.assertTrue(second["init_truncated"])
        self.assertFalse(second["complete"] or second["tasks_complete"])
        self.assertEqual(second["blocked"], [
            {"task": "ut-abox-prime:grep 112/112", "helper_pid": "111", "start_ticks": "1100",
             "wchan": "rpm_resume", "stack": ["__switch_to", "rpm_resume"]},
            {"task": "kworker/0:1 101/101", "start_ticks": None, "stack": None}])

    def test_snapshot_script(self):
        source = Path(__file__).resolve().parent
        helper = (source / "beyond0lte-audio-snapshot").read_text()
        # All proc and sysfs reads use a disposable tree. Keep the literal
        # path used to recognise the sh -c script in the fake cmdline.
        helper = helper.replace("/proc/", "proc/").replace("/sys/", "sys/").replace("'cd sys/", "'cd /sys/")
        helper = helper.replace("/usr/libexec/", "filters/").replace("/system/bin/logcat", "logcat")
        mock = """
ps() { [ "$2" = pid=,tid=,ppid=,stat=,comm= ] || exit 1; cat tasks; }
dmesg() { return 1; }
timeout() {
    case "$4" in
        getprop) cat props ;;
        logcat)
            case "$*" in *" android.system.suspend@1.0-service:I *:S") ;; *) return 1 ;; esac
            echo '16.800 0 4421 V audio_hw_primary: adev_open: audio_hw_if'
            echo '17.100 61 78 I android.system.suspend@1.0-service: automatic system suspend enabled'
            ;;
        *) exit 99 ;;
    esac
}
"""
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "filters").symlink_to(source)

            def put(path, text):
                dst = root / path
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(text)

            def capture():
                lines = subprocess.check_output(["/bin/sh", "-c", mock + helper], cwd=root,
                                                text=True, timeout=5).splitlines()
                self.assertNotIn("PRIVATE", str(lines))
                self.assertNotIn("deadbeef", str(lines))
                report, = boot.early_audio(lines)
                self.assertTrue(report["complete"])
                self.assertEqual(report["end_uptime"], "35.25s")
                return report

            put("proc/uptime", "35.25 90.00\n")
            put("proc/interrupts", "")
            put("tasks", "112 112 111 D grep\n111 111 1 S mksh\n122 122 1 S sh\n123 123 122 D setprop\n")
            put("proc/111/cmdline", "sh\0-c\0cd /sys/devices/platform/18c50000.abox/power || exit 1\n"
                "setprop vendor.ut.abox.prime requesting\nPRIVATE\0")
            put("proc/122/cmdline", "sh\0-c\0PRIVATE\0")
            put("proc/112/task/112/stack", "[<deadbeef>] rpm_resume+0x100/0x2a0\n")
            put("props", "[ro.serialno]: [PRIVATE]\n[init.svc.ut-abox-prime]: [running]\n")
            result = capture()
            self.assertTrue(result["tasks_complete"] and result["properties_partial"])
            self.assertEqual(result["dmesg"], "unavailable")
            self.assertEqual(result["hal_events"][0]["event"], "wrapper_open")
            self.assertEqual(result["suspend_log"], "read")
            self.assertEqual(result["suspend_event_count"], 1)
            self.assertEqual(result["hal_event_count"], 1)
            self.assertEqual(result["suspend_events"][0]["event"], "autosuspend_enabled")
            self.assertEqual(result["blocked"], [{"task": "ut-abox-prime:grep 112/112", "helper_pid": "111",
                                                  "stack": ["rpm_resume"], "start_ticks": None, "wchan": None}])
            (root / "proc/111/cmdline").unlink()
            put("props", "[ro.serialno]: [PRIVATE]\n")
            result = capture()
            self.assertTrue(result["helper_cmdline_unavailable"] and result["properties_unavailable"])
            self.assertFalse(result["tasks_complete"])
            self.assertIsNone(result["blocked"])

    def test_suspend_scan(self):
        source = Path(__file__).resolve().parent
        helper = (source / "beyond0lte-audio-snapshot").read_text()
        helper = helper.replace("/proc/", "proc/").replace("/sys/", "sys/").replace("/usr/libexec/", "filters/")
        helper = helper.replace("/rootsys/power/", "/root/sys/power/")
        mock = """
ps() { cat tasks; }
dmesg() { return 1; }
stat() {
    if [ -f vanish ] && [ -L proc/4495/fd/1 ]; then rm proc/4495/fd/1; fi
    if [ -f reuse ]; then
        mv proc/4495/fd/1 proc/4495/fd/2
        ln -s ../ns/pid proc/4495/fd/1
        rm reuse
    fi
    command stat "$@"
}
awk() {
    command awk "$@" || return 1
    case "$*" in *task/8562/status) if [ -f worker ]; then cat worker > proc/4495/task/8562/stat; fi ;; esac
}
timeout() {
    if [ "$4" = /system/bin/logcat ] && [ -f restart ]; then cat restart > proc/4495/task/4495/stat; fi
    if [ "$4" = /system/bin/logcat ] && [ -f logger ]; then cat logger > proc/4359/task/4359/stat; fi
    return 1
}
"""
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "filters").symlink_to(source)

            def put(path, text):
                dst = root / path
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(text)

            def capture():
                lines = subprocess.check_output(["/bin/sh", "-c", mock + helper], cwd=root,
                                                text=True, timeout=5).splitlines()
                self.assertNotIn("PRIVATE", str(lines))
                report, = boot.early_audio(lines)
                self.assertTrue(report["complete"])
                self.assertEqual(report["suspend_log"], "unavailable")
                return report

            put("proc/uptime", "420.52 70.40\n")
            put("proc/interrupts", "")
            tasks = "4495 4495 4055 Sl suspend@1.0-ser\n4495 8562 4055 S Binder:61_2\n4359 4359 4055 S logd\n"
            put("tasks", tasks)
            stat = "4495 (suspend@1.0-ser) S " + "1 " * 18 + "545 0 0\n"
            put("proc/4495/task/4495/stat", stat)
            logger = "4359 (logd) S " + "1 " * 18 + "498 0 0\n"
            put("proc/4359/task/4359/stat", logger)
            put("proc/4495/task/4495/status", "NStgid:\t4495\t61\nNSpid:\t4495\t61\n")
            put("proc/4495/task/8562/status", "NStgid:\t4495\t61\nNSpid:\t8562\t1472\n")
            put("proc/4495/task/8562/stat", "8562 (Binder:61_2) S " + "1 " * 18 + "34060 0 0\n")
            put("proc/4495/ns/pid", "PRIVATE")
            (root / "proc/4359/ns").mkdir(parents=True)
            (root / "proc/4359/ns/pid").symlink_to(root / "proc/4495/ns/pid")
            fd = root / "proc/4495/fd"
            fd.mkdir()
            (root / "sys/power").mkdir(parents=True)
            (root / "proc/4495/root").symlink_to(root)
            # Opening either FIFO would hang this test. A bind alias has a
            # different pathname but the same device and inode.
            for i, name in enumerate(("state", "wakeup_count")):
                node = root / "sys/power" / name
                os.mkfifo(node)
                alias = root / ("PRIVATE-" + name)
                alias.hardlink_to(node)
                (fd / str(i)).symlink_to(alias)
            result = capture()
            self.assertEqual(result["suspend_scan"], {"status": "matched", "pid": "4495", "start_ticks": "545"})
            self.assertEqual(result["suspend_fd_start_ticks"], "545")
            self.assertEqual(result["suspend_fds"], "SystemSuspend pid=4495 visible_fds=2 state=yes wakeup_count=yes")
            self.assertEqual(result["suspend_fd_errors"], 0)
            self.assertEqual(result["suspend_fd_repeat"], "same")
            self.assertEqual(result["suspend_pm_view"], {"state": "same", "wakeup_count": "same"})
            self.assertEqual(result["suspend_tasks_inspected"], 2)
            self.assertEqual(result["logd_same_pidns"], "yes")
            self.assertEqual(result["suspend_threads"]["8562"],
                             {"pid": "4495", "start_ticks": "34060", "stack": None, "ns_pid": "61", "ns_tid": "1472"})
            put("reuse", "1")
            result = capture()
            self.assertEqual(result["suspend_fd_repeat"], "different")
            self.assertEqual(result["suspend_fd_errors"], 0)
            self.assertTrue(result["suspend_fds"].endswith("state=yes wakeup_count=unknown"))
            self.assertTrue(capture()["suspend_fds"].endswith("state=yes wakeup_count=yes"))
            (fd / "2").unlink()
            (fd / "1").unlink()
            (root / "proc/4495/root").unlink()
            result = capture()
            self.assertEqual(result["suspend_pm_view"], {"state": "unknown", "wakeup_count": "unknown"})
            self.assertTrue(result["suspend_fds"].endswith("state=yes wakeup_count=unknown"))
            # Separate sysfs view: the same path can refer to a different
            # inode inside the service. Neither side may open the FIFO.
            guest = root / "proc/4495/root/sys/power"
            guest.mkdir(parents=True)
            (guest / "state").hardlink_to(root / "sys/power/state")
            os.mkfifo(guest / "wakeup_count")
            (fd / "1").symlink_to(guest / "wakeup_count")
            result = capture()
            self.assertEqual(result["suspend_pm_view"], {"state": "same", "wakeup_count": "different"})
            self.assertTrue(result["suspend_fds"].endswith("state=yes wakeup_count=yes"))
            put("vanish", "1")
            result = capture()
            self.assertEqual(result["suspend_fd_errors"], 1)
            self.assertTrue(result["suspend_fds"].endswith("state=yes wakeup_count=unknown"))
            put("worker", "8562 (Binder:61_2) S " + "1 " * 18 + "55000 0 0\n")
            put("logger", logger.replace("498", "900"))
            result = capture()
            self.assertEqual(result["suspend_threads"]["8562"], {"pid": "4495", "start_ticks": None, "stack": None})
            self.assertEqual(result["logd_same_pidns"], "unknown")
            (root / "proc/4359/ns/pid").unlink()
            put("proc/4359/ns/pid", "PRIVATE")
            put("proc/4495/task/8562/status", "NStgid:\t4495\t61\nNSpid:\t8562\t1472\tPRIVATE\n")
            result = capture()
            self.assertNotIn("ns_tid", result["suspend_threads"]["8562"])
            self.assertEqual(result["logd_same_pidns"], "no")
            self.assertTrue(result["suspend_fds"].endswith("state=yes wakeup_count=no"))
            self.assertNotIn("suspend_fd_unverified", result)
            (fd / "2").symlink_to(root / "gone")
            result = capture()
            self.assertEqual(result["suspend_fd_errors"], 1)
            self.assertTrue(result["suspend_fds"].endswith("state=yes wakeup_count=unknown"))
            (fd / "0").unlink()
            (root / "proc/4359/ns/pid").unlink()
            result = capture()
            self.assertEqual(result["logd_same_pidns"], "unknown")
            self.assertTrue(result["suspend_fds"].endswith("state=unknown wakeup_count=unknown"))
            put("restart", stat.replace("545", "782"))
            self.assertEqual(capture()["suspend_scan"]["status"], "changed")
            put("restart", "")
            self.assertEqual(capture()["suspend_scan"]["status"], "unavailable")
            put("tasks", tasks + "5060 5060 4055 Sl suspend@1.0-ser\n")
            result = capture()
            self.assertEqual(result["suspend_fds"], "SystemSuspend: ambiguous")
            self.assertNotIn("suspend_threads", result)

    def test_suspend_scan_integrity(self):
        begin = "S10e audio snapshot: uptime=420.12s format=3"
        lines = [
            begin, "ABOX runtime PM: active", "S10e blocked task scan: complete",
            "SystemSuspend pid=44 visible_fds=9 state=no wakeup_count=no start_ticks=99",
            "SystemSuspend fd errors: 0 repeat=same", "SystemSuspend PM view: state=same wakeup_count=same",
            "SystemSuspend task=44/44 start_ticks=99 stack=binder_ioctl ns_pid=61 ns_tid=61",
            "SystemSuspend task=44/70 start_ticks=126 stack=sock_read_iter ns_pid=61 ns_tid=73",
            "SystemSuspend tasks inspected: 2", "SystemSuspend log: no_matches",
            "SystemSuspend scan: matched pid=44 start_ticks=99", "SystemSuspend logd pidns: yes",
            "S10e dmesg: read", "ABOX properties: unavailable", "Audio log: no_matches",
            "S10e audio snapshot: end_uptime=420.25s", "S10e audio snapshot: complete uptime=420.12s blocked=0"]

        def verify(rows, status):
            report, = boot.early_audio(rows)
            self.assertEqual(report["suspend_scan"]["status"], status, rows)
            if status != "matched":
                self.assertNotEqual(report.get("logd_same_pidns"), "yes")
            return report

        verify(lines, "matched")
        for i in range(2, len(lines)):
            report = verify(lines[:i] + lines[i + 1:], "incomplete")
            if i in (2, 3, 9, 12, 13, 14, 15, 16):
                self.assertFalse(report["complete"])
        for i in range(1, len(lines) - 1):
            report, = boot.early_audio(lines[i:])
            self.assertTrue(report["header_missing"])
            self.assertFalse(report["complete"])
            self.assertNotEqual(report.get("suspend_scan", {}).get("status"), "matched")
        for i, old, new in ((3, "pid=44", "pid=42"), (3, "ticks=99", "ticks=100"),
                            (3, "fds=9", "fds=0"), (4, "errors: 0", "errors: 1"), (4, "same", "different"),
                            (5, "state=same", "state=unknown"), (6, "ticks=99", "ticks=100"),
                            (7, "44/70", "42/70"), (7, "ns_pid=61", "ns_pid=62"),
                            (7, "ns_tid=73", "ns_tid=61")):
            verify(lines[:i] + [lines[i].replace(old, new)] + lines[i + 1:], "inconsistent")
        for extra in ("SystemSuspend scan: changed", "SystemSuspend fd errors: 1",
                      "SystemSuspend scan: matched pid=44 start_ticks=100", "SystemSuspend logd pidns: no",
                      lines[7].replace("126", "117")):
            verify(lines[:-1] + [extra, lines[-1]], "inconsistent")
        for status in ("changed", "unavailable"):
            verify(lines[:10] + ["SystemSuspend scan: " + status] + lines[11:], status)
        for i, old, new in ((6, "ns_pid=61", "ns_pid=0"), (7, "ns_tid=73", "ns_tid=0"),
                            (9, "no_matches", "read"), (15, "420.25s", "419.90s"),
                            (3, " start_ticks=99", ""), (4, " repeat=same", ""), (16, "blocked=0", "blocked=1")):
            verify(lines[:i] + [lines[i].replace(old, new)] + lines[i + 1:], "incomplete")

        # A dropped suffix and the next missing prefix must not make
        # old file descriptors look like those of a new process.
        following = [line.replace("420.", "620.").replace("ticks=99", "ticks=200")
                     .replace("state=no", "state=yes") for line in lines]
        verify(following, "matched")
        for i in range(1, len(lines)):
            joined, = boot.early_audio(lines[:i] + following[i:])
            self.assertTrue(joined["footer_mismatch"])
            self.assertFalse(joined["complete"] or joined["tasks_complete"])
            self.assertNotEqual(joined["suspend_scan"]["status"], "matched")
        for last in ("S10e audio snapshot: complete", lines[-1]):
            report, = boot.early_audio([begin, last])
            self.assertFalse(report["complete"])
        lost = verify(lines[:-1] + ["Blocked: audio.service 11/11", lines[-1].replace("blocked=0", "blocked=1")],
                      "incomplete")
        self.assertTrue(lost["blocked_incomplete"])
        self.assertFalse(lost["complete"] or lost["tasks_complete"])

        for last in ("S10e audio snapshot: complete", lines[-1].replace("blocked=0", "blocked=1")):
            for body in ([], ["Blocked: main_abox 22/88", "Blocked details: start_ticks=99 stack=rpm_resume"]):
                tail, = boot.early_audio([*body, lines[2], "SystemSuspend: not_found", last])
                self.assertTrue(tail["header_missing"])
                self.assertFalse(tail["complete"] or tail["tasks_complete"])
                if body:
                    self.assertEqual(tail["blocked"][0]["task"], "main_abox 22/88")
                else:
                    self.assertIsNone(tail["blocked"])

        log = self.filter_audio([
            "5.901 61 61 E android.system.suspend@1.0-service: error opening /sys/power/state: Permission denied",
            "6.201 61 62 I android.system.suspend@1.0-service: automatic system suspend enabled",
            "7.301 0 4421 V audio_hw_primary: adev_open: audio_hw_if"])
        def replay(records):
            return lines[:9] + records + lines[10:14] + lines[15:]

        verify(replay(log), "matched")
        for i, line in enumerate(log):
            result = verify(replay(log[:i] + log[i+1:]), "incomplete")
            self.assertFalse(result["complete"])
            if " event:" in line:
                field = "hal" if line.startswith("Audio ") else "suspend"
                self.assertTrue(result[field + "_log_incomplete"])

    def test_suspend_worker(self):
        source = "[  340.676106] active wakeup source: dwc3-otg"
        report, = boot.early_audio([
            "S10e audio snapshot: uptime=420.12s format=2", source,
            "[  340.676107] last active wakeup source: unrelated",
            "S10e blocked task scan: complete",
            "SystemSuspend pid=4495 visible_fds=15 state=yes wakeup_count=yes",
            "SystemSuspend task=4495/4501 start_ticks=546 stack=binder_thread_read,binder_ioctl",
            "SystemSuspend task=4495/8562 start_ticks=34060 stack=__switch_to,pm_get_wakeup_count,wakeup_count_show",
            "SystemSuspend task=4495/9000 start_ticks=unknown stack=unavailable",
            "Suspend stats: success=0", "Suspend stats: fail=1", "Suspend stats: failed_freeze=1",
            "S10e audio snapshot: complete",
        ])
        self.assertEqual(report["active_sources"], [source])
        self.assertEqual(report["suspend_stats"], {"success": 0, "fail": 1, "failed_freeze": 1})
        self.assertEqual(report["suspend_threads"]["8562"], {"pid": "4495", "start_ticks": "34060",
                         "stack": ["__switch_to", "pm_get_wakeup_count", "wakeup_count_show"]})
        self.assertEqual(report["suspend_threads"]["9000"], {"pid": "4495", "start_ticks": None, "stack": None})

    def test_calliope(self):
        prefix = "samsung-abox 18c50000.abox: "
        deferred = "[  2.255389] samsung-abox-core 18c55000.abox-core: calliope_sram.bin isn't loaded yet"
        download = "[ 16.753537] " + prefix + "abox_core_download_firmware: download calliope_sram.bin"
        mixer = "[ 16.798786] " + prefix + "calliope2.dt is loaded"
        failed = "[ 16.800000] " + prefix + "abox_register_void_component: foo register failed (-1)"
        wfi = "[ 37.000000] " + prefix + "wakeup from WFI"
        ready = "[ 37.100000] " + prefix + "Calliope is ready to sing (version:TEST)"
        first, second = boot.early_audio([
            "ABOX runtime PM: active", deferred, download, mixer, failed,
            "[ 16.800001] unrelated: calliope", "S10e audio snapshot: uptime=105.2s",
            "ABOX runtime PM: suspended", wfi, ready])
        self.assertEqual(first["calliope"], [deferred, download, mixer, failed.replace("foo", "control")])
        self.assertEqual(second["calliope"], [wfi, ready])

    def test_charger_boot_inputs(self):
        files = {
            "/proc/cmdline": "androidboot.serialno=private androidboot.bootreason=usb "
                             "androidboot.mode=normal androidboot.mode=charger_debug boot=halium",
            "/proc/bootconfig": 'androidboot.mode = "charger"\nandroidboot.serialno = "private"\n'
                                'androidboot.bootreason = "usb"\n',
            "/proc/device-tree/firmware/android/compatible": "android,firmware\0",
            "/proc/device-tree/firmware/android/mode": "charger\0",
            "/sys/class/power_supply/battery/online": "4",
            "/sys/class/power_supply/usb/online": "1",
        }
        with patch.object(boot, "read", lambda p: files.get(str(p))), \
                patch.object(boot, "run", return_value=["charger.target"]), \
                patch.object(boot, "metadata", return_value={"error": "No such file or directory"}):
            result = boot.charger([])
            self.assertEqual(result["default_target"], "charger.target")
            self.assertEqual(result["cmdline"], ["androidboot.bootreason=usb", "androidboot.mode=normal",
                                                 "androidboot.mode=charger_debug"])
            self.assertEqual(result["bootconfig"], ['androidboot.mode = "charger"', 'androidboot.bootreason = "usb"'])
            self.assertEqual(result["default_android_dt"], {"compatible": "android,firmware",
                                                            "mode": "charger", "bootreason": None})
            self.assertNotIn("private", str(result))
            self.assertEqual(result["online"]["usb"], "1")
            self.assertEqual(result["battery"]["online"], "4")
            self.assertIsNone(result["kernel"])
            del files["/proc/bootconfig"]
            files["/proc/cmdline"] = "boot=halium"
            normal = boot.charger(["[ 10.1] other: unrelated"])
            self.assertIsNone(normal["bootconfig"])
            self.assertEqual(normal["cmdline"], [])
            self.assertEqual(normal["kernel"], {})
            files["/proc/cmdline"] += " charging_mode=0x3030 androidboot.mode=usbcharger"
            files["/sys/class/power_supply/battery/batt_lp_charging"] = ""
            self.assertEqual(boot.charger([])["battery"]["batt_lp_charging"], "")
            files["/proc/cmdline"] += " halium_no_avoid_android_mode other_charging_mode=1"
            files["/sys/class/power_supply/battery/batt_lp_charging"] = "1"
            special = boot.charger([])
            self.assertEqual(special["cmdline"], ["charging_mode=0x3030", "androidboot.mode=usbcharger",
                                                  "halium_no_avoid_android_mode"])
            self.assertEqual(special["battery"]["batt_lp_charging"], "1")

    def test_quoted_boot_values(self):
        files = {
            "/proc/cmdline": 'note="abc androidboot.mode=charger androidboot.bootreason=usb xyz" '
                             'androidboot.mode="normal" androidboot.bootreason=kernel_panic,PRIVATE',
            "/proc/bootconfig": 'other = "abc androidboot.mode=charger xyz"\nandroidboot.bootreason = "PRIVATE"\n',
            "/proc/device-tree/firmware/android/bootreason": "PRIVATE\0",
        }
        with patch.object(boot, "read", lambda p: files.get(str(p))), \
                patch.object(boot, "run", return_value=[]), patch.object(boot, "metadata", return_value={}):
            report = boot.charger([])
            self.assertEqual(report["cmdline"], ['androidboot.mode="normal"', "androidboot.bootreason=other"])
            self.assertEqual(report["bootconfig"], ['androidboot.bootreason = "other"'])
            self.assertNotIn("PRIVATE", json.dumps(report))
            files["/proc/cmdline"] = 'note="abc androidboot.mode=charger'
            self.assertIsNone(boot.charger([])["cmdline"])

    def test_charger_events(self):
        events = boot.charger_events(boot.current_messages([
            "[   0.000] sec_bat_is_lpm_check: Low power charging mode: 1",
            "[   3.005] initrd: Android system image API level is 32",
            "[   3.006] initrd: Android 8+ device detected! Charging is to be handled by rootfs, continue boot normally",
            "[   3.007] initrd: boot mode: halium",
            "[   3.008] initrd: boot mode: halium extra text",
            "[   8.001] init: processing action (charger) from (/system/etc/init/hw/init.rc:1182)",
            "[   8.002] init: starting service 'charger'...",
            "[   8.003] init: starting service 'charger-extra'...",
            "[   8.004] charger: charger_utils.cpp:34] Charger uses health HAL service.",
            "[   8.005] charger: *************** LAST KMSG ***************",
            "[   8.006] charger: gr_init failed",
            "[   8.007] charger: ************* END LAST KMSG *************",
            "[   8.008] charger: -------- STARTING CHARGER MODE --------",
            "[   8.009] charger: [8009] wait for battery capacity ready",
            "[   8.010] charger: [8010] wait for battery capacity ready",
            "[   8.011] sec-battery: device unplugged: shutting down",
            "[  19.002] charger: [19002] booting from charger mode",
            "[  19.003] init: processing action (late-init) from (/system/etc/init/hw/init.rc:500)",
        ]))
        self.assertEqual(events, {
            "sec_bat_is_lpm_check: Low power charging mode: 1": "0.000",
            "initrd: Android system image API level is 32": "3.005",
            "initrd: Android 8+ device detected! Charging is to be handled by rootfs, continue boot normally": "3.006",
            "initrd: boot mode: halium": "3.007",
            "processing action (charger)": "8.001", "starting service 'charger'": "8.002",
            "Charger uses health HAL service.": "8.004", "STARTING CHARGER MODE": "8.008",
            "wait for battery capacity ready": "8.009", "booting from charger mode": "19.002",
            "processing action (late-init)": "19.003",
        })

    def test_health_before_graphics(self):
        wait = "getService: Trying again for android.hardware.health@2.1::IHealth/default..."
        markers = boot.charger_events([
            "[ 4.002] init: starting service 'apexd-bootstrap'...",
            "[ 4.808] init: starting service 'hwservicemanager'...",
            "[ 5.101] init: starting service 'health-hal-2-1-samsung'...",
            "[ 5.103] init: starting service 'sec-thermal-1-0'...",
            "[ 5.102] init: starting service 'charger'...",
            "[ 5.310] hw-ProcessState: Opening '/dev/hwbinder' failed: No such file or directory",
            "[ 5.607] HidlServiceManagement: Waited for hwservicemanager.ready for a second, waiting another...",
            "[ 6.001] HidlServiceManagement: " + wait.replace("IHealth/default", "IHealth/default2"),
            "[ 6.006] HidlServiceManagement: " + wait,
            "[ 6.010] android.hardware.health@2.1-service-samsung: ISehThermal::getService() fail",
            "[ 6.011] android.hardware.health@2.1-service-samsung: Cannot call getHealthInfo_2_1: PRIVATE",
            "[ 6.012] HealthLoop: sehGetHealthInfo_2_1() on the health HAL implementation failed with PRIVATE",
            "[ 7.008] charger: Charger uses health HAL service.",
            "[ 7.009] HealthLoop: wakealarm_init: timerfd_create failed",
            "[ 7.010] charger: cannot open fb0: Permission denied",
            "[ 7.011] charger: battery_scale image has unexpected frame count (0, expected 6)",
            "[ 7.012] charger: gr_init failed",
            "[ 7.013] charger: [7013] device unplugged: shutting down in 10000 (@ 17013)",
            "[17.013] charger: [17013] shutting down",
        ])
        self.assertEqual(markers["starting service 'hwservicemanager'"], "4.808")
        self.assertEqual(markers["starting service 'health-hal-2-1-samsung'"], "5.101")
        self.assertEqual(markers["starting service 'sec-thermal-1-0'"], "5.103")
        self.assertEqual(markers["Opening '/dev/hwbinder' failed"], "5.310")
        self.assertEqual(markers["Waited for hwservicemanager.ready for a second"], "5.607")
        self.assertEqual(markers["waiting for IHealth 2.1/default"], "6.006")
        self.assertEqual(markers["ISehThermal lookup failed"], "6.010")
        self.assertEqual(markers["Cannot call getHealthInfo_2_1:"], "6.011")
        self.assertEqual(markers["sehGetHealthInfo_2_1() on the health HAL implementation failed"], "6.012")
        self.assertNotIn("PRIVATE", str(markers))
        self.assertEqual(markers["wakealarm_init: timerfd_create failed"], "7.009")
        self.assertEqual(markers["cannot open fb0"], "7.010")
        self.assertEqual(markers["battery_scale image has unexpected frame count"], "7.011")
        self.assertEqual(markers["gr_init failed"], "7.012")
        self.assertEqual(markers["device unplugged: shutting down"], "7.013")
        self.assertEqual(markers["shutting down"], "17.013")
        logs = ["W/HidlServiceManagement(  87): " + wait] * 2
        logs += ["E/android.hardware.health@2.1-service-samsung( 44): ISehThermal::getService() fail",
                 "I/hwservicemanager( 29): Since vendor.samsung.hardware.thermal@1.0::ISehThermal/default "
                 "is not registered, trying to start it as a lazy HAL.",
                 'E/linker(  89): CANNOT LINK EXECUTABLE "/system/bin/charger": private',
                 "I/other: private", wait.replace("2.1", "2.0")]
        with patch.object(boot, "run", return_value=logs) as logcat:
            self.assertEqual(boot.charger_logcat(), {"waiting for IHealth 2.1/default": 2,
                                                     "ISehThermal lookup failed": 1,
                                                     "ISehThermal unregistered": 1,
                                                     'CANNOT LINK EXECUTABLE "/system/bin/charger"': 1})
            self.assertIn("android.hardware.health@2.1-service-samsung:E", logcat.call_args.args)
            self.assertIn("hw-ProcessState:W", logcat.call_args.args)
            self.assertIn("*:S", logcat.call_args.args)
        with patch.object(boot, "run", return_value=[]):
            self.assertIsNone(boot.charger_logcat())

    def test_replayed_crashes(self):
        start = "[  6.000] charger: *************** LAST KMSG ***************"
        end = "[  6.003] charger: ************* END LAST KMSG *************"
        old = "[  6.001] init: Service 'charger' (pid 8) received signal 6"
        current = "[  6.004] init: Service 'health-hal-2-1-samsung' (pid 10) received signal 11"
        self.assertEqual(boot.current_messages([start, old, end, current]), [current])
        self.assertEqual(boot.current_messages([old, end, current]), [current])
        self.assertEqual(boot.current_messages([current, start, old]), [current])
        with patch.object(boot, "run", lambda key, *cmd: [old, end, current] if key == "dmesg" else []), \
                patch.object(boot, "android", return_value={}), patch.object(boot, "usb", return_value={}), \
                patch.object(boot, "audio", return_value={}), patch.object(boot, "metadata", return_value={}), \
                patch.object(boot, "read", return_value=None), patch.object(boot, "charger_logcat") as reader:
            self.assertEqual(boot.boot()["android_signals"], {"health-hal-2-1-samsung:11": 1})
            reader.assert_not_called()
            with patch.object(boot, "android", return_value={"services": {"charger": {"started_ns": "1000"}}}):
                boot.boot()
            reader.assert_called_once_with()

    def test_android_namespace(self):
        def commands(label, *cmd):
            if label == "init":
                return ["123", "456", "789"]
            return ["[init.svc.adbd]: [restarting]", "[ro.boottime.adbd]: [11574933991]",
                    "[init.svc.hwservicemanager]: [running]", "[hwservicemanager.ready]: [true]",
                    "[apexd.status]: [ready]", "[ro.vndk.version]: [31]",
                    "[ro.boot.bootreason]: [usb]", "[ro.bootmode]: [unknown]",
                    "[init.svc.charger]: [stopped]", "[ro.boottime.charger]: [8000000000]",
                    "[ro.serialno]: [unrelated]", "[vendor.ut.abox.prime]: [active]"]

        files = {
            "/proc/123/status": "NSpid:\t123\t1",
            "/proc/123/cgroup": "0::/lxc.payload.waydroid",
            "/proc/456/status": "NSpid:\t456\t9",
            "/proc/456/cgroup": "0::/lxc.payload.android",
            "/proc/789/status": "NSpid:\t789\t1",
            "/proc/789/cgroup": "0::/lxc.payload.android",
            "/proc/789/mountinfo": "\n".join([
                "12 1 0:1 / /sys rw,nosuid,nodev,noexec - sysfs sys rw",
                "13 1 0:2 / /system/lib64/hw rw - overlay halium-overlay-hw ro",
                "24 1 0:4 / /linkerconfig rw - tmpfs tmpfs rw",
                "25 24 0:4 /bootstrap /linkerconfig rw - tmpfs tmpfs rw",
                "26 25 0:5 / /linkerconfig rw - tmpfs linkerconfig rw",
                *(f"{i} 1 0:3 /opt/halium-overlay/{path} /{path} ro - ext4 /dev/sda25 ro"
                  for i, path in enumerate(boot.MOUNTS, 14)),
            ]),
        }
        with patch.object(boot, "run", commands), patch.object(boot, "read", lambda p: files.get(str(p))):
            result = boot.android()
            self.assertTrue(all(result["binds"].values()))
            self.assertTrue(result["merged_hw"])
            self.assertEqual(result["linkerconfig_roots"], ["/", "/bootstrap", "/"])
            self.assertEqual(result["services"]["hwservicemanager"]["state"], "running")
            self.assertEqual(result["hwservicemanager.ready"], "true")
            self.assertEqual(result["apexd.status"], "ready")
            self.assertEqual(result["ro.vndk.version"], "31")
            self.assertEqual(result["restarting"], ["adbd"])
            self.assertEqual(result["services"]["adbd"]["started_ns"], "11574933991")
            self.assertEqual(result["services"]["charger"], {"state": "stopped", "started_ns": "8000000000"})
            self.assertEqual(result["ro.boot.bootreason"], "usb")
            self.assertEqual(result["ro.bootmode"], "unknown")
            self.assertIsNone(result["ro.boot.mode"])
            self.assertNotIn("ro.serialno", result)
            files["/proc/789/mountinfo"] = files["/proc/789/mountinfo"].replace(
                "/opt/halium-overlay/vendor/", "/other/vendor/")
            result = boot.android()
            self.assertFalse(result["binds"][boot.MASKS[0]])
            self.assertEqual(result["bind_failures"][boot.MASKS[0]], "unexpected mount root")
            files["/proc/789/mountinfo"] = files["/proc/789/mountinfo"].splitlines()[0]
            self.assertEqual(set(boot.android()["bind_failures"].values()), {"no bind mount"})
            del files["/proc/789/mountinfo"]
            self.assertNotIn("binds", boot.android())
            self.assertIn("mountinfo", boot.errors["android_mounts"])
            files["/proc/789/cgroup"] += "-test"
            self.assertNotIn("binds", boot.android())
            self.assertIn("init not visible", boot.errors["android_mounts"])

    def test_shell_identity(self):
        tasks = [" 101 101 2 D kworker/0:1", "111 111 1 D sh", " 112 112 1 D mksh", "113 113 1 D sh",
                 " 114 114 1 S sh", "115 115 1 D<l audio.service", "120 120 1 D abox", "invalid"]
        script = "/system/bin/sh\0-c\0cd /sys/devices/platform/18c50000.abox/power || exit 1\n"
        cmdlines = {"/proc/111/cmdline": script + "setprop vendor.ut.abox.prime requesting",
                    "/proc/112/cmdline": script + "unrelated"}
        with patch.object(boot, "read", cmdlines.get):
            blocked = boot.blocked_tasks(tasks)
        self.assertEqual([task[3] for task in blocked],
                         ["kworker/0:1", "ut-abox-prime", "audio.service", "abox"])
        self.assertIn("helper_cmdline", boot.errors)
        self.assertNotIn("setprop", str(blocked))

    def test_blocked_helper_child(self):
        script = "/system/bin/sh\0-c\0cd /sys/devices/platform/18c50000.abox/power || exit 1\n"
        cmdlines = {"/proc/111/cmdline": script + "setprop vendor.ut.abox.prime requesting\nPRIVATE",
                    "/proc/114/cmdline": script + "unrelated"}
        for program in ("grep", "setprop", "toybox", "toolbox", "sleep"):
            tasks = [f"112 112 111 D {program}", "111 111 1 S sh", "113 113 111 D unrelated",
                     "114 114 1 S mksh", "115 115 114 D grep", "116 116 1 D grep", "1 1 0 S init"]
            with patch.object(boot, "read", cmdlines.get):
                self.assertEqual(boot.blocked_tasks(tasks), [["112", "112", "D", "ut-abox-prime:" + program]])
        self.assertNotIn("helper_cmdline", boot.errors)
        with patch.object(boot, "read", return_value=None):
            self.assertIsNone(boot.blocked_tasks(tasks))
        self.assertIn("helper_cmdline", boot.errors)

    def test_audio_workers(self):
        tasks = ["122 125 1 D<l HwBinder:129_1", "121 121 1 Sl unrelated", "121 126 1 D Binder:10_1",
                 "122 122 1 S<l audio.service", "123 123 1 Sl main_abox", "123 127 1 D worker"]
        self.assertEqual(boot.blocked_tasks(tasks), [["122", "125", "D<l", "audio.service"],
                                                     ["123", "127", "D", "main_abox"]])

    def test_android_service_instances(self):
        props = {"init.svc.vendor.audio-hal": "running", "init.svc_debug_pid.vendor.audio-hal": "129",
                 "init.svc.adbd": "restarting", "init.svc_debug_pid.adbd": "66",
                 "init.svc.abox": "running", "init.svc_debug_pid.abox": "292",
                 "init.svc.unrelated": "running", "init.svc_debug_pid.unrelated": "12"}
        self.assertIsNone(boot.service_processes("4055", {}))
        files = {
            "/proc/4715/status": "NSpid:\t4715\t129\n",
            "/proc/4715/stat": "4715 (audio ) worker) D 4055 " + "0 " * 17 + "1097 0 0",
            "/proc/4716/status": "NSpid:\t4716\t129\t1\n",  # A nested namespace.
            "/proc/5122/status": "NSpid:\t5122\t292\n",
            "/proc/5122/stat": "5122 (main_abox) S 4000 " + "0 " * 17 + "1174",  # Reparented.
            "/proc/6000/status": "NSpid:\t6000\t66\n",
            "/proc/6001/status": "NSpid:\t6001\t12\n",
        }
        with patch.object(boot, "run", return_value=["  4715", "4716", "5122", "6000", "6001", "6100", "-"]), \
                patch.object(boot, "read", lambda p: files.get(str(p))):
            self.assertEqual(boot.service_processes("4055", props), {
                "vendor.audio-hal": {"pid": "4715", "android_pid": "129", "start_ticks": "1097"}})
            del files["/proc/4715/stat"]
            self.assertEqual(boot.service_processes("4055", props), {})
        with patch.object(boot, "run", return_value=[]):
            self.assertIsNone(boot.service_processes("4055", props))

    def test_manager_restarts(self):
        managers = ["servicemanager", "hwservicemanager", "vndservicemanager"]
        lines = [f"[   5.000] init: Service '{name}' (pid 10) received signal 6" for name in managers]
        snapshot, = boot.early_audio(["ABOX runtime PM: suspended", *lines,
                                      "[   5.100] init: Service 'fake-servicemanager' (pid 20) received signal 6"])
        self.assertEqual(snapshot["init"], lines)
        with patch.object(boot, "run", lambda key, *cmd: lines if key == "dmesg" else []), \
                patch.object(boot, "android", return_value={}), patch.object(boot, "usb", return_value={}), \
                patch.object(boot, "audio", return_value={}), patch.object(boot, "metadata", return_value={}), \
                patch.object(boot, "read", return_value=None):
            self.assertEqual(boot.boot()["android_signals"], {name + ":6": 1 for name in managers})

    def test_missing_journal(self):
        with patch.object(boot, "read", return_value=None), patch.object(boot, "run", return_value=[]), \
                patch.object(boot, "metadata", return_value={}), patch.object(boot, "usb", return_value={}), \
                patch.object(boot.os.path, "realpath", side_effect=FileNotFoundError), \
                patch.object(boot.Path, "stat", side_effect=FileNotFoundError):
            report = boot.boot()
        for label in ("pulse", "snapshots", "overlay", "tmpfiles", "android_mounts", "udev"):
            self.assertIn(label, report["unavailable"])
        for key in ("readonly_errors", "android_signals", "overlay_warnings", "power_relay_errors"):
            self.assertIsNone(report[key])
        for key in ("pulse_log", "early", "blocked_now"):
            self.assertIsNone(report["audio"][key])

    def test_power_relay_error(self):
        error = ("battery: /usr/lib/udev/rules.d/72-beyond0lte-power.rules:35 Failed to write ATTR"
                 "{/sys/devices/platform/battery/power_supply/usb/uevent}, ignoring: Permission denied")
        lines = [error, error.replace("72-beyond0lte-power", "99-other"),
                 "battery: /usr/lib/udev/rules.d/72-beyond0lte-power.rules:35 ATTR 'uevent' writing 'change'"]
        with patch.object(boot, "run", lambda key, *cmd: lines if key == "udev" else []), \
                patch.object(boot, "android", return_value={}), patch.object(boot, "usb", return_value={}), \
                patch.object(boot, "audio", return_value={}), patch.object(boot, "metadata", return_value={}), \
                patch.object(boot, "read", return_value=None):
            self.assertEqual(boot.boot()["power_relay_errors"], [error])

    def test_droid_messages(self):
        examples = [
            "Failed to parse any configuration.", "Failed to find a working profile.",
            "Failed to open audio hw device : PRIVATE (-22).",
            "Failed to open output stream: -16", "Failed to open output stream.",
            "Failed to open input stream.", "Could not open input stream, trying with defaults.",
            "Could not open input stream and no suggested changes received, bailing out.",
            'Failed to create input audio patch "PRIVATE"<-"PRIVATE" (-22)',
            'Failed to create output audio patch "PRIVATE"->"PRIVATE" (-16)',
            "Failed to update output stream audio patch (-16)",
            "input_stream_set_route(PRIVATE) failed", 'Created output audio patch "primary-out"->"Speaker"',
            'Created input audio patch "primary-in"<-"Built-In Mic"',
            'Created input audio patch "primary-in"<-"Built-In Back Mic"',
            'Created input audio patch "primary-in"<-"Wired Headset Mic"',
        ]
        noise = ["Stale PID file.", "Failed to parse configuration from /odm/etc/audio_policy_configuration.xml",
                 "Failed to open file (/vendor/etc/audio/audio_policy_configuration.xml): No such file or directory",
                 "previous: Failed to open input stream.", "PRIVATE\nFailed to parse any configuration.",
                 "Failed to find a working profile. PRIVATE", "Failed to open output stream: unknown",
                 'Created input audio patch "primary-in"<-"Built-In Mic PRIVATE"']
        rows = [json.dumps({"MESSAGE": text}) for text in examples + noise]
        rows += ["{", '{"MESSAGE":null}', '{"MESSAGE":[1,2]}', "[]"]
        with patch.object(boot, "run", return_value=rows) as journal:
            result = boot.droid_messages()
            self.assertIn("SYSLOG_IDENTIFIER=pulseaudio", journal.call_args.args)
            self.assertIn("--user-unit=pulseaudio.service", journal.call_args.args)
        self.assertEqual(result, {"entries": len(rows), "at_limit": False, "invalid": 4,
                                  "events": {"config_failed": 1, "profile_failed": 1, "hw_open_failed": 1,
                                             "output_open_failed": 2, "input_open_failed": 2, "input_retry": 1,
                                             "input_patch_failed": 1, "output_patch_failed": 2,
                                             "input_route_failed": 1, "speaker_patch": 1, "builtin_patch": 1,
                                             "back_patch": 1, "headset_patch": 1}})
        self.assertNotIn("PRIVATE", str(result))
        with patch.object(boot, "run", return_value=[rows[len(examples)]] * 512):
            self.assertEqual(boot.droid_messages(), {"entries": 512, "at_limit": True, "invalid": 0, "events": {}})
        with patch.object(boot, "run", return_value=[]):
            self.assertIsNone(boot.droid_messages())

    def test_rate_limit(self):
        lines = ["Starting pulseaudio.service - Sound Service...",
                 "pulseaudio.service: start operation timed out. Terminating."] * 3
        lines += ["pulseaudio.service: Failed with result 'start-limit-hit'.",
                  "pulseaudio.socket: Failed with result 'unit-start-limit-hit'."]
        with patch.object(boot, "read", return_value=None), \
                patch.object(boot, "run", lambda key, *cmd: lines if key == "pulse" else []), \
                patch.object(boot.os.path, "realpath", side_effect=FileNotFoundError), \
                patch.object(boot.Path, "stat", side_effect=FileNotFoundError):
            audio = boot.audio(None)
        self.assertEqual(audio["pulse_log"], {"starts": 3, "ready": 0, "timeouts": 3,
                                              "service_limit": 1, "socket_limit": 1})
        self.assertIsNone(audio["irq"])
        self.assertIsNone(audio["primary"])
        self.assertEqual(list(audio["firmware_bytes"].values()), [None] * 5)


if __name__ == "__main__":
    unittest.main()
