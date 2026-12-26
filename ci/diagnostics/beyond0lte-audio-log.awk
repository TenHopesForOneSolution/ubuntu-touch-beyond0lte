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
# logcat converts old timestamps at read time. A forward RTC correction
# can give earlier records a negative timestamp.
$1 !~ /^-?[0-9]+\.[0-9]+$/ || $2 !~ /^[0-9]+$/ || $3 !~ /^[0-9]+$/ { next }
length($1) > 24 || length($2) > 10 || length($3) > 10 { next }
$5 == "android.system.suspend@1.0-service:" {
    event = reason = ""
    if ($4 == "E" && $6 == "error" && $7 == "opening" && NF >= 9) {
        if ($8 == "/sys/power/wakeup_count:") event = "wakeup_count_open_failed"
        else if ($8 == "/sys/power/state:") event = "state_open_failed"
        if (NF == 10 && / Permission denied$/) reason = " errno=13"
        else if (NF == 13 && / No such file or directory$/) reason = " errno=2"
    } else if ($4 == "I" && NF == 9 && /: automatic system suspend enabled$/) {
        event = "autosuspend_enabled"
    } else if ($4 == "E" && NF == 8 && /: Autosuspend already started\.$/) {
        event = "autosuspend_already_started"
    }
    if (!event || suspend_seen[$1, $2, $3, event, reason]++) next
    # A burst of repeated enable calls must not displace an open failure
    # or consume any of the audio log budget.
    if (++suspend_count[event] > 4) {
        suspend_truncated = 1
        next
    }
    print "SystemSuspend event:", $1, $2, $3, event reason
    suspend_events++
    next
}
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
        else if ($6 == "proxy-adev_init_route:" && /: no mixer_info or there is error, will use default mixer file\(\/vendor\/etc\/mixer_paths\.xml\)$/) event = "mixer_default"
        else if ($6 == "proxy-adev_init_route:" && /: there is mixer_info, will use specific mixer file\(\/vendor\/etc\/[^/()]+\.xml\)$/) event = "mixer_specific"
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
        # Samsung can substitute a regional file and parse a separate gain
        # table. Keep file roles only, never the region, control or value.
        else {
            msg = substr($0, index($0, "audio_route: ") + length("audio_route: "))
            if (msg ~ /^init: path \(\/vendor\/etc\/mixer_paths(_[[:alnum:]][[:alnum:]][[:alnum:]])?\.xml\)$/) event = "mixer_opened"
            else if (msg ~ /^init: include path \(\/vendor\/etc\/mixer_gains(_[[:alnum:]][[:alnum:]][[:alnum:]])?\.xml\)$/) event = "gains_opened"
            else if (msg ~ /^get_csc_xml_path: \(\/vendor\/etc\/mixer_(paths|gains)_[[:alnum:]][[:alnum:]][[:alnum:]]\.xml\)$/) event = "regional_mixer"
            else if (msg ~ /^Failed to open \/vendor\/etc\/mixer_paths(_[[:alnum:]][[:alnum:]][[:alnum:]])?\.xml: /) event = "mixer_open_failed"
            else if (msg ~ /^Failed to open \/vendor\/etc\/mixer_gains(_[[:alnum:]][[:alnum:]][[:alnum:]])?\.xml: /) event = "gains_open_failed"
            else if (msg ~ /^Failed to create XML (ext_)?parser$/ || msg ~ /^Error in mixer xml \(.+\)$/) event = "mixer_xml_failed"
            else if (msg ~ /^Control '.+' doesn't exist - skipping$/) event = "mixer_control_skipped"
            else if (msg ~ /^unable to find sub path '.+'$/) event = "mixer_subpath_missing"
            else if (msg ~ /^unable to find path '.+'$/) event = "mixer_path_missing"
            else if (msg ~ /^unknown enum value string .+ for ctl .+$/) event = "mixer_enum_unknown"
        }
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
        # Count only emitted markers. A missing journal line can otherwise
        # hide an open failure while leaving a plausible activation record.
        if (suspend_events)
            print "SystemSuspend log:", (suspend_truncated ? "truncated" : "read"), "events=" suspend_events
        else print "SystemSuspend log: no_matches"
        for (i = 1; i <= events; i++) if (i in line) print line[i]
        if (events)
            print "Audio log:", (events > 48 ? "truncated" : "read"), "events=" (events > 48 ? 48 : events)
        else print "Audio log: no_matches"
    }
}
