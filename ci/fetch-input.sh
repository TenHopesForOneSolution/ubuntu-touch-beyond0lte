# Sourced by the image, recovery and biometry builds.
# Use a second URL only on transport failure. A checksum mismatch is fatal
# for every source, including restored GitHub Actions caches.
fetch() {
    local name=${1:?input name} pin
    shift
    pin=$(awk -v file="$name" '$2 == file { print $1 }' ci/inputs.sha256)
    fetch_pinned "$name" "$pin" "$@" || return 1
    printf '%s  %s\n' "$pin" "$name" >> "$work/inputs.sha256"
}

# All three jobs use a fresh working directory and flat cache filenames.
fetch_pinned() {
    local name=${1:?input name} pin=$2 url cached=false
    shift 2
    [[ $name != */* && $name != . && $name != .. && -d ${work:?} ]] || return 1
    if [[ ! $pin =~ ^[0-9a-f]{64}$ ]]; then
        echo "Missing or ambiguous checksum for $name" >&2
        return 1
    fi
    if [[ -n ${INPUT_CACHE:-} && -f $INPUT_CACHE/$name ]]; then
        cp --reflink=auto "$INPUT_CACHE/$name" "$work/$name" || return 1
        cached=true
    else
        for url in "$@"; do
            if curl -fsSL --retry 3 --connect-timeout 20 --max-time 900 \
                --output "$work/$name" "$url"; then
                break
            fi
            rm -f -- "$work/$name" || return 1
        done
    fi
    (cd "$work" && printf '%s  %s\n' "$pin" "$name" | sha256sum --strict -c -) || return 1
    if [[ -n ${INPUT_CACHE:-} && $cached == false ]]; then
        install -Dm644 "$work/$name" "$INPUT_CACHE/$name" || return 1
    fi
}
