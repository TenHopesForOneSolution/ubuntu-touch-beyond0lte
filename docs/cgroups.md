# CUPS and cgroups on kernel build-5

The test phone runs the unified cgroup v2 hierarchy. Leave it in place
while bringing up suspend and audio. The standalone SYSTEM image contains
the UBports snapd package. The CUPS and snapd snaps and generated CUPS units
are on writable storage and can change independently of the OS release.

## What failed

In three boots (`0b3ec5c3`, `642dc204`, `9665fd37`), `snap-confine` logged
`cannot attach cgroup program: Operation not permitted` five times per boot
for each of `snap.cups.cupsd` and `snap.cups.cups-browsed`. The failures
precede execution of the print daemons. CUPS was `2.4.21-2` (revision 1323,
`core26`, strict confinement). The journal identified snapd revision 28331
(`2.78`) and `_CAP_EFFECTIVE=12c000f`. The `SNAP_REEXEC=0` drop-in applies
to `snapd.service`; the two CUPS units launch `/usr/bin/snap run` separately.

The [2.78 device filter](https://github.com/canonical/snapd/blob/2.78/cmd/libsnap-confine-private/device-cgroup-support.c#L587-L591)
fails at `BPF_PROG_ATTACH` for `BPF_CGROUP_DEVICE`. The observed capabilities
match the [snap-confine set](https://github.com/canonical/snapd/blob/2.78/cmd/snap-confine/snap-confine.c#L366-L377)
and exclude `CAP_NET_ADMIN`. Kernel commit `f4324551489e` requires that
capability at attach time; the device-controller backport `346145fba9fe`
and fix `709c6eb7bb44` retain the check. Build-5 has `cap_last_cap=37`.
This explains the observed `EPERM`; no change to capabilities, AppArmor or
device filtering was made.

## Baseline and checks for a future test

On `ut-24.04-10.1`, `/sys/fs/cgroup` was `cgroup2` with `nsdelegate` and
`io memory pids`; the Lomiri user manager and `app.slice` had `memory pids`.
SystemSuspend and the audio HAL had separate `uid_*/pid_*` groups under
`/lxc.payload.android`. `cgroup.freeze` was absent in the Android payload,
`system.slice` and the user session. These checks are read-only:

```sh
findmnt -t cgroup,cgroup2,bpf
cat /proc/cgroups /sys/fs/cgroup/cgroup.controllers
cat /proc/$(pgrep -xo 'suspend@1\.0-ser')/cgroup
systemctl show user@$(id -u).service -p Delegate,DelegateControllers,ControlGroup
systemctl --failed --no-pager
journalctl -b -u snap.cups.cupsd -u snap.cups.cups-browsed --no-pager \
    -g 'cannot attach cgroup program' -o short-monotonic
```

The [UBports suggestion for older kernels](https://forums.ubports.com/post/90734)
is `systemd.unified_cgroup_hierarchy=0`. With systemd `255.4-1ubuntu8.19`
this can select hybrid mode. The kernel has `CONFIG_CGROUP_DEVICE` and
`CONFIG_CGROUP_FREEZER`, and snap-confine has a v1 devices implementation.
These facts alone cannot establish that the switch is safe on this port.
Before adopting any change, test a separately prepared boot with a recovery
path and compare against the baseline:

* Check the actual host and Android controller mounts, LXC `5.0.3` startup,
  APEX and HAL services. Android #1378 `cgroups.json` requests v1 blkio,
  cpu, cpuset and optional memory, plus v2 freezer. Its `task_profiles.json`
  uses `cgroup.freeze`. The schedtune probe in `mount-android-partitions`
  does not run with the build-5 `CONFIG_SCHED_TUNE` setting (disabled).
* Test LightDM login, Lomiri, app launch and per-user scopes. `user@.service`
  requests `Delegate=pids memory cpu` and `DelegateSubgroup=init.scope`.
  The delegation available to an unprivileged user can change under hybrid.
* Verify strict snap confinement, actual device access restrictions, both
  print services and printing. Recheck suspend, wakeups and Waydroid if
  installed. An empty failed-unit list alone is insufficient.
