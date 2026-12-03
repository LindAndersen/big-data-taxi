"""Fetch seven full days of hourly Central Park forecasts starting tomorrow."""
import json
from datetime import datetime, time, timedelta, timezone
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo

NYC = ZoneInfo("America/New_York")
FIELDS = {
    "temperature_2m": "temperature_c",
    "relative_humidity_2m": "humidity_pct",
    "precipitation": "precipitation_mm",
    "wind_speed_10m": "wind_speed_kmh",
}


def forecast():
    tomorrow = datetime.now(NYC).date() + timedelta(days=1)
    start = datetime.combine(tomorrow, time.min, NYC).astimezone(timezone.utc)
    end = datetime.combine(tomorrow + timedelta(days=7), time.min, NYC).astimezone(timezone.utc)
    query = urlencode({
        "latitude": 40.7829, "longitude": -73.9654, "hourly": ",".join(FIELDS),
        "start_date": start.date(), "end_date": end.date(), "timezone": "GMT",
        "timeformat": "unixtime",
    })
    with urlopen(f"https://api.open-meteo.com/v1/forecast?{query}", timeout=30) as response:
        hourly = json.load(response)["hourly"]
    fetched = datetime.now(timezone.utc).isoformat()
    events = []
    for row in zip(hourly["time"], *(hourly[key] for key in FIELDS), strict=True):
        instant = datetime.fromtimestamp(row[0], timezone.utc)
        if start <= instant < end:
            local = instant.astimezone(NYC).isoformat()
            events.append(dict(event_type="weather.forecast", event_id=f"central-park/{local}",
                               location="NYC Central Park", source="Open-Meteo",
                               forecast_for=local, fetched_at=fetched,
                               **dict(zip(FIELDS.values(), row[1:]))))
    expected = range(int(start.timestamp()), int(end.timestamp()), 3600)
    actual = [datetime.fromisoformat(event["forecast_for"]).timestamp() for event in events]
    if actual != list(expected):
        raise ValueError(f"Incomplete seven-day forecast starting {tomorrow}")
    return events


if __name__ == "__main__":
    for event in forecast():
        print(json.dumps(event, allow_nan=False))
