#!/usr/bin/env bash
# Replay GitHub REST pages and advance the selector's poll count without a network or a timer.
set -euo pipefail
cd "$(dirname "$0")"
export KERNEL_REPO=example/kernel
export sha=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa

sleep() {
    [[ $1 == 30 && $poll -lt 12 ]] || exit 75
    (( ++poll ))
    # Check that a publication still pending at 120 min is allowed to
    # finish. The next check beyond the elapsed time budget must fail.
    if [[ $scenario == queued ]]; then
        case "$poll" in
            1) SECONDS=$((SECONDS + 120 * 60)) ;;
            2) SECONDS=$((SECONDS + 30)) ;;
            *) SECONDS=$((SECONDS + 15 * 60)) ;;
        esac
    fi
}

gh() {
    [[ $1 == api && $scenario != pinned ]] || return 70
    shift
    local paginated=false
    if [[ $1 == --paginate ]]; then paginated=true; shift; fi
    case "$1" in
        repos/example/kernel/commits/main)
            [[ $poll == 0 && $2 == --jq && $3 == .sha ]] || return 71
            echo "$sha"
            ;;
        repos/example/kernel/releases\?per_page=100)
            $paginated || return 72
            # An older commit finished last; neither draft nor preview is eligible.
            echo '[{"tag_name":"build-11","target_commitish":"older","draft":false,"prerelease":false},
                   {"tag_name":"build-9","target_commitish":"previous","draft":false,"prerelease":false}]'
            jq -cn --arg sha "$sha" --argjson ready "$([[ $poll == "$arrival" ]] && echo true || echo false)" '
                def release($tag; $draft; $preview):
                    {tag_name:$tag, target_commitish:$sha, draft:$draft, prerelease:$preview};
                [release("build-12"; true; false), release("build-13"; false; true),
                 release("other"; false; false), if $ready then release("build-10"; false; false) else empty end]'
            ;;
        repos/example/kernel/actions/workflows/kernel.yml/runs\?branch=main\&head_sha="$sha"\&per_page=100)
            $paginated || return 73
            [[ $scenario != api-error ]] || return 74
            jq -cn --arg sha "$sha" --arg case "$scenario" '
                def run($event; $result):
                    {event:$event, head_sha:$sha, conclusion:$result,
                     status:(if $result then "completed" else "in_progress" end)};
                {workflow_runs:[run("pull_request"; null), (run("push"; null) | .head_sha = "other"),
                     if $case != "missing" then run("workflow_dispatch"; "failure") else empty end]},
                 {workflow_runs:[if $case == "active" or $case == "queued" then run("push"; null)
                                elif $case == "success" then run("push"; "success") else empty end]}'
            ;;
        repos/example/kernel/releases/latest)
            [[ $scenario == failed || $scenario == invalid ]] || return 76
            jq -cn --arg case "$scenario" '{tag_name:"build-9", draft:false, prerelease:($case == "invalid")}'
            ;;
        *) return 77 ;;
    esac
}
export -f gh sleep

check() {
    local scenario=$1 arrival=$2 expected=$3 result status=0
    result=$(scenario="$scenario" arrival="$arrival" KERNEL_TAG="${4:-}" \
        bash -ec 'declare -F gh sleep >/dev/null; poll=0; source ./select-kernel.sh' 2>/dev/null) || status=$?
    if [[ $result != "$expected" || ( -n $expected && $status != 0 ) || ( -z $expected && $status == 0 ) ]]; then
        echo "Kernel selection failed for $scenario at $arrival: '$result', exit $status" >&2
        exit 1
    fi
}

check pinned - build-15 build-15
check pinned - '' build-01
check pinned - '' main
check immediate 0 build-10
check active 1 build-10
check queued 2 build-10
check queued 4 ''
check success 5 build-10
check missing 5 build-10
check missing - ''
check success - ''
check failed - build-9
check invalid - ''
check api-error - ''
echo "Kernel release selection checks passed"
