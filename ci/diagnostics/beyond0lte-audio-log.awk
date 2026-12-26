# Diagnostic builds only. Never copy a log message, address or arbitrary
# pathname from the root process into the system journal.
pid != "" {
    path = $6
    sub(/^\/android\//, "/", path)
    if (path !~ /^\/(vendor\/lib\/(hw\/|vndk\/)?|system\/lib\/|(system\/)?apex\/com\.android\.vndk\.(v31|current)\/lib\/)[^/]+$/) next
    file = path
    sub(/^.*\//, "", file)
    if (file !~ /^(lib(tinyalsa|audioroute|audioproxy)|audio\.primary\.(exynos9820|default)|sound_trigger\.primary\.exynos9820|android\.hardware\.audio@5\.0-impl|vendor\.samsung\.hardware\.audio@1\.0-impl)\.so$/) next
    if (!seen[path]++) print "Audio module:", pid, path
    next
}

# logcat -v threadtime -v monotonic -v usec. The Ubuntu wrapper can be
# reported with Android PID 0 and its host TID. Keep those fields distinct.
$1 !~ /^[0-9]+\.[0-9]+$/ || $2 !~ /^[0-9]+$/ || $3 !~ /^[0-9]+$/ { next }
{
    event = ""
    if ($5 == "audiohalservice:") {
        if (/Start audio hal service/) event = "hal_start"
        else if (/Could not register (Audio Core|Audio Effect|Sec Audio HIDL) API/) event = "hal_registration_failed"
        else if (/Could not register Soundtrigger API/) event = "soundtrigger_registration_failed"
    } else if ($5 == "soundtrigger_hw_primary:") {
        if (/VTS Force Reset configured value: 1$/) event = "vts_reset"
        else if (/VTS Force Reset configuration Failed/) event = "vts_reset_failed"
        else if (/Failed to open VTS-Misc device|VTS Device MMAP failed|Error mixer init|failed to open SoundTrigger HW Device/) event = "vts_open_failed"
    } else if ($5 == "audio_hw_primary:") {
        if (/adev_open: audio_hw_if$/) event = "wrapper_open"
        else if (/devicesFactoryHal->openDevice\(\) error/) event = "wrapper_failed"
        else if (/created Audio HW Device Instance!/) event = "primary_allocated"
        else if (/opened Primary Audio HW Device\(/) event = "primary_opened"
        else if (/opened existing Primary Audio HW Device\(/) event = "primary_reused"
        else if (/failed to (init Audio (Proxy|Route)|open Primary Audio HW Device)/) event = "primary_failed"
    } else if ($5 == "audio_hw_proxy_9820:") {
        if (/failed to set Mixer Control\(ABOX Tickle\)/) event = "tickle_failed"
        else if (/set Mixer Control\(ABOX Tickle\) to 1$/) event = "tickle_requested"
        else if (/opened Mixer & initialized audio route/) event = "route_initialized"
        else if (/failed to (re-)?(init audio route|open Mixer)$/) event = "route_failed"
        else if (/missing control found, update thread is created/) event = "missing_controls"
        else if (/started running Mixer Updater Thread/) event = "updater_started"
        else if (/mixer and route are updated/) event = "route_updated"
        else if (/Mixer Update Timeout/) event = "updater_timeout"
        else if (/all mixer controls are found/) event = "updater_finished"
    } else if ($5 == "audio_route:") {
        if (/Num Mixer Controls = [0-9]+/) event = "enumerating_controls"
        else if (/Unable to find mixer "/) event = "unknown_control"
    }
    # One Binder worker may handle several opens. Repeated control or
    # route messages on the same thread must not crowd out later errors.
    when = (event ~ /^(wrapper_open|primary_allocated|primary_opened|primary_reused)$/ ? $1 : "")
    if (event == "" || seen[$2, $3, event, when]++) next
    events++
    # Reserve the first occurrence of every marker, in order. Even after
    # 48 opens, a new failure replaces the most recent redundant entry.
    first = !types[event]++
    if (events > 48) {
        if (!first) next
        delete line[spare[n--]]
    }
    if (!first) spare[++n] = events
    line[events] = "Audio event: " $1 " " $2 " " $3 " " event
}
END {
    if (pid != "") {
        if (!NR) exit 1
        print "Audio maps:", pid, "read"
    } else {
        for (i = 1; i <= events; i++) if (i in line) print line[i]
        print "Audio log:", (events > 48 ? "truncated" : (events ? "read" : "no_matches"))
    }
}
