#!/usr/bin/env python3
"""pg_flamegraph - Generate flame graphs from PostgreSQL query execution using perf."""

import argparse
import getpass
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time


SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
FLAMEGRAPH_DIR = os.path.join(SCRIPT_DIR, "vendor", "FlameGraph")
STACKCOLLAPSE = os.path.join(FLAMEGRAPH_DIR, "stackcollapse-perf.pl")
FLAMEGRAPH_PL = os.path.join(FLAMEGRAPH_DIR, "flamegraph.pl")


def check_prerequisites():
    """Check that perf and FlameGraph tools are available."""
    if not shutil.which("perf"):
        print("Error: 'perf' not found in PATH.", file=sys.stderr)
        print("Install it with: sudo apt install linux-perf  (or linux-tools-common)", file=sys.stderr)
        sys.exit(1)

    if not os.path.isfile(STACKCOLLAPSE) or not os.path.isfile(FLAMEGRAPH_PL):
        print("Error: FlameGraph tools not found in vendor/FlameGraph/", file=sys.stderr)
        print("Run:  git clone https://github.com/brendangregg/FlameGraph.git vendor/FlameGraph", file=sys.stderr)
        sys.exit(1)


def parse_args():
    parser = argparse.ArgumentParser(
        prog="pg_flamegraph",
        description="Generate a CPU flame graph for a PostgreSQL query using perf.",
    )
    parser.add_argument("sql", metavar="SQL", help="SQL query to profile")
    parser.add_argument("-H", "--host", default="localhost", help="PG host (default: localhost)")
    parser.add_argument("-p", "--port", type=int, default=5432, help="PG port (default: 5432)")
    parser.add_argument("-d", "--dbname", default="postgres", help="database (default: postgres)")
    parser.add_argument("-U", "--username", default=getpass.getuser(), help="PG user (default: current OS user)")
    parser.add_argument("-o", "--output", default="flamegraph.svg", help="output SVG path (default: flamegraph.svg)")
    parser.add_argument("-F", "--freq", type=int, default=999, help="sampling frequency Hz (default: 999)")
    parser.add_argument("-t", "--title", default=None, help="flamegraph title")
    parser.add_argument("--repeat", type=int, default=1, metavar="N", help="repeat SQL N times (default: 1)")
    parser.add_argument("--keep-tmp", action="store_true", help="keep intermediate files (perf.data etc.)")
    return parser.parse_args()


def main():
    args = parse_args()
    check_prerequisites()

    title = args.title or f"pg_flamegraph: {args.sql[:50]}"
    tmpdir = tempfile.mkdtemp(prefix="pg_flamegraph_")
    perf_data = os.path.join(tmpdir, "perf.data")
    perf_proc = None
    conn = None

    try:
        import psycopg2

        # 1. Connect to PostgreSQL and get backend PID
        conn = psycopg2.connect(
            host=args.host,
            port=args.port,
            dbname=args.dbname,
            user=args.username,
        )
        conn.autocommit = True
        backend_pid = conn.info.backend_pid
        print(f"Connected to PG (backend PID: {backend_pid})")

        # 2. Start perf record
        perf_cmd = [
            "perf", "record", "-g",
            "--call-graph", "dwarf",
            "-F", str(args.freq),
            "-p", str(backend_pid),
            "-o", perf_data,
        ]
        print(f"Starting perf: {' '.join(perf_cmd)}")
        perf_proc = subprocess.Popen(
            perf_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        # 3. Wait for perf to attach
        time.sleep(0.1)

        # Check if perf started successfully
        ret = perf_proc.poll()
        if ret is not None:
            stderr = perf_proc.stderr.read().decode()
            print(f"Error: perf exited immediately (code {ret})", file=sys.stderr)
            print(stderr, file=sys.stderr)
            if "perf_event_paranoid" in stderr or "Permission" in stderr or "permission" in stderr:
                print("\nHint: try one of:", file=sys.stderr)
                print("  sudo sysctl kernel.perf_event_paranoid=-1", file=sys.stderr)
                print("  sudo sh -c 'echo -1 > /proc/sys/kernel/perf_event_paranoid'", file=sys.stderr)
                print("  or run this script with sudo", file=sys.stderr)
            sys.exit(1)

        # 4. Execute the SQL
        print(f"Executing SQL ({args.repeat}x): {args.sql[:80]}...")
        cur = conn.cursor()
        for i in range(args.repeat):
            cur.execute(args.sql)
        cur.close()
        print("SQL execution completed.")

        # 5. Stop perf
        perf_proc.send_signal(signal.SIGINT)
        perf_proc.wait(timeout=10)
        perf_stderr = perf_proc.stderr.read().decode()
        perf_proc = None  # mark as handled

        if not os.path.isfile(perf_data):
            print("Error: perf.data was not created.", file=sys.stderr)
            print(perf_stderr, file=sys.stderr)
            sys.exit(1)

        perf_data_size = os.path.getsize(perf_data)
        print(f"perf.data size: {perf_data_size} bytes")

        # 6. perf script -> check output -> stackcollapse -> flamegraph
        print("Generating flame graph...")
        perf_script_result = subprocess.run(
            ["perf", "script", "-i", perf_data],
            capture_output=True,
            timeout=30,
        )
        script_output = perf_script_result.stdout
        if not script_output or not script_output.strip():
            print("No samples collected - the query finished too fast for perf to capture any data.", file=sys.stderr)
            print("Hint: use --repeat N to run the query multiple times and accumulate samples.", file=sys.stderr)
            sys.exit(0)

        stackcollapse = subprocess.run(
            ["perl", STACKCOLLAPSE],
            input=script_output,
            capture_output=True,
            timeout=30,
        )

        flamegraph = subprocess.run(
            ["perl", FLAMEGRAPH_PL, "--title", title],
            input=stackcollapse.stdout,
            capture_output=True,
            timeout=30,
        )

        if flamegraph.returncode != 0:
            print(f"Error: flamegraph.pl failed (code {flamegraph.returncode})", file=sys.stderr)
            print(flamegraph.stderr.decode(), file=sys.stderr)
            sys.exit(1)

        # 7. Write SVG output
        output_path = os.path.abspath(args.output)
        with open(output_path, "wb") as f:
            f.write(flamegraph.stdout)

        svg_size = os.path.getsize(output_path)
        print(f"Flame graph written to: {output_path} ({svg_size} bytes)")

    except ImportError:
        print("Error: psycopg2 not installed. Run: pip install psycopg2-binary", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        # Clean up perf if still running
        if perf_proc is not None:
            try:
                perf_proc.send_signal(signal.SIGINT)
                perf_proc.wait(timeout=5)
            except Exception:
                perf_proc.kill()
                perf_proc.wait()
        sys.exit(1)
    finally:
        if conn is not None:
            conn.close()
        if not args.keep_tmp:
            shutil.rmtree(tmpdir, ignore_errors=True)
        else:
            print(f"Temporary files kept in: {tmpdir}")


if __name__ == "__main__":
    main()
