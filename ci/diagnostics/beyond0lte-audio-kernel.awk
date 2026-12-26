# Bound output from one dmesg read. Android init can log whole commands;
# retain only recognised service messages and the three audio rc triggers.
BEGIN {
    core = "calliope_(sram|dram)(_2)?\\.bin"
    extra = "(calliope2\\.dt|(AP(BargeIn|DV|BiBF|TV|SV)?_AUDIO_SLSI|SoundBoosterParam|dnn|" \
            "usbout|usbin|fmsb|txse[123]|rxse|a2dpcom|bidirmic)\\.bin)"
}

# Keep only known driver formats. Mixer control names come from firmware.
function driver(s,    head, msg) {
    if (s ~ /^samsung-abox-gic 18cf1000\.abox-gic: abox_gic_(init_gic|enable_irq|disable_irq)$/ ||
        s ~ /^madera spi2\.0: (Entering|Leaving) sleep mode$/ ||
        s ~ /^madera-extcon madera-extcon: (HPDET handler|HPDET Status: [0-9]+|jackdet IRQ)$/ ||
        s ~ /^beyond-madera sound: (beyond_late_probe|disable abox profiling, ret=-?[0-9]+)$/) return s
    if (!match(s, /^samsung-abox( 18c50000\.abox|-core 18c55000\.abox-core): /)) return ""
    head = substr(s, 1, RLENGTH)
    msg = substr(s, RLENGTH + 1)
    if (msg ~ /^(abox_enable|abox_disable|wakeup from WFI|Failed to download firmware|Falling back to user helper)$/ ||
        msg ~ /^(Invalid calliope state: -?[0-9]+|Calliope is not compatible with the driver)$/ ||
        msg ~ /^Calliope is ready to sing \(version:[a-zA-Z0-9_.-][a-zA-Z0-9_.-][a-zA-Z0-9_.-][a-zA-Z0-9_.-]\)$/ ||
        msg ~ ("^abox_core_download_firmware: download " core "$") ||
        msg ~ ("^" core " isn't loaded yet$") ||
        msg ~ ("^Direct firmware load for " core " failed with error -?[0-9]+$") ||
        msg ~ ("^new extra firmware " extra "$") || msg ~ ("^" extra " is loaded$") ||
        msg ~ /^component register failed:-?[0-9]+$/ ||
        msg ~ /^pm qos aud: [0-9]+kHz$/) return s
    if (msg ~ /^Calliope is ready to sing( |$)/) return head "Calliope is ready to sing"
    if (msg ~ /^abox_register_(void_component|component_work_func|component): .+ register fail(ed \(-?[0-9]+\))?$/) {
        sub(/: .* register fail/, ": control register fail", msg)
        return head msg
    }
    return ""
}

/^S10e dmesg failed$/ { failed = 1; next }
length($0) { input_seen = 1 }
!match($0, /^\[ *[0-9]+\.[0-9]+\] /) { next }
{
    prefix = substr($0, 1, RLENGTH)
    text = substr($0, RLENGTH + 1)
    stamp = prefix
    gsub(/[^0-9.]/, "", stamp)
}

# When the ring begins in a replay, discard everything before its end.
text ~ /^charger: \*+ LAST KMSG \*+ *$/ { replay = 1; next }
text ~ /^charger: \*+ END LAST KMSG \*+ *$/ {
    if (!replay) {
        first = ""
        actions = services = managers = suspend = entries = wakes = kept = audio = 0
    }
    replay = 0
    next
}
replay { next }
{
    if (!length(first)) first = stamp
}
text ~ /^init: processing action \(.*\) from \(\/vendor\/etc\/init\/android\.hardware\.audio\.service\.rc:[0-9]+\)$/ {
    sub(/^init: processing action \(/, "", text)
    sub(/\) from \(\/vendor\/etc\/init\/android\.hardware\.audio\.service\.rc:[0-9]+\)$/, "", text)
    if (text == "boot") action = "boot"
    else if (text == "init.svc.ut-abox-prime=stopped") action = "stopped"
    else if (text == "init.svc.ut-abox-prime=running && vendor.ut.abox.prime=active") action = "active"
    else next
    if (++actions <= 12) init[entries++] = "ABOX init action: " stamp " " action
    next
}
text ~ /^init: (starting service|Service) '(ut-abox-prime|vendor\.audio-hal|abox|system_suspend|(hw|vnd)?servicemanager)'/ {
    if (!match(text, /^init: (starting service '[^']+'\.\.\.|Service '[^']+' \(pid [0-9]+\) (received signal|exited with status) [0-9]+)/)) next
    line = prefix substr(text, 1, RLENGTH)
    if (line ~ /'system_suspend'/) {
        # Keep the first four starts/exits and the last four in order,
        # even when a restart loop interleaves them with audio init.
        suspend++
        if (suspend > 8) delete init[previous[suspend % 4]]
        if (suspend > 4) previous[suspend % 4] = entries
        init[entries++] = line
    } else if (line ~ /servicemanager'/) {
        if (++managers <= 16) init[entries++] = line
    } else if (++services <= 24) init[entries++] = line
    next
}
text ~ /^active wakeup source: [[:alnum:]_.:-]+$/ { source[wakes++ % 12] = $0; next }
text ~ /^(samsung-abox|beyond-madera|madera)/ {
    text = driver(text)
    if (!length(text)) next
    # Keep the first firmware/registration messages even if later traffic
    # pushes them out of the last 160 audio lines. Preserve order and limits.
    audio++
    if (text ~ /^samsung-abox(-core)? / && kept < 40 &&
        text ~ /[Cc]alliope|abox_enable$|abox_disable$|register fail|wakeup from WFI|Failed to download firmware/) {
        early[++kept] = audio
        message[kept] = substr(prefix text, 1, 200)
    }
    tail[audio % 160] = substr(prefix text, 1, 200)
}
END {
    incomplete = replay || (input_seen && !length(first))
    print "S10e dmesg:", (failed ? "unavailable" : (incomplete ? "incomplete" : (input_seen ? "read" : "empty")))
    if (length(first)) print "S10e dmesg first:", first
    for (i = 0; i < entries; i++) if (i in init) print init[i]
    if (actions > 12 || services > 24 || managers > 16 || suspend > 8) print "ABOX init: truncated"
    if (suspend > 8) print "SystemSuspend init: truncated"
    for (i = (wakes > 12 ? wakes - 12 : 0); i < wakes; i++) print source[i % 12]
    for (i = 1; i <= kept && early[i] <= audio - 160; i++) print message[i]
    for (i = (audio > 160 ? audio - 159 : 1); i <= audio; i++) print tail[i % 160]
}
