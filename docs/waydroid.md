# Waydroid on Galaxy S10e (beyond0lte)

Ubuntu Touch 24.04 build 4 includes Waydroid 1.6.3 and LXC, but not the
Android images. Connect to Wi-Fi (about 1 GB for Vanilla) and choose **one**
initialization method:

- **Terminal on the phone or interactive `adb shell`:** run `sudo waydroid init`.
  This build requires root for initialization. Wait for both images to be
  verified and extracted.
- **GUI:** open [Waydroid Helper](https://open-store.io/app/waydroidhelper.aaronhafer/)
  (optional third-party app from OpenStore). Select **Install Waydroid**, leave
  **GAPPS** off for Vanilla, tap **Start** and authenticate if prompted. Keep
  Helper open until **Installation complete!** The built-in `waydroid init --client`
  needs GTK 3 introspection, which is absent on build 4.

Refresh the Lomiri app drawer by pulling down, then tap **Waydroid**.
The launcher is hidden until initialization. Alternatively, run
`waydroid show-full-ui` in the phone's Terminal **without sudo**. Allow several
minutes for first boot. Check `waydroid status` for a running session and
container plus an IP address. Use `waydroid log` for diagnostics and
`waydroid session stop` to stop Android.

## Build 4 checks (2026-12-19)

- The phone reached the [arm64 Vanilla OTA](https://ota.waydro.id/system/lineage/waydroid_arm64/VANILLA.json)
  and [Halium 12 vendor OTA](https://ota.waydro.id/vendor/waydroid_arm64/HALIUM_12.json)
  and received ZIP headers from both download URLs. `beyond0.json` returning
  404 is expected: VNDK 31 selects the Halium 12 fallback. Its current
  LineageOS 20 vendor archive is named `HALIUM_13`; keep the default channels.
- No initialization blocker found for Linux 4.14.356 arm64. AArch32 compatibility,
  separate `anbox-*` Binder nodes, ashmem, loop, OverlayFS, veth, bridge and
  IPv4 NAT are present. Waydroid creates `waydroid0` at startup.
   Full downloads, initialization and Android boot were not tested.

## Binder check on kernel build-5

The optional `/dev/binderfs` mount reported by LXC is absent on this kernel.
Waydroid 1.6.3 on Halium checks for separate device nodes instead. Inspect
them without starting Android or changing permissions:

```sh
getprop ro.vndk.version
ls -l /dev/{binder,hwbinder,vndbinder} /dev/anbox-{binder,hwbinder,vndbinder}
```

On `ut-24.04-10.1`, VNDK was 31. The three host devices were `10:97`,
`10:96`, `10:95` and their `anbox-` counterparts were `10:94`, `10:93`,
`10:92`. The numbers may change; verify six distinct character devices.
The images were still absent, so container startup remains untested.
