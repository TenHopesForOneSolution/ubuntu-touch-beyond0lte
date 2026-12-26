# Bound output from one dmesg read. Android init can log whole commands;
# retain only recognised service messages and the three audio rc triggers.
/^S10e dmesg failed$/ { failed = 1; next }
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
        actions = services = managers = entries = wakes = kept = audio = 0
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
text ~ /^init: (starting service|Service) '(ut-abox-prime|vendor\.audio-hal|abox|(hw|vnd)?servicemanager)'/ {
    if (!match(text, /^init: (starting service '[^']+'\.\.\.|Service '[^']+' \(pid [0-9]+\) (received signal|exited with status) [0-9]+)/)) next
    line = prefix substr(text, 1, RLENGTH)
    if (text ~ /servicemanager'/) {
        if (++managers <= 16) init[entries++] = line
    } else if (++services <= 24) init[entries++] = line
    next
}
text ~ /^active wakeup source: [[:alnum:]_.:-]+$/ { source[wakes++ % 12] = $0; next }
text ~ /^(samsung[-_]abox|beyond-madera|madera|snd[_-]soc|ASoC:)/ {
    # Keep the first firmware/registration messages even if later traffic
    # pushes them out of the last 160 audio lines. Preserve order and limits.
    audio++
    if (text ~ /^samsung-abox(-core)? / && kept < 40 &&
        text ~ /[Cc]alliope|abox_enable$|abox_disable$|register fail|wakeup from WFI|Failed to download firmware/) {
        early[++kept] = audio
        message[kept] = substr($0, 1, 200)
    }
    tail[audio % 160] = substr($0, 1, 200)
}
END {
    print "S10e dmesg:", (failed ? "unavailable" : (length(first) ? "read" : "empty"))
    if (length(first)) print "S10e dmesg first:", first
    for (i = 0; i < entries; i++) print init[i]
    if (actions > 12 || services > 24 || managers > 16) print "ABOX init: truncated"
    for (i = (wakes > 12 ? wakes - 12 : 0); i < wakes; i++) print source[i % 12]
    for (i = 1; i <= kept && early[i] <= audio - 160; i++) print message[i]
    for (i = (audio > 160 ? audio - 159 : 1); i <= audio; i++) print tail[i % 160]
}
