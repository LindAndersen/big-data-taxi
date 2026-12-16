"""Publish consecutive monthly Yellow Taxi files, resuming after Kafka acknowledgements."""
import argparse
import io
import json
import math
import os
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from zoneinfo import ZoneInfo

import duckdb
from fastavro import parse_schema, schemaless_writer


STATE = Path("/state")
# AVRO_SCHEMA_DIR in the cluster (the chart's avro-schemas ConfigMap); the repo copy locally.
SCHEMAS = Path(os.environ.get("AVRO_SCHEMA_DIR") or
               Path(__file__).resolve().parents[2] / "deploy/helm/taxi-platform/files/avro")
TAXI_SCHEMA = parse_schema(json.loads((SCHEMAS / "taxi_pickup.avsc").read_text()))


def avro(event, schema=TAXI_SCHEMA):
    """Plain Avro binary (no Schema Registry header); the stream reads the same schema."""
    out = io.BytesIO()
    schemaless_writer(out, schema, event)
    return out.getvalue()
FIRST = datetime(2025, 1, 1)
NEW_YORK = ZoneInfo("America/New_York")


def atomic_write(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as out:
        json.dump(value, out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)


def read_state(path, default):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


class ReplayClock:
    def __init__(self, origin, speed_file):
        self.origin = origin
        self.speed_file = speed_file
        self.last = time.monotonic()
        self.elapsed = 0.0
        self.next_check = self.last
        self.speed = 1.0

    def wait(self, pickup):
        target = (pickup - self.origin).total_seconds()
        while True:
            now = time.monotonic()
            self.elapsed += (now - self.last) * self.speed
            self.last = now
            if now >= self.next_check:
                self.speed = read_state(self.speed_file, 1.0)
                self.next_check = now + 1
            remaining = target - self.elapsed
            if remaining <= 0:
                return
            time.sleep(min(remaining / self.speed, self.next_check - now))


class ReplayReset(Exception):
    """The simulation clock moved to a new run."""


class SharedReplayClock:
    def __init__(self, url):
        self.url = url
        self.next_check = 0.0
        self.as_of = None
        self.running = False
        self.generation = 0

    def snapshot(self):
        while True:
            try:
                with urlopen(self.url, timeout=5) as response:
                    return json.load(response)
            except (URLError, TimeoutError, ValueError) as error:
                print(f"Waiting for simulation clock: {error}", flush=True)
                time.sleep(1)

    def select_generation(self, previous=None):
        while True:
            generation = self.snapshot()["generation"]
            if generation != previous:
                self.generation = generation
                self.next_check = 0
                return generation
            time.sleep(1)

    def wait(self, pickup):
        target = pickup.replace(tzinfo=NEW_YORK).timestamp()
        while True:
            now = time.monotonic()
            if now >= self.next_check:
                snapshot = self.snapshot()
                if snapshot["generation"] != self.generation:
                    raise ReplayReset()
                self.as_of = datetime.fromisoformat(snapshot["asOf"]).timestamp()
                self.running = snapshot["running"]
                self.next_check = time.monotonic() + 1
            if self.running and self.as_of is not None and target <= self.as_of:
                return
            time.sleep(max(0, self.next_check - time.monotonic()))


def publish_month(path, month, after, end, clock, producer, topic, checkpoint, generation=0):
    pending = []
    saved_at = time.monotonic()

    def commit():
        for future in pending:
            future.get(timeout=60)
        atomic_write(checkpoint, [month, pickup.isoformat(), number])
        pending.clear()

    with duckdb.connect() as db:
        rows = db.execute("""
            SELECT file_row_number, tpep_pickup_datetime, VendorID, PULocationID
            FROM read_parquet(?, file_row_number=true)
            WHERE (tpep_pickup_datetime, file_row_number) > (?, ?)
              AND tpep_pickup_datetime < ?
            ORDER BY tpep_pickup_datetime, file_row_number
        """, [str(path), *after, end])
        while batch := rows.fetchmany(2048):
            for number, pickup, vendor, zone in batch:
                clock.wait(pickup)
                event = dict(event_id=f"{month}/{number}", event_type="taxi.pickup",
                             simulation_generation=generation,
                             tpep_pickup_datetime=pickup, VendorID=vendor,
                             PULocationID=zone)
                pending.append(producer.send(topic, value=avro(event)))
                if len(pending) >= 500 or time.monotonic() - saved_at >= 2:
                    commit()
                    saved_at = time.monotonic()
        if pending:
            commit()


def replay(hdfs, directory, clock, producer, generation):
    listing = subprocess.check_output(hdfs + ["-ls", "-C", directory], text=True)
    paths = set(listing.splitlines())
    checkpoint = STATE / (f"checkpoint-{generation}.json" if generation else "checkpoint.json")
    month, stamp, number = read_state(checkpoint, ["2025-01", FIRST.isoformat(), -1])
    start = datetime.strptime(month, "%Y-%m")
    after = datetime.fromisoformat(stamp), number
    while True:
        source = f"{directory}/yellow_tripdata_{month}.parquet"
        if source not in paths:
            if any(p > source for p in paths if p.startswith(directory + "/yellow_tripdata_")
                   and p.endswith(".parquet")) or start == FIRST:
                raise ValueError(f"Missing monthly input: {source}")
            print(f"Finished available input before {month}", flush=True)
            return
        end = datetime(start.year + (start.month == 12), start.month % 12 + 1, 1)
        print(f"Replaying {source} after {after}", flush=True)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rides.parquet"
            size = int(subprocess.check_output(hdfs + ["-stat", "%b", source]))
            with path.open("wb") as out:
                subprocess.run(hdfs + ["-cat", source], stdout=out, check=True)
            if path.stat().st_size != size:
                raise IOError(f"Incomplete HDFS transfer: {source}")
            if clock is None:
                clock = ReplayClock(after[0], STATE / "speed.json")
            publish_month(path, month, after, end, clock, producer,
                          os.environ["KAFKA_TAXI_TOPIC"], checkpoint, generation)
        month = end.strftime("%Y-%m")
        atomic_write(checkpoint, [month, end.isoformat(), -1])
        start, after = end, (end, -1)


def run():
    from kafka import KafkaProducer

    hdfs = ["kubectl", "-n", "bd-gr-02", "exec", "taxi-platform-namenode-0", "--",
            "/opt/hadoop/bin/hdfs", "dfs"]
    directory = os.environ["HDFS_RAW_TAXI_PATH"].rstrip("/")
    clock_url = os.environ.get("SIMULATION_CLOCK_URL")
    producer = KafkaProducer(bootstrap_servers=os.environ["KAFKA_BOOTSTRAP_SERVERS"],
                             acks="all", max_in_flight_requests_per_connection=1)
    try:
        if not clock_url:
            replay(hdfs, directory, None, producer, 0)
            return
        clock = SharedReplayClock(clock_url)
        generation = clock.select_generation()
        while True:
            try:
                replay(hdfs, directory, clock, producer, generation)
            except ReplayReset:
                generation = clock.select_generation()
            else:
                generation = clock.select_generation(previous=generation)
    finally:
        producer.close(timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--set-speed", type=float)
    args = parser.parse_args()
    if args.set_speed is not None:
        if os.environ.get("SIMULATION_CLOCK_URL"):
            parser.error("Set the shared simulation speed through the System API.")
        if not math.isfinite(args.set_speed) or args.set_speed <= 0:
            parser.error("Speed must be finite and positive")
        atomic_write(STATE / "speed.json", args.set_speed)
        print(f"Replay speed: {args.set_speed:g}x")
    else:
        import fcntl
        with (STATE / "writer.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            run()
