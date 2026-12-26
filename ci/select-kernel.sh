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

# Budget 90 min to build, 15 for a preceding publication, 15 to publish
# and 15 for runner/API delays. The enclosing step also downloads the bundle.
# Pin the branch tip once. A later push may finish first.
deadline=$((SECONDS + 135 * 60))
unpublished=0
while :; do
    tag=$(gh api --paginate "${api}releases?per_page=100" | jq -sr --arg head "$head" '
        [.[][] | select(.draft == false and .prerelease == false and .target_commitish == $head
                        and (.tag_name | test("^build-[1-9][0-9]*$")))]
        | max_by(.tag_name | ltrimstr("build-") | tonumber).tag_name // empty')
    if [[ -n $tag ]]; then
        echo "$tag"
        exit 0
    fi

    # A failed dispatch and a still-running push can have the same head SHA.
    # Only use a fallback when all eligible runs have finished unsuccessfully.
    runs="${api}actions/workflows/kernel.yml/runs?branch=main&head_sha=$head&per_page=100"
    status=$(gh api --paginate "$runs" | jq -ser --arg head "$head" '
        [.[].workflow_runs[] | select(.head_sha == $head and
            (.event == "push" or .event == "workflow_dispatch"))]
        | if length == 0 then "missing"
          elif any(.[]; .status != "completed" or .conclusion == null) then "active"
          elif any(.[]; .conclusion == "success") then "success"
          else first.conclusion end')
    case "$status" in
        failure|cancelled|timed_out|skipped|startup_failure|action_required|stale|neutral)
            # A late build of an older commit can have a larger build number.
            tag=$(gh api "${api}releases/latest" | jq -er '
                select(.draft == false and .prerelease == false)
                | .tag_name | select(test("^build-[1-9][0-9]*$") and . != "build-1")')
            echo "::warning::Kernel ${head:0:12} ended with $status; using latest published $tag" >&2
            echo "$tag"
            exit 0
            ;;
        missing|success)
            # Allow five minutes for Actions registration and API propagation.
            if (( ++unpublished > 10 )); then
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
