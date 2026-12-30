#!/bin/sh
# Runs the suite against a throwaway platform. Two halves, side by side, each on its own instance.
# ./test.sh measure  runs the measurements instead, with production timings.
set -u
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1

run() {
    name=$1; shift
    export SLIPWAY_INSTANCE="slipway-$name"
    export SLIPWAY_ALLOWED_REPOS="$(for r in a b c d e f g h i j k l m n o p q d2; do printf 'file:///repos/%s.git,' $r; done)"
    [ "$1" = measure ] || export SLIPWAY_LEASE_SECONDS=4 SLIPWAY_HEALTH_TIMEOUT=8 SLIPWAY_RECONCILE_SECONDS=2 SLIPWAY_LOG_LIMIT_BYTES=100000
    export SLIPWAY_HTTP_PORT=$PORT
    dc="docker compose --env-file tests/test.env -p $SLIPWAY_INSTANCE -f compose.yml -f compose.test.yml"
    $dc build -q >/dev/null 2>&1 || return 1  # every instance has its own image names, so none may go stale
    $dc up -d --wait --quiet-pull --scale worker=$WORKERS db caddy api worker >/dev/null 2>&1 || $dc logs --tail 30
    if [ "$1" = measure ]; then $dc run --rm -T tests python -m bench.measure
    else $dc run --rm -T tests python -m pytest -q -p no:cacheprovider "$@" 2>&1; fi
    code=$?
    [ $code -eq 0 ] || $dc logs --tail 40 worker
    $dc stop -t 1 worker >/dev/null 2>&1  # or it would repair what the teardown removes
    # Only this instance's labelled app containers and networks, then its own compose project.
    $dc run --rm -T tests python -m tests.teardown 2>/dev/null
    $dc --profile '*' down -v -t 2 >/dev/null 2>&1
    return $code
}

docker build -q -t slipway-test-setup --target base . >/dev/null || exit 1
for line in $(docker run --rm slipway-test-setup python -m slipway.cli init --out - --password test-password); do
    export "${line?}"  # throwaway secrets, new on every run
done
if [ "${1:-}" = measure ]; then WORKERS=6; PORT=8093; run bench measure; exit; fi
if [ $# -gt 0 ]; then WORKERS=4; PORT=8091; run test "$@"; exit; fi

# Tests that restart parts of the platform get an instance to themselves.
WORKERS=2; PORT=8092; run test-disrupt -m disruptive tests >"${TMPDIR:-/tmp}/slipway-disrupt.out" 2>&1 & other=$!
WORKERS=4; PORT=8091; run test -n 6 -m "not disruptive" tests; a=$?
wait $other; b=$?
cat "${TMPDIR:-/tmp}/slipway-disrupt.out"
exit $((a || b))
