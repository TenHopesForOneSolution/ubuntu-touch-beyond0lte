# Ubuntu Touch 24.04-2.x · Samsung Galaxy S10e (beyond0lte)

Experimental Exynos 9820 port based on [UBports' Halium 12 adaptation](https://gitlab.com/ubports/porting/community-ports/android10/samsung-galaxy-s10/samsung-exynos9820/-/tree/halium-12).
The Android 12 vendor/ODM stack and compatible Samsung DTB/DTBO partitions
are external prerequisites. No vendor firmware or installer is included.

## GitHub Actions

1. If changing [the kernel](https://github.com/TenHopesForOneSolution/ubuntu-touch-kernel-beyond0lte),
   push its `main` first. There is no need to wait for publication.
2. Push this repository's `main`. **Ubuntu Touch 24.04 / S10e** starts automatically,
   takes the kernel `main` SHA once and waits for its release. A failed
   dispatch cannot override an active push for that SHA. If all eligible
   builds fail, the workflow warns and uses GitHub's Latest kernel release.
   The workflow checks the kernel commit against its tag, verifies the bundle
   and requires an identical manifest for Recovery. New pushes supersede older
   automatic image builds. Retries run separately; release uploads are queued.
   Manual dispatch still accepts a specific tag or an empty field for automatic selection.
3. Download the [latest OS release](https://github.com/TenHopesForOneSolution/ubuntu-touch-beyond0lte/releases/latest):
   `boot.img`, raw ext4 `ubuntu.img.zst`, `images.json`, `build-info.json`, input hashes
   and `SHA256SUMS`. Verify with `sha256sum -c SHA256SUMS`.
   These are test images. Verify the partition layout on each device.

Each release also includes the UBports `device_beyond0lte.tar.xz` adaptation,
build stamp and Installer v2 profile. See [UBports integration](docs/ubports.md)
for the native update path and outstanding prerequisites, and [Waydroid](docs/waydroid.md)
for optional Android apps.

`ci/images.sh` assembles upstream binaries on an ARM64 GitHub runner. It uses
[rootfs-builder-debos](https://gitlab.com/ubports/development/core/rootfs-builder-debos/-/tree/ubports/24.04-2.x)
Android 9+ arm64 build 200 from the [UBports system-image pool](docs/ubports.md#standalone-rootfs),
[generic_arm64](https://gitlab.com/ubports/porting/community-ports/jenkins-ci/generic_arm64/-/tree/halium-12.0)
Halium 12 build 1378, [Halium initrd](https://github.com/Halium/initramfs-tools-halium/releases/tag/continuous)
and LineageOS mkbootimg. The [input checksums](ci/inputs.sha256) cover the
standalone and Recovery builds. They are checked on both downloads and cache hits.
The workflow builds the patched biometryd library and Qt media plugin from
pinned sources. The build rejects unexpected original library checksums.
The summary records the selected kernel and Ubuntu Touch build. A newer successful
rootfs triggers a warning so both library pins can be reviewed before upgrading.
Automatic builds enable `audio_diagnostics`; on manual builds it is optional.
It logs the charging mode selected before LXC starts, then captures
ABOX messages, runtime power state, blocked driver stacks,
selected audio library paths and startup events, plus SystemSuspend
descriptors and thread stacks at 35, 105 and 420 seconds of
awake time. The timer never wakes the phone. Read the result with
`journalctl -b -u beyond0lte-audio.service`. This does not open ALSA.
The inherited GitLab scripts target several models and bypass our kernel fragments;
use the GitHub workflow for this port.

## Read-only boot report

After a normal boot and the second diagnostic snapshot, run from this checkout:

```sh
adb -s RF8MB2YTZHH shell -T 'python3 -IB -' < ci/diagnostics/boot.py > boot.json
```

The report uses the authorized `phablet` shell. It reads service state, the
current boot journal, kernel messages, file metadata and Android init mounts.
It neither requests suspend nor opens audio clients. Compare `boot_id` before
combining readings. Check `unavailable`, `dmesg_first` and the timer. A
`null` journal result means there were no visible records for that query;
counts from a partial journal are lower bounds.

* Check the [ABOX and PulseAudio sequence](ci/audio/README.md) before any
  playback or recording. `android.services.*.started_ns` is Android's first
  service start time in nanoseconds; `state` is the current state. Compare
  the current process's `android.processes.*.start_ticks` divided by
  `android.ticks_per_second` with that first start to spot restarts. On new
  diagnostic builds check the first two `audio.early` snapshots and repeat
  after seven minutes of awake time for the SystemSuspend worker. Check
  `complete`, `tasks_complete` and the last timer trigger. For format 3
  (release 16),
  check `suspend_scan.status`, descriptor visibility and the
  [SystemSuspend wait path](ci/sleep/README.md#заморозка-задач-и-abox).
  A `null` blocked list means a clean scan could not be confirmed. In release
  15 (format 2), `complete` confirms only the snapshot boundaries and
  `suspend_fd_unverified` flags inconclusive negative descriptor checks.
  Release 14 has two snapshots without completion markers; release 10 has
  one without a header.
  If startup stalls, capture again after 10 and 16 minutes of awake time to
  check the service and socket limits.
* `android.binds` checks the actual LXC mount namespace. `usb.masks`
  checks the contents visible from Ubuntu. Both USB masks should be present,
  `usb.secure_config` should read `["1"]`, and the approval socket should
  belong to `phablet`. Review `android.bind_failures` and `overlay_warnings`
  even if `mount-halium-overlay.service` succeeded. Check for Android
  restarts and signals separately. The kernel ring may have overwritten
  early crashes.
* For [charging while powered off](ci/diagnostics/charger.md), compare
  `charger.default_target`, the Android boot properties and the first start
  of `android.services.charger`. A USB boot reason alone can select the
  Ubuntu target without triggering Android's charger UI. `android.boot_history`
  contains up to four entries, newest first. Check `charger.rtc` and
  `charger.timekeeper_offset` (file metadata only) before interpreting dates.
  When available, `audio.early[].rtc_cleared` is the Samsung RTC reset flag
  for that boot.
* On standalone builds, expect `ExecMainStatus=0` for
  `systemd-tmpfiles-setup.service`, no `readonly_errors`, `0755` on `/var`
  and `/var/lib`, and the [expected file metadata](docs/ubports.md#metadata-after-a-system-image-update).
  Check both `system.failed` and `user.failed`. `Result=success` alone can
  hide tmpfiles errors.

### After the phone has booted again

These reports can also be taken on the installed release 10:

```sh
adb -s RF8MB2YTZHH shell -T 'python3 -IB -' < ci/diagnostics/power_history.py > power-history.json
adb -s RF8MB2YTZHH shell -T 'python3 -IB -' < ci/diagnostics/charger_pmsg.py > charger-pmsg.json
```

`power-history.json` groups selected system journal events by boot ID without
hyphens. Check `limited` and `unavailable`. Compare `monotonic_us` **within**
each boot: wall time can jump backwards by years. New diagnostic images
after release 14 add an `early_boot` marker before the charger path requests
read-only mounts. A short persistent journal can cover just the startup
of a much longer charging session.

The second command filters the inherited Android pmsg ring on the phone.
It returns counts, fixed labels and numeric fields only. Its `collector`
is the boot that saved the ring, usually the current boot. To select a
different one, use `python3 -IB - --collector ID` in the same command,
with a 32-digit ID from `power-history.json` containing `pstore:pmsg`.
The original Android messages have no boot ID. Check the
[timing and evidence limits](ci/diagnostics/charger.md#pmsg) before
attributing the ring to an earlier boot. Keep a normal charge level
throughout testing.

## Device checks before distribution

- Confirm `system` and `userdata` labels in recovery, ext4 userdata, the Android
  12 vendor/ODM versions, and DTB/DTBO compatibility with the kernel release.
- Check LXC, HWComposer, Lomiri, suspend/resume and application confinement
  (`aa-status`). The old unbounded LightDM wait, generic Exynos 7904 rules,
  conflicting grid size and panic telnet overlay are excluded from this build.
  See [CUPS and cgroups](docs/cgroups.md) for the observed snap startup
  failure and the checks required before changing the cgroup hierarchy.
- [repowerd](https://gitlab.com/ubports/development/core/repowerd/-/blob/main/src/adapters/sysfs_backlight.cpp)
  discovers `/sys/class/backlight/*` and reads `max_brightness`. Check the
  selected node, slider endpoints, automatic brightness, blanking and wake.
  Capture `journalctl -b -u repowerd` if the slider fails. Verify ambient light
  sensor readings separately. No hardcoded brightness writes are installed.
- Verify touch, Wi-Fi, Bluetooth, modem/data/SMS, two-way call audio, proximity,
  camera, GPS, charging and [battery drain in suspend](ci/sleep/README.md).
- Check USB in both normal and charger boots. `usb-moded` owns the gadget.
  With developer mode enabled and the screen unlocked, verify MTP, host-key
  approval, `adbd.socket` and `adbd.service` on Ubuntu. The Android property
  `init.svc.adbd` must stay empty or stopped, with no `adbd` crash loop in
  `dmesg`. Check that `/dev/socket/adbd` still exists and belongs to
  `phablet`. On G970FXXSGHWC1 Android init loads both `init.exynos9820.usb.rc`
  and `init.recovery.exynos9820.rc` during normal startup. The Halium overlay
  masks both files to prevent the recovery request for root ADB and the
  competing Android gadget setup. This leaves the USB Type-C HAL, Halium
  charger service and physical Recovery alone. Android 12 may still report
  `persist.sys.usb.config=adb` even with the Android daemon stopped.
- Verify that `init.svc.vold` is `running`, userdata is available and MTP
  transfers work. Android `storaged` collects per-UID disk statistics for
  the Android framework, which is absent on Halium. It crashed repeatedly
  for the first ten minutes on build-5. Its init overlay disables automatic
  starts and retries. The cause of the crashes is still unconfirmed.
- Check fscrypt, PAM login and cold-boot unlock on disposable test data before
  enabling `FilesystemEncryption: true` in `overlay/system/etc/deviceinfo/devices/beyond0lte.yaml`.
  This does not unlock Droidian LUKS userdata.
