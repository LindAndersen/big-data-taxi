"""Export Central Park forecasts from Open-Meteo's fixed-lead archive."""

import argparse
import json
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import urlencode
from urllib.request import urlopen

from forecast import FIELDS, NYC

LEAD_DAYS = tuple(range(1, 8))  # 1- to 7-day-ahead forecasts: a 7-day prediction horizon


def load_month(start, end):
    hourly = ",".join(f"{field}_previous_day{lead}" for lead in LEAD_DAYS for field in FIELDS)
    query = urlencode({
        "latitude": 40.7829, "longitude": -73.9654, "models": "gfs_global",
        "hourly": hourly, "start_date": start, "end_date": end,
        "timezone": "GMT", "timeformat": "unixtime",
    })
    with urlopen(f"https://previous-runs-api.open-meteo.com/v1/forecast?{query}", timeout=60) as response:
        return json.load(response)["hourly"]


def archive(start, end):
    first = datetime.combine(start, time.min, NYC)
    last = datetime.combine(end + timedelta(days=1), time.min, NYC)
    current = first.astimezone(timezone.utc).date()
    last_utc_day = (last.astimezone(timezone.utc) - timedelta(seconds=1)).date()
    events = []
    while current <= last_utc_day:
        through = min(current + timedelta(days=30), last_utc_day)
        hourly = load_month(current, through)
        for i, stamp in enumerate(hourly["time"]):
            valid = datetime.fromtimestamp(stamp, timezone.utc)
            if not first <= valid < last:
                continue
            for lead in LEAD_DAYS:
                weather = {
                    name: hourly[f"{field}_previous_day{lead}"][i]
                    for field, name in FIELDS.items()
                }
                if all(value is None for value in weather.values()):
                    continue
                available = valid - timedelta(days=lead)
                target = valid.astimezone(NYC).isoformat()
                events.append({
                    "event_type": "weather.forecast",
                    "event_id": f"central-park/{target}/lead-{lead}d",
                    "forecast_for": target,
                    "fetched_at": available.isoformat(),
                    "availability_basis": "open-meteo-fixed-lead",
                    "source": "Open-Meteo Previous Runs (GFS)",
                    "location": "NYC Central Park",
                    **weather,
                })
        current = through + timedelta(days=1)
    return sorted(events, key=lambda event: (event["fetched_at"], event["forecast_for"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat, help="Last New York date to include")
    args = parser.parse_args()
    if args.end < args.start:
        parser.error("--end must be on or after --start")
    events = archive(args.start, args.end)
    if not events:
        raise SystemExit("No forecasts found in the requested date range")
    for event in events:
        print(json.dumps(event, allow_nan=False))
