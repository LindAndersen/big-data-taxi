"""Publish archived weather.forecast JSON Lines when their issue time is reached."""

import argparse
import json
import os
import time
from datetime import datetime
from itertools import groupby
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from kafka import KafkaProducer


def timestamp(value):
    instant = datetime.fromisoformat(value)
    if instant.utcoffset() is None:
        raise ValueError(f"Expected timestamp with UTC offset: {value}")
    return instant


def revisions(archive):
    previous_issue = None
    with archive.open() as records:
        for line in records:
            event = json.loads(line)
            issued = timestamp(event["fetched_at"])
            valid = timestamp(event["forecast_for"])
            if event["event_type"] != "weather.forecast" or issued > valid:
                raise ValueError("Expected a forecast issued by the start of its target hour")
            if previous_issue is not None and issued < previous_issue:
                raise ValueError("Forecast archive must be ordered by issue time")
            previous_issue = issued
            yield issued, event


def clock_snapshot(clock_url):
    while True:
        try:
            with urlopen(clock_url, timeout=5) as response:
                return json.load(response)
        except (URLError, TimeoutError, ValueError, KeyError) as error:
            print(f"Waiting for simulation clock: {error}", flush=True)
        time.sleep(1)


def wait_until_issued(clock_url, issued, generation):
    while True:
        clock = clock_snapshot(clock_url)
        if clock["generation"] != generation:
            return False
        if clock["running"] and timestamp(clock["asOf"]) >= issued:
            return True
        time.sleep(1)


def replay(archive, checkpoint, clock_url, producer, topic, generation):
    last_issue = timestamp(checkpoint.read_text().strip()) if checkpoint.exists() else None
    for issued, group in groupby(revisions(archive), key=lambda row: row[0]):
        if last_issue is not None and issued <= last_issue:
            continue
        if not wait_until_issued(clock_url, issued, generation):
            return
        pending = [
            producer.send(topic, json.dumps({**event, "simulation_generation": generation}).encode())
            for _, event in group
        ]
        for delivery in pending:
            delivery.get(timeout=60)
        temporary = checkpoint.with_suffix(".tmp")
        temporary.write_text(issued.isoformat())
        temporary.replace(checkpoint)
        print(f"Published {len(pending)} forecasts issued at {issued.isoformat()}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--checkpoint", required=True, type=Path)
    args = parser.parse_args()
    producer = KafkaProducer(bootstrap_servers=os.environ["KAFKA_BOOTSTRAP_SERVERS"], acks="all")
    try:
        clock_url = os.environ["SIMULATION_CLOCK_URL"]
        previous = None
        while True:
            generation = clock_snapshot(clock_url)["generation"]
            if generation == previous:
                time.sleep(1)
                continue
            checkpoint = (args.checkpoint.with_name(f"{args.checkpoint.stem}-{generation}{args.checkpoint.suffix}")
                          if generation else args.checkpoint)
            replay(args.archive, checkpoint, clock_url, producer,
                   os.environ["KAFKA_WEATHER_TOPIC"], generation)
            previous = generation
    finally:
        producer.close(timeout=10)
