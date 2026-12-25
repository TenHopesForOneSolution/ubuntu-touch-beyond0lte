# beyond0lte Unified Recovery — CI candidate

Run in a separate clean Ubuntu job at the OS repository root, after the same
verified kernel release download as `ci/images.sh`. `dtbo.py` packs seven
S10e overlays from `kernel/dtbs.tar.gz` into the recovery DTBO table. The
build-4 result matches all 1,200,128 bytes of the reference. No device dumps are
inputs. Keep `kernel/` and `out/` outside source control.

```sh
sudo apt-get install -y fakeroot cpio gzip curl python3
bash ci/recovery/build.sh
(cd out && sha256sum -c recovery.img.sha256)
```

Upload only `out/recovery.img` and `out/recovery.img.sha256` as test artifacts
on success. The script does not invoke the OS build. It uses UBports' generic
arm64 Halium 14 Unified Recovery #633 (gzip/newc, stock UI, SHA-256 pinned),
independent of the Halium 12 OS. If Jenkins drops #633, the latest successful
job can supply the ramdisk only if the hash still matches #633. The #640
ramdisk was byte-identical. See [input storage](../../docs/ubports.md#standalone-rootfs).
Compare adaptation-build-tools
`585716f65a0fd5dc46efe7a552e4b5213fdbfb0d` (`setup_repositories.sh`,
`make-bootimage.sh`): its separate recovery branch does not explicitly pass
header v1. Here mkbootimg gets v1 and `--recovery_dtbo` explicitly.

## Physical layout and update contract

* Reference recovery: 2048-byte pages, kernel `0x10008000`, ramdisk
  `0x11000000`, tags `0x10000100`, no second stage, gzip, embedded DTBO
  (1,200,128 bytes, identical to the DTBO partition prefix), AVB footer.
  Use the measured sda15 size **67,633,152** bytes, not PIT. The unsigned
  AVB payload budget is 67,563,520 bytes including alignment and DTBO.
  Keep the port's OS version/patch fields. The kernel defconfig already
  extends the command line with the UFS boot device and super label.
* Android fs_mgr v2 `system/etc/recovery.fstab` uses physical UFS labels.
  `/system` means the entire 7,340,032,000-byte sda25, ext4, replacing
  Lineage super and its logical partitions. Recovery generates `/mnt/system`
  in `/etc/fstab`; the upgrader uses that entry and mounts at `/cache/system`.
  `/data` requires plain ext4 userdata, not encrypted Lineage F2FS. `/cache`
  is backed by `/data/cache`. `/boot` is raw `emmc` (sda14, 57,671,680 bytes);
  the signed device tarball supplies `partitions/boot.img`. `/misc` is for BCB.
* In `ubports/halium_bootable_recovery` at
  `9cdb4a9815b002acbb4a0c1ca292a9ffc0282ee3`, `recovery_main.cpp` checks
  `/cache/recovery/ubuntu_command` when neither argv nor BCB supplies options.
  It selects `--update_ubuntu`, then `ubupdater` runs the stock
  `/system/bin/system-image-upgrader`. Keep the stock `setup-fake-cache`
  service and init barrier. Halium 12 #1378 has no root-level fstab for
  physical cache, so the normal initrd binds `/userdata/cache` to
  `/android/cache`. Verify both views with a harmless marker before updating.

## Release blockers

1. Check the CI payload size and AVB report. The reference AVB metadata is signed; `NONE` only
   produces an unsigned test footer. Confirm the target boot chain and
   signing requirements before distribution.
2. Verify recovery boot, display/input, USB controller and ADB, physical
   by-name links, generated fstab, cache mount **after reboot**, BCB and
   ext4 feature compatibility on hardware. Check usable cache space for
   a full signed update plus extraction overhead; if insufficient, redesign
   staging consistently across installer, OS and recovery.
3. Validate first-install formatting and signed full/delta updates against
   an actual UBports channel. The standalone `.zst` image and build
   metadata are not system-image archives. Installer transport and device
   registration are separate prerequisites.
