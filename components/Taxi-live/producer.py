"""Replay Yellow Taxi pickups from the platform's HDFS files."""
import argparse
import json
import math
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

import duckdb


def arguments():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--month", required=True, help="YYYY-MM, starting in 2025")
    p.add_argument("--start", help="Inclusive NYC local time (DDTHH:MM or full ISO timestamp)")
    p.add_argument("--end", help="Exclusive NYC local time (DDTHH:MM or full ISO timestamp)")
    p.add_argument("--speed", type=float, default=1)
    p.add_argument("--preview", action="store_true", help="Write events to stdout")
    p.add_argument("--namespace", default="bd-gr-02")
    p.add_argument("--release", default="taxi-platform")
    p.add_argument("--file", type=Path, help="Use a local copy of the selected month")
    a = p.parse_args()
    try:
        first = datetime.strptime(a.month, "%Y-%m")
        following = datetime(first.year + (first.month == 12), first.month % 12 + 1, 1)
    except ValueError:
        p.error("Invalid month")
    if first.year < 2025 or first.strftime("%Y-%m") != a.month:
        p.error("Expected YYYY-MM from 2025 onwards")

    def local_time(value, default, option):
        if value is None:
            return default
        if len(value) > 2 and value[2] == "T":
            value = f"{a.month}-{value}"
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            p.error(f"{option} expects DDTHH:MM or a full ISO timestamp")

    a.start = local_time(a.start, first, "--start")
    a.end = local_time(a.end, following, "--end")
    if a.start.tzinfo or a.end.tzinfo or not first <= a.start < a.end <= following:
        p.error("Select local times within the chosen month (end exclusive)")
    if not math.isfinite(a.speed) or a.speed <= 0:
        p.error("Speed must be finite and positive")
    return a


def replay(a, path, output):
    with duckdb.connect() as db:
        rows = db.execute("""
            SELECT file_row_number, tpep_pickup_datetime, VendorID, PULocationID
            FROM read_parquet(?, file_row_number=true)
            WHERE tpep_pickup_datetime >= ? AND tpep_pickup_datetime < ?
            ORDER BY tpep_pickup_datetime, file_row_number
        """, [str(path), a.start, a.end])
        origin = time.monotonic()
        count = 0
        while batch := rows.fetchmany(2048):
            for number, pickup, vendor, zone in batch:
                target = origin + (pickup - a.start).total_seconds() / a.speed
                time.sleep(max(0, target - time.monotonic()))
                event = dict(event_id=f"{a.month}/{number}", event_type="taxi.pickup",
                             tpep_pickup_datetime=pickup.isoformat(), VendorID=vendor,
                             PULocationID=zone)
                print(json.dumps(event), file=output, flush=True)
                count += 1
        print(f"{count} pickups", file=sys.stderr)


def main():
    a = arguments()
    kubectl = ["kubectl", "-n", a.namespace]
    missing = f"Can't watch the future: no taxi dataset found for {a.month}"
    with tempfile.TemporaryDirectory() as tmp:
        path = a.file
        source = str(path)
        if path is None:
            path = Path(tmp) / f"yellow_tripdata_{a.month}.parquet"
            source = f"/raw/taxi/{path.name}"
            hdfs = kubectl + ["exec", f"{a.release}-namenode-0", "--",
                              "/opt/hadoop/bin/hdfs", "dfs"]
            exists = subprocess.run(hdfs + ["-test", "-e", source],
                                    capture_output=True, text=True)
            # kubectl can report the HDFS command's exit status on stderr.
            if exists.returncode == 1 and exists.stderr.strip() in (
                "", "command terminated with exit code 1"
            ) and not exists.stdout.strip():
                raise SystemExit(f"{missing} at {source}.")
            if exists.returncode:
                raise SystemExit(f"Could not check HDFS input {source}: "
                                 f"{exists.stderr.strip() or exists.stdout.strip() or exists.returncode}")
            stat = subprocess.run(hdfs + ["-stat", "%b", source],
                                  capture_output=True, text=True)
            if stat.returncode:
                raise SystemExit(f"Could not get HDFS file size for {source}: "
                                 f"{stat.stderr.strip() or stat.returncode}")
            try:
                expected_size = int(stat.stdout.strip())
            except ValueError:
                raise SystemExit(f"Invalid HDFS file size for {source}: {stat.stdout.strip()}")
            for attempt in range(1, 4):
                with path.open("wb") as dest:
                    transfer = subprocess.run(hdfs + ["-cat", source], stdout=dest)
                size = path.stat().st_size
                if transfer.returncode == 0 and size == expected_size:
                    break
                problem = (f"received {size} of {expected_size} bytes "
                           f"(exit code {transfer.returncode})")
                if attempt < 3:
                    print(f"HDFS download failed for {source}: {problem}. Retrying.",
                          file=sys.stderr)
                    time.sleep(attempt)
            else:
                raise SystemExit(f"HDFS download failed for {source} after 3 attempts: "
                                 f"{problem}. Try --file with a known-good local copy.")
        try:
            with path.open("rb") as parquet:
                header = parquet.read(4)
                size = parquet.seek(0, 2)
                if size >= 12:
                    parquet.seek(-4, 2)
                valid = size >= 12 and header == parquet.read(4) == b"PAR1"
        except FileNotFoundError as exc:
            raise SystemExit(f"{missing} at {source}.") from exc
        except OSError as exc:
            raise SystemExit(f"Cannot read Parquet input {source}: {exc}") from exc
        if not valid:
            hint = (" Try --file with a known-good local copy to check the HDFS download."
                    if a.file is None else "")
            raise SystemExit(f"Invalid or incomplete Parquet input {source} ({size} bytes).{hint}")
        if a.preview:
            replay(a, path, sys.stdout)
            return
        raise SystemExit("The taxi topic carries Avro events published on the simulation clock; "
                         "use --preview here and continuous.py to publish.")
        topic = subprocess.check_output(kubectl + ["get", "configmap",
            f"{a.release}-pipeline-config", "-o", "jsonpath={.data.KAFKA_TAXI_TOPIC}"],
            text=True).strip()
        command = kubectl + ["exec", "-i", f"{a.release}-kafka-0", "--",
            "/opt/kafka/bin/kafka-console-producer.sh", "--bootstrap-server",
            f"{a.release}-kafka:9092", "--topic", topic, "--sync"]
        with subprocess.Popen(command, stdin=subprocess.PIPE, text=True) as proc:
            with proc.stdin:
                replay(a, path, proc.stdin)
        if proc.returncode:
            raise SystemExit("Kafka producer failed")


if __name__ == "__main__":
    main()
