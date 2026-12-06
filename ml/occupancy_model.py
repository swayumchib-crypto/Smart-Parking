import math
from datetime import datetime, timedelta, timezone
from typing import Any

from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error, mean_squared_error


HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
MINIMUM_HISTORY_DAYS = 7
MINIMUM_TRAINING_SAMPLES = 100
MINIMUM_RECENT_SNAPSHOTS = MINIMUM_HISTORY_DAYS * 24 * 4 * 0.5
VALIDATION_GAP_SAMPLES = 24 * 4


def parse_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def occupancy_features(
    target_time: datetime, current_occupancy: float, previous_occupancy: float
) -> list[float]:
    local_time = target_time.astimezone()
    hour = local_time.hour + local_time.minute / 60
    weekday = local_time.weekday()
    return [
        current_occupancy / 100,
        previous_occupancy / 100,
        math.sin(2 * math.pi * hour / 24),
        math.cos(2 * math.pi * hour / 24),
        math.sin(2 * math.pi * weekday / 7),
        math.cos(2 * math.pi * weekday / 7),
    ]


def build_training_samples(
    snapshots: list[dict[str, Any]],
) -> tuple[dict[datetime, float], list[dict[str, Any]]]:
    occupancy_by_time: dict[datetime, float] = {}
    for snapshot in snapshots:
        try:
            recorded_at = parse_datetime(snapshot["recordedAt"])
            total_slots = int(snapshot["totalSlots"])
            occupied_slots = int(snapshot["occupiedSlots"])
        except (KeyError, TypeError, ValueError):
            continue
        if total_slots <= 0 or occupied_slots < 0 or occupied_slots > total_slots:
            continue
        occupancy_by_time[recorded_at] = occupied_slots / total_slots * 100

    samples = []
    for recorded_at in sorted(occupancy_by_time):
        previous_occupancy = occupancy_by_time.get(recorded_at - HOUR)
        target_occupancy = occupancy_by_time.get(recorded_at + HOUR)
        if previous_occupancy is None or target_occupancy is None:
            continue
        target_time = recorded_at + HOUR
        samples.append(
            {
                "time": target_time,
                "features": occupancy_features(
                    target_time, occupancy_by_time[recorded_at], previous_occupancy
                ),
                "target": target_occupancy,
            }
        )
    return occupancy_by_time, samples


def empty_forecast(days_covered: int, training_samples: int) -> dict[str, Any]:
    return {
        "status": "collecting",
        "minimumDays": MINIMUM_HISTORY_DAYS,
        "daysCovered": min(MINIMUM_HISTORY_DAYS, days_covered),
        "trainingSamples": training_samples,
        "validationSamples": 0,
        "validationMae": None,
        "validationRmse": None,
        "forecasts": [],
    }


def create_occupancy_forecast(
    snapshots: list[dict[str, Any]], now: datetime
) -> dict[str, Any]:
    ordered_snapshots = sorted(
        (
            snapshot
            for snapshot in snapshots
            if int(snapshot.get("totalSlots", 0)) > 0
        ),
        key=lambda snapshot: parse_datetime(snapshot["recordedAt"]),
    )
    occupancy_by_time, samples = build_training_samples(ordered_snapshots)
    history_window_start = now - 7 * DAY
    recent_snapshots = [
        snapshot
        for snapshot in ordered_snapshots
        if history_window_start
        <= parse_datetime(snapshot["recordedAt"])
        <= now
    ]
    recent_samples = [
        sample
        for sample in samples
        if history_window_start <= sample["time"] <= now
    ]
    recent_days = {sample["time"].date() for sample in recent_samples}
    result = empty_forecast(len(recent_days), len(samples))

    if (
        len(recent_days) < MINIMUM_HISTORY_DAYS
        or len(recent_snapshots) < MINIMUM_RECENT_SNAPSHOTS
        or len(recent_samples) < MINIMUM_TRAINING_SAMPLES
        or len(samples) < MINIMUM_TRAINING_SAMPLES
    ):
        return result

    split_index = int(len(samples) * 0.8)
    training_samples = samples[: max(0, split_index - VALIDATION_GAP_SAMPLES)]
    validation_samples = samples[split_index:]
    if len(training_samples) < MINIMUM_TRAINING_SAMPLES or not validation_samples:
        return result

    training_features = [sample["features"] for sample in training_samples]
    training_targets = [sample["target"] for sample in training_samples]
    validation_features = [sample["features"] for sample in validation_samples]
    validation_targets = [sample["target"] for sample in validation_samples]

    validation_model = Ridge(alpha=1.0, fit_intercept=True)
    validation_model.fit(training_features, training_targets)
    validation_predictions = validation_model.predict(validation_features)
    validation_mae = mean_absolute_error(validation_targets, validation_predictions)
    validation_rmse = math.sqrt(
        mean_squared_error(validation_targets, validation_predictions)
    )

    final_model = Ridge(alpha=1.0, fit_intercept=True)
    final_model.fit(
        [sample["features"] for sample in samples],
        [sample["target"] for sample in samples],
    )

    latest_snapshot = ordered_snapshots[-1]
    latest_time = parse_datetime(latest_snapshot["recordedAt"])
    previous_occupancy = occupancy_by_time.get(latest_time - HOUR)
    if previous_occupancy is None:
        return result

    current_occupancy = occupancy_by_time[latest_time]
    forecasts = []
    for hour in range(1, 7):
        target_time = latest_time + hour * HOUR
        features = occupancy_features(target_time, current_occupancy, previous_occupancy)
        occupancy = float(final_model.predict([features])[0])
        occupancy = max(0.0, min(100.0, occupancy))
        forecasts.append(
            {
                "at": target_time.isoformat().replace("+00:00", "Z"),
                "occupancy": round(occupancy, 1),
                "availableSlots": round(
                    int(latest_snapshot["totalSlots"]) * (100 - occupancy) / 100
                ),
            }
        )
        previous_occupancy, current_occupancy = current_occupancy, occupancy

    return {
        **result,
        "status": "ready",
        "validationSamples": len(validation_samples),
        "validationMae": round(float(validation_mae), 2),
        "validationRmse": round(float(validation_rmse), 2),
        "forecasts": forecasts,
        "trainedAt": now.isoformat().replace("+00:00", "Z"),
        "trainingWindow": {
            "from": ordered_snapshots[0].get("recordedAt"),
            "to": latest_snapshot.get("recordedAt"),
        },
    }
