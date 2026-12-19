#!/usr/bin/env bash
# Only the resolved release tag goes to stdout.
set -euo pipefail

if [[ -n ${KERNEL_TAG:-} ]]; then
    [[ $KERNEL_TAG =~ ^build-[1-9][0-9]*$ ]] || { echo "Expected build-N" >&2; exit 1; }
    echo "$KERNEL_TAG"
    exit 0
fi

api="repos/${KERNEL_REPO:?}/"
head=$(gh api "${api}commits/main" --jq .sha)
[[ $head =~ ^[0-9a-f]{40}$ ]] || exit 1

# A simultaneous kernel push can take up to 90 min to build + 15 to publish.
# Match its commit even if another, older build finishes out of order.
deadline=$((SECONDS + 108 * 60))
unpublished=0
while :; do
    releases=$(gh api "${api}releases?per_page=100" | jq -ce '
        map(select(.draft == false and .prerelease == false and
                   (.tag_name | test("^build-[1-9][0-9]*$"))))
        | sort_by(.tag_name | ltrimstr("build-") | tonumber)')
    tag=$(jq -r --arg head "$head" 'map(select(.target_commitish == $head)) | last.tag_name // empty' <<< "$releases")
    if [[ -n $tag ]]; then
        echo "$tag"
        exit 0
    fi

    # Do not silently build with the previous kernel while main is building.
    runs=$(gh api "${api}actions/workflows/kernel.yml/runs?branch=main&head_sha=$head&per_page=10")
    status=$(jq -er '[.workflow_runs[] | select(.event == "push" or .event == "workflow_dispatch")]
        | first | if . == null then "missing" else .conclusion // .status end' <<< "$runs")
    case "$status" in
        failure|cancelled|timed_out|skipped|startup_failure|action_required|stale|neutral)
            tag=$(jq -er 'last.tag_name // error("No published Ubuntu Touch kernel")' <<< "$releases")
            echo "::warning::Kernel ${head:0:12} ended with $status; using latest published $tag" >&2
            echo "$tag"
            exit 0
            ;;
        missing|success)
            # Allow for Actions registration and release API propagation.
            if (( ++unpublished > 4 )); then
                echo "No published kernel for $head (workflow: $status)" >&2
                exit 1
            fi
            ;;
        *) unpublished=0 ;;
    esac
    (( SECONDS < deadline )) || { echo "Timed out waiting for kernel $head" >&2; exit 1; }
    echo "Waiting for kernel ${head:0:12} ($status)" >&2
    sleep 30
done
