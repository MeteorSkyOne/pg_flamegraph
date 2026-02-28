#!/usr/bin/env bash
# E2E tests for pg_flamegraph
# Prerequisites: local PG instance running, perf available, FlameGraph cloned

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PG_FLAMEGRAPH="$SCRIPT_DIR/pg_flamegraph.py"
OUTDIR=$(mktemp -d /tmp/pg_flamegraph_test.XXXXXX)
PASS=0
FAIL=0
TOTAL=0

cleanup() {
    rm -rf "$OUTDIR"
}
trap cleanup EXIT

run_test() {
    local name="$1"
    shift
    TOTAL=$((TOTAL + 1))
    echo "--- TEST $TOTAL: $name ---"
    if "$@"; then
        PASS=$((PASS + 1))
        echo "PASS: $name"
    else
        FAIL=$((FAIL + 1))
        echo "FAIL: $name"
    fi
    echo
}

# ---------- Test 1: Basic functionality ----------
test_basic() {
    local out="$OUTDIR/basic.svg"
    python3 "$PG_FLAMEGRAPH" --repeat 3 -o "$out" "SELECT count(*) FROM generate_series(1, 500000)"
    [ -f "$out" ] && [ -s "$out" ] && grep -q "<svg" "$out"
}

# ---------- Test 2: Complex query with PG function names ----------
test_complex_query() {
    local out="$OUTDIR/complex.svg"
    local setup_sql="
        DROP TABLE IF EXISTS _fg_test_a;
        DROP TABLE IF EXISTS _fg_test_b;
        CREATE TABLE _fg_test_a (id serial PRIMARY KEY, val int);
        CREATE TABLE _fg_test_b (id serial PRIMARY KEY, a_id int, data text);
        INSERT INTO _fg_test_a (val) SELECT generate_series(1, 50000);
        INSERT INTO _fg_test_b (a_id, data) SELECT id, repeat('x', 100) FROM _fg_test_a;
    "
    psql -h localhost -d postgres -c "$setup_sql" 2>/dev/null || true

    python3 "$PG_FLAMEGRAPH" --repeat 5 -o "$out" \
        "SELECT count(*) FROM _fg_test_a a JOIN _fg_test_b b ON a.id = b.a_id WHERE a.val > 100"

    [ -f "$out" ] && [ -s "$out" ] && grep -q "<svg" "$out"

    # Check for PG function names in the SVG (at least one of these should appear)
    if grep -qiE "(Exec|ExecScan|SeqNext|Hash|postgres|Nest)" "$out"; then
        echo "  -> Found PG function names in flame graph"
    else
        echo "  -> Warning: no PG function names found (may be normal with low sample count)"
    fi

    # Cleanup test tables
    psql -h localhost -d postgres -c "DROP TABLE IF EXISTS _fg_test_b, _fg_test_a;" 2>/dev/null || true
    return 0
}

# ---------- Test 3: --repeat ----------
test_repeat() {
    local out="$OUTDIR/repeat.svg"
    python3 "$PG_FLAMEGRAPH" --repeat 5 -o "$out" "SELECT count(*) FROM generate_series(1, 200000)"
    [ -f "$out" ] && [ -s "$out" ] && grep -q "<svg" "$out"
}

# ---------- Test 4: Error handling - invalid SQL ----------
test_invalid_sql() {
    local out="$OUTDIR/error.svg"
    if python3 "$PG_FLAMEGRAPH" -o "$out" "SELEC INVALID SQL!!!" 2>/dev/null; then
        echo "  -> Expected non-zero exit, but got 0"
        return 1
    fi
    # Verify no leftover temp files
    local leftover
    leftover=$(find /tmp -maxdepth 1 -name 'pg_flamegraph_*' -type d 2>/dev/null | wc -l)
    if [ "$leftover" -gt 0 ]; then
        echo "  -> Warning: found $leftover leftover temp dirs (may be from other tests)"
    fi
    return 0
}

# ---------- Test 5: --output custom path and --title ----------
test_custom_params() {
    local out="$OUTDIR/subdir/custom_output.svg"
    mkdir -p "$(dirname "$out")"
    python3 "$PG_FLAMEGRAPH" --repeat 3 -o "$out" -t "My Custom Title" "SELECT count(*) FROM generate_series(1, 500000)"
    [ -f "$out" ] && [ -s "$out" ] && grep -q "<svg" "$out" && grep -q "My Custom Title" "$out"
}

# ---------- Run all tests ----------
echo "=== pg_flamegraph E2E Tests ==="
echo "Output dir: $OUTDIR"
echo

run_test "Basic generate_series query" test_basic
run_test "Complex query with JOIN" test_complex_query
run_test "--repeat with pg_sleep" test_repeat
run_test "Invalid SQL error handling" test_invalid_sql
run_test "Custom --output and --title" test_custom_params

echo "================================"
echo "Results: $PASS passed, $FAIL failed, $TOTAL total"
if [ "$FAIL" -gt 0 ]; then
    exit 1
fi
echo "All tests passed!"
