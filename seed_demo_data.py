from datetime import datetime, timedelta, timezone
import re

import server


REAL_SENSOR_ID = "A01"
SAMPLE_SPACES = (
    ("A02", "North", "accessible"),
    ("A03", "North", "standard"),
    ("A04", "North", "standard"),
    ("A05", "Central", "standard"),
    ("A06", "Central", "ev"),
    ("A07", "South", "standard"),
    ("A08", "South", "standard"),
    ("B01", "North", "standard"),
    ("B02", "North", "ev"),
    ("B03", "North", "standard"),
    ("B04", "Central", "standard"),
    ("B05", "Central", "accessible"),
    ("B06", "South", "standard"),
    ("B07", "South", "standard"),
    ("C01", "North", "standard"),
    ("C02", "North", "standard"),
    ("C03", "Central", "ev"),
    ("C04", "Central", "standard"),
    ("C05", "South", "standard"),
    ("C06", "South", "standard"),
)
HISTORY_INTERVALS = 7 * 24 * 4
SAMPLE_INTERVAL = timedelta(minutes=15)


def sample_reading(slot_index: int, recorded_at: datetime) -> tuple[str, float]:
    is_peak = 8 <= recorded_at.hour < 12 or 13 <= recorded_at.hour < 18
    is_evening_rush = 17 <= recorded_at.hour < 19 and recorded_at.weekday() < 5
    occupied = (
        (is_peak and (slot_index + recorded_at.hour) % 4 != 0)
        or (is_evening_rush and slot_index % 3 == 0)
    )
    if occupied:
        return "occupied", 35.0 + ((slot_index * 7 + recorded_at.hour) % 30)
    return "available", 95.0 + ((slot_index * 11 + recorded_at.hour) % 45)


def seed_demo_data(real_sensor_id: str = REAL_SENSOR_ID) -> tuple[int, int]:
    if not re.fullmatch(r"[ABC]\d{2}", real_sensor_id):
        raise ValueError("The real sensor ID must use the A01-C99 slot format.")
    if any(slot_id == real_sensor_id for slot_id, _, _ in SAMPLE_SPACES):
        raise ValueError("The real sensor ID conflicts with a configured sample space.")

    now = datetime.now(timezone.utc)
    latest = now.replace(second=0, microsecond=0)
    latest -= timedelta(minutes=latest.minute % 15)
    first = latest - (HISTORY_INTERVALS - 1) * SAMPLE_INTERVAL
    demo_ids = [slot_id for slot_id, _, _ in SAMPLE_SPACES]
    added_readings = 0

    with server.connect_database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        real_config = connection.execute(
            "SELECT is_demo FROM slot_configs WHERE slot_id = ?",
            (real_sensor_id,),
        ).fetchone()
        if real_config and real_config["is_demo"]:
            raise RuntimeError(f"Refusing to overwrite sample slot {real_sensor_id}.")

        placeholders = ",".join("?" for _ in demo_ids)
        configured = {
            row["slot_id"]: bool(row["is_demo"])
            for row in connection.execute(
                f"SELECT slot_id, is_demo FROM slot_configs WHERE slot_id IN ({placeholders})",
                demo_ids,
            )
        }
        occupied_ids = {
            row["slot_id"]
            for row in connection.execute(
                f"SELECT slot_id FROM slots WHERE slot_id IN ({placeholders})",
                demo_ids,
            )
        }
        conflicts = [
            slot_id
            for slot_id in demo_ids
            if configured.get(slot_id) is False
            or (slot_id in occupied_ids and slot_id not in configured)
        ]
        if conflicts:
            raise RuntimeError(
                "Sample IDs already belong to real slots: " + ", ".join(conflicts)
            )

        connection.execute(
            """
            INSERT INTO slot_configs
                (slot_id, zone, category, threshold_cm, active, is_demo, created_at)
            VALUES (?, 'General', 'standard', ?, 1, 0, ?)
            ON CONFLICT(slot_id) DO NOTHING
            """,
            (
                real_sensor_id,
                server.DEFAULT_THRESHOLD_CM,
                now.isoformat().replace("+00:00", "Z"),
            ),
        )
        for slot_id, zone, category in SAMPLE_SPACES:
            connection.execute(
                """
                INSERT INTO slot_configs
                    (slot_id, zone, category, threshold_cm, active, is_demo, created_at)
                VALUES (?, ?, ?, ?, 1, 1, ?)
                ON CONFLICT(slot_id) DO NOTHING
                """,
                (
                    slot_id,
                    zone,
                    category,
                    server.DEFAULT_THRESHOLD_CM,
                    now.isoformat().replace("+00:00", "Z"),
                ),
            )

        existing_readings = {
            (row["slot_id"], row["recorded_at"])
            for row in connection.execute(
                f"""
                SELECT slot_id, recorded_at FROM readings
                WHERE source = 'demo' AND slot_id IN ({placeholders})
                """,
                demo_ids,
            )
        }
        reading_rows = []
        latest_statuses = []
        for slot_index, (slot_id, _, _) in enumerate(SAMPLE_SPACES):
            slot_status = "available"
            distance_cm = server.DEFAULT_THRESHOLD_CM + 20
            for sample_index in range(HISTORY_INTERVALS):
                recorded_at = first + sample_index * SAMPLE_INTERVAL
                status, distance = sample_reading(slot_index, recorded_at)
                timestamp = recorded_at.isoformat().replace("+00:00", "Z")
                if (slot_id, timestamp) not in existing_readings:
                    reading_rows.append((slot_id, status, distance, timestamp, "demo"))
                if sample_index == HISTORY_INTERVALS - 1:
                    slot_status = status
                    distance_cm = distance
            latest_statuses.append(
                (
                    slot_id,
                    slot_status,
                    distance_cm,
                    latest.isoformat().replace("+00:00", "Z"),
                )
            )

        connection.executemany(
            """
            INSERT INTO slots (slot_id, status, distance_cm, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(slot_id) DO UPDATE SET
                status = excluded.status,
                distance_cm = excluded.distance_cm,
                updated_at = excluded.updated_at
            """,
            latest_statuses,
        )
        connection.executemany(
            """
            INSERT INTO readings (slot_id, status, distance_cm, recorded_at, source)
            VALUES (?, ?, ?, ?, ?)
            """,
            reading_rows,
        )
        added_readings = len(reading_rows)

    return len(SAMPLE_SPACES), added_readings


def main() -> None:
    server.initialize_database()
    slots, readings = seed_demo_data()
    print(
        f"Kept real sensor {REAL_SENSOR_ID} untouched; "
        f"prepared {slots} sample spaces and added {readings} synthetic readings."
    )


if __name__ == "__main__":
    main()
