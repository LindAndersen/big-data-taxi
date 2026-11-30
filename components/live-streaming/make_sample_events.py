"""
Print fake events as JSON lines, to test the streaming job before the real replay exists.

    python make_sample_events.py taxi    > taxi.jsonl      # 3 hours of trips
    python make_sample_events.py weather > weather.jsonl   # 3 hourly readings
"""
import json
import random
import sys
from datetime import datetime, timedelta

START = datetime(2025, 1, 15, 16, 0)  # New York clock time
HOURS = 3
TRIPS_PER_HOUR = 500
ZONES = [43, 48, 79, 161, 162, 230, 236, 237]  # a few Manhattan zones

kind = sys.argv[1] if len(sys.argv) > 1 else "taxi"

if kind == "taxi":
    times = [START + timedelta(seconds=random.randrange(HOURS * 3600))
             for _ in range(HOURS * TRIPS_PER_HOUR)]
    for t in sorted(times):
        print(json.dumps({"pickup_at": t.isoformat(sep=" "), "zone_id": random.choice(ZONES)}))
else:
    for h in range(HOURS):
        print(json.dumps({
            "observed_at": (START + timedelta(hours=h, minutes=51)).isoformat(sep=" "),
            "temperature": round(random.uniform(25, 40), 1),
            "precipitation": 0.0,
            "humidity": float(random.randint(40, 90)),
            "wind_speed": float(random.randint(3, 15)),
        }))
