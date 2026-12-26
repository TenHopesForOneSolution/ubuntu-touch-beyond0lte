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
poweroff_cases = ("immediate", "later", "replug", "denied", "inactive")
compatible = mode not in ("empty", "unavailable", "tty")
seat = "/org/freedesktop/login1/seat/seat0"
session = "/org/freedesktop/login1/session/c1"
query = "UPowerPowerSourceAndLid: DEBUG: is_using_battery_power() => "
source_change = "DefaultStateMachine[c1]: DEBUG: handle_power_source_change\n"


class SessionInfo(dbus.service.Object):
    def __init__(self, owner, path):
        super().__init__(owner, path)
        self.path = path
        self.empty = mode == "empty"

    @dbus.service.signal("org.freedesktop.DBus.Properties", signature="sa{sv}as")
    def PropertiesChanged(self, interface, changed, invalidated):
        pass

    @dbus.service.method("test.Session", in_signature="", out_signature="")
    def Deactivate(self):
        assert self.path == seat and mode in ("inactive", "removed")
        self.empty = True
        interface = "org.freedesktop.login1.Seat"
        self.PropertiesChanged(interface, {"ActiveSession": self.Get(interface, "ActiveSession")}, [])

    @dbus.service.method("org.freedesktop.DBus.Properties", in_signature="ss", out_signature="v")
    def Get(self, interface, name):
        if self.path == seat and interface == "org.freedesktop.login1.Seat" and name == "ActiveSession":
            if mode == "unavailable":
                raise dbus.exceptions.DBusException("mock missing ActiveSession",
                                                    name="org.freedesktop.DBus.Error.UnknownProperty")
            if self.empty:
                Path("/tmp/empty-seat").touch()
                return dbus.Struct(("", dbus.ObjectPath("/")), signature="so")
            return dbus.Struct(("c1", dbus.ObjectPath(session)), signature="so")
        if self.path == session and interface == "org.freedesktop.login1.Session" and name == "Type":
            return dbus.String("tty" if mode == "tty" else "wayland")
        raise dbus.exceptions.DBusException("mock unknown property", name="org.freedesktop.DBus.Error.UnknownProperty")


def wait_for(predicate, proc=None):
    deadline = time.monotonic() + 6
    while not predicate():
        assert (proc is None or proc.poll() is None) and time.monotonic() < deadline, mode
        time.sleep(0.04)


def ready(bus):
    text = log.read_text(errors="replace")
    if not bus.name_has_owner(service) or "add_display_device(" not in text:
        return False
    if mode == "empty":
        return Path("/tmp/empty-seat").exists()
    if mode == "unavailable":
        return "failed to get ActiveSession" in text and "UnknownProperty" in text
    if mode == "tty":
        return "track_session(c1), type=tty" in text and "activate_session(c1)" in text
    # Finish start()'s OnBattery read before injecting any changes.
    following = text.partition("DefaultStateMachine[c1]: DEBUG: start\n")[2]
    return "\n" in following.partition(query)[2]


def deactivate(bus):
    # A phone can keep the Wayland state machine after seat deactivation.
    # SessionRemoved is a separate signal with a different effect.
    def mock(path):
        return bus.get_object("org.freedesktop.login1", path, introspect=False)

    mock(seat).Deactivate(dbus_interface="test.Session", timeout=2)
    wait_for(lambda: "deactivate_session()" in log.read_text(errors="replace"))
    if mode == "removed":
        mock("/org/freedesktop/login1").Remove(dbus_interface="test.Session", timeout=2)
        wait_for(lambda: "DefaultStateMachine[c1]: DEBUG: pause" in log.read_text(errors="replace"))
        assert "remove_session(c1)" in log.read_text(errors="replace")


def observe(percent, using_battery=None, *, state_change=False, charging=False, after=0):
    """Wait for repowerd itself, not just UPower's D-Bus properties."""
    state = "charging" if charging else "discharging"
    change = ("change_device(/org/freedesktop/UPower/devices/DisplayDevice), "
              f"type=battery, is_present=1, state={state}, percentage={percent}.00,")

    def received():
        text = log.read_text(errors="replace")[after:]
        _, found, following = text.partition(change)
        if not found:
            return False
        # ConsoleLog has no caller IDs. Serialize the fixture's transitions:
        # state-only changes read OnBattery in the session handler (if any),
        # which may overlap duplicate device notifications. Finish that read
        # before lowering the percentage, even at threshold's initial 2%.
        if state_change and compatible:
            following = following.partition(source_change)[2]
        elif using_battery is None:
            return True
        else:
            # A percentage drop to <= 2% reads synchronously in change_device.
            # Never borrow a result from a later device or session handler.
            following = following.partition("UPowerPowerSourceAndLid: DEBUG: change_device(")[0]
            following = following.partition(source_change)[0]
        value = following.partition(query)[2]
        if "\n" not in value:
            return False
        result = value.splitlines()[0]
        assert result in ("true", "false"), (mode, percent, result)
        if using_battery is not None:
            assert result == str(using_battery).lower(), (mode, percent, result)
        return True

    wait_for(received)
    return len(log.read_text(errors="replace"))


def check_requests():
    text = log.read_text(errors="replace")
    assert "AndroidDeviceQuirks: DEBUG: DeviceName: beyond0\n" in text
    assert "Quirk: ignore_session_deactivation=true" in text
    assert ("DefaultStateMachineOptions: DEBUG: DeviceName: beyond0\n" in text) == compatible
    assert ("DefaultStateMachine[c1]: DEBUG: start" in text) == compatible
    initial = 2 if mode in ("threshold", "cold") else 3
    state = "discharging" if mode == "cold" else "charging"
    assert ("add_display_device(/org/freedesktop/UPower/devices/DisplayDevice), "
            f"type=battery, is_present=1, state={state}, percentage={initial}.00,") in text
    if mode == "libsuspend":
        assert shutdown.read_text().splitlines() == ["-P now"]
        assert "LibsuspendSystemPowerControl" in text
    else:
        assert not shutdown.exists()
    if mode in poweroff_cases:
        interactive, timestamp = calls.read_text().split()
        assert interactive == "False" and float(timestamp) > 0
        assert ("AccessDenied" in text) == (mode == "denied")
    else:
        assert not calls.exists()
    critical = mode not in ("threshold", "stale", "late", "cold", "resume")
    message = "Battery energy percentage is at critical level"
    assert text.count(message) == int(critical)
    if critical:
        level = 1 if mode == "later" else 2
        assert f"UPowerPowerSourceAndLid: INFO: {message} {level}.0%" in text
    assert ("handle_power_source_critical" in text) == (mode in poweroff_cases or mode == "libsuspend")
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
        wait_for(lambda: ready(bus), proc)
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
