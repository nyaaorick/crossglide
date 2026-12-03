# Read a distribution decision from reviewed main while the MSI is still on the runner.
# The caller exports the returned JSON only to the gate process.
set -eu
record="packaging/release/windows/approvals/${GITHUB_RUN_ID:?}-${GITHUB_RUN_ATTEMPT:?}.json"
deadline=$((SECONDS + ${1:-0}))
echo "Reading distribution decision from main at $record" >&2
while :; do
    git fetch --quiet --no-tags --depth=1 origin refs/heads/main
    if git cat-file -e "FETCH_HEAD:$record" 2>/dev/null; then
        echo "Distribution decision read at $(git rev-parse FETCH_HEAD):$record" >&2
        git show "FETCH_HEAD:$record"
        exit
    fi
    if (( SECONDS >= deadline )); then
        echo "No decision on main at $record" >&2
        exit 1
    fi
    sleep 30
done
