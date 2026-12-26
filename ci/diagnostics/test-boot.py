"""Exercise boot report parsing with offline S10e fixtures."""

from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import boot


class BootTest(unittest.TestCase):
    def setUp(self):
        boot.errors.clear()

    def filter_audio(self, lines, *args):
        source = Path(__file__).with_name("beyond0lte-audio-log.awk")
        return subprocess.check_output(["awk", *args, "-f", source], text=True,
                                       input="\n".join(lines) + "\n", timeout=5).splitlines()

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
        self.assertEqual(self.filter_audio(noise), ["Audio log: no_matches"])
        repeated = [lines[1].replace("129  129", f"{pid}  {pid}") for pid in range(50)]
        capped = self.filter_audio(repeated)
        self.assertEqual(len(capped), 49)
        self.assertEqual(capped[-1], "Audio log: truncated")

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
        self.assertEqual([line.split()[-1] for line in report[:-1]], [
            "hal_registration_failed", "soundtrigger_registration_failed", "vts_reset_failed",
            "vts_open_failed", "wrapper_failed", "primary_failed", "tickle_failed", "route_failed"])
        self.assertEqual(report[-2], "Audio event: 11.8 129 188 route_failed")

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
        self.assertEqual(clean, {"uptime": "35.1s", "complete": True, "tasks_complete": True,
                                 "blocked": [], "suspend_fds": "SystemSuspend: not_found",
                                 "properties_unavailable": True})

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
        self.assertEqual(first["calliope"], [deferred, download, mixer, failed])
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
            "[ 5.102] init: starting service 'charger'...",
            "[ 5.310] hw-ProcessState: Opening '/dev/hwbinder' failed: No such file or directory",
            "[ 5.607] HidlServiceManagement: Waited for hwservicemanager.ready for a second, waiting another...",
            "[ 6.001] HidlServiceManagement: " + wait.replace("IHealth/default", "IHealth/default2"),
            "[ 6.006] HidlServiceManagement: " + wait,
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
        self.assertEqual(markers["Opening '/dev/hwbinder' failed"], "5.310")
        self.assertEqual(markers["Waited for hwservicemanager.ready for a second"], "5.607")
        self.assertEqual(markers["waiting for IHealth 2.1/default"], "6.006")
        self.assertEqual(markers["wakealarm_init: timerfd_create failed"], "7.009")
        self.assertEqual(markers["cannot open fb0"], "7.010")
        self.assertEqual(markers["battery_scale image has unexpected frame count"], "7.011")
        self.assertEqual(markers["gr_init failed"], "7.012")
        self.assertEqual(markers["device unplugged: shutting down"], "7.013")
        self.assertEqual(markers["shutting down"], "17.013")
        logs = ["W/HidlServiceManagement(  87): " + wait] * 2
        logs += ['E/linker(  89): CANNOT LINK EXECUTABLE "/system/bin/charger": private',
                 "I/other: private", wait.replace("2.1", "2.0")]
        with patch.object(boot, "run", return_value=logs) as logcat:
            self.assertEqual(boot.charger_logcat(), {"waiting for IHealth 2.1/default": 2,
                                                     'CANNOT LINK EXECUTABLE "/system/bin/charger"': 1})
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
        tasks = [" 101 101 D kworker/0:1", "111 111 D sh", " 112 112 D mksh", "113 113 D sh",
                 " 114 114 S sh", "115 115 D<l audio.service", "120 120 D abox", "invalid"]
        script = "/system/bin/sh\0-c\0cd /sys/devices/platform/18c50000.abox/power || exit 1\n"
        cmdlines = {"/proc/111/cmdline": script + "setprop vendor.ut.abox.prime requesting",
                    "/proc/112/cmdline": script + "unrelated"}
        with patch.object(boot, "read", cmdlines.get):
            blocked = boot.blocked_tasks(tasks)
        self.assertEqual([task[3] for task in blocked],
                         ["kworker/0:1", "ut-abox-prime", "audio.service", "abox"])
        self.assertIn("helper_cmdline", boot.errors)
        self.assertNotIn("setprop", str(blocked))

    def test_audio_workers(self):
        tasks = ["122 125 D<l HwBinder:129_1", "121 121 Sl unrelated", "121 126 D Binder:10_1",
                 "122 122 S<l audio.service", "123 123 Sl main_abox", "123 127 D worker"]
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
