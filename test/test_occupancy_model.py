import math
import unittest
from datetime import datetime, timedelta, timezone

from ml.occupancy_model import create_occupancy_forecast, occupancy_features


def make_snapshots(start: datetime, count: int) -> list[dict]:
    snapshots = []
    interval = timedelta(minutes=15)
    for index in range(count):
        recorded_at = start + index * interval
        local_time = recorded_at.astimezone()
        weekday_offset = -12 if local_time.weekday() >= 5 else 0
        occupancy = round(
            50
            + 25 * math.sin(2 * math.pi * local_time.hour / 24)
            + weekday_offset
        )
        snapshots.append(
            {
                "recordedAt": recorded_at.isoformat().replace("+00:00", "Z"),
                "totalSlots": 100,
                "occupiedSlots": occupancy,
            }
        )
    return snapshots


class OccupancyModelTests(unittest.TestCase):
    def test_features_encode_cyclical_time_and_occupancy(self) -> None:
        features = occupancy_features(
            datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc), 60, 45
        )
        self.assertEqual(len(features), 6)
        self.assertAlmostEqual(features[0], 0.6)
        self.assertAlmostEqual(features[1], 0.45)

    def test_returns_no_forecast_until_recent_history_is_sufficient(self) -> None:
        now = datetime(2026, 1, 20, 12, 0, tzinfo=timezone.utc)
        snapshots = make_snapshots(now - timedelta(days=2), 2 * 24 * 4)
        result = create_occupancy_forecast(snapshots, now)
        self.assertEqual(result["status"], "collecting")
        self.assertEqual(result["forecasts"], [])

    def test_old_history_cannot_replace_the_recent_collection_window(self) -> None:
        now = datetime(2026, 1, 20, 12, 0, tzinfo=timezone.utc)
        old_history = make_snapshots(now - timedelta(days=20), 14 * 24 * 4)
        recent_fragments = make_snapshots(now - timedelta(hours=5), 19)
        result = create_occupancy_forecast(old_history + recent_fragments, now)
        self.assertEqual(result["status"], "collecting")
        self.assertEqual(result["forecasts"], [])

    def test_forecast_uses_chronological_holdout_and_returns_six_bounded_hours(self) -> None:
        now = datetime(2026, 1, 20, 12, 0, tzinfo=timezone.utc)
        snapshots = make_snapshots(now - timedelta(days=14), 14 * 24 * 4)
        result = create_occupancy_forecast(snapshots, now)

        self.assertEqual(result["status"], "ready")
        self.assertEqual(len(result["forecasts"]), 6)
        self.assertGreater(result["trainingSamples"], result["validationSamples"])
        self.assertGreaterEqual(result["validationMae"], 0)
        self.assertEqual(result["trainingWindow"]["from"], snapshots[0]["recordedAt"])
        self.assertTrue(
            all(
                0 <= forecast["occupancy"] <= 100
                and 0 <= forecast["availableSlots"] <= 100
                for forecast in result["forecasts"]
            )
        )


if __name__ == "__main__":
    unittest.main()
