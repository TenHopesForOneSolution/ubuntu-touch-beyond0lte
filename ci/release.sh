#!/usr/bin/env bash
set -euo pipefail
[[ $GITHUB_REF == refs/heads/main && $KERNEL_TAG =~ ^build-[1-9][0-9]*$ ]]
tag="ut-24.04-${GITHUB_RUN_NUMBER}.${GITHUB_RUN_ATTEMPT}"
cd out
files=(boot.img ubuntu.img.zst build-info.json inputs.sha256 kernel.sha256
       images.json device_beyond0lte.tar.xz device_beyond0lte.tar.build beyond0lte.yml)
sha256sum "${files[@]}" | cmp - SHA256SUMS
files+=(SHA256SUMS)
for file in "${files[@]}"; do
    [[ -s $file && $(stat -c %s "$file") -lt 2147483648 ]]
done
jq -e --arg tag "$tag" --arg sha "$GITHUB_SHA" --arg kernel "$KERNEL_TAG" \
    '.tag==$tag and .commit==$sha and .kernel==$kernel and .device=="beyond0lte"' images.json
repo="repos/$GITHUB_REPOSITORY"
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
gh release create "$tag" --repo "$GITHUB_REPOSITORY" --target "$GITHUB_SHA" \
    --draft --title "Ubuntu Touch 24.04 · S10e · $tag · $KERNEL_TAG" --notes-file "$notes"
gh release upload "$tag" --repo "$GITHUB_REPOSITORY" "${files[@]}"
id=$(gh release view "$tag" --repo "$GITHUB_REPOSITORY" --json databaseId --jq .databaseId)
gh api "$repo/releases/$id" --jq '.assets[] | "\(.digest)  \(.name)"' | LC_ALL=C sort > "$RUNNER_TEMP/assets"
sha256sum "${files[@]}" | sed 's/^/sha256:/' | LC_ALL=C sort | cmp - "$RUNNER_TEMP/assets"
# Historical re-runs and explicit kernel overrides must not replace Latest.
latest=true
preview=false
main=$(gh api "$repo/commits/main" --jq .sha)
if [[ -n ${PINNED_KERNEL:-} || $main != "$GITHUB_SHA" ]]; then
    latest=false
    preview=true
fi
gh api "$repo/releases/$id" -X PATCH -F draft=false -F prerelease="$preview" \
    -f make_latest="$latest" --jq .html_url >> "$GITHUB_STEP_SUMMARY"
