# beyond0lte Unified Recovery — CI candidate

Run in a separate clean Ubuntu job at the OS repository root, after the same
verified kernel release download as `ci/images.sh`. Keep `kernel.config`:
the pinned ramdisk uses an ARM32 BusyBox for `xzcat` and `awk` alongside
the arm64 shell, GPG and bsdtar. `dtbo.py` packs seven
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
  Keep the port's OS version/patch fields. The build-5 kernel extends
  the command line with the UFS boot device and the physical `system` label.
* Android fs_mgr v2 `system/etc/recovery.fstab` uses physical UFS labels.
  `/system` means the entire 7,340,032,000-byte sda25, ext4, replacing
  Lineage super and its logical partitions. Recovery generates `/mnt/system`
  in `/etc/fstab`; the upgrader uses that entry and mounts at `/cache/system`.
  `/data` requires plain ext4 userdata, not encrypted Lineage F2FS. `/cache`
  is backed by `/data/cache`. `/boot` is raw `emmc` (sda14, 57,671,680 bytes);
  the channel's signed `boot` layer supplies `partitions/boot.img`. `/misc` is for BCB.
* In `ubports/halium_bootable_recovery` at
  `9cdb4a9815b002acbb4a0c1ca292a9ffc0282ee3`, `recovery_main.cpp` checks
  `/cache/recovery/ubuntu_command` when neither argv nor BCB supplies options.
  It selects `--update_ubuntu`, then `ubupdater` runs the stock
  `/system/bin/system-image-upgrader`. Keep the stock `setup-fake-cache`
  service and init barrier. Halium 12 #1378 has no root-level fstab for
  physical cache, so the normal initrd binds `/userdata/cache` to
  `/android/cache`. Compare both views before updating.

## Check before staging an update

CI checks the source `recovery.fstab`. These **read-only** checks are for
an existing Ubuntu installation with an empty update queue. Run from the
OS checkout. Do not stage an `ubuntu_command` for this test. Before leaving
Ubuntu, record the inode numbers of the cache and its `recovery` directory:

```sh
adb -s RF8MB2YTZHH shell -T '/bin/sh -s -- --ubuntu' < ci/recovery/check-layout.sh
```

Stop on an error, a pending `ubuntu_command`, an interrupted `.applying`
file, an Android `command` or leftover `removed`, `system`, `partitions` or
`data` in the cache root. Inspect them before continuing. In particular,
#633 tolerates a failed selective extraction of `removed`, then uses a file
of that name if present. The check never cleans the cache.
On the tested installation this printed `4718593:4718594`. After a separately
authorized boot of the experimental recovery, wait for the UI. Substitute
the **actual pair from the same phone** for the example below:

```sh
adb -s RF8MB2YTZHH shell -T '/system/bin/sh -s -- --cache-inodes 4718593:4718594' < ci/recovery/check-layout.sh
```

The script requires the tested SM-G970F partition numbers, labels and sector
counts, including userdata. It checks the generated table, the global
`/dev/block/by-name/userdata` link, and exactly one writable ext4 `/cache`
mount with root `/cache` on sda34. It rejects overmounts and displays
free space and inodes. `halium.datamount.done=1` also occurs on failure.
Ubuntu's `/android/cache` and `/userdata/cache` were the same directory
on sda34. The separate physical `cache` partition on sda31 is unused.

On #633, [copy_userdata_files](https://github.com/ubports/halium_bootable_recovery/blob/9cdb4a9815b002acbb4a0c1ca292a9ffc0282ee3/recovery_main.cpp#L214-L228)
can unmount `/data` before ADB starts (`ro.debuggable=1`). The separate
bind at `/cache` can survive. With `/data` detached, the check requires
the inode pair from Ubuntu and ignores any underlying ramdisk directory.
With `/data` mounted it also checks the source, filesystem, mount flags
and identity of `/data/cache`; only in this case can the Recovery check
run without arguments. Refresh the pair after a filesystem or directory
change. Matching inodes cannot confirm write access, AVB or OTA success.

The expected `/etc/fstab` comes from
[UBports roots.cpp](https://github.com/ubports/halium_bootable_recovery/blob/9cdb4a9815b002acbb4a0c1ca292a9ffc0282ee3/recovery_utils/roots.cpp#L52-L165).
It [retains emmc entries](https://github.com/ubports/halium_bootable_recovery/commit/84136e2b7461d20f4bd9b6af8d3efe1e19ee09ce)
and rewrites `/system` to `/mnt/system`. A conflicting device-tree entry
or missing block link can invalidate that expectation. Stop on any mismatch.

Isolated checks using the pinned #633 ramdisk (Android incremental `630`):

* With the generated table model and ordinary files under QEMU, the stock
  upgrader's partition loop wrote the 51,890,176-byte release 13 BOOT fixture
  when it differed and skipped an identical prefix with trailing padding.
  **Missing `/boot` or its destination also returned success**, leaving the
  image unapplied. A missing SYSTEM entry selected `emmc@android`.
* Its keyring and signature functions accepted the signed version 710 index
  and version archive from the [reference channel](../../docs/ubports.md#standalone-rootfs).
  They rejected a mismatched signature and a missing image-master. The test
  used private namespaces, no block devices and `bsdtar --no-same-owner` for
  keyring extraction. It did not install another model's data.
* Recovery `mke2fs` 1.46.6 with its own `mke2fs.conf` created a disposable
  sparse file of the measured SYSTEM size: 1,792,000 blocks of 4096 bytes,
  448,800 inodes and no `orphan_file`. Recovery `e2fsck -fn` passed.

## Offline transfer check

`staging.py` inspects a **local copy** of one completed no-wipe transfer
for `beyond0lte`. It runs on a PC with Python 3.11+, `gpg` and `gpgv`.
It never contacts a server or phone, writes a command, extracts files to
SYSTEM, or applies an update. Use a static copy and a correct host clock.
As of 26 December 2026 the signed UBports channels have no entry for the
S10e. **The real channel check stops there.** Do not substitute another
model's identity or files.

* `METADATA/`: `archive-master.tar.xz`, `blacklist.tar.xz`, `channels.json`
  and the device `index.json`, each with its detached `.asc`. Supply current
  authenticated metadata. An offline check cannot establish freshness.
* `CACHE/`: an exact copy of `cache/recovery/` including `ubuntu_command`,
  both `image-master.tar.xz` and `image-signing.tar.xz`, every named layer
  and each `.asc`. Only regular `log` and `last_log` files may also be present.
  Keep the original names, links and file contents. A copy made after
  Recovery has consumed any layer is incomplete.
* Record `stat -fLc '%S %a %d' /android/cache/recovery` in Ubuntu **before**
  any transfer. Pass the block size, available blocks and free inodes from
  that same device. Do not substitute the PC's free space or charge a second
  copy of the transfer against the remaining space after download.

With the directories, signed `CHANNEL`, and numeric `TARGET` and `BASE`
set for a future S10e transfer, the offline commands are:

```sh
python3 -IB ci/recovery/staging.py "$METADATA" "$CACHE" "$CHANNEL" "$TARGET" \
    --cache-before "$BLOCK_SIZE" "$AVAILABLE_BLOCKS" "$FREE_INODES"
# For one delta, instead:
python3 -IB ci/recovery/staging.py "$METADATA" "$CACHE" "$CHANNEL" "$TARGET" \
    --base "$BASE" --cache-before "$BLOCK_SIZE" "$AVAILABLE_BLOCKS" "$FREE_INODES"
```

The check pins the archive-master `keyring.gpg` from #200 and #633. It
checks the signed key chain, signing-keyring lifetime, blacklist, metadata,
layer signatures, SHA-256 and sizes. It expects a direct daily, rc or stable
channel under `24.04-2.x/arm64/android9plus`, the client command order and
final LF, and both config links in the signed version layer. A delta needs
both full endpoints in the same index. Its patch names must match the two
pool IDs; `boot`, `keyring` and `version` must match the target full. A chain
of deltas, firmware layer, separate device signing key or change to the
installed archive master needs separate review.

The inventory permits only `system/`, the `partitions/` directory, one
raw `partitions/boot.img` in the adaptation, and literal SYSTEM removal
lists in generic patches. It checks the S10e DeviceInfo profile, BOOT v1
addresses, page and component sizes and the physical SYSTEM command line.
Compare the reported `boot_sha256` to the intended build. Those checks
cannot establish kernel/module compatibility, model file ownership, paths
through existing links or compatibility with a previously installed base.

`budget_bytes` rounds each transfer file up to 4096 bytes and adds the
full 55 MiB BOOT capacity, the largest `removed` (at least one block), two
directory blocks and **16 MiB** headroom. `budget_inodes` includes those
four temporary objects and **16** spare inodes. The margins for logs,
directory growth and filesystem metadata are an engineering allowance;
log size and concurrent writes have no fixed upper bound. No credit is
taken for deleting earlier archives. Check SYSTEM space and inodes, the
installed revision, phased rollout, minimum versions, BCB and live cache
mounts separately. A passing result cannot confirm installation safety.

`python3 -B ci/recovery/test-staging.py` runs synthetic full/delta cases,
including invalid commands, mismatched endpoints, unexpected partitions,
wrong device profiles, invalid links, damaged XZ streams and low space.
It checks empty, duplicate and misplaced `removed` entries and the maximum
space required across patches. These tests substitute GnuPG status responses. Separately, real
GnuPG verified UBports metadata, the pinned chain and reference objects.
An isolated check using stock #200 commands rejected the `gta8` full 665
and 664 → 665 delta: their adaptation includes DTBO and Recovery. The
`mimameid_h12` reference has a separate firmware layer. Both tests used
the respective reference identity only in the isolated fixture. The S10e
release 14 adaptation passed the inventory alongside #200 and #1378.

## Stock updater behaviour

The [stock #633 script](https://github.com/ubports/halium_bootable_recovery/blob/9cdb4a9815b002acbb4a0c1ca292a9ffc0282ee3/ubports/system-image-upgrader)
was replayed in 21 isolated cases with the Recovery shell, Toybox, BusyBox,
GPG and bsdtar under QEMU, signed keyring/version fixtures and disposable
files. Mounts, filesystem operations and partition devices were simulated.
The user marker survived each no-wipe case. This exercises the command
interpreter; it does not demonstrate a successful installation on hardware.

| Input | Result in the fixture |
|---|---|
| Client full or delta, final LF | Applied the selected layer and unmounted SYSTEM. |
| Installer 0.11.2 `wipe=false` | Exit 0, SYSTEM remained mounted. Appending LF in the fixture restored `unmount system`. |
| Missing `update` archive or `.asc` | Logged `Skipping missing file`, continued and exited 0. A later version layer could still update the build number. |
| Command interrupted partway through `update` | Exit 0 without applying that layer or unmounting SYSTEM. |
| Mismatched signature or changed archive | Exit 1; `.applying` remained. |
| Missing signing key or its signature, followed by a signed update | Verification failed. |
| Failed final `/data` mount | Exit 1 **after** applying the version layer and removing the command. |
| Additional replay with a repeated signed keyring | Applied the keyring once, skipped its missing second copy, applied both version layers and returned 0 with SYSTEM unmounted. |

Three further replays used the same signed version 710 archive without
a `removed` member and a test file `system/etc/retired.conf`. A clean delta
left the file in place. A delta with an old `/cache/removed` naming the file
deleted it. The full command with the same leftover list did not process it
(the fixture simulated `mkfs`, so this only tests the removal loop). All three
returned 0, unmounted SYSTEM and preserved the userdata marker. The delta
[extraction step](https://github.com/ubports/halium_bootable_recovery/blob/9cdb4a9815b002acbb4a0c1ca292a9ffc0282ee3/ubports/system-image-upgrader#L721-L730)
tolerates a missing member, then processes the existing list. Check the
**cache root** as well as `cache/recovery/` before starting a new transfer.

The `while read line` loop drops an unterminated last line. The
[Installer command generator](https://github.com/ubports/ubports-installer/blob/0.11.2/src/core/plugins/systemimage/api.js#L49-L83)
joins lines without a trailing LF and places `format system` before key
loading. The empty `wipe=false` line produces `Unknown command:`. Installer
checks archive SHA-256 on the PC and [pushes the files and command together](https://github.com/ubports/ubports-installer/blob/0.11.2/src/core/plugins/systemimage/plugin.js#L52-L96).
There is no complete readback in that step. Stop after a transfer or mount
error. Ignoring an error or reconnecting does not prove that the entire set
was transferred. The stock client verifies signatures and checksums, including
cached archives, and writes the command atomically with LF. `_copy_if_missing`
does not validate the final keyring copies. An earlier command may remain
after an early failure. Revalidate the exact on-device set before reboot.

Check the complete command, every referenced pair, sizes, checksums, signing
chain, blacklist and expiry **before formatting SYSTEM**. A full reference
710 required 1,056,710,980 compressed bytes and delta 709 → 710 required
160,034,172; also allow space and inodes for signatures, keyrings, temporary
files and extracted partition images. Recalculate for the S10e. The upgrader
deletes each processed archive immediately, so [repeated references](../../docs/ubports.md#model-files-across-updates)
in a chain can look like missing files. Inspect `/cache/ubuntu_updater.log`
and verify the actual installed contents before accepting a result.

### When userdata is visible

The [Ubuntu updater entry point](https://github.com/ubports/halium_bootable_recovery/blob/9cdb4a9815b002acbb4a0c1ca292a9ffc0282ee3/ubports/ubupdater/ubupdater.cpp#L28-L41)
calls [setup_install_mounts](https://github.com/ubports/halium_bootable_recovery/blob/9cdb4a9815b002acbb4a0c1ca292a9ffc0282ee3/recovery_utils/roots.cpp#L415-L445)
before running the shell script. It attempts to unmount `/data`; failure
here aborts installation. The separate `/cache` bind is outside our fstab.
With physical SYSTEM and no wipe the script skips the initial `mount_data`.
In the detached fixture, cleanup of old `/data/*.img` files and creation of
`/data/.last_update` affected the underlying ramdisk. The existing userdata
images survived, and the script could not see the blacklist in
`/data/system-data/var/lib/system-image`. When userdata was visible, full
cleanup removed `system.img`, `android-rootfs.img`, `rootfs.img` and
`ubuntu.img`; both full and delta removed `SWAP.img`. The late `/data`
mount for ext4 reservation happens after these operations and the success
message. Verify blacklist visibility and the actual mount sequence on
hardware. A missing `.last_update` alone is inconclusive.

## Release blockers

1. Check the CI payload size and AVB report. The reference AVB metadata is signed; `NONE` only
   produces an unsigned test footer. Confirm the target boot chain and
   signing requirements before distribution.
2. Verify recovery boot, display/input, USB controller and ADB, physical
   by-name links, generated fstab, cache mount **after reboot**, BCB and
   ext4 feature compatibility on hardware. Check usable cache space for
   a full signed update plus extraction overhead; if insufficient, redesign
   staging consistently across installer, OS and recovery. The generic
   recovery declares `ro.adb.secure=0` and the test image requests root ADB.
   Keep it off production devices pending review of the recovery access
   policy. The running Ubuntu system has its own authenticated ADB service.
3. Validate first-install formatting and signed full/delta updates against
   an actual UBports channel. The standalone `.zst` image and build
   metadata are not system-image archives. Installer transport and device
   registration are separate prerequisites.
