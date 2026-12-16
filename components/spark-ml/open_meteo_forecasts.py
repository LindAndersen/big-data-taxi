"""Forecasts as they were known at the simulation time, from Open-Meteo's Previous Runs API.

The API stores what the GFS model forecast for each hour 1 to 7 days in advance
(`<variable>_previous_day<N>`). A forecast with lead N for target hour V is taken to
have been available at V - N days (Open-Meteo does not publish the exact run time).
The API returns every lead for every hour, so the caller must only use forecasts
issued by the simulation time; `issued_between` does that filtering.
"""

import json
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from urllib.request import urlopen

URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
LATITUDE, LONGITUDE = 40.7829, -73.9654  # Central Park, like the NOAA station
MODEL = "gfs_global"
LEADS = range(1, 8)
# Open-Meteo variable -> ml_ready_weather_forecasts column (Celsius, mm, %, km/h: the
# training units)
FIELDS = {
    "temperature_2m": "temperature",
    "precipitation": "precipitation",
    "relative_humidity_2m": "humidity",
    "wind_speed_10m": "wind_speed",
}
CHUNK_DAYS = 16  # target days per request; one request covers about two simulated weeks


def fetch(start, end):
    """Hourly rows for target dates start..end (UTC, inclusive):
    {(valid_hour, lead): {column: value}}. Hours with a missing value are skipped."""
    hourly = ",".join(f"{field}_previous_day{lead}" for lead in LEADS for field in FIELDS)
    query = urlencode({
        "latitude": LATITUDE, "longitude": LONGITUDE, "models": MODEL, "hourly": hourly,
        "start_date": start.isoformat(), "end_date": end.isoformat(),
        "timezone": "GMT", "timeformat": "unixtime",
    })
    with urlopen(f"{URL}?{query}", timeout=60) as response:
        data = json.load(response)["hourly"]
    rows = {}
    for index, epoch in enumerate(data["time"]):
        valid = datetime.fromtimestamp(epoch, timezone.utc)
        for lead in LEADS:
            values = {column: data[f"{field}_previous_day{lead}"][index]
                      for field, column in FIELDS.items()}
            if all(value is not None for value in values.values()):
                rows[valid, lead] = values
    return rows


class PreviousRuns:
    """Caches fetched days, so the API is called about once per two simulated weeks."""

    def __init__(self, fetcher=fetch, retry_seconds=60):
        self.fetcher = fetcher
        self.retry_seconds = retry_seconds
        self.days = {}  # target date -> {(valid_hour, lead): values}
        self.failed_at = None

    def _ensure(self, first, last):
        day = first
        while day <= last:
            if day not in self.days:
                end = day + timedelta(days=CHUNK_DAYS - 1)
                rows = self.fetcher(day, end)
                for offset in range(CHUNK_DAYS):
                    self.days.setdefault(day + timedelta(days=offset), {})
                for (valid, lead), values in rows.items():
                    self.days.setdefault(valid.date(), {})[valid, lead] = values
                print(f"Fetched Open-Meteo previous runs for {day} to {end}", flush=True)
            day += timedelta(days=1)

    def issued_between(self, after, until, first_valid):
        """Forecasts with after < issued_at <= until and valid_hour >= first_valid, as
        (valid_hour, issued_at, temperature, precipitation, humidity, wind_speed).
        Returns None if Open-Meteo could not be reached (retried after a pause)."""
        if self.failed_at is not None and time.monotonic() - self.failed_at < self.retry_seconds:
            return None
        lowest = first_valid if after is None else max(first_valid, after + timedelta(days=1))
        highest = until + timedelta(days=max(LEADS))
        try:
            self._ensure(lowest.date(), highest.date())
        except OSError as error:  # URLError, timeouts and HTTP errors
            print(f"Open-Meteo unavailable, retrying in {self.retry_seconds}s: {error}", flush=True)
            self.failed_at = time.monotonic()
            return None
        self.failed_at = None
        forecasts = []
        day = lowest.date()
        while day <= highest.date():
            for (valid, lead), values in self.days[day].items():
                issued = valid - timedelta(days=lead)
                if valid >= first_valid and (after is None or issued > after) and issued <= until:
                    forecasts.append((valid, issued, *(values[c] for c in FIELDS.values())))
            day += timedelta(days=1)
        return sorted(forecasts, key=lambda row: (row[1], row[0]))


def _example():
    """Print the forecasts known at the start of the simulation (for a manual check)."""
    start = datetime(2025, 1, 1, 5, tzinfo=timezone.utc)
    for row in PreviousRuns().issued_between(None, start, start)[:10]:
        print(row)


if __name__ == "__main__":
    _example()
