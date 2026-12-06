import os
import sqlite3
import tempfile
import unittest
from datetime import timedelta
from http.cookies import SimpleCookie
from pathlib import Path
from unittest.mock import patch

import server
from fastapi import HTTPException, Response
from seed_demo_data import SAMPLE_SPACES, seed_demo_data


class PortalApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database_path = server.DATABASE_PATH
        server.DATABASE_PATH = Path(self.temporary_directory.name) / "test.db"
        self.environment = patch.dict(
            os.environ,
            {
                "ADMIN_USERNAME": "parkadmin",
                "ADMIN_EMAIL": "admin@example.com",
                "ADMIN_PASSWORD": "test-admin-password-123",
                "DEVICE_API_KEY": "test-device-api-key-that-is-long-enough",
                "ADMIN_LOCAL_ONLY": "true",
                "DATABASE_URL": "",
            },
        )
        self.environment.start()
        server.initialize_database()
        server.bootstrap_admin_user()

    def tearDown(self) -> None:
        server.DATABASE_PATH = self.database_path
        self.environment.stop()
        self.temporary_directory.cleanup()

    def request(self, token: str | None = None, address: str = "127.0.0.1"):
        headers = []
        if token:
            headers.append(
                (b"cookie", f"{server.SESSION_COOKIE}={token}".encode("ascii"))
            )
        return server.Request(
            {
                "type": "http",
                "method": "GET",
                "headers": headers,
                "client": (address, 12345),
            }
        )

    def token_from(self, response: Response) -> str:
        cookie = SimpleCookie()
        cookie.load(response.headers["set-cookie"])
        return cookie[server.SESSION_COOKIE].value

    def register_user(self, username: str = "driver1") -> tuple[dict, str]:
        response = Response()
        user = server.register_user(
            server.RegistrationPayload(
                username=username,
                email=f"{username}@example.com",
                password="a-strong-password-123",
            ),
            response,
        )
        return user, self.token_from(response)

    def admin_token(self) -> str:
        response = Response()
        server.login_user(
            server.LoginPayload(
                identifier="parkadmin",
                password="test-admin-password-123",
            ),
            response,
        )
        return self.token_from(response)

    def test_postgres_sql_keeps_json_alias_case_and_converts_parameters(self) -> None:
        translated = server.translate_postgres_sql(
            "SELECT slot_id AS slotId, status AS status FROM slots WHERE slot_id = ?"
        )
        self.assertEqual(
            translated,
            'SELECT slot_id AS "slotId", status AS status FROM slots WHERE slot_id = %s',
        )

    def add_available_slot(self, admin_token: str, threshold: float = 80.0) -> None:
        server.add_slot(
            server.NewSlotPayload(
                slotId="A01",
                zone="North",
                category="standard",
                thresholdCm=threshold,
                active=True,
            ),
            self.request(admin_token),
        )

    def test_registration_login_and_session_cookie(self) -> None:
        user, token = self.register_user()
        self.assertEqual(user["role"], "user")
        self.assertEqual(server.current_user(self.request(token))["username"], "driver1")

        with server.connect_database() as connection:
            password_hash = connection.execute(
                "SELECT password_hash FROM users WHERE username = 'driver1'"
            ).fetchone()["password_hash"]
        self.assertNotEqual(password_hash, "a-strong-password-123")
        self.assertTrue(server.verify_password("a-strong-password-123", password_hash))

        login_response = Response()
        logged_in = server.login_user(
            server.LoginPayload(
                identifier="DRIVER1",
                password="a-strong-password-123",
            ),
            login_response,
        )
        self.assertEqual(logged_in["id"], user["id"])
        self.assertEqual(
            server.current_user(self.request(self.token_from(login_response)))["id"],
            user["id"],
        )

    def test_threshold_occupancy_and_booking_conflicts(self) -> None:
        admin_token = self.admin_token()
        self.add_available_slot(admin_token, threshold=80)
        server.save_reading(
            {"slotId": "A01", "distanceCm": 120, "recordedAt": server.utc_now().isoformat().replace("+00:00", "Z")}
        )
        self.assertEqual(server.slot_rows()[0]["status"], "available")

        _, user_token = self.register_user()
        booking = server.create_booking(
            server.BookingPayload(slotId="A01", durationHours=1, vehicle="ABC 123"),
            self.request(user_token),
        )
        with self.assertRaises(HTTPException) as duplicate:
            server.create_booking(
                server.BookingPayload(slotId="A01", durationHours=2, vehicle="XYZ 999"),
                self.request(user_token),
            )
        self.assertEqual(duplicate.exception.status_code, 409)

        server.cancel_booking(booking["id"], self.request(user_token))
        server.save_reading(
            {"slotId": "A01", "distanceCm": 70, "recordedAt": server.utc_now().isoformat().replace("+00:00", "Z")}
        )
        self.assertEqual(server.slot_rows()[0]["status"], "occupied")
        with self.assertRaises(HTTPException) as occupied:
            server.create_booking(
                server.BookingPayload(slotId="A01", durationHours=1, vehicle="ABC 123"),
                self.request(user_token),
            )
        self.assertEqual(occupied.exception.status_code, 409)

    def test_booking_rejects_stale_sensor_and_admin_is_local_only(self) -> None:
        admin_token = self.admin_token()
        self.add_available_slot(admin_token)
        recorded_at = (server.utc_now() - timedelta(minutes=6)).isoformat().replace("+00:00", "Z")
        server.save_reading({"slotId": "A01", "distanceCm": 120, "recordedAt": recorded_at})
        _, user_token = self.register_user()
        with self.assertRaises(HTTPException) as stale:
            server.create_booking(
                server.BookingPayload(slotId="A01", durationHours=1, vehicle="ABC 123"),
                self.request(user_token),
            )
        self.assertEqual(stale.exception.status_code, 409)

        server.require_admin(self.request(admin_token))
        with self.assertRaises(HTTPException) as remote:
            server.require_admin(self.request(admin_token, address="203.0.113.12"))
        self.assertEqual(remote.exception.status_code, 404)

    def test_remote_admin_requires_an_admin_session(self) -> None:
        admin_token = self.admin_token()
        _, user_token = self.register_user()
        with patch.dict(os.environ, {"ADMIN_LOCAL_ONLY": "false"}):
            user = server.require_admin(
                self.request(admin_token, address="203.0.113.12")
            )
            self.assertEqual(user["role"], "admin")
            with self.assertRaises(HTTPException) as denied:
                server.require_admin(
                    self.request(user_token, address="203.0.113.12")
                )
        self.assertEqual(denied.exception.status_code, 403)

    def test_demo_seed_preserves_real_sensor_and_isolated_history(self) -> None:
        sample_count, reading_count = seed_demo_data("A01")
        self.assertEqual(sample_count, 20)
        self.assertEqual(reading_count, 20 * 7 * 24 * 4)
        self.assertEqual(seed_demo_data("A01"), (20, 0))

        slots = {slot["id"]: slot for slot in server.slot_rows(active_only=False)}
        self.assertFalse(slots["A01"]["isDemo"])
        self.assertEqual(slots["A01"]["status"], "unknown")
        self.assertTrue(all(slots[slot_id]["isDemo"] for slot_id, _, _ in SAMPLE_SPACES))
        self.assertFalse(any(slots[slot_id]["sensorOnline"] for slot_id, _, _ in SAMPLE_SPACES))
        self.assertIsNone(server.capture_occupancy_snapshot())

        admin_token = self.admin_token()
        analytics = server.admin_analytics(self.request(admin_token))
        self.assertEqual(analytics["realReadings"], 0)
        self.assertGreater(analytics["syntheticReadings"], 0)
        self.assertEqual(
            analytics["syntheticReadings"],
            sum(day["syntheticReadings"] for day in analytics["daily"]),
        )

        with self.assertRaises(ValueError):
            server.save_reading(
                {
                    "slotId": SAMPLE_SPACES[0][0],
                    "distanceCm": 120,
                    "recordedAt": server.utc_now().isoformat().replace("+00:00", "Z"),
                }
            )
        _, user_token = self.register_user()
        with self.assertRaises(HTTPException) as sample_booking:
            server.create_booking(
                server.BookingPayload(
                    slotId=SAMPLE_SPACES[0][0],
                    durationHours=1,
                    vehicle="ABC 123",
                ),
                self.request(user_token),
            )
        self.assertEqual(sample_booking.exception.status_code, 409)

    def test_legacy_sensor_database_migrates_as_real_data(self) -> None:
        legacy_path = Path(self.temporary_directory.name) / "legacy.db"
        legacy_connection = sqlite3.connect(legacy_path)
        try:
            connection = legacy_connection
            connection.executescript(
                """
                CREATE TABLE slots (
                    slot_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    distance_cm REAL NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE readings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    slot_id TEXT NOT NULL REFERENCES slots(slot_id),
                    status TEXT NOT NULL,
                    distance_cm REAL NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                INSERT INTO slots VALUES ('A01', 'available', 120, '2026-12-06T10:00:00Z');
                INSERT INTO readings (slot_id, status, distance_cm, recorded_at)
                VALUES ('A01', 'available', 120, '2026-12-06T10:00:00Z');
                """
            )
        finally:
            legacy_connection.close()

        current_path = server.DATABASE_PATH
        server.DATABASE_PATH = legacy_path
        try:
            server.initialize_database()
            with server.connect_database() as connection:
                reading_source = connection.execute(
                    "SELECT source FROM readings"
                ).fetchone()["source"]
                demo_flag = connection.execute(
                    "SELECT is_demo FROM slot_configs WHERE slot_id = 'A01'"
                ).fetchone()["is_demo"]
            self.assertEqual(reading_source, "real")
            self.assertEqual(demo_flag, 0)
        finally:
            server.DATABASE_PATH = current_path

    def test_public_prediction_includes_real_weekday_averages(self) -> None:
        admin_token = self.admin_token()
        self.add_available_slot(admin_token)
        now = server.utc_now()
        server.save_reading(
            {
                "slotId": "A01",
                "distanceCm": 120,
                "recordedAt": now.isoformat().replace("+00:00", "Z"),
            }
        )
        with server.connect_database() as connection:
            for day_offset in range(7):
                timestamp = (now - timedelta(days=day_offset)).isoformat().replace(
                    "+00:00", "Z"
                )
                weekday = (now - timedelta(days=day_offset)).astimezone().weekday()
                connection.execute(
                    """
                    INSERT INTO occupancy_snapshots
                        (recorded_at, total_slots, occupied_slots)
                    VALUES (?, 2, ?)
                    """,
                    (timestamp, weekday % 2),
                )

        result = server.get_predictions()
        self.assertEqual(result["status"], "collecting")
        self.assertEqual(len(result["weeklyAverage"]["days"]), 7)
        self.assertTrue(
            all(day["sampleCount"] == 1 for day in result["weeklyAverage"]["days"])
        )
        self.assertTrue(
            all(day["averageBusyPct"] is not None for day in result["weeklyAverage"]["days"])
        )


if __name__ == "__main__":
    unittest.main()
