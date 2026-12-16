import io
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import duckdb
from fastavro import schemaless_reader

import continuous as replay


class ContinuousReplayTests(unittest.TestCase):
    def test_speed_change_during_gap(self):
        now = 0

        def advance(seconds):
            nonlocal now
            now += seconds

        with (
            patch.object(replay.time, "monotonic", lambda: now),
            patch.object(replay.time, "sleep", advance),
            patch.object(replay, "read_state", lambda *_: 1 if now < 2 else 4),
        ):
            clock = replay.ReplayClock(datetime(2025, 1, 1), None)
            clock.wait(datetime(2025, 1, 1, 0, 0, 10))
            self.assertEqual(now, 4)

    def test_resume_and_month_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rides.parquet"
            cursor = Path(tmp) / "checkpoint.json"
            jan = datetime(2025, 1, 1)
            feb = datetime(2025, 2, 1)
            mar = datetime(2025, 3, 1)
            with duckdb.connect() as db:
                db.execute("""
                    CREATE TABLE rides AS SELECT ts AS tpep_pickup_datetime,
                        1 AS VendorID, 2 AS PULocationID
                    FROM (VALUES (?::TIMESTAMP), (?), (?)) t(ts)
                """, [jan, jan, feb])
                db.execute("COPY rides TO ? (FORMAT PARQUET)", [str(path)])
            producer = Mock()
            clock = Mock()

            def send(month, after, end):
                replay.publish_month(path, month, after, end, clock, producer, "taxi", cursor)
                ids = [schemaless_reader(io.BytesIO(c.kwargs["value"]), replay.TAXI_SCHEMA, None)["event_id"]
                       for c in producer.send.call_args_list]
                producer.send.reset_mock()
                return ids

            self.assertEqual(send("2025-01", (jan, 0), feb), ["2025-01/1"])
            month, stamp, row = json.loads(cursor.read_text())
            self.assertEqual(send(month, (datetime.fromisoformat(stamp), row), feb), [])
            producer.send.return_value.get.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                send("2025-02", (feb, -1), mar)
            self.assertEqual(json.loads(cursor.read_text())[0], "2025-01")
            producer.send.reset_mock()
            producer.send.return_value.get.side_effect = None
            self.assertEqual(send("2025-02", (feb, -1), mar), ["2025-02/2"])


if __name__ == "__main__":
    unittest.main()
