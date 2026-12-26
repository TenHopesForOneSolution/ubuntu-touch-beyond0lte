#!/usr/bin/env bash
set -euo pipefail
[[ $GITHUB_REF == refs/heads/main && $KERNEL_TAG =~ ^build-[1-9][0-9]*$ ]]
cd out
[[ $KERNEL_MANIFEST =~ ^[0-9a-f]{64}$ ]]
echo "$KERNEL_MANIFEST  kernel.sha256" | sha256sum --strict -c -
files=(boot.img ubuntu.img.zst build-info.json inputs.sha256 kernel.sha256
       images.json device_beyond0lte.tar.xz device_beyond0lte.tar.build beyond0lte.yml)
sha256sum "${files[@]}" | cmp - SHA256SUMS
files+=(SHA256SUMS)
for file in "${files[@]}"; do
    [[ -s $file && $(stat -c %s "$file") -lt 2147483648 ]]
done
# Retrying only the release job increments run_attempt without rebuilding
# images.json. The tag belongs to the verified artifact from this run.
tag=$(jq -er --arg sha "$GITHUB_SHA" --arg kernel "$KERNEL_TAG" '
    select(.commit == $sha and .kernel == $kernel and .device == "beyond0lte" and .format == 1)
    | .tag | strings' images.json)
[[ $tag =~ ^ut-24\.04-([1-9][0-9]*)\.([1-9][0-9]*)$ ]]
[[ ${BASH_REMATCH[1]} == "$GITHUB_RUN_NUMBER" && ${BASH_REMATCH[2]} -le $GITHUB_RUN_ATTEMPT ]]
repo="repos/$GITHUB_REPOSITORY"
title="Ubuntu Touch 24.04 · S10e · $tag · $KERNEL_TAG"
notes="$RUNNER_TEMP/notes.md"
cat > "$notes" <<EOF
Ubuntu Touch 24.04-2.x · Halium 12 · Samsung Galaxy S10e SM-G970F only.

Kernel: [$KERNEL_TAG](https://github.com/TenHopesForOneSolution/ubuntu-touch-kernel-beyond0lte/releases/tag/$KERNEL_TAG) · $(jq -r .kernel_release build-info.json)

OS commit: $GITHUB_SHA · [Actions](https://github.com/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID)

Full images for the existing standalone port. Requires compatible Samsung Android 12 vendor and partition layout.
The device tarball and installer profile are for [UBports integration](https://github.com/$GITHUB_REPOSITORY/blob/$GITHUB_SHA/docs/ubports.md).
This release is not a signed system-image channel.
CI verified the images; hardware testing is pending.
EOF
# List releases with write access: the public tag endpoint omits drafts.
gh api --paginate "$repo/releases?per_page=100" | jq -c --arg sha "$GITHUB_SHA" --arg tag "$tag" '
    .[] | select(.tag_name == $tag or .target_commitish == $sha)
    | {tag_name, id, draft, prerelease}' > "$RUNNER_TEMP/releases"
id=$(jq -sr --arg tag "$tag" '
    map(select(.tag_name == $tag)) | if length > 1 then error("Duplicate releases") else first.id // empty end
    ' "$RUNNER_TEMP/releases")
if [[ -z $id ]]; then
    id=$(gh api "$repo/releases" -X POST -f tag_name="$tag" -f target_commitish="$GITHUB_SHA" \
        -f name="$title" -F body=@"$notes" -F draft=true --jq .id)
fi
[[ $id =~ ^[1-9][0-9]*$ ]]
read_release() {
    gh api "$repo/releases/$id" | jq -ce --arg tag "$tag" --arg sha "$GITHUB_SHA" --arg title "$title" '
        select(.tag_name == $tag and .target_commitish == $sha and (.assets | type == "array") and
               (.draft == false or (.draft == true and .name == $title)))'
}
release=$(read_release)
{ cat SHA256SUMS; sha256sum SHA256SUMS; } | sed 's/^/sha256:/' | LC_ALL=C sort > "$RUNNER_TEMP/expected"
if jq -e '.draft' <<< "$release" >/dev/null; then
    upload=()
    while read -r digest file; do
        if ! jq -e --arg name "$file" --arg digest "$digest" '
            any(.assets[]; .name == $name and .state == "uploaded" and .digest == $digest)
        ' <<< "$release" >/dev/null; then
            upload+=("$file")
        fi
    done < "$RUNNER_TEMP/expected"
    if (( ${#upload[@]} )); then
        # Replace incomplete draft assets only. Preserve matching large uploads.
        gh release upload "$tag" --repo "$GITHUB_REPOSITORY" --clobber "${upload[@]}"
        release=$(read_release)
    fi
fi
jq -er '.assets[] | select(.state == "uploaded") | "\(.digest)  \(.name)"' <<< "$release" |
    LC_ALL=C sort | cmp - "$RUNNER_TEMP/expected"
[[ $(jq '.assets | length' <<< "$release") == "${#files[@]}" ]]
if jq -e '.draft == false' <<< "$release" >/dev/null; then
    jq -er .html_url <<< "$release" >> "$GITHUB_STEP_SUMMARY"
    exit 0
fi
# Historical re-runs and explicit kernel overrides must not replace Latest.
latest=true
preview=false
main=$(gh api "$repo/commits/main" --jq .sha)
newer=$(jq -sr --arg tag "$tag" '
    def version: capture("^ut-24\\.04-(?<run>[0-9]+)\\.(?<attempt>[0-9]+)$")
                 | [.run, .attempt] | map(tonumber);
    any(.[]; .draft == false and .prerelease == false and (.tag_name | version) > ($tag | version))
    ' "$RUNNER_TEMP/releases")
if [[ -n ${PINNED_KERNEL:-} || $main != "$GITHUB_SHA" || $newer == true ]]; then
    latest=false
    preview=true
fi
gh api "$repo/releases/$id" -X PATCH -F draft=false -F prerelease="$preview" \
    -f make_latest="$latest" --jq .html_url >> "$GITHUB_STEP_SUMMARY"
