"""Optional ARM64 repowerd inside run-case.sh's isolated UPower test."""

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import time

import dbus
import dbus.service
from gi.repository import GLib


service = "com.lomiri.Repowerd"
calls = Path("/tmp/repowerd-requests")
shutdown = Path("/tmp/shutdown-argv")
log = Path("/tmp/repowerd.log")
mode = os.environ["S10E_REPOWERD"]
failed_get = {"get-error": "GDBus.Error:org.freedesktop.DBus.Error.Failed: mock OnBattery failure",
              "get-timeout": "Timeout was reached"}
poweroff_cases = ("immediate", "later", "replug", "denied", "inactive", *failed_get,
                  "attach-battery-first", "detach-line-first", "detach-battery-first")
compatible = mode not in ("empty", "unavailable", "tty")
seat = "/org/freedesktop/login1/seat/seat0"
session = "/org/freedesktop/login1/session/c1"
query = "UPowerPowerSourceAndLid: DEBUG: is_using_battery_power() => "
source_change = "DefaultStateMachine[c1]: DEBUG: handle_power_source_change\n"
up = "org.freedesktop.UPower"
root = "/org/freedesktop/UPower"
display = root + "/devices/DisplayDevice"
props = "org.freedesktop.DBus.Properties"
trace = Path("/tmp/on-battery")
armed = Path("/tmp/armed")
warning = "UPowerPowerSourceAndLid: WARNING: is_using_battery_power() failed, assuming true, more info: "
delays = {"get-fast": 100, "get-timeout": 2500}


class Mirror(dbus.service.Object):
    """Forward real UPower properties and signals to the private repowerd bus."""

    def __init__(self, owner, backend, path, pid):
        super().__init__(owner, path)
        self.pid = pid
        self.backend = backend.get_object(up, path, introspect=False, follow_name_owner_changes=True)
        self.backend.connect_to_signal("PropertiesChanged", self.PropertiesChanged, dbus_interface=props)

    @dbus.service.signal(props, signature="sa{sv}as")
    def PropertiesChanged(self, interface, changed, invalidated):
        pass

    @dbus.service.method(up, in_signature="", out_signature="o")
    def GetDisplayDevice(self):
        return self.backend.GetDisplayDevice(dbus_interface=up, timeout=2)

    @dbus.service.method(props, in_signature="s", out_signature="a{sv}")
    def GetAll(self, interface):
        return self.backend.GetAll(interface, dbus_interface=props, timeout=2)

    @dbus.service.method(props, in_signature="ss", out_signature="v", async_callbacks=("reply", "error"),
                         sender_keyword="sender")
    def Get(self, interface, name, reply, error, sender):
        received = time.monotonic()
        value = self.backend.Get(interface, name, dbus_interface=props, timeout=2)
        if (interface, name) != (up, "OnBattery") or not armed.exists():
            return reply(value)
        assert self.pid(self.connection, sender) == self.pid(self.connection, self.connection.get_name_owner(service))
        assert self.backend.object_path == root and isinstance(value, dbus.Boolean) and not value

        def record(event, timestamp):
            with trace.open("a") as out:
                print(event, timestamp, file=out)

        def respond():
            if mode == "get-error":
                error(dbus.exceptions.DBusException("mock OnBattery failure", name="org.freedesktop.DBus.Error.Failed"))
                record("error", time.monotonic())
            else:
                reply(value)
                record("false", time.monotonic())
            return GLib.SOURCE_REMOVE

        record("get", received)
        # Keep login1 and UPower responsive even after the client's own timeout.
        if mode in delays:
            GLib.timeout_add(delays[mode], respond)
        else:
            respond()


def bridge(backend, client, pid):
    owner = dbus.service.BusName(up, client, do_not_queue=True)
    return [Mirror(owner, backend, path, pid) for path in (root, display)]


def check_get(start):
    wait_for(lambda: trace.exists() and len(trace.read_text().splitlines()) >= 2)
    event, received, result, sent = trace.read_text().split()
    received, sent = float(received), float(sent)
    assert event == "get" and result == ("error" if mode == "get-error" else "false")
    assert start <= received <= sent
    elapsed = sent - received
    assert delays.get(mode, 0) / 1000 - 0.01 <= elapsed < (4 if mode == "get-timeout" else 1), elapsed
    detail = ""
    if mode in failed_get:
        wait_for(lambda: calls.exists() and calls.read_text().endswith("\n"))
        request = float(calls.read_text().split()[1])
        if mode == "get-timeout":
            assert received + 0.9 <= request < sent, (received, request, sent)
        else:
            assert received <= request < received + 1
        detail = f", PowerOff after {request - received:.3f}s"
    print(f"{mode}: Get(OnBattery=false) -> {result} after {elapsed:.3f}s{detail}")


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


def wait_request(start):
    wait_for(lambda: calls.exists() and calls.read_text().endswith("\n"))
    assert 0 < float(calls.read_text().split()[1]) - start < 3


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
            if mode in failed_get and percent == 2:
                _, found, tail = following.partition(warning + failed_get[mode] + "\n")
                if not found or "Battery energy percentage is at critical level 2.0%" not in tail:
                    return False
                assert query not in following
                return True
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
    if mode.startswith("get-"):
        assert text.count(warning) == int(mode in failed_get)
        assert len(trace.read_text().splitlines()) == 2
    if mode.startswith(("attach-", "detach-")):
        assert warning not in text
    critical = mode not in ("threshold", "stale", "late", "cold", "resume", "get-ok", "get-fast", "attach-line-first")
    message = "Battery energy percentage is at critical level"
    assert text.count(message) == int(critical)
    if critical:
        level = 1 if mode in ("later", "detach-battery-first") else 2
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
        print(mode, trace.read_text() if trace.exists() else "", log.read_text(errors="replace")[-1800:], file=sys.stderr)
        raise
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
