"""Optional ARM64 repowerd inside run-case.sh's isolated UPower test."""

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import time

import dbus
import dbus.service


service = "com.lomiri.Repowerd"
calls = Path("/tmp/repowerd-requests")
shutdown = Path("/tmp/shutdown-argv")
log = Path("/tmp/repowerd.log")
mode = os.environ["S10E_REPOWERD"]
session = "/org/freedesktop/login1/session/c1"


class SessionInfo(dbus.service.Object):
    @dbus.service.method("org.freedesktop.DBus.Properties", in_signature="ss", out_signature="v")
    def Get(self, interface, name):
        if name == "ActiveSession":
            return dbus.Struct(("c1", dbus.ObjectPath(session)), signature="so")
        if name == "Type":
            return dbus.String("wayland")
        raise ValueError(name)


def sender_is_repowerd(bus, sender):
    # Each process can open more than one connection to this private bus.
    ipc = bus.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus", introspect=False)

    def pid(name):
        return ipc.GetConnectionUnixProcessID(name, dbus_interface="org.freedesktop.DBus", timeout=2)

    return pid(sender) == pid(bus.get_name_owner(service))


def wait_for(predicate, proc=None):
    deadline = time.monotonic() + 6
    while not predicate():
        assert (proc is None or proc.poll() is None) and time.monotonic() < deadline, mode
        time.sleep(0.04)


def observe(percent, using_battery=None, *, charging=False, after=0):
    """Wait for repowerd itself, not just UPower's D-Bus properties."""
    state = "charging" if charging else "discharging"
    change = ("change_device(/org/freedesktop/UPower/devices/DisplayDevice), "
              f"type=battery, is_present=1, state={state}, percentage={percent}.00,")

    def received():
        text = log.read_text(errors="replace")[after:]
        _, found, following = text.partition(change)
        if not found or using_battery is None:
            return bool(found)
        _, queried, value = following.partition("is_using_battery_power() => ")
        if not queried or "\n" not in value:
            return False
        assert value.splitlines()[0] == str(using_battery).lower(), (mode, percent, value[:10])
        return True

    wait_for(received)
    return len(log.read_text(errors="replace"))


def check_requests():
    text = log.read_text(errors="replace")
    assert "DefaultStateMachineOptions: DEBUG: DeviceName: beyond0\n" in text
    initial = 2 if mode == "threshold" else 3
    assert ("add_display_device(/org/freedesktop/UPower/devices/DisplayDevice), "
            f"type=battery, is_present=1, state=charging, percentage={initial}.00,") in text
    if mode == "libsuspend":
        assert shutdown.read_text().splitlines() == ["-P now"]
        assert "LibsuspendSystemPowerControl" in text
    else:
        assert not shutdown.exists()
    if mode in ("immediate", "later", "replug", "denied"):
        interactive, timestamp = calls.read_text().split()
        assert interactive == "False" and float(timestamp) > 0
        level = 1 if mode == "later" else 2
        assert f"Battery energy percentage is at critical level {level}.0%" in text
        assert ("AccessDenied" in text) == (mode == "denied")
    else:
        assert not calls.exists()
    if mode in ("threshold", "stale", "late"):
        assert "Battery energy percentage is at critical level" not in text
    result = "shutdown -P now" if shutdown.exists() else "PowerOff(false)" if calls.exists() else "no request"
    sys.stdout.write(f"repowerd {mode}: {result}\n")


@contextmanager
def run(bus, address):
    if (not address.startswith("unix:path=/tmp/") or not bus.name_has_owner("org.freedesktop.login1")
            or any(Path(p).exists() for p in ("/dev/binder", "/dev/hwbinder", "/dev/vndbinder",
                                               "/run/systemd/private", "/run/dbus/system_bus_socket",
                                               "/usr/sbin/shutdown", "/sbin/shutdown", "/usr/bin/shutdown"))
            or "CapEff:\t0000000000000000" not in Path("/proc/self/status").read_text()):
        sys.exit("Missing private login1, device isolation or capability restrictions")
    lib = "/ut/usr/lib/aarch64-linux-gnu"
    # No UMockdev preload in the emulator. Only a failing stub is in PATH.
    env = {"DBUS_SYSTEM_BUS_ADDRESS": address, "DBUS_SESSION_BUS_ADDRESS": address,
           "REPOWERD_DEVICE_CONFIG_DIR": "/ut/usr/share/repowerd/device-configs",
           "REPOWERD_LOG": "console", "REPOWERD_LOG_LEVEL": "debug", "DEVICEINFO_DEVICE_NAME": "beyond0",
           "HYBRIS_LINKER_DIR": lib + "/libhybris/linker", "HYBRIS_ANDROID_SDK_VERSION": "32",
           "PATH": "/tmp/mockbin", "HOME": "/tmp", "LC_ALL": "C.UTF-8"}
    if mode == "libsuspend":
        env["REPOWERD_MOCKSUSPEND"] = "1"
    dummy = Path("/tmp/mockbin/shutdown")
    dummy.parent.mkdir()
    dummy.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> /tmp/shutdown-argv\nexit 1\n')
    dummy.chmod(0o755)
    # Use the sandbox's empty sysfs without UMockdev redirection.
    subprocess.run(["/bin/sh", "-ec", """
        test "$(/usr/bin/stat -f -c %T /sys)" = tmpfs
        cd /sys
        /usr/bin/mkdir -p class/backlight/panel
        cd class/backlight/panel
        echo platform > type
        echo 1023 > max_brightness
        echo 200 > brightness
    """], env=env, check=True, timeout=3)
    cmd = ["/qemu", "-L", "/ut", lib + "/ld-linux-aarch64.so.1",
           "--library-path", lib, "/ut/usr/sbin/repowerd"]
    with log.open("wb") as stream:
        proc = subprocess.Popen(cmd, env=env, stdout=stream, stderr=subprocess.STDOUT)
    try:
        wait_for(lambda: bus.name_has_owner(service) and
                 "DefaultStateMachine[c1]: DEBUG: start" in log.read_text(errors="replace"), proc)
        yield
        assert proc.poll() is None
        check_requests()
    except Exception:
        print(mode, log.read_text(errors="replace")[-1800:], file=sys.stderr)
        raise
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
