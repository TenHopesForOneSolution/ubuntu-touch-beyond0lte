# S10e build-4: route the arm64 Droid card through Halium audio HIDL

`ci/images.sh` runs `ci/audio/install.sh` after copying the Halium overlay.

Requires `debugfs` (e2fsprogs). The installer checks the two Halium 12 #1378
binaries inside the staged Android image before writing the rootfs. To roll
back, omit the invocation and rebuild from a clean staging tree.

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

This verifies selection only. Runtime loading, SIGSEGV resolution and ABOX
stability still need confirmation. After an independently scheduled image boot,
inspect existing state without starting services or connecting audio clients:

```bash
adb -s RF8MB2YTZHH shell 'readlink -f /system/lib64/hw/audio.primary.exynos9820.so; grep halium-overlay-hw /proc/mounts'
adb -s RF8MB2YTZHH shell 'journalctl -b --no-pager | grep -Ei "pulseaudio|audio_hw_primary|halium-overlay-hw" | tail -80'
adb -s RF8MB2YTZHH shell 'for p in $(pgrep -x pulseaudio); do grep -E "audio\.(primary|hidl_compat)|libaudiohal" /proc/$p/maps; done'
```

Expect the link to resolve to the wrapper, a stable daemon with the wrapper
mapped, and no restart loop. If the daemon still crashes, obtain the fault
location from existing crash records before attributing it to the HAL.
