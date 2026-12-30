#!/bin/sh
# Runs the suite against a throwaway platform. Two halves, side by side, each on its own instance.
set -u
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1

run() {
    name=$1; shift
    export SLIPWAY_INSTANCE="slipway-$name" POSTGRES_PASSWORD=test-only
    export SLIPWAY_ALLOWED_REPOS="$(for r in a b c d e f g h; do printf 'file:///repos/%s.git,' $r; done)"
    export SLIPWAY_LEASE_SECONDS=4
    dc="docker compose --env-file tests/test.env -p $SLIPWAY_INSTANCE -f compose.yml -f compose.test.yml"
    $dc up -d --wait --quiet-pull --scale worker=$WORKERS >/dev/null 2>&1 || $dc logs --tail 30
    $dc run --rm -T tests python -m pytest -q -p no:cacheprovider "$@" 2>&1
    code=$?
    [ $code -eq 0 ] || $dc logs --tail 40 worker
    # Only this instance's labelled app containers and networks, then its own compose project.
    $dc run --rm -T tests python -m tests.teardown 2>/dev/null
    $dc --profile '*' down -v -t 2 >/dev/null 2>&1
    return $code
}

SLIPWAY_INSTANCE=slipway-test POSTGRES_PASSWORD=x SLIPWAY_ALLOWED_REPOS=x \
    docker compose --env-file tests/test.env -f compose.yml build -q || exit 1
if [ $# -gt 0 ]; then WORKERS=4; run test "$@"; exit; fi

# Tests that restart parts of the platform get an instance to themselves.
WORKERS=2; run test-disrupt -m disruptive tests >"${TMPDIR:-/tmp}/slipway-disrupt.out" 2>&1 & other=$!
WORKERS=4; run test -n 6 -m "not disruptive" tests; a=$?
wait $other; b=$?
cat "${TMPDIR:-/tmp}/slipway-disrupt.out"
exit $((a || b))
