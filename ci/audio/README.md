# S10e: route the arm64 Droid card through Halium audio HIDL

`ci/images.sh` runs `ci/audio/install.sh` after copying the Halium overlay.

Requires `debugfs` (e2fsprogs). The installer checks the two Halium 12 #1378
binaries inside the staged Android image before writing the rootfs.

## Why keep `module_id=primary`?

* The vendor XML declares `primary` with `primary-out` (48 kHz stereo PCM16)
  and `primary-in`. Droid 14.2.109 finds the XML module by ID, then calls
  `hw_get_module_by_class("audio", module->name, ...)`. Only `primary`
  publishes `droid.handle.v1` and the parameter callbacks for `module-droid-hidl`
  ([upstream droid-util.c](https://github.com/mer-hybris/pulseaudio-modules-droid/blob/14.2.109/src/common/droid-util.c#L955-L1014)).
  Keep the stock `touch.pa` discovery arguments, including `hidl_args='helper=false'`.
  Leave `PulseaudioModulesDroid_ExtraCardArgs` unset. Setting `module_id=hidl_compat`
  would fail XML lookup; `module-droid-hidl` handles AudioSystem passthrough.
* `ro.hardware=exynos9820`. The real Samsung primary exists only in
  `/vendor/lib/hw`. The 32-bit `android.hardware.audio.service` can use it;
  vendor VINTF declares `android.hardware.audio@5.0::IDevicesFactory/default`.
  The arm64 fallback identifies itself as `Default audio HW HAL`.
* The loader checks hardware variants before `default`. The merged
  `/system/lib64/hw` adds a relative `audio.primary.exynos9820.so` link to
  `audio.hidl_compat.default.so`, which uses `libaudiohal.so` to open `primary`.
  A same-directory target passes the loader's realpath check. Only the arm64
  search changes. The PulseAudio user unit must **unset** the vendor namespace
  variable: libhybris q tests its presence, including an empty value or `0`.

## Verification and limits

On build-4 the user journal showed repeated `status=11/SEGV` during startup
without a stack trace. The installer passed against a local copy of the phone's
ext4 image and Ubuntu config files. Offline AArch64 emulation of the pinned
`hw_get_module_by_class` with simulated filesystem/property calls stopped at
the first load request:

| Layout | Loader call and resolved path |
| --- | --- |
| Stock | `android_load_sphal_library` → `/vendor/lib64/hw/audio.primary.default.so` |
| Merged | `dlopen` → `/system/lib64/hw/audio.hidl_compat.default.so` |

On build-5, the running PulseAudio process mapped `audio.hidl_compat.default.so`,
`libaudiohal.so` and `libaudiohal@5.0.so`. Startup now times out. In two boots
the early DSP snapshot caught the following stacks together:

* `audio.service`: `snd_ctl_ioctl_compat → abox_ctl_get → rpm_resume`
* `kworker`: `abox_runtime_resume → abox_register_control → snd_ctl_add →
  __rwsem_down_write_failed_common`

In the second boot, `ueventd` started at 4.44 s, the HAL at 10.98 s and
PulseAudio at 16.26 s. At 16.75 s ABOX resumed and downloaded all four Calliope
images. The earlier lookup failure at 2.26 s was transient. Runtime PM stayed
in `resuming` and the ABOX interrupt count stayed at zero. This is consistent
with a mixer reader waiting for a resume which needs the ALSA control write
lock. Do not retry opening ALSA or the HIDL audio device in this state.
The same waits can also prevent the kernel from freezing userspace and
draining its PM workqueue. Compare [freezer diagnostics](../sleep/README.md#заморозка-задач-и-abox)
with an unplugged idle interval before attributing a suspend failure to audio.
On the inspected build-5 boot, `/proc/<android-init>/mountinfo` showed a
writable sysfs in the Android namespace and the merged `halium-overlay-hw`
mount. The PM control file was `0644 root:root`. These checks do not prove
that a write will complete.

On the SM-G970F the live device tree under `abox@18c50000` describes two
cores, each with SRAM and DRAM, and 18 enabled `ext-bin` nodes. `ext-bin@0`
is a disabled dummy. Only `ext-bin@f` has `samsung,mixer-control`:
`calliope2.dt` (7,620 bytes on G970FXXSGHWC1). Both boot logs accounted for
all four core images and all 18 extra files, including the mixer data.
The firmware class path was `/vendor/firmware`.

The [Samsung import](https://github.com/TenHopesForOneSolution/ubuntu-touch-kernel-beyond0lte/commit/5c435c1f1cfe)
uses that flag to call `abox_register_void_component()` during extra firmware
download. It returns early for an existing component with ID `0xAB0C`.
This explains why the **first** successful registration matters. The
driver records that ID before attempting each control. If `cmpnt->card` is
absent it can skip adding a control and return success. Other failures can
appear as `abox_register_void_component: ... register failed`. Loading
`calliope2.dt` alone does not confirm registration. The
separate `/sys/devices/platform/18c50000.abox/service` flag belongs to the
failsafe handler. The evidence does not establish a dependency on the
`main_abox` fault-reporting process for mixer registration.

## What reads the mixer on G970FXXSGHWC1

The following paths were traced in the 32-bit vendor libraries on the
test phone, with the Halium 12 #1378 wrapper and VNDK 31. The VNDK search
order in the vendor linker configuration puts `/vendor/lib/vndk` before
the APEX. Samsung's `libtinyalsa.so` and `libaudioroute.so` there provide
all 34 PCM, mixer and route symbols required by `libaudioproxy.so`.
The APEX copies lack `mixer_read_event_sec` and `audio_route_missing_ctl`.
Check the actual mappings on the new boot before diagnosing a link failure.

1. The arm64 wrapper requests `primary`. Registration of the standard
   HIDL 5.0 factory creates the factory object. A client's `openDevice`
   request invokes `hw_get_module_by_class` and `audio_hw_if` on the server.
   Samsung `adev_open` allocates the device, then calls `proxy_init` and
   `proxy_init_route`. `sec_primary` can get the allocated pointer before
   initialization finishes.
2. `libaudioproxy.so` opens mixer 0 and tries to set `ABOX Tickle` to 1
   before `audio_route_init`. In Samsung TinyALSA, `mixer_ctl_set_value`
   reads the control (`0xc2c85512`, ELF address `0x3844`) before writing
   it (`0xc2c85513`, `0x38a2`). The [Samsung import](https://github.com/TenHopesForOneSolution/ubuntu-touch-kernel-beyond0lte/commit/5c435c1f1cfe)
   gives this control its own `tickle_get` returning the enabled flag.
   `tickle_put(1)` requests an **asynchronous** resume (`140a6c945211`).
3. Samsung `audio_route_init` opens the mixer again, enumerates controls
   and calls `mixer_ctl_get_array` / `mixer_ctl_get_value` before `fopen`
   of the route XML. The observed `abox_ctl_get` belongs to the separate
   effect controls and calls `pm_runtime_get_sync`. This sequence could
   put an effect read under the ALSA lock while a worker is registering
   Calliope controls. The captured stack does not identify which effect
   was read or prove that Tickle initiated this particular resume.
4. The proxy may launch `mixer_update_loop` for missing controls **after**
   `audio_route_init` returns. It cannot resolve a wait inside that call.
   The proxy logs thread creation without checking the `pthread_create`
   result. Its timeout path also prints `all mixer controls are found`.
   Check for a preceding timeout and for actual route updates.

SoundTrigger 2.0 has another early mixer path within the same process.
On the first reference it opens `sound_trigger.primary.exynos9820.so`.
After opening and mapping the VTS device it can open mixer 0 and set
`VTS Force Reset`. The kernel callbacks here are `get_vtsforce_reset`
and `set_vtsforce_reset`. Android's `/vendor/ueventd.rc` requests mode
`0660`, owner `audioserver:system` for `/dev/vts_fio_dev` in its own `/dev` mount.
Ubuntu's node was `0600 root:root`. SoundTrigger can load `libaudioproxy.so`
to look up a notification callback. Its mapping alone does not demonstrate
an open audio primary. `stdev_open` can return 0 after a VTS configuration
error. Check `vts_reset_failed` and `vts_open_failed` even if registration
completed. Deferring the entire audio service covers both paths.

## Next image: separate the first runtime resume from mixer access

The `android.hardware.audio.service.rc` overlay defers Samsung's audio HAL.
On normal Android `boot`, after `firmware_mounts_complete`, a separate shell
requests `on` only for a suspended ABOX in automatic mode. The shell checks
that both SRAM files, both DRAM files and `calliope2.dt` are nonempty under
`/vendor/firmware`. This does not guarantee that the kernel has loaded
them or that DSP startup will succeed. It does not open ALSA.

The measured autosuspend delay is 500 ms. Once the shell reads back `on`
and runtime PM reports `active`,
init can start the HAL while the shell holds `on` for 10 seconds, covering
the first PulseAudio lookup on the two observed boots. An exit trap restores
`auto` and checks the result. Android mksh R59 can skip that trap on SIGHUP
or during a signal handler that interrupts the trap itself. The HUP, INT
and TERM handler masks further signals, clears the exit trap and restores
`auto` directly before reporting `interrupted`. Cleanup also masks these
signals on the normal exit path. A stuck write or SIGKILL can still prevent
cleanup. Once the shell
has started, init also starts the HAL on shell exit to cover skipped or failed
probes. If init cannot create the process, the exit trigger is not guaranteed.
There is no action on `charger`. The overlay does not write vendor.
`ci/audio/check-boot.py` checks the remaining service definition against
G970FXXSGHWC1, rejects a competing Halium `init.disabled.rc` definition
and tests the power policy on temporary files.

On images after release 14, `boot` first sets `vendor.ut.abox.prime=starting`.
This clears a previous `active` result before init publishes `running` on a
second start. The `userspace-reboot-resume` path in #1378 can trigger `boot`
again. The inspected S10e did not advertise userspace reboot support.
The transition out of charger mode also runs `boot`, so a persistent
`ro.bootmode=charger` must not disable the normal audio probe.

There is a second way to start a disabled HAL. In #1378 the service
managers `servicemanager`, `hwservicemanager` and `vndservicemanager` all
have `onrestart class_restart hal`. Android 12L
[`class_restart`](https://android.googlesource.com/platform/system/core/+/android-12.1.0_r1/init/builtins.cpp#223)
calls [`Service::Restart`](https://android.googlesource.com/platform/system/core/+/android-12.1.0_r1/init/service.cpp#693),
which can directly start a stopped, disabled service. A manager crash during
the probe could therefore bring up the audio HAL early. An ordinary HIDL
lookup cannot do that via `ctl.interface_start`: the Samsung service has no
`interface` declaration in its rc. Preserve the vendor class and check the
actual start order and manager failures before changing restart handling.

Build-5 restarted PulseAudio 1,082 times during one discharge. Its 90 s
startup and 90 s stop timeouts gave a median 181 s between attempts. With
the 15-minute start limit, systemd 255 should reject a fourth attempt after
about nine minutes of awake time. Check both `pulseaudio.service` for
`start-limit-hit` and `pulseaudio.socket` for `unit-start-limit-hit`. The
interval expiring does not restart them. A socket path alone cannot show
readiness: `touch.pa` loads Droid discovery before the native protocol.
The limit does not repair a blocked driver.

After an independently scheduled image boot, inspect existing state without
starting services or connecting audio clients:

```bash
adb -s RF8MB2YTZHH shell 'readlink -f /system/lib64/hw/audio.primary.exynos9820.so; grep halium-overlay-hw /proc/mounts'
adb -s RF8MB2YTZHH shell 'journalctl -b -u beyond0lte-audio.service --no-pager -o cat'
adb -s RF8MB2YTZHH shell 'XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user show pulseaudio.service pulseaudio.socket -p Id,ActiveState,SubState,Result,NRestarts,MainPID,StartLimitIntervalUSec,StartLimitBurst'
adb -s RF8MB2YTZHH shell 'journalctl -b --no-pager | grep -Ei "pulseaudio|audio_hw_primary|halium-overlay-hw" | tail -80'
adb -s RF8MB2YTZHH shell 'for p in $(pgrep -x pulseaudio); do grep -E "audio\.(primary|hidl_compat)|libaudiohal" /proc/$p/maps; done'
```

The standalone diagnostic build schedules snapshots at 35, 105 and 420
seconds of monotonic time. The last one covers a later Android startup and
the first screen timeout observed on `9665fd37`. The timer never requests a
wakeup. The header uses `/proc/uptime`, which also includes time asleep.
If timer activation is delayed past several deadlines they can coalesce.
These diagnostics are excluded from the UBports device tarball.

Release 16 uses format 3. In release 15 (format 2), `complete` only means
the parser saw a header and footer. Missing sections or logcat events can
go undetected. The older collector has no `suspend_scan`, PID namespace
checks or `system_suspend` init history. It matches literal descriptor paths
and ignores failed `readlink` calls. `suspend_fd_unverified` flags any
legacy `no` in the preserved `suspend_fds` line, including `visible_fds=0`.
Do not infer a socket fallback from that line.

Compare PM policy, interrupts and blocked stacks. A blocked `sh` or `mksh`
is recorded as `ut-abox-prime` only if its command matches the PM helper.
A child such as `ut-abox-prime:grep` can block while its parent sleeps.
`helper_pid` identifies that parent in the Ubuntu PID namespace.
The scan associates Binder worker TIDs with their audio process. Check
`start_ticks` before matching tasks in later snapshots. `stack=null` means
no symbols were readable. Use `audio.blocked_now` as a separate observation.

* `uptime` and `end_uptime` bracket each collection. Format 3 repeats the
  starting uptime in the footer and checks the blocked task count and the
  number of retained logcat events. `complete` requires a matching footer,
  these counts and the main section markers. It cannot guarantee that every
  kernel message survived. `header_missing` and `footer_mismatch` flag
  partial or potentially joined runs. `tasks_complete` confirms a task scan;
  `helper_cmdline_unavailable` indicates a shell could not be identified.
  An empty `blocked` list requires an explicit scan completion marker.
  Partial reports keep any observed tasks. Older builds lack the markers:
  the report shows `null` if no blocked task was recorded.
* The single `getprop` query has a two-second timeout. `properties_unavailable`
  means it failed or returned no usable fields. `properties_partial` means
  some service states, start times or the probe result were missing. This
  can happen before a service has started.
* `dmesg` distinguishes `read`, `empty`, `incomplete` and `unavailable`.
  An unfinished charger replay or a nonempty ring with no usable timestamp
  gives `incomplete`. Check `dmesg_first` for lost early messages.
  The filter retains known driver formats and firmware names. A failed
  mixer registration keeps the function and error code, omitting the
  control name. `prime_actions` records the time init processed
  the audio rc `boot`, `active` or `stopped` trigger. These INFO messages
  can be suppressed. `init_truncated` indicates an output limit was reached.
  Compare the `active` and `stopped` times with the first HAL start:
  the fallback on `stopped` can also execute after a successful start.
  The filter retains the first and last four `system_suspend` init events
  independently of audio service restarts. `suspend_init_truncated` flags
  a gap between them.

Check `suspend_scan.status` before associating the SystemSuspend descriptors
and stack samples. `matched` confirms the process identity across the scan.
It can coexist with `unknown` descriptor visibility and unreadable stacks.
`suspend_fd_repeat` compares two listings by descriptor number, device and
inode. A missing descriptor is conclusive only if the listings agree, all
lookups succeeded and both views of the PM node were visible. No target is
opened. See the [sleep checks](../sleep/README.md#заморозка-задач-и-abox)
for the PID namespace and `wakeup_count` interpretation.

`android.services.*.started_ns` is written only on the first start. For
running services compare it with `android.processes.*.start_ticks` divided
by `android.ticks_per_second`. The report matches Android's diagnostic PID
to `NSpid` among the current init process's direct children. A process may
exit during the scan. A missing match gives no information about restarts.
On the installed release 10 boot `9665fd37`, all three service managers,
`vendor.audio-hal` and `abox` matched their first starts within one 10 ms
tick. In contrast, the running `storaged` began 604 s after its first start.
Check `audio.early[].init` for earlier starts and exits, then
`android_signals` for what remains in the current kernel ring.

Diagnostic images after release 14 capture selected library paths under
`audio.early[].hal_maps` by host PID. `status=unavailable` means the process
disappeared or maps could not be read. `hal_events` contains known log
markers by Android PID/TID, with logcat's monotonic timestamp. Repeated
opens on the same thread are retained at distinct timestamps. Other
markers contribute one entry per thread. Once the buffer fills, the
first instance of a new marker replaces a repeat of an earlier marker.
The reader has a two-second timeout, uses the last
4,096 main/system records and keeps up to 48 audio events. The same
read separately retains up to 16 [SystemSuspend events](../sleep/README.md#заморозка-задач-и-abox).
It emits no raw logcat messages. Check `hal_log` for `no_matches`,
`unavailable` or `truncated`. `hal_log_incomplete` or
`suspend_log_incomplete` flags missing or inconsistent event records in
the collected journal. `truncated` reports the filter's own limit.
Use `android.processes.vendor.audio-hal` to match host and Android PIDs
for the same service instance. Android can report Ubuntu's wrapper as PID
0 with a host TID. In the installed build's unprivileged log, 45
`wrapper_open` records followed
PulseAudio starts by 0.149–0.225 s. The shell could not see Samsung's
service logs or mappings. The filter accepts VERBOSE, but cannot recover
messages suppressed by the producer, dropped by logd or overwritten in
the ring. No global or per-tag `log.tag` or `persist.log.tag` override
for these five audio tags was visible on boot `9665fd37`. Clock adjustments
can shift old logcat timestamps even across zero. The report preserves the
markers and sets `logcat_time_out_of_range` if it sees a negative timestamp
or one later than the end of the snapshot. An in-range timestamp may also
have shifted. Check boot order against init and kernel messages.

Compare `wrapper_open`, `primary_allocated`, `tickle_requested`,
`enumerating_controls`, `route_initialized` and `primary_opened` with the
kernel and IRQ evidence. `tickle_requested` only reports a successful
mixer operation. `updater_finished` can follow `updater_timeout`. A
`vts_reset_failed` or `soundtrigger_registration_failed` pertains to the
separate SoundTrigger path. Check `hal_registration_failed` for fatal
Audio Core, Audio Effect or Samsung HIDL registration failures.

### Mixer files and PulseAudio routes

The G970FXXSGHWC1 primary HAL reads `/proc/device-tree/sound/mixer-paths`.
On `9665fd37` this node was absent. The expected `mixer_default` branch
selects `/vendor/etc/mixer_paths.xml`; a DT name gives `mixer_specific`.
Samsung `libaudioroute.so` can then try a regional variant (`regional_mixer`).
The main file includes `/vendor/etc/mixer_gains.xml`. Both files were
readable and neither had regional alternatives on this device. The two
tables defined 552 and 428 unique paths, respectively. All nested paths
referred to earlier definitions. There were 285 distinct control names
across the two tables. The set of controls registered by ABOX at runtime
still needs to be checked.

* `mixer_opened` and `gains_opened` follow a successful file open, before
  parsing finishes. Check `mixer_open_failed`, `gains_open_failed` and
  `mixer_xml_failed` separately. The HAL can continue after an include
  failure. One parse error prints a constant `/system/etc/mixer_paths.xml`
  regardless of the path actually opened.
* `mixer_control_skipped` occurs during XML parsing; `unknown_control`
  comes from direct mixer access. Check `mixer_subpath_missing`,
  `mixer_path_missing` and `mixer_enum_unknown` before attributing a
  silent route to PulseAudio. The early filter discards control names,
  values and regional codes. Release 16 predates these extra XML markers.
* `audio.droid_log` in the boot report counts recognised messages in the
  last 512 visible PulseAudio entries of the current boot. `at_limit` means
  older records may be missing, `invalid` counts unusable entries, and
  `null` means no readable entries. `config_failed` requires exhaustion
  of candidate paths. Check `profile_failed`, `hw_open_failed`,
  `input_retry`, `input_route_failed` and the input/output open and patch
  failures. Successes such as `speaker_patch` and `builtin_patch` use
  INFO level and may be absent at the default verbosity. Counts can span
  several processes and retries. They cannot establish the latest route.

In an isolated ARM64 user-mode test, the release 16 `libdroid-util-30.so`
(`722913d0c05d5020c74d86b40f5846019b08f7a492df379bf2245e4f10d53dca`)
matched the installed library. `dm_config_load` tried `/odm/etc/`,
`/vendor/etc/audio/`, `/vendor/etc/`, then `/system/etc/` as needed.
The phone's `audio_policy_configuration.xml` (version 1.0, SHA-256
`675afdcc226683a777c97010008edc5d713685fe18ac894772cdb9cdfe2ebe45`)
loaded from `/vendor/etc/`. Both module includes (`a2dp` and `r_submix`)
were required with no system fallback. This parser never opened the
volume tables. A wrong policy version produced a warning; a truncated
file failed or fell back to the next valid candidate.

`pa_droid_profile_set_default_new` produced the same `default` profile
before and after `dm_config_dup`. The primary output is `Speaker`
(priority 300, `primary-out` PCM16 stereo at 48 kHz). The `primary-in`
mapping includes `Built-In Mic` (`bottom`), `Built-In Back Mic` (`back`)
and `Voice Call Mic`, each at priority 200. The first attached input is
`Built-In Mic`. Check the actual active port during recording: a headset,
mode change or new stream may alter routing. Wired playback, headset input
and SCO have routes. Five ignored multichannel masks belong to the
unrouted `Aux Device Out`. This primary policy has no USB route; separate
Linux USB and BlueZ paths need their own tests. The FM input entry alone
cannot establish tuner support. This test had no sound device, Binder,
PulseAudio server or HAL.

### First resume on the phone

Verify that `ut-abox-prime` ran before `vendor.audio-hal`. Compare
`vendor.ut.abox.prime` with the helper's service state and stacks:

| Result | Last confirmed step |
|---|---|
| `starting`, `requesting` | Init requested startup, or the helper is about to write `on`. Check for blocked tasks if unchanged. |
| `no_pm`, `no_firmware`, `not_suspended` | The PM directory, required firmware or suspended state could not be established. |
| `already_active`, `skip_policy` | No policy write. ABOX was already active or the policy was already `on`. |
| `policy_failed`, `write_failed`, `on_unverified` | Initial policy unknown, write of `on` failed, or its readback failed. |
| `resume_failed`, `notify_failed` | Runtime PM did not report `active`, or publishing `active` failed. |
| `active` | The helper observed `active` after writing `on`. The ten-second hold may still be in progress. |
| `hold_failed`, `interrupted` | The hold command failed or a signal interrupted the helper. |
| `restore_failed`, `restore_unverified` | Writing `auto` failed or its readback failed. Inspect `control` immediately. |

A missing property can also mean the property service failed. Verify that
the policy is back to `auto`, interrupts are delivered, startup finishes, and the
blocked stacks are absent. Test playback, capture and subsequent resumes
only after these checks. Verify charger-only boot separately. The ordering
change still needs hardware validation. To isolate it, revert the change
adding the vendor audio rc overlay and its checks; keep the HIDL wrapper.

Compare `audio.early[].calliope` in the boot report with the HAL start time,
interrupts, blocked stacks and PulseAudio readiness. The lines carry kernel
timestamps. The two measured boots showed `calliope_sram.bin isn't loaded yet`
around 2.2 s, `abox_disable` about 500 ms later, then four downloads and
`calliope2.dt is loaded` around 16.8 s. Neither snapshot showed
`Calliope is ready to sing`. In `5c435c1f1cfe` an early `-EAGAIN` becomes
success in `abox_enable()` before powering the CPU. `abox_boot_done()` logs
the ready message on a DSP boot notification, but can also run on a boot
gear request or `wakeup from WFI`. Check for an incompatibility warning
even if the ready message appears. These logs are bounded and may be
incomplete. The 500 ms autosuspend delay is relative to the most recent
activity; restoring `auto` after the hold may allow immediate suspension.

## AudioFlinger parameters after startup

The Ubuntu user unit `audiosystem-passthrough-af.service` is ordered
`After=pulseaudio.service` and has `PartOf=pulseaudio.service`. On the
long build-5 discharge it started and stopped 1,082 times alongside the
PulseAudio restart cycle. A start message for this helper cannot establish
that the HAL or its parameter callbacks are ready.

There is a separate compatibility issue to check **after** resolving the
first ABOX resume. The #200 session script selects
`AUDIOSYSTEM_PASSTHROUGH_IDX=18` for SDK 32. The installed
`audiosystem-passthrough` 1.3.1 helper accepts both `IAudioFlinger` and
`IAudioFlingerService` descriptors through the
[same handler](https://github.com/mer-hybris/audiosystem-passthrough/blob/1.3.1/src/impl-af.c#L90-L143).
The arm and arm64 `audioflinger-aidl-cpp.so` libraries in #1378 agree with
the [Android 12L interface](https://android.googlesource.com/platform/frameworks/av/+/android-12.1.0_r1/media/libaudioclient/aidl/android/media/IAudioFlingerService.aidl):

| Method | Helper at index 18 | SDK 32 AIDL |
|---|---:|---:|
| `setParameters` | 19 | 21 |
| `getParameters` | 20 | 22 |
| `registerClient` | 21 | 23 |

After the RPC header, the helper reads two integers and a NUL-terminated
8-bit string. The AIDL parameter methods send one handle and a length-prefixed
UTF-16 string. `@utf8InCpp` affects the C++ representation. The GET reply
also needs a Binder status followed by UTF-16. Changing the index to 20
would align method numbers while leaving these payloads incompatible.
Keep the current Binder settings. Direct parameter calls from the active
S10e clients have not been established. If a route fails, identify the
caller and descriptor before changing the helper. The QTI helper targets
`IQcRilAudio`, absent from the inspected Samsung vendor manifests.
