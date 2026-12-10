"""Replay Central Park NOAA LCD hourly observations on the shared clock."""

import argparse
import csv
import json
import os
import re
from datetime import datetime, timedelta, timezone
from itertools import groupby
from pathlib import Path

from kafka import KafkaProducer

from replay_archive import timestamp, wait_until_issued


LOCAL_STANDARD_TIME = timezone(timedelta(hours=-5))
FIELDS = {
    "HourlyDryBulbTemperature": "temperature_c",
    "HourlyPrecipitation": "precipitation_mm",
    "HourlyRelativeHumidity": "relative_humidity_pct",
    "HourlyWindSpeed": "wind_speed_mps",
}


def numeric(value):
    cleaned = re.sub(r"[^0-9.\-]", "", value or "")
    try:
        return float(cleaned) if cleaned else None
    except ValueError:
        return None


def reports(files):
    previous_time = None
    for path in sorted(files):
        with path.open(newline="", encoding="utf-8-sig") as file:
            for row in csv.DictReader(file):
                report_type = row["REPORT_TYPE"].strip()
                if report_type != "FM-15":
                    continue
                observed = datetime.fromisoformat(row["DATE"]).replace(
                    tzinfo=LOCAL_STANDARD_TIME
                ).astimezone(timezone.utc)
                if previous_time is not None and observed < previous_time:
                    raise ValueError(f"{path} contains NOAA reports out of timestamp order")
                previous_time = observed
                readings = {target: numeric(row.get(source)) for source, target in FIELDS.items()}
                if (row.get("HourlyPrecipitation") or "").strip() == "T":
                    readings["precipitation_mm"] = 0.0
                yield observed, {
                    "event_type": "weather.observation",
                    "event_id": f"central-park/{observed.isoformat()}/{report_type}",
                    "observed_at": observed.isoformat(),
                    "report_type": report_type,
                    "present_weather": row.get("HourlyPresentWeatherType") or None,
                    "sky_conditions": row.get("HourlySkyConditions") or None,
                    **readings,
                }


def replay(files, checkpoint, clock_url, producer, topic):
    last_observed = timestamp(checkpoint.read_text().strip()) if checkpoint.exists() else None
    for observed, group in groupby(reports(files), key=lambda item: item[0]):
        if last_observed is not None and observed <= last_observed:
            continue
        wait_until_issued(clock_url, observed)
        for _, event in group:
            producer.send(topic, json.dumps(event, allow_nan=False).encode()).get(timeout=60)
        temporary = checkpoint.with_suffix(".tmp")
        temporary.write_text(observed.isoformat())
        temporary.replace(checkpoint)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args()
    producer = KafkaProducer(bootstrap_servers=os.environ["KAFKA_BOOTSTRAP_SERVERS"], acks="all")
    try:
        replay(args.files, args.checkpoint, os.environ["SIMULATION_CLOCK_URL"], producer,
               os.environ["KAFKA_WEATHER_TOPIC"])
    finally:
        producer.close(timeout=10)


if __name__ == "__main__":
    main()
