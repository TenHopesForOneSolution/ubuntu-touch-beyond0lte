"""Exercise boot report parsing with offline S10e fixtures."""

import unittest
from unittest.mock import patch

import boot


class BootTest(unittest.TestCase):
    def test_audio_snapshots(self):
        irq = "185:  1  0  0  2  4  0  0  0  GIC-0  78 Edge      18cf1000.abox-gic"
        snapshots = boot.early_audio([
            "Starting beyond0lte-audio.service",
            "S10e audio snapshot: uptime=35.12s",
            "ABOX runtime PM: resuming",
            "ABOX first resume result: requesting",
            "Blocked: ut-abox-prime 111/111",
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
        self.assertEqual(first["blocked"], [{"task": "ut-abox-prime 111/111", "stack": ["rpm_resume"]}])
        self.assertEqual(first["ABOX first resume result"], "requesting")
        self.assertIn("wakeup_count=yes", first["suspend_fds"])
        self.assertEqual(second, {"uptime": "105.17s", "runtime": "suspended", "blocked": [],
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

    def test_android_namespace(self):
        def commands(label, *cmd):
            if label == "init":
                return ["123", "456", "789"]
            return ["[init.svc.adbd]: [restarting]", "[ro.boottime.adbd]: [11574933991]",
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
                *(f"{i} 1 0:3 /opt/halium-overlay/{path} /{path} ro - ext4 /dev/sda25 ro"
                  for i, path in enumerate(boot.MOUNTS, 14)),
            ]),
        }
        with patch.object(boot, "run", commands), patch.object(boot, "read", lambda p: files.get(str(p))):
            result = boot.android()
            self.assertTrue(all(result["binds"].values()))
            self.assertTrue(result["merged_hw"])
            self.assertEqual(result["restarting"], ["adbd"])
            self.assertEqual(result["services"]["adbd"]["started_ns"], "11574933991")
            self.assertNotIn("ro.serialno", result)
            files["/proc/789/mountinfo"] = files["/proc/789/mountinfo"].replace(
                "/opt/halium-overlay/vendor/", "/other/vendor/")
            self.assertFalse(boot.android()["binds"][boot.MASKS[0]])
            del files["/proc/789/mountinfo"]
            self.assertNotIn("binds", boot.android())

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
