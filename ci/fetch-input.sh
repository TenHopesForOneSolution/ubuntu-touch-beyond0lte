# Sourced by the image and recovery jobs from the repository root.
# Use a second URL only on transport failure. A checksum mismatch is fatal
# for every source, including restored GitHub Actions caches.
fetch() {
    local name=${1:?input name} pin url cached=false
    shift
    pin=$(awk -v file="$name" '$2 == file { print $1 }' ci/inputs.sha256)
    if [[ ! $pin =~ ^[0-9a-f]{64}$ ]]; then
        echo "Missing or ambiguous checksum for $name" >&2
        return 1
    fi
    if [[ -n ${INPUT_CACHE:-} && -f $INPUT_CACHE/$name ]]; then
        cp --reflink=auto "$INPUT_CACHE/$name" "$work/$name"
        cached=true
    else
        for url in "$@"; do
            if curl -fsSL --retry 3 --connect-timeout 20 --max-time 900 \
                --output "$work/$name" "$url"; then
                break
            fi
            rm -f -- "$work/$name"
        done
    fi
    (cd "$work" && printf '%s  %s\n' "$pin" "$name" | sha256sum --strict -c -) || return 1
    if [[ -n ${INPUT_CACHE:-} && $cached == false ]]; then
        install -Dm644 "$work/$name" "$INPUT_CACHE/$name"
    fi
    printf '%s  %s\n' "$pin" "$name" >> "$work/inputs.sha256"
}
