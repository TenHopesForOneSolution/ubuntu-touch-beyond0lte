# GitHub OTA · Samsung Galaxy S10e SM-G970F

This channel is for the standalone `beyond0lte` port with Ubuntu ext4 on
`system` and Samsung Android 12 vendor. It is independent of UBports'
system-image server and the Updates panel. It does not install Ubuntu on Android.

## First installation

Build 4 lacks the updater. Install **both** images of the first OTA-capable
release using the existing Lineage Recovery procedure. Download all seven assets
from [Releases](https://github.com/TenHopesForOneSolution/ubuntu-touch-beyond0lte/releases/latest).
Run `sha256sum -c SHA256SUMS`, `zstd -d ubuntu.img.zst` and `e2fsck -fn ubuntu.img`.
Check the raw SHA-256 against `system_sha256` in `ota.json`. The two images
belong together. `ubuntu.img` is raw ext4, not a recovery ZIP. Never format
userdata for an upgrade.

## Subsequent builds

Lomiri checks the latest GitHub release after login and every six hours when
`wlan0` is up. Only metadata is fetched automatically. A new version triggers
one notification per user. In Terminal or an interactive `adb shell`:

```sh
s10e-update check
sudo s10e-update install
```

Wait for `Verified` before rebooting normally. To discard a staged update
before reboot: `sudo s10e-update cancel`. Keep power connected. Allow time for
hashing and writing the full images; the screen can stay dark. The installer
reboots again after successful readback. Run `s10e-update check` to confirm.

Installation requires at least 50% battery and about 5 GiB free on userdata.
The client uses the fixed repository over HTTPS and compares GitHub API
SHA-256 digests, the OTA manifest, sizes, model, mounts, partition labels and
ext4 integrity. Trust rests on the GitHub repository and its Actions workflow;
there is no separate offline signing key. Staged data lives under the root-only
`/userdata/.beyond0lte-ota/`. The initramfs checks both files again **before**
mounting SYSTEM. It writes and reads back SYSTEM, then BOOT. No other partition
is flashed. The raw images are deleted after success.

## Failure handling

This is a single-slot device. There is no automatic rollback. Before the
first write, a rejected update leaves the original installation bootable;
check `sudo cat /userdata/.beyond0lte-ota/install.log`. An interrupted write
can be retried on reboot if the old boot image still starts and staging is
intact. On a write/readback failure the installer stops rather than mounting a
partially written system. If necessary use Lineage Recovery, remove the
`pending`/`applying` markers in that directory on mounted userdata and restore
both images from a known-good release. Keep recovery and the USB cable available.

## Publishing

The `images` job has read-only repository access. A separate job publishes
`ut-24.04-<run_number>.<run_attempt>` after a successful `main` build. It
checks the exact artifact, uploads to a draft and compares GitHub asset digests
before publishing. Explicit kernel overrides and historical builds become
prereleases, outside the automatic channel. The run number is the workflow's
counter, independent of kernel `build-N`. A green build is not hardware testing.
