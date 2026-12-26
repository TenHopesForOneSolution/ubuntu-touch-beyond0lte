"""UPower 1.90.3 integration test. Start only via run-case.sh."""

from contextlib import nullcontext
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import dbus
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
import gi

gi.require_version("UMockdev", "1.0")
from gi.repository import GLib, UMockdev


address = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
mounts = {line.split()[4]: line.partition(" - ")[2].split()[0]
          for line in Path("/proc/self/mountinfo").read_text().splitlines()}
if (__file__ != "/case.py" or not address.startswith("unix:path=/tmp/")
        or any(mounts.get(p) != "tmpfs" for p in ("/sys", "/run", "/tmp", "/dev"))
        or any(p.startswith(("/sys/", "/run/")) for p in mounts)
        or "CapBnd:\t0000000000000000" not in Path("/proc/self/status").read_text()
        or Path("/run/dbus/system_bus_socket").exists() or any(Path("/sys").iterdir())):
    sys.exit("Requires run-case.sh with an empty /sys and private D-Bus")
os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = address
DBusGMainLoop(set_as_default=True)
bus = dbus.SessionBus()
login = "org.freedesktop.login1"
manager = login + ".Manager"
up = "org.freedesktop.UPower"
root = "/org/freedesktop/UPower"
props = "org.freedesktop.DBus.Properties"
requests = Path("/tmp/requests")
actions = Path("/tmp/critical-locks")
unexpected = Path("/tmp/unexpected-request")
mode = os.environ.get("S10E_REPOWERD")
if mode:
    sys.path.insert(0, "/fixture")
    import repower_test


def pid(bus, name):
    ipc = bus.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus", introspect=False)
    return ipc.GetConnectionUnixProcessID(name, dbus_interface="org.freedesktop.DBus", timeout=2)


def request_log(sender, connection):
    # A daemon may use a connection other than the one owning its name.
    origin = pid(connection, sender)
    if connection is bus and origin == pid(bus, bus.get_name_owner(up)):
        return requests
    if mode and origin == pid(connection, connection.get_name_owner(repower_test.service)):
        return repower_test.calls
    raise AssertionError(f"Unexpected sender PID: {origin}")


class Login(dbus.service.Object):
    @dbus.service.signal(manager, signature="b")
    def PrepareForSleep(self, entering):
        pass

    @dbus.service.method("test.Session", in_signature="b", out_signature="")
    def SignalSleep(self, entering):
        # A D-Bus notification only; no sleep operation exists on this mock.
        self.PrepareForSleep(entering)

    @dbus.service.signal(manager, signature="so")
    def SessionRemoved(self, session_id, path):
        pass

    @dbus.service.method("test.Session", in_signature="", out_signature="")
    def Remove(self):
        assert mode == "removed"
        session.remove_from_connection()
        self.SessionRemoved("c1", dbus.ObjectPath(repower_test.session))

    @dbus.service.method(manager, in_signature="ssss", out_signature="h")
    def Inhibit(self, what, who, why, mode):
        if what == "sleep" and who == "UPower" and mode == "delay":
            with Path("/tmp/delay-locks").open("a") as out:
                print(time.monotonic(), file=out)
        if (what, who, why, mode) == ("sleep", "UPower", "Execute critical action", "block"):
            # UPower 1.90.3 arms its timer immediately after this sync call.
            with actions.open("a") as out:
                print(time.monotonic(), file=out)
        with open("/dev/null", "rb") as fd:
            return dbus.types.UnixFd(fd.fileno())

    @dbus.service.method(manager, in_signature="", out_signature="s")
    def CanHybridSleep(self):
        return "na"

    @dbus.service.method(manager, in_signature="", out_signature="s")
    def CanHibernate(self):
        return "na"

    @dbus.service.method(props, in_signature="ss", out_signature="v")
    def Get(self, interface, name):
        assert interface == manager and name == "BlockInhibited"
        return dbus.String("")

    @dbus.service.method(manager, in_signature="b", out_signature="", sender_keyword="sender",
                         connection_keyword="connection")
    def PowerOff(self, interactive, sender, connection):
        received = time.monotonic()
        try:
            with request_log(sender, connection).open("a") as out:
                print(bool(interactive), received, file=out)
        except Exception as error:
            # dbus-python turns exceptions into replies. A negative test
            # must fail even when the caller ignores the D-Bus error.
            unexpected.write_text(type(error).__name__)
            raise
        if mode == "denied":
            raise dbus.exceptions.DBusException("simulated failure", name="org.freedesktop.DBus.Error.AccessDenied")


client_address = os.environ.get("REPOWERD_BUS", address)
client = bus
if client_address != address:
    assert client_address.startswith("unix:path=/tmp/")
    client = dbus.bus.BusConnection(client_address)


if sys.argv[1:] == ["login1"]:
    backend_name = dbus.service.BusName(login, bus, do_not_queue=True)
    instance = Login(backend_name, "/org/freedesktop/login1")
    name = backend_name
    if client is not bus:
        name = dbus.service.BusName(login, client, do_not_queue=True)
        client_login = Login(name, "/org/freedesktop/login1")
        proxy = repower_test.bridge(bus, client, pid)
    if mode:
        seat = repower_test.SessionInfo(name, repower_test.seat)
        if mode not in ("empty", "unavailable"):
            session = repower_test.SessionInfo(name, repower_test.session)
    print(bus.get_unique_name())
    GLib.MainLoop().run()
    sys.exit(0)

scenario, supply = sys.argv[1:]
inputs = {"usb": "USB", "ac": "Mains", "wireless": "Wireless"}
short_disconnect = scenario in ("short", "short-stale")
startup = {"cold2": 2, "cold1": 1, "cold0": 0, "residual": 0, "late-input": 2,
           "empty-unknown": 0, "empty-pending": 0}
mixed_same_level = ("replug-mixed", "unplug-mixed")
cases = ("normal", "stale", "stable", "order", "edge", "mixed", "lost", "zero", "replug", "late-status", *mixed_same_level,
         "replug-lost", "replug-status", "replug-late", "resume", "resume-only", "no-resume",
         "residual-stale", *startup)
assert supply in inputs and (scenario in cases or (short_disconnect and supply == "usb"))
assert not bus.name_has_owner(login) and not bus.name_has_owner(up)
conf = Path("/etc/UPower/UPower.conf").read_bytes()
assert hashlib.sha256(conf).hexdigest() == "92567aaaac69f9eee445600b1488f18f25614ca2062fb8df41294c67cf2329e8"
assert subprocess.check_output(["udevadm", "--version"]).strip() == b"255"


def forward(*expected, drop=False, stage_threshold=False):
    # UMockdev intercepts udev db opens but not atomic renames. Run udevadm
    # on a copy in the sandbox's /sys, then replay its ATTR writes as events.
    env = dict(os.environ, SYSTEMD_LOG_COLOR="0", SYSTEMD_LOG_LEVEL="debug")
    del env["LD_PRELOAD"]
    env.pop("UMOCKDEV_DIR", None)
    subprocess.run(["cp", "-a", mock_dir + "/sys/.", "/sys/"], env=env, check=True, timeout=4)
    if stage_threshold:
        # Give udev the threshold reading in its private copy. UPower can
        # re-read the battery on LinePower.Online before its battery event;
        # keep its own reading at 3% until the new input is observable.
        assert scenario == "order" and battery.startswith("/sys/devices/") and mounts["/sys"] == "tmpfs"
        level = Path("/tmp/threshold-capacity")
        level.write_text("2\n")
        subprocess.run(["cp", level, battery + "/capacity"], env=env, check=True, timeout=4)
    test = subprocess.run(["udevadm", "test", "--action=change", "-N", "never", battery],
                          env=env, text=True, capture_output=True, check=True, timeout=4)
    assert "Failed to update database" not in test.stderr
    assert "Failed to write ATTR" not in test.stderr, test.stderr[-1600:]
    seen = re.findall(r"ATTR '[^']*/(\w+)/uevent' writing 'change'", test.stderr)
    assert sorted(seen) == sorted(expected), (seen, expected, test.stderr[-900:])
    if not drop:
        for item in seen:
            # Build-5 adds SYNTH_UUID=0 to a bare sysfs "change" write.
            # UMockdev sources event properties from this temporary file.
            event = Path(mock_dir) / lines[item].lstrip("/") / "uevent"
            original = event.read_bytes()
            try:
                bed.set_property(lines[item], "SYNTH_UUID", "0")
                assert b"SYNTH_UUID=0" in event.read_bytes().splitlines()
                bed.uevent(lines[item], "change")
            finally:
                event.write_bytes(original)


def line_updated(item):
    line = bus.get_object(up, root + "/devices/line_power_" + item, introspect=False)
    return int(line.Get(up + ".Device", "UpdateTime", dbus_interface=props, timeout=2))


def sync_inputs(*, drop=False):
    # UMockdev queues a change; UPower reads the current sysfs value later.
    # The initial relay must have been consumed before we change any input,
    # particularly when the test then deliberately drops the unplug event.
    before = {item: line_updated(item) for item in inputs}
    assert min(before.values()) > 0
    # UPower 1.90.3 updates this whole-second field even for an unchanged input.
    time.sleep(max(0, min(1.1, max(before.values()) + 1.01 - time.time())))
    forward(*inputs, drop=drop)
    if drop:
        return before
    end = time.monotonic() + 4
    for item, stamp in before.items():
        while line_updated(item) <= stamp:
            assert daemon.poll() is None and time.monotonic() < end, (scenario, item, stamp)
            time.sleep(0.02)
    return before


def expect(online, percent, state, warning):
    def obj(path):
        return bus.get_object(up, root + path, introspect=False)

    target = online, percent, state, warning, state == 2 and not online
    end = time.monotonic() + 4
    while True:
        d = obj("/devices/DisplayDevice").GetAll(up + ".Device", dbus_interface=props, timeout=2)
        path = "/devices/line_power_" + supply
        if root + path in obj("").EnumerateDevices(dbus_interface=up, timeout=2):
            line = bool(obj(path).Get(up + ".Device", "Online", dbus_interface=props, timeout=2))
        else:
            line = None
        on_battery = obj("").Get(up, "OnBattery", dbus_interface=props, timeout=2)
        values = (line, round(float(d["Percentage"]), 6), int(d["State"]),
                  int(d["WarningLevel"]), bool(on_battery))
        if values == target:
            return
        assert time.monotonic() < end, (scenario, supply, values, target)
        time.sleep(0.05)


def short_usb_cycles():
    # Boot 9665fd37: physical USB detaches at 54% and 55% lasted about
    # 1.5 and 3.3 seconds. The battery history changed but USB UpdateTime
    # stayed at coldplug. Test both sides of the rule above the low threshold.
    stale = scenario == "short-stale"
    expect(True, 54, 1, 1)
    if not stale:
        sync_inputs()
    stamp = line_updated("usb")
    assert stamp > 0
    durations = []
    for level, duration in ((54, 1.5), (55, 3.3)):
        bed.set_attribute(battery, "capacity", str(level))
        bed.set_attribute(battery, "charge_now", str(level * 30000))
        bed.uevent(battery, "change")
        expect(True, level, 1, 1)
        # UpdateTime records whole seconds. Cross a boundary before each edge.
        time.sleep(1.1)
        for online in (False, True):
            if online:
                time.sleep(max(0, disconnected + duration - time.monotonic()))
            bed.set_attribute(lines["usb"], "online", "1" if online else "0")
            if online:
                durations.append(round(time.monotonic() - disconnected, 3))
            else:
                disconnected = time.monotonic()
            bed.set_attribute(battery, "status", "Charging" if online else "Discharging")
            bed.uevent(battery, "change")
            if not stale:
                forward("usb")
            expect(stale or online, level, 1 if online else 2, 1)
            new = line_updated("usb")
            assert (new == stamp if stale else new > stamp), (level, online, stamp, new)
            stamp = new
    assert not requests.exists()
    result = "unchanged" if stale else "advanced on all four edges"
    sys.stdout.write(f"{scenario} USB UpdateTime {result}, offline seconds: {durations}\n")


def lower_to_one():
    bed.set_attribute(battery, "capacity", "1")
    bed.set_attribute(battery, "charge_now", "30000")
    bed.uevent(battery, "change")
    forward(*inputs)
    expect(False, 1, 2, 5)
    repower_test.observe(1, True)


def cold_start():
    # No post-start change event. A newly enumerated line can still
    # arrive after the initial battery and cancel the action.
    if scenario == "late-input":
        expect(None, 2, 2, 5)
        lines[supply] = bed.add_device("power_supply", supply, None,
                                       ["type", inputs[supply], "online", "1"], [])
        expect(True, 2, 2, 1)
        return check_timer(True, 2, launched)
    if scenario == "residual":
        # S10e maps charge_counter to charge_now. With capacity=0 the
        # DisplayDevice uses remaining charge divided by charge_full.
        expect(False, 3, 2, 4)
        check_timer(False, 3, launched, warning=4)
        bed.set_attribute(battery, "charge_now", "30910")
        start = time.monotonic()
        bed.uevent(battery, "change")
        expect(False, 1.1, 2, 5)
        return check_timer(False, 1.1, start)
    if scenario in ("empty-unknown", "empty-pending"):
        # With 0.5% inferred from the charge counter, both statuses can
        # cancel an armed action even without a change to any power input.
        expect(False, 0.5, 2, 5)
        sync_inputs()
        unknown = scenario == "empty-unknown"
        bed.set_attribute(battery, "status", "Unknown" if unknown else "Not charging")
        bed.uevent(battery, "change")
        forward()
        state = 3 if unknown else 5
        expect(False, 0.5, state, 1)
        check_timer(False, 0.5, launched, state=state, warning=1)
        start = time.monotonic()
        bed.set_attribute(battery, "status", "Discharging")
        bed.uevent(battery, "change")
        forward(*(() if unknown else inputs))
        expect(False, 0.5, 2, 5)
        return check_timer(False, 0.5, start, previous=1)
    expect(False, level, 2, 5)
    return check_timer(False, level, launched)


def residual_stale():
    # Lose the final relay at capacity=0. Changes to residual charge alone
    # can cross the UPower action threshold without another udev refresh.
    expect(True, 3, 1, 1)
    sync_inputs()
    bed.set_attribute(lines[supply], "online", "0")
    bed.set_attribute(battery, "status", "Discharging")
    bed.set_attribute(battery, "capacity", "0")
    before = sync_inputs(drop=True)
    for charge, percent in ((84300, 3), (30910, 1.1), (0, 0)):
        bed.set_attribute(battery, "charge_now", str(charge))
        bed.uevent(battery, "change")
        forward()
        expect(True, percent, 2, 1)
    check_timer(True, 0, launched)
    assert all(line_updated(key) == stamp for key, stamp in before.items())
    start = time.monotonic()
    bed.uevent(lines[supply], "change")
    expect(False, 0, 2, 5)
    return check_timer(False, 0, start)


def missed_unplug():
    # Keep the same stale input and low reading. Vary only the login1
    # notifications; no synthetic or native line event is delivered.
    expect(True, 3, 1, 1)
    sync_inputs()
    bed.set_attribute(lines[supply], "online", "0")
    bed.set_attribute(battery, "status", "Discharging")
    bed.set_attribute(battery, "capacity", "2")
    bed.set_attribute(battery, "charge_now", "60000")
    before = sync_inputs(drop=True)
    bed.uevent(battery, "change")
    expect(True, 2, 2, 1)
    forward()
    if mode:
        repower_test.observe(2, False)
    locks = Path("/tmp/delay-locks")
    assert len(locks.read_text().splitlines()) == 1
    start = time.monotonic()
    if scenario != "no-resume":
        target = bus.get_object(login, "/org/freedesktop/login1", introspect=False)
        for value in ((True, False) if scenario == "resume" else (False,)):
            target.SignalSleep(value, dbus_interface="test.Session", timeout=2)
        expect(False, 2, 2, 5)
        assert len(locks.read_text().splitlines()) == (2 if scenario == "resume" else 1)
        assert all(line_updated(key) > stamp for key, stamp in before.items())
        return check_timer(False, 2, start)
    check_timer(True, 2, start)
    assert all(line_updated(key) == stamp for key, stamp in before.items())


def opposite_edges():
    # A native line event does not update the battery's udev record.
    # Return to the recorded value before the next battery event. There
    # is no percentage or status transition to force another relay.
    replug = scenario == "replug-mixed"
    expect(True, 2, 1, 1)
    sync_inputs()
    if not replug:
        bed.set_attribute(lines[supply], "online", "0")
    bed.set_attribute(battery, "status", "Discharging")
    start = time.monotonic()
    bed.uevent(battery, "change")
    sync_inputs()
    expect(replug, 2, 2, 1 if replug else 5)
    bed.set_attribute(lines[supply], "online", "0" if replug else "1")
    bed.uevent(lines[supply], "change")
    expect(not replug, 2, 2, 5 if replug else 1)
    stamp = line_updated(supply)
    bed.set_attribute(lines[supply], "online", "1" if replug else "0")
    bed.uevent(battery, "change")
    forward()
    check_timer(not replug, 2, start)
    assert line_updated(supply) == stamp
    if not replug:
        start = time.monotonic()
        bed.set_attribute(battery, "capacity", "1")
        bed.set_attribute(battery, "charge_now", "30000")
        bed.uevent(battery, "change")
        forward(*inputs)
        expect(False, 1, 2, 5)
        check_timer(False, 1, start, previous=1)


def threshold_order():
    """Lose one USB edge at 3%, then order the observations at 2%."""
    assert mode in ("attach-line-first", "attach-battery-first", "detach-line-first", "detach-battery-first")
    assert supply == "usb" and client is bus
    attach = mode.startswith("attach-")
    line_first = mode.endswith("-line-first")
    expect(True, 3, 1, 1)
    sync_inputs()
    if attach:
        bed.set_attribute(lines[supply], "online", "0")
        forward(supply)
        expect(False, 3, 1, 1)
    bed.set_attribute(battery, "status", "Discharging")
    bed.uevent(battery, "change")
    forward()
    expect(not attach, 3, 2, 4 if attach else 1)
    before = repower_test.observe(3, attach, state_change=True)

    # No line event here. Both orderings begin with the same stale UPower
    # value, and exactly one relay (USB, AC and wireless) at the threshold.
    bed.set_attribute(lines[supply], "online", str(int(attach)))
    expect(not attach, 3, 2, 4 if attach else 1)
    assert not actions.exists() and not repower_test.calls.exists()
    if line_first:
        forward(*inputs, stage_threshold=True)
        expect(attach, 3, 2, 1 if attach else 4)
    start = time.monotonic()
    bed.set_attribute(battery, "capacity", "2")
    bed.set_attribute(battery, "charge_now", "60000")
    bed.uevent(battery, "change")
    using_battery = not attach if line_first else attach
    expect(not using_battery, 2, 2, 5 if using_battery else 1)
    seen = repower_test.observe(2, using_battery, after=before)
    if using_battery:
        repower_test.wait_request(start)
        assert actions.exists()
    else:
        assert not actions.exists() and not repower_test.calls.exists()
    if not line_first:
        # The synchronous Get at 2% must finish before the correction.
        forward(*inputs)
        expect(attach, 2, 2, 1 if attach else 5)
        repower_test.observe(2, after=seen)
    forward()
    print(f"{mode}: OnBattery at 2% = {using_battery}, after correction = {not attach}")
    if attach:
        return check_timer(True, 2, start)
    assert repower_test.calls.exists() == line_first
    drop = time.monotonic()
    lower_to_one()
    if not line_first:
        repower_test.wait_request(drop)
    check_timer(False, 1, start)


def exercise():
    power = bus.get_object(up, root, introspect=False)
    assert power.Get(up, "DaemonVersion", dbus_interface=props, timeout=2) == "1.90.3"
    assert power.GetCriticalAction(dbus_interface=up, timeout=2) == "PowerOff"
    if short_disconnect:
        return short_usb_cycles()
    if scenario in startup:
        return cold_start()
    if scenario == "residual-stale":
        return residual_stale()
    if scenario in mixed_same_level:
        return opposite_edges()
    if scenario == "order":
        return threshold_order()
    if scenario in ("resume", "resume-only", "no-resume"):
        return missed_unplug()
    if scenario == "stable":
        # Leave USB online throughout. Finish the state-only read at 3%
        # before intercepting the synchronous read on the drop to 2%.
        assert client is not bus and supply == "usb"
        expect(True, 3, 1, 1)
        sync_inputs()
        bed.set_attribute(battery, "status", "Discharging")
        bed.uevent(battery, "change")
        forward()
        expect(True, 3, 2, 1)
        seen = repower_test.observe(3, False, state_change=True)
        repower_test.armed.touch()
        start = time.monotonic()
        bed.set_attribute(battery, "capacity", "2")
        bed.set_attribute(battery, "charge_now", "60000")
        bed.uevent(battery, "change")
        sync_inputs()
        expect(True, 2, 2, 1)
        repower_test.observe(2, False, after=seen)
        repower_test.check_get(start)
        return check_timer(True, 2, start)
    if scenario == "late-status":
        # Already at 2%. The input drops before the battery status changes.
        # Lose that one relay: udev now remembers zero, UPower still sees one.
        expect(True, 2, 1, 1)
        sync_inputs()
        bed.set_attribute(lines[supply], "online", "0")
        bed.uevent(battery, "change")
        forward(supply, drop=True)
        forward()
        expect(True, 2, 1, 1)
        bed.set_attribute(battery, "status", "Discharging")
        start = time.monotonic()
        bed.uevent(battery, "change")
        forward(*inputs)
        forward()
        expect(False, 2, 2, 5)
        if mode == "threshold":
            # Distinguish an unchanged level from a missing previous high.
            repower_test.observe(2, state_change=True)
            lower_to_one()
            return check_timer(False, 1, start)
        return check_timer(False, 2, start)
    # A native plug event between two battery samples can leave udev's
    # last reading at zero while UPower believes the supply is online.
    if scenario not in ("normal", "stale"):
        sync_inputs()
        forward()
    if scenario == "mixed":
        bed.set_attribute(lines[supply], "online", "1")
        bed.uevent(lines[supply], "change")
    expect(True, 3, 1, 1)
    bed.set_attribute(lines[supply], "online", "0")
    if scenario == "normal":
        bed.uevent(lines[supply], "change")
    elif scenario in ("edge", "lost", "zero", "replug", "replug-lost", "replug-status", "replug-late"):
        forward(supply, drop=scenario in ("lost", "zero"))
    elif scenario == "mixed":
        forward()
    bed.set_attribute(battery, "status", "Discharging")
    bed.uevent(battery, "change")
    stale = scenario in ("mixed", "stale", "lost", "zero")
    expect(stale, 3, 2, 1 if stale else 4)
    if mode:
        repower_test.observe(3, not stale if repower_test.compatible else None, state_change=True)
        if mode in ("inactive", "removed"):
            repower_test.deactivate(bus)

    recover_at = {"lost": 1, "zero": 0}.get(scenario, 2)
    for percent in range(2, recover_at - 1, -1):
        start = time.monotonic()
        bed.set_attribute(battery, "capacity", str(percent))
        # Boot 642dc204 ended at 1% -> 1.1% -> 0% while discharging.
        # At zero capacity UPower infers a percentage from residual charge.
        bed.set_attribute(battery, "charge_now", str(percent * 30000 if percent else 33000))
        bed.uevent(battery, "change")
        if mode in ("late", "later"):
            # Give repowerd the stale OnBattery value at the 2% transition.
            expect(True, 2, 2, 1)
            seen = repower_test.observe(2, False)
            time.sleep(max(0, start + 0.35 - time.monotonic()))
            start = time.monotonic()  # UPower arms its timer after correction.
        drop = percent > recover_at
        if scenario in ("replug", "replug-lost", "replug-status", "replug-late"):
            # Consume all threshold relays before changing online again.
            sync_inputs()
        elif scenario not in ("normal", "stale"):
            forward(*inputs, drop=drop)
            forward()
        stale = scenario == "stale" or drop
        expect(stale, percent if percent else 1.1, 2, 1 if stale else 5)
        if mode in ("late", "later"):
            repower_test.observe(2, after=seen)
        elif mode:
            repower_test.observe(2, not stale)

    if scenario == "zero":
        bed.set_attribute(battery, "charge_now", "0")
        bed.set_attribute(battery, "voltage_now", "0")
        bed.uevent(battery, "change")
        forward()
        expect(False, 0, 2, 5)
        assert "assuming 10V" in log.read_text()

    if mode == "later":
        assert not repower_test.calls.exists()
        request_start = time.monotonic()
        lower_to_one()
        percent = 1
    else:
        request_start = start
    if mode and mode in repower_test.poweroff_cases:
        repower_test.wait_request(request_start)
    if scenario in ("replug-lost", "replug-status"):
        stamp = line_updated(supply)
        bed.set_attribute(lines[supply], "online", "1")
        forward(supply, drop=True)
        forward()
        expect(False, 2, 2, 5)
        if scenario == "replug-status":
            bed.set_attribute(battery, "status", "Charging")
            bed.uevent(battery, "change")
            forward()
            expect(False, 2, 1, 1)
            check_timer(False, 2, start, state=1, warning=1)
        else:
            bed.uevent(battery, "change")
            check_timer(False, 2, start)
        assert line_updated(supply) == stamp
        return
    if scenario in ("replug", "replug-late"):
        if scenario == "replug-late":
            # Keep Discharging even after the input recovers. Use monotonic
            # time at Inhibit, not the wall clock in the device's UpdateTime.
            armed, = map(float, actions.read_text().splitlines())
            assert armed >= start
            time.sleep(max(0, armed + 18.5 - time.monotonic()))
            expect(False, 2, 2, 5)
            assert not requests.exists()
        bed.set_attribute(lines[supply], "online", "1")
        forward(supply)
        # A delayed battery status must not keep the action armed.
        expect(True, 2, 2, 1)
        if scenario == "replug-late":
            elapsed = time.monotonic() - armed
            assert 18.5 <= elapsed < 19.7, elapsed
            sys.stdout.write(f"{scenario} {supply}: warning cleared after {elapsed:.3f}s\n")
            return check_timer(True, percent, start)
        bed.set_attribute(battery, "status", "Charging")
        bed.uevent(battery, "change")
        expect(True, 2, 1, 1)
        if mode:
            repower_test.observe(2, False, state_change=True, charging=True)
        return check_timer(True, percent, start, state=1)
    check_timer(stale, percent, start)


def check_timer(online, percent, start, state=2, warning=None, previous=0):
    # Observe the real 20-second UPower action timer, including cancellation.
    time.sleep(22)
    assert daemon.poll() is None and bus.get_name_owner(login) == owner
    if warning is None:
        warning = 1 if online else 5
    expect(online, percent, state, warning)
    label = f"{scenario} {supply}" + (f" ({mode})" if mode else "")
    armed = [float(t) for t in actions.read_text().splitlines()] if actions.exists() else []
    if warning == 5 or mode == "attach-battery-first" or scenario in (
            "replug", "replug-status", "replug-late", "late-input", "empty-unknown", "empty-pending", "unplug-mixed"):
        assert len(armed) == previous + 1 and armed[-1] >= start, (label, armed, start)
    else:
        assert not armed, (label, armed)
    if warning != 5:
        assert not requests.exists()
        sys.stdout.write(f"{label}: UPower no PowerOff request\n")
    else:
        interactive, timestamp = requests.read_text().split()
        delay = float(timestamp) - armed[-1]
        assert interactive == "False" and 18 < delay < 22, (interactive, delay)
        sys.stdout.write(f"{label}: UPower mock PowerOff(false) after {delay:.2f}s\n")
        if mode == "denied":
            lower_to_one()
            time.sleep(22)
            assert daemon.poll() is None and bus.get_name_owner(login) == owner
            assert len(requests.read_text().splitlines()) == 1


mock = subprocess.Popen([sys.executable, "-I", "-B", "-u", __file__, "login1"],
                        stdout=subprocess.PIPE, text=True)
try:
    owner = mock.stdout.readline().strip()
    assert owner == bus.get_name_owner(login)
    bed = UMockdev.Testbed.new()
    mock_dir = bed.get_root_dir()
    (Path(mock_dir) / "run/udev/data").mkdir(parents=True, exist_ok=True)
    lines = {}
    for item, kind in {**inputs, "ps": "POWER_SHARING", "otg": "OTG"}.items():
        if scenario == "late-input" and item == supply:
            continue
        initial = "1" if item == supply and scenario != "mixed" and scenario not in startup else "0"
        lines[item] = bed.add_device("power_supply", item, None, ["type", kind, "online", initial], [])
    level = startup.get(scenario, 54 if short_disconnect else (2 if scenario in ("late-status", *mixed_same_level) else 3))
    full = 2810000 if scenario in startup or scenario == "residual-stale" else 3000000
    charge = {"residual": 84300, "empty-unknown": 14050, "empty-pending": 14050}.get(scenario, level * full // 100)
    status = "Discharging" if scenario in startup else "Charging"
    battery = bed.add_device("power_supply", "battery", None, [
        "type", "Battery", "status", status, "technology", "Li-ion",
        "capacity", str(level), "present", "1", "charge_now", str(charge),
        "charge_full", str(full), "charge_full_design", "3100000",
        "voltage_now", "3600000", "current_now", "40000"], [])
    Path("/tmp/history").mkdir()
    env = dict(os.environ, UMOCKDEV_DIR=mock_dir, UPOWER_HISTORY_DIR="/tmp/history")
    log = Path("/tmp/upower.log")
    with log.open("wb") as stream:
        launched = time.monotonic()
        daemon = subprocess.Popen(["/usr/libexec/upowerd"], env=env,
                                  stdout=stream, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 5
        while not bus.name_has_owner(up):
            assert daemon.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
        with repower_test.run(client, client_address) if mode else nullcontext():
            exercise()
        assert not unexpected.exists(), unexpected.read_text()
    except Exception:
        print(scenario, supply, log.read_text(errors="replace")[-1500:], file=sys.stderr)
        raise
    finally:
        daemon.terminate()
        daemon.wait(timeout=4)
finally:
    mock.terminate()
    mock.wait(timeout=4)
