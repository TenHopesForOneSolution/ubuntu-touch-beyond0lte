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
  DTBO, vbmeta or recovery go in this tarball. Entries are sorted and use
  the OS commit time (`SOURCE_DATE_EPOCH` can override it). The separate
  build stamp uses the actual packaging time in UTC. CI tests the XZ stream,
  then checks the archive contents, modes, ownership and links against staging.
  It checks `modules.dep` against the module files and rejects an Android
  `/system/lib/modules` directory that would hide the kernel release modules
  when `mount-halium-overlay` runs.
* `beyond0lte.yml` is validated with the pinned upstream v2 validator. The
  repository copy is `installer/beyond0lte.yml`.
* A separate Actions job produces an [experimental Unified Recovery](../ci/recovery/README.md)
  from the same kernel tag. It is an Actions artifact only, pending boot,
  AVB, partition and update tests. It is not flashed by this profile.
* `ubuntu.img.zst` and `boot.img` are standalone engineering images for
  the existing layout. They are **not** inputs to `systemimage:install`.
  `images.json` describes these files. Verify assets with `sha256sum -c SHA256SUMS`.
  A successful `main` build produces a draft, verifies uploaded digests, then
  publishes `ut-24.04-<run>.<attempt>`. The attempt is the one that built the
  image. Retrying just the release job reuses the artifact tag and checks
  the run number, commit, kernel tag and kernel manifest. The job resumes a
  matching draft by uploading missing or mismatched files. For an already published tag it
  verifies all ten assets and leaves the release unchanged. Explicit kernel
  overrides, obsolete commits and older artifacts of a commit that already
  has a newer stable release are prereleases. The image job's numeric artifact
  ID selects the bundle, excluding experimental Recovery. GitHub retains the
  workflow artifacts for **14 days**. If the bundle has expired or been deleted,
  re-run all jobs. A full rerun uses the original OS commit and workflow,
  repeats automatic kernel selection and creates a new image attempt.

The kernel workflow and OS release job each serialize publication with
[GitHub's concurrency queue](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency).
Automatic OS builds resolve the kernel `main` SHA once. The selector checks
all matching push and dispatch runs before falling back to Latest, even if a
failed dispatch is listed before an active push. GitHub may expose the release
after the run finishes; the selector allows five minutes for propagation.
The 135-minute wait covers a 90-minute kernel job and two 15-minute publication
slots with 15 minutes of headroom. A longer queue can still exceed that limit.
Timeouts and API errors stop selection; they do not trigger a fallback.
Run `bash ci/test-select-kernel.sh` and `python3 -B ci/test-release.py`
to replay these cases with a local substitute for `gh` and small test files.

## Standalone rootfs

Jenkins removed the rootfs #200 `.tar.gz` before OS run 11. The common
`24.04-2.x/arm64/android9plus` rootfs is also published as a signed `.tar.xz`
under `system-image.ubports.com/pool/`. For the pinned build the signed
daily indexes identify it as
`2026-12-18T02:25:37Z_arm64_ubports/24.04-2.x_200_608c8ff0ad11cb8c1d7ac291f58289b83a7ad29a`.
The [daily index for version 710](https://system-image.ubports.com/24.04-2.x/arm64/android9plus/daily/mimameid_h12/index.json)
listed the same rootfs and a generic Halium layer named
`device-8532352138de566796c26563f4e727b6c4245f11771d976782ec6fb895d60aa0.tar.xz`.
This layer matches all 147,415,896 bytes of the Jenkins `generic_arm64`
Halium 12 #1378 archive. No model-specific firmware, boot, channel or version
layer from the index is installed.

When changing URLs in `ci/images.sh` or hashes in `ci/inputs.sha256`, verify the UBports index and file
signatures with the archive-master → image-master → image-signing key chain.
Use the index `checksum` for the compressed archive; the pool filename contains
a different identifier. CI checks the pinned SHA-256 before extraction.
The pool archive includes `system/` and omits extended attributes. Compare
the new base's capabilities and ACLs with `ci/rootfs-metadata.sh` before
upgrading. For #200 the original image has two executable capabilities and
the journal's access and default ACLs. Recheck the camera and biometryd
binaries, the Halium overlay targets and `etc/logrotate.d/touch-syslog`.
After extracting Halium, the standalone build restores `0755` on `/var`
and `/var/lib` and makes the Debian tmpfiles locale link conditional on
the file being absent. This preserves the separate UT locale files and
avoids three writes to the read-only root at boot.
After `mkfs.ext4` and `e2fsck`, CI reads back both capabilities, both ACLs,
the directory permissions, the two locale files and the tmpfiles rule from
the image. Repeat with `python3 -IB ci/check-rootfs-metadata.py ubuntu.img`
on the uncompressed standalone file. This uses `debugfs` in read-only mode.

GitHub Actions keeps separate caches for the OS, Recovery and the seven
UBports ARM64 packages in `ci/biometry.sha256`. Each key includes the
corresponding checksum file. The biometry build copies only the listed
packages into a fresh directory and verifies them before installation.
An alternate URL is tried only after a transfer failure.
A checksum mismatch stops the job,
including on cache hits. Delete a damaged cache before retrying.

Jenkins, the pool and Actions caches can all expire. Keep a separate copy of
the six inputs under the names in `ci/inputs.sha256`, together with the
signed UBports index, archive signatures and keyrings. To check a saved
directory, run `sha256sum --strict -c /path/to/checkout/ci/inputs.sha256`
from that directory. The scripts accept an absolute `INPUT_CACHE` directory
with those filenames. They still verify every file before use.
Keep the seven packages too. The biometry cache uses the `.deb` filenames
without the repository path prefixes from `ci/biometry.sha256`.

## Metadata after a system-image update

The standalone build runs `ci/rootfs-metadata.sh` after unpacking both
layers. The stock `system-image-upgrader` in Recovery #633 extracts the
signed layers without running this script. Check the following on **both**
full and delta installations before publishing a channel:

| Path | Expected on the standalone build | What to check on OTA |
|---|---|---|
| `/usr/bin/ping` | `cap_net_raw=ep` | A full extraction of #200 lacks this capability. |
| `gst-ptp-helper` under `/usr/lib/aarch64-linux-gnu/gstreamer1.0/gstreamer-1.0/` | `cap_net_bind_service,cap_net_admin,cap_sys_nice=ep` | A full extraction lacks these capabilities too. |
| `/var` and `/var/lib` | `0755` | Halium #1378 carries `0775` for both. |
| `/etc/default/locale` | Existing file preserved by `L` in `tmpfiles.d/debian.conf` | #200 uses `L+`, which tries to replace the file on the read-only root. |
| `/var/log/journal` | `0:105`, `02755`, group `adm:r-x` in access and default ACLs | Check the writable directory after boot, separately from the contents of SYSTEM. |

The package `postinst` scripts set the capabilities during `configure`.
Both packages are already configured in #200; no first-boot service was
found that repeats these operations. The generic `device` delta 709→710
in the reference index replaces `android-rootfs.img` and includes both
`0775` directories. It does not replace either executable, `debian.conf`
or the journal directory. A delta can therefore reintroduce the directory
mode mismatch while retaining the previous executable metadata.

Halium binds persistent `/var/log` before `systemd-tmpfiles-setup.service`.
In an isolated test with Noble systemd 255, the original #200 groups and
`tmpfiles.d/systemd.conf`, the `a+` rules restored both ACLs on an existing
directory without ACLs. Repeating the test preserved the ACLs and existing
data. The rules did not create an absent directory. With a read-only root,
the three mode and locale errors still allowed ACL restoration. Check
`ExecMainStatus` and the journal: the unit accepts exit code 73 as success.
The standalone corrections gave exit code 0 on the same fixture.
This tests tmpfiles on a writable ACL-capable mount. A real S10e channel
and a full installation followed by its signed delta are still required.

## What identifies the installed release

The rootfs build, GitHub run and system-image revision are independent
numbers. The signed `channels.json` retrieved on 26 December 2026 listed
75 channels. None advertised `beyond0lte`, `beyond0` or `beyond0ltexx`.
The following are results from ARM64 `system-image-dbus` 4.0 and
`lomiri-download-manager` from #200 under QEMU. Both started by cold
activation on a private system bus without external networking. The test
substituted Samsung's `getprop` result `beyond0`:

| Files loaded | `device_name` | `channel_name` | `current_build_number` |
|---|---|---|---|
| Standalone release 14, empty `/etc/system-image/config.d` | `beyond0` | `daily` | `0` |
| Plus the signed **reference** version layer | `mimameid_h12` | `24.04-2.x/arm64/android9plus/daily` | `710` |

`Information()` returned `target_build_number=-1` before checking for updates.
The client uses built-in defaults when `00_default.ini` points at an absent
`client.ini`. The reference `01_channel.ini` points to `../channel.ini`;
its explicit `[service] device` takes precedence over `ro.product.device`.
Check `device: beyond0lte`, the channel, numeric build number, `version_detail`
and `/etc/ubuntu-build` together on a future S10e version layer. Leave the
Samsung runtime identity alone.

On the test phone both `com.ubports.SystemImage` and
`com.lomiri.applications.Downloader` were listed as activatable. In the
isolated test, removing the Downloader caused both configurations to fail
**after** bus activation: PycURL is absent, `Information()` returned
`NoReply` and the process exited. With the actual Downloader, both replies
matched the earlier test with its bus name simulated. The Downloader
reported an unavailable NetworkManager and a log file creation error.
Only `Information()` was exercised. Verify downloading separately on a
test installation. The Settings entry only checks for the
SystemImage service file. A real `CheckForUpdate()` can schedule a download
automatically. Keep GUI tests on an isolated bus until staging is safe.

### Package differences to verify

Release 14 and #200 have identical `/var/lib/dpkg/status`. Compare actual
files and functionality as well as package versions. The following
standalone changes were still needed for parity with #207:

* `qtubuntu-media` (`6873bd3`): check the [null surface guard](../ci/camera/qtubuntu-media.patch)
  in `libaalmediaplayer.so` and test camera preview and playback. The
  separate camera plugin is `libaalcamera.so`.
* `libbiometry2` (`816029` in #200): check the UID and `LinuxSecurityLabel`
  from `GetConnectionCredentials`, the [label validation](../ci/biometry.patch)
  and real biometric authorization. The standalone library uses upstream
  `3bde0904` plus that patch. Verify the two built library hashes against
  the release's `inputs.sha256`.
* Compare the 52 additional Russian strings in [three gettext catalogs](../ci/locale-ru.py)
  with the target packages. The standalone script preserves existing translations.
* `lxc-android-config` runs `wipe-aa-cache-on-channel-switch.py` before
  AppArmor. Its standalone change handles missing system-image settings.
  Verify the original helper with the real channel and build number, then
  check AppArmor and Click confinement after both installation and upgrade.

## Full and delta selection

`system-image` 4.0 (`c2a1ee8`) was exercised with the signed reference
index and local inputs, stopping before payload download. With only 709
and 710 in the candidate set, an installed 709 chose delta 710 by default
and full 710 with `--filter full`. Installed 710 was current. In the same
isolated test, `system-image-cli --build 0 --filter full --dry-run` selected
full 710 even from 710. This is a way to inspect selection for a system
reinstall while keeping userdata. **`--no-apply` already stages an update.**

On the complete 691–720 index, 709 chose full 720 (1,056,690,964 bytes)
over eleven deltas (1,284,716,692 bytes scored). `--maximage` caps the
chosen path afterwards, so `--maximage 710` could yield an empty path.
`--build 0` retains installed `version_detail`. Check `minversion`,
`min_version_detail`, `si_compat_level` (client supports up to 2) and
phased distribution before interpreting “Already up-to-date”.

### Model files across updates

In the signed `mimameid_h12`, `sargo` and `fp4` indexes checked, all 87
deltas included the complete target `boot` archive. In 20 of the FP4
transitions its contents changed. The
[server](https://gitlab.com/ubports/infrastructure/system-image-server/-/tree/4ba2d768)
imports `boot` even if unchanged (`bin/import-images:249–311`) and returns
the target archive directly for `boot-*` (`lib/systemimage/generators.py:104–150`).
Copying between channels can omit an unchanged `boot` (`bin/copy-image:247–263`).
Track [UBports MR !21](https://gitlab.com/ubports/infrastructure/system-image-server/-/merge_requests/21)
for changes to delta generation and stale module handling.

An isolated merge with the #633 extraction and BOOT loops under QEMU
compared full 710 to 709 plus its delta. The fixture used 14 base entries,
the real generic Halium layers, keyring and version, S10e release 13 → 14
adaptations and ordinary files for partitions. It omitted the other phone's
firmware. All 122 expected entries matched, including BOOT, the Android
image, three modules and both overlapping configs (`ril_subscription.conf`
and `touch-syslog`). The transition added the Samsung recovery init mask.
Two deliberately retired files, a config and an old kernel module, remained
only after the delta. Neither adaptation listed removals. Check paths
deleted or renamed between releases, especially entire old module trees.
For incompatible changes require a tested **full** path without `format data`
until upstream handles removals. Do not invent a model-specific `removed` list.

Multi-step deltas need their own test. Installed 718 chose 719 → 720 on the
unmodified reference index. `DownloadManagerBase` reduced 16 archive/signature
records to 12 unique downloads, but `_prepare_recovery()` still issued eight
`update` commands. The duplicate `boot` and `keyring` commands refer to
archives #633 deletes after their first use. A repeated keyring was skipped
in a separate isolated replay that still returned success. A later layer
can overwrite an adaptation file without a second extraction restoring it.
See the [Recovery command tests](../ci/recovery/README.md#stock-updater-behaviour).

The signed daily indexes for `herolte`, `hero2lte`, `gracerlte` and `gta8`
each contained 30 fulls and 29 deltas. For each device 26 deltas patched
the rootfs and three carried only `boot`, `keyring` and `version`. All 236
entries passed the one-step layer order and endpoint checks. That shared
format says nothing about the partitions carried by another phone's
adaptation. Use the [offline transfer check](../ci/recovery/README.md#offline-transfer-check)
on copies of future S10e transfers before hardware tests.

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
   layer. In the daily index above, `device` is the generic Halium layer and
   `boot` carries the model adaptation. Version 710 and its delta from 709
   contain the same complete `boot` archive. Verify both signed indexes for
   the S10e and confirm the generated recovery `/etc/fstab` resolves `/boot`
   to the physical boot partition before testing an update. Run the
   [read-only recovery layout check](../ci/recovery/README.md#check-before-staging-an-update):
   a missing `/boot` target can silently skip the kernel update. The server supplies
   the keyrings and version layer. Its `[service] device` must be `beyond0lte`,
   even though the Samsung vendor runtime reports `beyond0`. Do not pin a
   fake build number or reuse another device's channel. Check the
   [channel list](https://system-image.ubports.com/channels.json).
   In isolation, `system-image` 4.0 (`c2a1ee8`) from #200 loaded the signed
   version 710 configuration. Its `_prepare_recovery()` wrote `format system`
   for full 710 only. Both full and delta 709→710 put `boot` after `device`
   and before `keyring` and `version`; neither generated `format data`.
   This checks command generation only. Review every partition image in the
   future S10e channel before testing on hardware.
4. The standalone build currently supplements Russian translations and
   replaces two rootfs-200-specific binaries (Qt media and biometryd). The
   device layer deliberately does not overwrite distribution packages across
   updates. Test the target UBports rootfs for camera preview and biometric
   credentials and submit any still-needed package fixes upstream. The
   standalone [metadata corrections](#metadata-after-a-system-image-update),
   AppArmor-cache workaround and diagnostic timers are excluded.
5. Test `ubports-installer -f installer/beyond0lte.yml` after registration.
   The installer downloads signed files for the selected channel, stages
   `ubuntu_command` and reboots into recovery. Wipe is off by default. Test
   first install on disposable data and a subsequent no-wipe upgrade. Confirm
   `system-image-cli -i`, Settings → Updates, reboot, kernel/module match and
   preservation of the user session before submitting the profile to
   [installer-configs](https://github.com/ubports/installer-configs).

Run `bash ci/validate-installer.sh` to reproduce schema validation without
connecting a phone. Schema validation cannot test recovery or publish a channel.
