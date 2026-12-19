# UBports integration · Samsung Galaxy S10e SM-G970F

The local profile is a candidate for `ubports/installer-configs`, not an
official listing. The installer and the phone use **system-image**. Publishing
a GitHub Release does not create a signed channel.

## What Actions publishes

* `device_beyond0lte.tar.xz` and `device_beyond0lte.tar.build` follow the
  [UBports usrmerge device tarball layout](https://gitlab.com/ubports/porting/community-ports/halium-generic-adaptation-build-tools/-/blob/585716f65a0fd5dc46efe7a552e4b5213fdbfb0d/build-tarball-mainline.sh).
  `partitions/boot.img` matches the standalone boot image; `system/` contains
  the model-specific overlay, DeviceInfo, power and sensor configuration,
  helpers and matching `usr/lib/modules`. No copies of vendor, userdata, DTB,
  DTBO, vbmeta or recovery go in this tarball.
* `beyond0lte.yml` is validated with the pinned upstream v2 validator. The
  repository copy is `installer/beyond0lte.yml`.
* A separate Actions job produces an [experimental Unified Recovery](../ci/recovery/README.md)
  from the same kernel tag. It is an Actions artifact only, pending boot,
  AVB, partition and update tests. It is not flashed by this profile.
* `ubuntu.img.zst` and `boot.img` are standalone engineering images for
  the existing layout. They are **not** inputs to `systemimage:install`.
  `images.json` describes these files. Verify assets with `sha256sum -c SHA256SUMS`.
  A successful `main` build produces a draft, verifies uploaded digests, then
  publishes `ut-24.04-<run>.<attempt>`. Explicit kernel overrides and obsolete
  commits are prereleases.

## Deployment requirements

1. Use an unlocked Exynos SM-G970F, Samsung Android 12 vendor, compatible
   DTB/DTBO and the tested **physical** partition layout. Validate GPT on each
   device: `boot` 57,671,680 bytes, `recovery` 67,633,152 bytes, `system`
   7,340,032,000 bytes, vendor separate, userdata ext4. Do not treat a live
   dynamic `super` as a standalone `system`. The Samsung PIT differs from the
   tested GPT. The profile does not repartition or bootstrap via Heimdall.
2. Before using the profile, install and test a compatible UBports Recovery.
   Verify `ro.ubuntu.recovery=true`, `ro.product.device=beyond0lte`, correct
   block mappings, OpenPGP verification and persistence of `/cache/recovery`
   across reboot. It must see the **same files** that the OS writes to
   `/android/cache/recovery`. Check free space for the entire signed update.
   Lineage Recovery on the test phone does not implement `ubuntu_command`.
3. Coordinate with UBports to import the device tarball and UTC build stamp
   alongside the `24.04-2.x/arm64/android9plus` rootfs and generic Halium 12
   layer. The server supplies the signed full image index, keyrings and version
   layer. Its `[service] device` must be `beyond0lte`, even though the Samsung
   vendor runtime reports `beyond0`. Do not pin a fake build number or reuse
   another device's channel. Check the [channel list](https://system-image.ubports.com/channels.json).
4. The standalone build currently supplements Russian translations and
   replaces two rootfs-200-specific binaries (Qt media and biometryd). The
   device layer deliberately does not overwrite distribution packages across
   updates. Test the target UBports rootfs for camera preview and biometric
   credentials and submit any still-needed package fixes upstream. The
   standalone AppArmor-cache workaround and diagnostic timers are excluded.
5. Test `ubports-installer -f installer/beyond0lte.yml` after registration.
   The installer downloads signed files for the selected channel, stages
   `ubuntu_command` and reboots into recovery. Wipe is off by default. Test
   first install on disposable data and a subsequent no-wipe upgrade. Confirm
   `system-image-cli -i`, Settings → Updates, reboot, kernel/module match and
   preservation of the user session before submitting the profile to
   [installer-configs](https://github.com/ubports/installer-configs).

Run `bash ci/validate-installer.sh` to reproduce schema validation without
connecting a phone. Schema validation cannot test recovery or publish a channel.
