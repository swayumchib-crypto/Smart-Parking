import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any, Iterator, Literal, Protocol, Sequence

import psycopg
import uvicorn
from fastapi import FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator
from psycopg.rows import dict_row

from ml.occupancy_model import create_occupancy_forecast
from security import hash_password, hash_token, new_session_token, verify_password


ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
ENV_FILE = ROOT / ".env"
SNAPSHOT_INTERVAL_SECONDS = 60
MAX_READING_AGE = timedelta(minutes=5)
SESSION_COOKIE = "smartpark_session"
SESSION_DURATION = timedelta(days=7)
DEFAULT_THRESHOLD_CM = 80.0
DEFAULT_SETTINGS = {
    "siteName": "SmartPark",
    "siteAddress": "",
    "openingHours": "Open 24 hours",
    "hourlyRate": 0.0,
    "occupancyAlertPct": 85,
}
logger = logging.getLogger("smartpark")


def load_environment_file() -> None:
    if not ENV_FILE.exists():
        return

    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$", line)
        if not match or match.group(1) in os.environ:
            continue
        value = match.group(2)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ[match.group(1)] = value


load_environment_file()
DATABASE_PATH = Path(os.environ.get("DATABASE_PATH", DATA_DIR / "parking.db"))


class DatabaseConnection(Protocol):
    def execute(
        self, query: str, parameters: Sequence[Any] = ()
    ) -> Any: ...

    def executemany(
        self, query: str, parameters: Sequence[Sequence[Any]]
    ) -> Any: ...

    def executescript(self, query: str) -> Any: ...


class PostgresConnection:
    def __init__(self, connection: psycopg.Connection) -> None:
        self.connection = connection

    def _translate(self, query: str) -> str:
        return translate_postgres_sql(query)

    def execute(self, query: str, parameters: Sequence[Any] = ()) -> Any:
        if query.strip().upper() == "BEGIN IMMEDIATE":
            query = "SELECT 1"
            parameters = ()
        translated = self._translate(query)
        if parameters:
            return self.connection.execute(translated, parameters)
        return self.connection.execute(translated)

    def executemany(
        self, query: str, parameters: Sequence[Sequence[Any]]
    ) -> Any:
        cursor = self.connection.cursor()
        return cursor.executemany(self._translate(query), parameters)

    def executescript(self, query: str) -> None:
        for statement in query.split(";"):
            if statement.strip():
                self.execute(statement)


def translate_postgres_sql(query: str) -> str:
    query = re.sub(
        r"\bAS\s+([A-Za-z_][A-Za-z0-9_]*)",
        lambda match: (
            f'AS "{match.group(1)}"'
            if (
                any(character.isupper() for character in match.group(1))
                and match.group(1) != match.group(1).upper()
            )
            else match.group(0)
        ),
        query,
    )
    return query.replace("?", "%s")


DATABASE_INTEGRITY_ERRORS = (sqlite3.IntegrityError, psycopg.IntegrityError)
DATABASE_ERRORS = (sqlite3.Error, psycopg.Error)


def uses_postgres() -> bool:
    return bool(os.environ.get("DATABASE_URL", "").strip())


def table_columns(connection: DatabaseConnection, table_name: str) -> set[str]:
    if uses_postgres():
        rows = connection.execute(
            """
            SELECT column_name FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = ?
            """,
            (table_name,),
        ).fetchall()
        return {row["column_name"] for row in rows}
    return {
        row["name"]
        for row in connection.execute(f"PRAGMA table_info({table_name})")
    }


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def validate_settings() -> tuple[int, str]:
    try:
        port = int(os.environ.get("PORT", "3000"))
    except ValueError as error:
        raise RuntimeError("PORT must be an integer between 1 and 65535.") from error
    if not 1 <= port <= 65535:
        raise RuntimeError("PORT must be an integer between 1 and 65535.")

    device_api_key = os.environ.get("DEVICE_API_KEY", "")
    if (
        len(device_api_key) < 32
        or device_api_key.startswith("replace-with-")
        or not device_api_key.isascii()
    ):
        raise RuntimeError(
            "Set DEVICE_API_KEY in .env to a random ASCII secret of at least 32 characters."
        )

    admin_username = os.environ.get("ADMIN_USERNAME", "").strip()
    admin_password = os.environ.get("ADMIN_PASSWORD", "")
    admin_email = os.environ.get("ADMIN_EMAIL", "").strip().lower()
    if not re.fullmatch(r"[A-Za-z0-9._-]{3,30}", admin_username):
        raise RuntimeError("Set ADMIN_USERNAME in .env to a 3-30 character username.")
    if len(admin_password) < 16 or admin_password.startswith("replace-with-"):
        raise RuntimeError("Set ADMIN_PASSWORD in .env to a private password of at least 16 characters.")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", admin_email):
        raise RuntimeError("Set ADMIN_EMAIL in .env to the administrator email address.")
    return port, device_api_key


@contextmanager
def connect_database() -> Iterator[DatabaseConnection]:
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if database_url:
        connection = psycopg.connect(
            database_url,
            row_factory=dict_row,
            prepare_threshold=None,
        )
        try:
            with connection:
                yield PostgresConnection(connection)
        finally:
            connection.close()
        return

    connection = sqlite3.connect(DATABASE_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            yield connection  # type: ignore[misc]
    finally:
        connection.close()


def initialize_database() -> None:
    if not uses_postgres():
        DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    identity_column = (
        "GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY"
        if uses_postgres()
        else "PRIMARY KEY AUTOINCREMENT"
    )
    slot_id_check = (
        "slot_id ~ '^[ABC][0-9][0-9]$'"
        if uses_postgres()
        else "slot_id GLOB '[ABC][0-9][0-9]'"
    )
    with connect_database() as connection:
        connection.executescript(
            f"""
            CREATE TABLE IF NOT EXISTS slots (
                slot_id TEXT PRIMARY KEY,
                status TEXT NOT NULL CHECK (status IN ('available', 'occupied')),
                distance_cm REAL NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS readings (
                id INTEGER {identity_column},
                slot_id TEXT NOT NULL REFERENCES slots(slot_id),
                status TEXT NOT NULL CHECK (status IN ('available', 'occupied')),
                distance_cm REAL NOT NULL,
                recorded_at TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'real' CHECK (source IN ('real', 'demo'))
            );

            CREATE INDEX IF NOT EXISTS readings_slot_recorded_at
                ON readings (slot_id, recorded_at DESC);

            CREATE TABLE IF NOT EXISTS slot_configs (
                slot_id TEXT PRIMARY KEY CHECK ({slot_id_check}),
                zone TEXT NOT NULL DEFAULT 'General',
                category TEXT NOT NULL DEFAULT 'standard'
                    CHECK (category IN ('standard', 'ev', 'accessible')),
                threshold_cm REAL NOT NULL DEFAULT 80
                    CHECK (threshold_cm >= 2 AND threshold_cm <= 400),
                active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
                is_demo INTEGER NOT NULL DEFAULT 0 CHECK (is_demo IN (0, 1)),
                presentation_status TEXT
                    CHECK (presentation_status IN ('available', 'unavailable')),
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS users (
                id INTEGER {identity_column},
                username TEXT NOT NULL UNIQUE,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT,
                google_subject TEXT UNIQUE,
                role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin')),
                active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS sessions_user_id ON sessions (user_id);

            CREATE TABLE IF NOT EXISTS oauth_states (
                state_hash TEXT PRIMARY KEY,
                code_verifier TEXT NOT NULL,
                expires_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS reservations (
                id INTEGER {identity_column},
                user_id INTEGER NOT NULL REFERENCES users(id),
                slot_id TEXT NOT NULL REFERENCES slot_configs(slot_id),
                vehicle TEXT NOT NULL,
                duration_hours INTEGER NOT NULL CHECK (duration_hours IN (1, 2, 4, 8)),
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'cancelled', 'completed')),
                starts_at TEXT NOT NULL,
                ends_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS reservations_user_id
                ON reservations (user_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS reservations_slot_status
                ON reservations (slot_id, status, ends_at);
            CREATE UNIQUE INDEX IF NOT EXISTS reservations_one_active_per_slot
                ON reservations (slot_id) WHERE status = 'active';

            CREATE UNIQUE INDEX IF NOT EXISTS users_username_lower
                ON users (LOWER(username));
            CREATE UNIQUE INDEX IF NOT EXISTS users_email_lower
                ON users (LOWER(email));

            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS occupancy_snapshots (
                recorded_at TEXT PRIMARY KEY,
                total_slots INTEGER NOT NULL,
                occupied_slots INTEGER NOT NULL
            );
            """
        )
        reading_columns = table_columns(connection, "readings")
        if "source" not in reading_columns:
            connection.execute(
                "ALTER TABLE readings ADD COLUMN source TEXT NOT NULL DEFAULT 'real' "
                "CHECK (source IN ('real', 'demo'))"
            )
        slot_config_columns = table_columns(connection, "slot_configs")
        if "is_demo" not in slot_config_columns:
            connection.execute(
                "ALTER TABLE slot_configs ADD COLUMN is_demo INTEGER NOT NULL DEFAULT 0 "
                "CHECK (is_demo IN (0, 1))"
            )
        if "presentation_status" not in slot_config_columns:
            connection.execute(
                "ALTER TABLE slot_configs ADD COLUMN presentation_status TEXT "
                "CHECK (presentation_status IN ('available', 'unavailable'))"
            )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS readings_source_recorded_at "
            "ON readings (source, recorded_at DESC)"
        )
        connection.execute(
            """
            INSERT INTO slot_configs (slot_id, zone, category, threshold_cm, active, created_at)
            SELECT slot_id, 'General', 'standard', ?, 1, updated_at FROM slots WHERE true
            ON CONFLICT (slot_id) DO NOTHING
            """,
            (DEFAULT_THRESHOLD_CM,),
        )
        connection.executemany(
            "INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO NOTHING",
            [(key, json.dumps(value)) for key, value in DEFAULT_SETTINGS.items()],
        )


def bootstrap_admin_user() -> None:
    username = os.environ["ADMIN_USERNAME"].strip().lower()
    email = os.environ["ADMIN_EMAIL"].strip().lower()
    password_hash = hash_password(os.environ["ADMIN_PASSWORD"])
    now = utc_now().isoformat().replace("+00:00", "Z")
    with connect_database() as connection:
        admin_exists = connection.execute(
            "SELECT 1 FROM users WHERE role = 'admin' LIMIT 1"
        ).fetchone()
        if admin_exists:
            return
        connection.execute(
            """
            INSERT INTO users (username, email, password_hash, role, created_at)
            VALUES (?, ?, ?, 'admin', ?)
            """,
            (username, email, password_hash, now),
        )


def load_settings() -> dict:
    with connect_database() as connection:
        rows = connection.execute("SELECT key, value FROM app_settings").fetchall()
    settings = DEFAULT_SETTINGS.copy()
    for row in rows:
        settings[row["key"]] = json.loads(row["value"])
    return settings


def is_loopback_request(request: Request) -> bool:
    if request.client is None:
        return False
    try:
        return ipaddress.ip_address(request.client.host).is_loopback
    except ValueError:
        return False


def require_current_user(request: Request) -> dict:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(status_code=401, detail="Please sign in.")

    now = utc_now().isoformat().replace("+00:00", "Z")
    with connect_database() as connection:
        row = connection.execute(
            """
            SELECT users.id, users.username, users.email, users.role, users.active
            FROM sessions
            JOIN users ON users.id = sessions.user_id
            WHERE sessions.token_hash = ? AND sessions.expires_at > ?
            """,
            (hash_token(token), now),
        ).fetchone()
        if not row:
            connection.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),))
            raise HTTPException(status_code=401, detail="Session expired. Please sign in again.")
        if not row["active"]:
            connection.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),))
            raise HTTPException(status_code=403, detail="This account is disabled.")
    return dict(row)


def require_admin(request: Request) -> dict:
    if os.environ.get("ADMIN_LOCAL_ONLY", "true").strip().lower() not in {"0", "false", "no"}:
        if not is_loopback_request(request):
            raise HTTPException(status_code=404, detail="Not found.")
    user = require_current_user(request)
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Administrator access required.")
    return user


def create_session(user_id: int, response: Response) -> dict:
    token = new_session_token()
    now = utc_now()
    expires_at = now + SESSION_DURATION
    with connect_database() as connection:
        connection.execute(
            "DELETE FROM sessions WHERE expires_at <= ?",
            (now.isoformat().replace("+00:00", "Z"),),
        )
        connection.execute(
            "INSERT INTO sessions (token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
            (
                hash_token(token),
                user_id,
                expires_at.isoformat().replace("+00:00", "Z"),
                now.isoformat().replace("+00:00", "Z"),
            ),
        )
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=int(SESSION_DURATION.total_seconds()),
        httponly=True,
        secure=os.environ.get("COOKIE_SECURE", "false").strip().lower() in {"1", "true", "yes"},
        samesite="lax",
        path="/",
    )
    with connect_database() as connection:
        row = connection.execute(
            "SELECT id, username, email, role FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    return dict(row)


def expire_old_reservations(connection: DatabaseConnection, now: datetime) -> None:
    connection.execute(
        "UPDATE reservations SET status = 'completed' WHERE status = 'active' AND ends_at <= ?",
        (now.isoformat().replace("+00:00", "Z"),),
    )


def save_reading(reading: dict) -> None:
    with connect_database() as connection:
        connection.execute(
            """
            INSERT INTO slot_configs
                (slot_id, zone, category, threshold_cm, active, created_at)
            VALUES (?, 'General', 'standard', ?, 1, ?)
            ON CONFLICT (slot_id) DO NOTHING
            """,
            (reading["slotId"], DEFAULT_THRESHOLD_CM, reading["recordedAt"]),
        )
        config = connection.execute(
            "SELECT threshold_cm, active, is_demo FROM slot_configs WHERE slot_id = ?",
            (reading["slotId"],),
        ).fetchone()
        if not config or not config["active"]:
            raise ValueError("This sensor slot is disabled.")
        if config["is_demo"]:
            raise ValueError("Sample slots cannot accept real sensor readings.")

        reading["status"] = (
            "occupied" if reading["distanceCm"] < config["threshold_cm"] else "available"
        )
        connection.execute(
            """
            INSERT INTO slots (slot_id, status, distance_cm, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(slot_id) DO UPDATE SET
                status = excluded.status,
                distance_cm = excluded.distance_cm,
                updated_at = excluded.updated_at
            """,
            (
                reading["slotId"],
                reading["status"],
                reading["distanceCm"],
                reading["recordedAt"],
            ),
        )
        connection.execute(
            """
            INSERT INTO readings (slot_id, status, distance_cm, recorded_at, source)
            VALUES (?, ?, ?, ?, 'real')
            """,
            (
                reading["slotId"],
                reading["status"],
                reading["distanceCm"],
                reading["recordedAt"],
            ),
        )


def capture_occupancy_snapshot(now: datetime | None = None) -> dict | None:
    now = now or utc_now()
    with connect_database() as connection:
        slots = connection.execute(
            """
            SELECT slots.status, slots.updated_at AS updatedAt
            FROM slots
            JOIN slot_configs AS config ON config.slot_id = slots.slot_id
            WHERE config.active = 1 AND config.is_demo = 0
            """
        ).fetchall()
        if not slots:
            return None

        latest_reading = max(
            datetime.fromisoformat(slot["updatedAt"].replace("Z", "+00:00"))
            for slot in slots
        )
        reading_age = now - latest_reading
        if reading_age < timedelta(0) or reading_age > MAX_READING_AGE:
            return None

        bucket_seconds = 15 * 60
        bucket_timestamp = int(now.timestamp()) // bucket_seconds * bucket_seconds
        recorded_at = datetime.fromtimestamp(bucket_timestamp, timezone.utc).isoformat().replace(
            "+00:00", "Z"
        )
        occupied_slots = sum(slot["status"] == "occupied" for slot in slots)
        connection.execute(
            """
            INSERT INTO occupancy_snapshots
                (recorded_at, total_slots, occupied_slots)
            VALUES (?, ?, ?)
            ON CONFLICT (recorded_at) DO NOTHING
            """,
            (recorded_at, len(slots), occupied_slots),
        )
        return {
            "recordedAt": recorded_at,
            "totalSlots": len(slots),
            "occupiedSlots": occupied_slots,
        }


async def snapshot_worker() -> None:
    while True:
        await asyncio.sleep(SNAPSHOT_INTERVAL_SECONDS)
        try:
            capture_occupancy_snapshot()
        except Exception:
            logger.exception("Failed to capture occupancy snapshot")


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_settings()
    initialize_database()
    bootstrap_admin_user()
    capture_occupancy_snapshot()
    snapshot_task = asyncio.create_task(snapshot_worker())
    try:
        yield
    finally:
        snapshot_task.cancel()
        try:
            await snapshot_task
        except asyncio.CancelledError:
            pass


class ReadingPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slotId: str = Field(pattern=r"^[ABC]\d{2}$")
    distanceCm: float = Field(ge=0, le=400)
    occupied: StrictBool | None = None

    @field_validator("distanceCm")
    @classmethod
    def distance_must_be_finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("distanceCm must be a finite number.")
        return value


class RegistrationPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(pattern=r"^[A-Za-z0-9._-]{3,30}$")
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=12, max_length=128)

    @field_validator("username")
    @classmethod
    def normalize_username(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        value = value.strip().lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
            raise ValueError("Enter a valid email address.")
        return value


class LoginPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    identifier: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class BookingPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slotId: str = Field(pattern=r"^[ABC]\d{2}$")
    durationHours: int
    vehicle: str = Field(min_length=2, max_length=12, pattern=r"^[A-Za-z0-9 -]{2,12}$")

    @field_validator("durationHours")
    @classmethod
    def validate_duration(cls, value: int) -> int:
        if value not in {1, 2, 4, 8}:
            raise ValueError("Duration must be 1, 2, 4, or 8 hours.")
        return value

    @field_validator("vehicle")
    @classmethod
    def normalize_vehicle(cls, value: str) -> str:
        return value.strip().upper()


class SlotConfigurationPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    zone: str = Field(min_length=2, max_length=60)
    category: str = Field(pattern=r"^(standard|ev|accessible)$")
    thresholdCm: float = Field(ge=2, le=400)
    active: StrictBool = True
    presentationStatus: Literal["auto", "available", "unavailable"] = "auto"

    @field_validator("zone")
    @classmethod
    def normalize_zone(cls, value: str) -> str:
        return value.strip()

    @field_validator("thresholdCm")
    @classmethod
    def threshold_must_be_finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Threshold must be a finite number.")
        return value


class NewSlotPayload(SlotConfigurationPayload):
    slotId: str = Field(pattern=r"^[ABC]\d{2}$")


class FacilitySettingsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    siteName: str = Field(min_length=2, max_length=80)
    siteAddress: str = Field(max_length=240)
    openingHours: str = Field(min_length=2, max_length=120)
    hourlyRate: float = Field(ge=0, le=10000)
    occupancyAlertPct: int = Field(ge=1, le=100)


class UserStatusPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active: StrictBool


def slot_rows(active_only: bool = True) -> list[dict]:
    now = utc_now()
    now_text = now.isoformat().replace("+00:00", "Z")
    where_clause = "WHERE config.active = 1" if active_only else ""
    with connect_database() as connection:
        expire_old_reservations(connection, now)
        rows = connection.execute(
            f"""
            SELECT
                config.slot_id AS id,
                substr(config.slot_id, 1, 1) AS floor,
                config.zone,
                config.category,
                config.threshold_cm AS thresholdCm,
                config.active,
                config.is_demo AS isDemo,
                config.presentation_status AS presentationStatus,
                slots.status AS sensorStatus,
                slots.distance_cm AS distanceCm,
                slots.updated_at AS updatedAt,
                reservations.id AS reservationId
            FROM slot_configs AS config
            LEFT JOIN slots ON slots.slot_id = config.slot_id
            LEFT JOIN reservations
                ON reservations.slot_id = config.slot_id
                AND reservations.status = 'active'
                AND reservations.ends_at > ?
            {where_clause}
            ORDER BY config.slot_id
            """,
            (now_text,),
        ).fetchall()

    result = []
    for row in rows:
        item = dict(row)
        updated_at = item["updatedAt"]
        fresh = False
        if updated_at:
            try:
                reading_time = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
                fresh = timedelta(0) <= now - reading_time <= MAX_READING_AGE
            except ValueError:
                fresh = False

        item["isDemo"] = bool(item["isDemo"])
        if item["isDemo"] and item["presentationStatus"] == "available":
            item["status"] = "available"
        elif item["isDemo"] and item["presentationStatus"] == "unavailable":
            item["status"] = "occupied"
        elif item["isDemo"] and item["sensorStatus"] in {"available", "occupied"}:
            item["status"] = item["sensorStatus"]
        elif item["sensorStatus"] == "occupied" and fresh:
            item["status"] = "occupied"
        elif item["reservationId"] is not None:
            item["status"] = "reserved"
        elif item["sensorStatus"] == "available" and fresh:
            item["status"] = "available"
        else:
            item["status"] = "unknown"
        item["sensorOnline"] = fresh and not item["isDemo"]
        item["active"] = bool(item["active"])
        del item["sensorStatus"]
        del item["reservationId"]
        result.append(item)
    return result


def google_is_configured() -> bool:
    return bool(os.environ.get("GOOGLE_CLIENT_ID") and os.environ.get("GOOGLE_CLIENT_SECRET"))


def google_redirect_uri() -> str:
    base_url = os.environ.get("PUBLIC_BASE_URL", "http://localhost:3000").rstrip("/")
    return f"{base_url}/auth/google/callback"


def create_google_username(connection: DatabaseConnection, email: str) -> str:
    base = re.sub(r"[^a-z0-9._-]", "-", email.split("@", 1)[0].lower()).strip("._-")
    base = (base if len(base) >= 3 else f"user-{base}")[:24]
    while True:
        suffix = secrets.token_hex(3)
        username = f"{base}-{suffix}"
        exists = connection.execute(
            "SELECT 1 FROM users WHERE LOWER(username) = ?", (username.lower(),)
        ).fetchone()
        if not exists:
            return username


def request_google_userinfo(code: str, code_verifier: str) -> dict:
    client_id = os.environ["GOOGLE_CLIENT_ID"]
    client_secret = os.environ["GOOGLE_CLIENT_SECRET"]
    token_payload = urllib.parse.urlencode(
        {
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": google_redirect_uri(),
            "grant_type": "authorization_code",
            "code_verifier": code_verifier,
        }
    ).encode("ascii")
    token_request = urllib.request.Request(
        "https://oauth2.googleapis.com/token",
        data=token_payload,
        headers={"Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(token_request, timeout=10) as response:
            token_data = json.loads(response.read())
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
        logger.warning("Google OAuth token exchange failed: %s", error.__class__.__name__)
        raise HTTPException(status_code=502, detail="Google sign-in could not be completed.") from error

    access_token = token_data.get("access_token")
    if not isinstance(access_token, str) or not access_token:
        raise HTTPException(status_code=502, detail="Google did not return an access token.")
    userinfo_request = urllib.request.Request(
        "https://openidconnect.googleapis.com/v1/userinfo",
        headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(userinfo_request, timeout=10) as response:
            userinfo = json.loads(response.read())
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
        logger.warning("Google user profile request failed: %s", error.__class__.__name__)
        raise HTTPException(status_code=502, detail="Google profile could not be verified.") from error

    if (
        not isinstance(userinfo.get("sub"), str)
        or not isinstance(userinfo.get("email"), str)
        or userinfo.get("email_verified") is not True
    ):
        raise HTTPException(status_code=401, detail="Google did not provide a verified email.")
    return userinfo


app = FastAPI(title="SmartPark API", version="1.0.0", lifespan=lifespan)
for directory in ("css", "js", "assets"):
    app.mount(
        f"/{directory}",
        StaticFiles(directory=ROOT / directory, check_dir=False),
        name=directory,
    )


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/public/config")
def public_config() -> dict:
    settings = load_settings()
    return {
        "googleEnabled": google_is_configured(),
        "facility": {
            "siteName": settings["siteName"],
            "siteAddress": settings["siteAddress"],
            "openingHours": settings["openingHours"],
            "hourlyRate": settings["hourlyRate"],
        },
    }


@app.post("/api/auth/register", status_code=201)
def register_user(payload: RegistrationPayload, response: Response) -> dict:
    now = utc_now().isoformat().replace("+00:00", "Z")
    try:
        with connect_database() as connection:
            cursor = connection.execute(
                """
                INSERT INTO users (username, email, password_hash, role, created_at)
                VALUES (?, ?, ?, 'user', ?)
                RETURNING id
                """,
                (payload.username, payload.email, hash_password(payload.password), now),
            )
            user_id = cursor.fetchone()["id"]
    except DATABASE_INTEGRITY_ERRORS as error:
        raise HTTPException(status_code=409, detail="Username or email is already registered.") from error

    return create_session(user_id, response)


@app.post("/api/auth/login")
def login_user(payload: LoginPayload, response: Response) -> dict:
    identifier = payload.identifier.strip().lower()
    with connect_database() as connection:
        row = connection.execute(
            """
            SELECT id, username, email, password_hash, role, active
            FROM users
            WHERE LOWER(username) = ? OR LOWER(email) = ?
            """,
            (identifier, identifier),
        ).fetchone()

    password_matches = verify_password(payload.password, row["password_hash"] if row else None)
    if not row or not password_matches:
        raise HTTPException(status_code=401, detail="Invalid username/email or password.")
    if not row["active"]:
        raise HTTPException(status_code=403, detail="This account is disabled.")
    return create_session(row["id"], response)


@app.get("/api/auth/me")
def current_user(request: Request) -> dict:
    return require_current_user(request)


@app.post("/api/auth/logout")
def logout_user(request: Request, response: Response) -> dict[str, bool]:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        with connect_database() as connection:
            connection.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),))
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="lax")
    return {"ok": True}


@app.get("/auth/google")
def begin_google_login() -> Response:
    if not google_is_configured():
        raise HTTPException(status_code=503, detail="Google sign-in is not configured.")

    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).decode("ascii").rstrip("=")
    now = utc_now()
    with connect_database() as connection:
        connection.execute("DELETE FROM oauth_states WHERE expires_at <= ?", (
            now.isoformat().replace("+00:00", "Z"),
        ))
        connection.execute(
            "INSERT INTO oauth_states (state_hash, code_verifier, expires_at) VALUES (?, ?, ?)",
            (
                hash_token(state),
                verifier,
                (now + timedelta(minutes=10)).isoformat().replace("+00:00", "Z"),
            ),
        )

    query = urllib.parse.urlencode(
        {
            "client_id": os.environ["GOOGLE_CLIENT_ID"],
            "redirect_uri": google_redirect_uri(),
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
    )
    redirect = RedirectResponse(f"https://accounts.google.com/o/oauth2/v2/auth?{query}")
    redirect.set_cookie(
        "smartpark_google_state",
        state,
        max_age=600,
        httponly=True,
        secure=os.environ.get("COOKIE_SECURE", "false").strip().lower() in {"1", "true", "yes"},
        samesite="lax",
        path="/",
    )
    return redirect


@app.get("/auth/google/callback")
def finish_google_login(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> Response:
    if error:
        raise HTTPException(status_code=401, detail="Google sign-in was cancelled or denied.")
    cookie_state = request.cookies.get("smartpark_google_state")
    if not state or not cookie_state or not hmac.compare_digest(state, cookie_state):
        raise HTTPException(status_code=400, detail="Google sign-in state did not match.")

    now = utc_now()
    with connect_database() as connection:
        state_row = connection.execute(
            "SELECT code_verifier, expires_at FROM oauth_states WHERE state_hash = ?",
            (hash_token(state),),
        ).fetchone()
        if state_row:
            connection.execute("DELETE FROM oauth_states WHERE state_hash = ?", (hash_token(state),))
    if (
        not state_row
        or datetime.fromisoformat(state_row["expires_at"].replace("Z", "+00:00")) <= now
    ):
        raise HTTPException(status_code=400, detail="Google sign-in has expired. Please try again.")
    if not code:
        raise HTTPException(status_code=400, detail="Google did not return an authorization code.")

    userinfo = request_google_userinfo(code, state_row["code_verifier"])
    email = userinfo["email"].strip().lower()
    now_text = now.isoformat().replace("+00:00", "Z")
    try:
        with connect_database() as connection:
            user = connection.execute(
                "SELECT id, active FROM users WHERE google_subject = ?",
                (userinfo["sub"],),
            ).fetchone()
            if not user:
                user = connection.execute(
                    "SELECT id, active, google_subject FROM users WHERE LOWER(email) = ?",
                    (email,),
                ).fetchone()
                if user and user["google_subject"] not in (None, userinfo["sub"]):
                    raise HTTPException(status_code=409, detail="This email is linked to another Google account.")
                if user:
                    connection.execute(
                        "UPDATE users SET google_subject = ? WHERE id = ?",
                        (userinfo["sub"], user["id"]),
                    )
                else:
                    username = create_google_username(connection, email)
                    cursor = connection.execute(
                        """
                        INSERT INTO users (username, email, google_subject, role, created_at)
                        VALUES (?, ?, ?, 'user', ?)
                        RETURNING id
                        """,
                        (username, email, userinfo["sub"], now_text),
                    )
                    user = {"id": cursor.fetchone()["id"], "active": 1}
    except DATABASE_INTEGRITY_ERRORS as exception:
        raise HTTPException(status_code=409, detail="This Google account is already registered.") from exception

    if not user["active"]:
        raise HTTPException(status_code=403, detail="This account is disabled.")
    redirect = RedirectResponse("/")
    create_session(user["id"], redirect)
    redirect.delete_cookie("smartpark_google_state", path="/", httponly=True, samesite="lax")
    return redirect


@app.get("/api/slots")
def get_slots() -> list[dict]:
    return slot_rows()


@app.get("/api/readings")
def get_readings(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[dict]:
    require_admin(request)
    with connect_database() as connection:
        rows = connection.execute(
            """
            SELECT
                id,
                slot_id AS slotId,
                status,
                distance_cm AS distanceCm,
                recorded_at AS recordedAt,
                source
            FROM readings
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/predictions")
def get_predictions() -> dict:
    now = utc_now()
    with connect_database() as connection:
        slots = [
            dict(row)
            for row in connection.execute(
                """
                SELECT slots.status, slots.updated_at AS updatedAt
                FROM slots
                JOIN slot_configs AS config ON config.slot_id = slots.slot_id
                WHERE config.active = 1 AND config.is_demo = 0
                """
            ).fetchall()
        ]
        snapshots = [
            dict(row)
            for row in connection.execute(
                """
                SELECT
                    recorded_at AS recordedAt,
                    total_slots AS totalSlots,
                    occupied_slots AS occupiedSlots
                FROM occupancy_snapshots
                WHERE recorded_at >= ?
                ORDER BY recorded_at
                """,
                ((now - timedelta(days=90)).isoformat().replace("+00:00", "Z"),),
            ).fetchall()
        ]

    latest_reading_at = max(
        (slot["updatedAt"] for slot in slots),
        default=None,
    )
    reading_age = (
        now - datetime.fromisoformat(latest_reading_at.replace("Z", "+00:00"))
        if latest_reading_at
        else None
    )
    sensor_online = (
        reading_age is not None
        and timedelta(0) <= reading_age <= MAX_READING_AGE
    )
    occupied_slots = sum(slot["status"] == "occupied" for slot in slots)
    current = (
        {
            "totalSlots": len(slots),
            "occupiedSlots": occupied_slots,
            "availableSlots": len(slots) - occupied_slots,
            "occupancy": round(occupied_slots / len(slots) * 100, 1),
        }
        if slots
        else None
    )
    weekday_names = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    weekly_samples = [[] for _ in weekday_names]
    weekly_dates = [set() for _ in weekday_names]
    weekly_start = now - timedelta(days=28)
    for snapshot in snapshots:
        recorded_at = datetime.fromisoformat(
            snapshot["recordedAt"].replace("Z", "+00:00")
        )
        total_slots = int(snapshot["totalSlots"])
        if recorded_at < weekly_start or recorded_at > now or total_slots <= 0:
            continue
        local_time = recorded_at.astimezone()
        weekday = local_time.weekday()
        weekly_samples[weekday].append(
            int(snapshot["occupiedSlots"]) / total_slots * 100
        )
        weekly_dates[weekday].add(local_time.date())
    weekly_average = [
        {
            "day": weekday_names[index],
            "dayIndex": index,
            "averageBusyPct": (
                round(sum(samples) / len(samples), 1) if samples else None
            ),
            "averageAvailablePct": (
                round(100 - sum(samples) / len(samples), 1) if samples else None
            ),
            "sampleCount": len(samples),
            "daysObserved": len(weekly_dates[index]),
        }
        for index, samples in enumerate(weekly_samples)
    ]
    model = {
        "name": "scikit-learn Ridge regression",
        "status": "collecting",
        "horizonHours": 6,
        "snapshotIntervalMinutes": 15,
        "minimumDays": 7,
        "daysCovered": 0,
        "trainingSamples": 0,
        "validationSamples": 0,
        "validationMae": None,
        "validationRmse": None,
        "forecasts": [],
    }

    if not slots:
        status = "waiting_for_sensors"
    elif not sensor_online:
        status = "sensor_stale"
    else:
        model.update(create_occupancy_forecast(snapshots, now))
        status = model["status"]

    return {
        "status": status,
        "sensorOnline": sensor_online,
        "latestReadingAt": latest_reading_at,
        "current": current,
        "model": model,
        "weeklyAverage": {
            "windowDays": 28,
            "days": weekly_average,
        },
    }


@app.post("/api/readings", status_code=201)
def post_reading(
    payload: ReadingPayload,
    x_device_key: Annotated[str | None, Header(alias="x-device-key")] = None,
) -> dict:
    _, device_api_key = validate_settings()
    if x_device_key is None or not hmac.compare_digest(x_device_key, device_api_key):
        raise HTTPException(status_code=401, detail="Invalid or missing device API key.")

    reading = {
        "slotId": payload.slotId,
        "distanceCm": payload.distanceCm,
        "recordedAt": utc_now().isoformat().replace("+00:00", "Z"),
    }
    try:
        save_reading(reading)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except DATABASE_ERRORS as error:
        logger.exception("Failed to save sensor reading")
        raise HTTPException(status_code=500, detail="Could not save sensor reading.") from error
    return {"ok": True, **reading}


@app.get("/api/bookings")
def user_bookings(request: Request) -> list[dict]:
    user = require_current_user(request)
    with connect_database() as connection:
        expire_old_reservations(connection, utc_now())
        rows = connection.execute(
            """
            SELECT id, slot_id AS slotId, vehicle, duration_hours AS durationHours,
                   status, starts_at AS startsAt, ends_at AS endsAt, created_at AS createdAt
            FROM reservations
            WHERE user_id = ?
            ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, created_at DESC
            LIMIT 200
            """,
            (user["id"],),
        ).fetchall()
    return [dict(row) for row in rows]


@app.post("/api/bookings", status_code=201)
def create_booking(payload: BookingPayload, request: Request) -> dict:
    user = require_current_user(request)
    now = utc_now()
    now_text = now.isoformat().replace("+00:00", "Z")
    ends_at = now + timedelta(hours=payload.durationHours)
    try:
        with connect_database() as connection:
            connection.execute("BEGIN IMMEDIATE")
            expire_old_reservations(connection, now)
            lock_clause = " FOR UPDATE" if uses_postgres() else ""
            slot_config = connection.execute(
                "SELECT active, is_demo FROM slot_configs WHERE slot_id = ?" + lock_clause,
                (payload.slotId,),
            ).fetchone()
            if not slot_config or not slot_config["active"]:
                raise HTTPException(status_code=404, detail="That parking space is not available.")
            if slot_config["is_demo"]:
                raise HTTPException(status_code=409, detail="Sample spaces cannot be reserved.")
            slot = connection.execute(
                "SELECT status, updated_at FROM slots WHERE slot_id = ?" + lock_clause,
                (payload.slotId,),
            ).fetchone()
            if not slot or slot["status"] != "available":
                raise HTTPException(status_code=409, detail="That space is not currently available.")
            reading_at = datetime.fromisoformat(slot["updated_at"].replace("Z", "+00:00"))
            if not timedelta(0) <= now - reading_at <= MAX_READING_AGE:
                raise HTTPException(status_code=409, detail="That space has no fresh sensor reading.")
            cursor = connection.execute(
                """
                INSERT INTO reservations
                    (user_id, slot_id, vehicle, duration_hours, starts_at, ends_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    user["id"],
                    payload.slotId,
                    payload.vehicle,
                    payload.durationHours,
                    now_text,
                    ends_at.isoformat().replace("+00:00", "Z"),
                    now_text,
                ),
            )
            reservation_id = cursor.fetchone()["id"]
    except DATABASE_INTEGRITY_ERRORS as error:
        raise HTTPException(status_code=409, detail="That space has just been reserved. Choose another.") from error

    return {
        "id": reservation_id,
        "slotId": payload.slotId,
        "vehicle": payload.vehicle,
        "durationHours": payload.durationHours,
        "status": "active",
        "startsAt": now_text,
        "endsAt": ends_at.isoformat().replace("+00:00", "Z"),
        "createdAt": now_text,
    }


@app.post("/api/bookings/{reservation_id}/cancel")
def cancel_booking(reservation_id: int, request: Request) -> dict[str, bool]:
    user = require_current_user(request)
    with connect_database() as connection:
        if user["role"] == "admin":
            result = connection.execute(
                "UPDATE reservations SET status = 'cancelled' WHERE id = ? AND status = 'active'",
                (reservation_id,),
            )
        else:
            result = connection.execute(
                """
                UPDATE reservations SET status = 'cancelled'
                WHERE id = ? AND user_id = ? AND status = 'active'
                """,
                (reservation_id, user["id"]),
            )
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Active reservation not found.")
    return {"ok": True}


@app.get("/api/admin/overview")
def admin_overview(request: Request) -> dict:
    require_admin(request)
    slots = slot_rows()
    with connect_database() as connection:
        user_count = connection.execute(
            "SELECT count(*) AS total FROM users WHERE role = 'user' AND active = 1"
        ).fetchone()["total"]
        active_bookings = connection.execute(
            "SELECT count(*) AS total FROM reservations WHERE status = 'active'"
        ).fetchone()["total"]
    counts = {
        status: sum(slot["status"] == status for slot in slots)
        for status in ("available", "occupied", "reserved", "unknown")
    }
    real_slots = [slot for slot in slots if not slot["isDemo"]]
    return {
        "totalSlots": len(slots),
        **counts,
        "onlineSensors": sum(slot["sensorOnline"] for slot in real_slots),
        "totalSensors": len(real_slots),
        "activeBookings": active_bookings,
        "activeUsers": user_count,
        "occupancyPct": round(counts["occupied"] / len(slots) * 100, 1) if slots else 0,
    }


@app.get("/api/admin/slots")
def admin_slots(request: Request) -> list[dict]:
    require_admin(request)
    return slot_rows(active_only=False)


@app.post("/api/admin/slots", status_code=201)
def add_slot(payload: NewSlotPayload, request: Request) -> dict:
    require_admin(request)
    now = utc_now().isoformat().replace("+00:00", "Z")
    try:
        with connect_database() as connection:
            connection.execute(
                """
                INSERT INTO slot_configs
                    (slot_id, zone, category, threshold_cm, active, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    payload.slotId,
                    payload.zone,
                    payload.category,
                    payload.thresholdCm,
                    int(payload.active),
                    now,
                ),
            )
    except DATABASE_INTEGRITY_ERRORS as error:
        raise HTTPException(status_code=409, detail="That slot is already configured.") from error
    return next(slot for slot in slot_rows(active_only=False) if slot["id"] == payload.slotId)


@app.put("/api/admin/slots/{slot_id}")
def update_slot(slot_id: str, payload: SlotConfigurationPayload, request: Request) -> dict:
    require_admin(request)
    if not re.fullmatch(r"[ABC]\d{2}", slot_id):
        raise HTTPException(status_code=422, detail="Invalid slot ID.")
    with connect_database() as connection:
        config = connection.execute(
            "SELECT is_demo FROM slot_configs WHERE slot_id = ?", (slot_id,)
        ).fetchone()
        if not config:
            raise HTTPException(status_code=404, detail="Slot configuration not found.")
        if not config["is_demo"] and payload.presentationStatus != "auto":
            raise HTTPException(
                status_code=409,
                detail="Manual presentation availability is only available for sample spaces.",
            )
        result = connection.execute(
            """
            UPDATE slot_configs
            SET zone = ?, category = ?, threshold_cm = ?, active = ?,
                presentation_status = ?
            WHERE slot_id = ?
            """,
            (
                payload.zone,
                payload.category,
                payload.thresholdCm,
                int(payload.active),
                None if payload.presentationStatus == "auto" else payload.presentationStatus,
                slot_id,
            ),
        )
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Slot configuration not found.")
    return next(slot for slot in slot_rows(active_only=False) if slot["id"] == slot_id)


@app.get("/api/admin/users")
def admin_users(request: Request) -> list[dict]:
    require_admin(request)
    with connect_database() as connection:
        rows = connection.execute(
            """
            SELECT users.id, users.username, users.email, users.role, users.active,
                   users.created_at AS createdAt, count(reservations.id) AS reservationCount
            FROM users
            LEFT JOIN reservations ON reservations.user_id = users.id
            GROUP BY users.id
            ORDER BY users.created_at DESC
            LIMIT 500
            """
        ).fetchall()
    return [{**dict(row), "active": bool(row["active"])} for row in rows]


@app.patch("/api/admin/users/{user_id}")
def update_user_status(
    user_id: int,
    payload: UserStatusPayload,
    request: Request,
) -> dict[str, bool]:
    admin = require_admin(request)
    if user_id == admin["id"]:
        raise HTTPException(status_code=400, detail="You cannot disable your own admin account.")
    with connect_database() as connection:
        result = connection.execute(
            "UPDATE users SET active = ? WHERE id = ? AND role = 'user'",
            (int(payload.active), user_id),
        )
        if not payload.active:
            connection.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="User account not found.")
    return {"ok": True}


@app.get("/api/admin/bookings")
def admin_bookings(request: Request) -> list[dict]:
    require_admin(request)
    with connect_database() as connection:
        expire_old_reservations(connection, utc_now())
        rows = connection.execute(
            """
            SELECT reservations.id, reservations.slot_id AS slotId, reservations.vehicle,
                   reservations.duration_hours AS durationHours, reservations.status,
                   reservations.starts_at AS startsAt, reservations.ends_at AS endsAt,
                   reservations.created_at AS createdAt, users.username, users.email
            FROM reservations
            JOIN users ON users.id = reservations.user_id
            ORDER BY reservations.created_at DESC
            LIMIT 500
            """
        ).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/admin/alerts")
def admin_alerts(request: Request) -> list[dict]:
    require_admin(request)
    slots = [slot for slot in slot_rows() if not slot["isDemo"]]
    alerts = []
    for slot in slots:
        if slot["active"] and not slot["sensorOnline"]:
            alerts.append({
                "id": f"sensor-{slot['id']}",
                "severity": "warning",
                "title": f"Sensor {slot['id']} is offline",
                "detail": "No fresh sensor reading received in the last five minutes.",
                "slotId": slot["id"],
            })
    if slots:
        occupancy = sum(slot["status"] == "occupied" for slot in slots) / len(slots) * 100
        threshold = load_settings()["occupancyAlertPct"]
        if occupancy >= threshold:
            alerts.append({
                "id": "high-occupancy",
                "severity": "critical",
                "title": "Parking occupancy is high",
                "detail": f"Current occupancy is {round(occupancy)}%, above the {threshold}% alert threshold.",
                "slotId": None,
            })
    if not slots:
        alerts.append({
            "id": "no-sensors",
            "severity": "info",
            "title": "No parking sensors configured",
            "detail": "Add a slot and connect its sensor to begin monitoring.",
            "slotId": None,
        })
    return alerts


@app.get("/api/admin/analytics")
def admin_analytics(request: Request) -> dict:
    require_admin(request)
    now = utc_now()
    start = (now - timedelta(days=6)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    with connect_database() as connection:
        rows = connection.execute(
            """
            SELECT substr(recorded_at, 1, 10) AS day, count(*) AS readings,
                   sum(CASE WHEN source = 'real' THEN 1 ELSE 0 END) AS realReadings,
                   sum(CASE WHEN source = 'demo' THEN 1 ELSE 0 END) AS syntheticReadings,
                   sum(CASE WHEN status = 'occupied' THEN 1 ELSE 0 END) AS occupiedReadings
            FROM readings
            WHERE recorded_at >= ?
            GROUP BY substr(recorded_at, 1, 10)
            ORDER BY day
            """,
            (start.isoformat().replace("+00:00", "Z"),),
        ).fetchall()
        totals = connection.execute(
            """
            SELECT count(*) AS total,
                   coalesce(sum(CASE WHEN source = 'real' THEN 1 ELSE 0 END), 0) AS real,
                   coalesce(sum(CASE WHEN source = 'demo' THEN 1 ELSE 0 END), 0) AS synthetic
            FROM readings WHERE recorded_at >= ?
            """,
            (start.isoformat().replace("+00:00", "Z"),),
        ).fetchone()
    recorded = {row["day"]: dict(row) for row in rows}
    daily = []
    for day_offset in range(7):
        day = (start + timedelta(days=day_offset)).date().isoformat()
        row = recorded.get(day)
        count = row["readings"] if row else 0
        occupied = row["occupiedReadings"] if row else 0
        daily.append({
            "date": day,
            "readings": count,
            "realReadings": row["realReadings"] if row else 0,
            "syntheticReadings": row["syntheticReadings"] if row else 0,
            "occupancyPct": round(occupied / count * 100, 1) if count else None,
        })
    return {
        "totalReadings": totals["total"],
        "realReadings": totals["real"],
        "syntheticReadings": totals["synthetic"],
        "daily": daily,
    }


@app.get("/api/admin/settings")
def admin_settings(request: Request) -> dict:
    require_admin(request)
    return load_settings()


@app.put("/api/admin/settings")
def update_admin_settings(payload: FacilitySettingsPayload, request: Request) -> dict:
    require_admin(request)
    settings = payload.model_dump()
    with connect_database() as connection:
        connection.executemany(
            """
            INSERT INTO app_settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            [(key, json.dumps(value)) for key, value in settings.items()],
        )
    return settings


@app.get("/api/admin/predictions")
def admin_predictions(request: Request) -> dict:
    require_admin(request)
    return get_predictions()


@app.get("/")
def index() -> FileResponse:
    return FileResponse(ROOT / "index.html")


@app.get("/admin")
def admin_index(request: Request) -> FileResponse:
    if os.environ.get("ADMIN_LOCAL_ONLY", "true").strip().lower() not in {"0", "false", "no"}:
        if not is_loopback_request(request):
            raise HTTPException(status_code=404, detail="Not found.")
    return FileResponse(ROOT / "admin.html")


if __name__ == "__main__":
    port, _ = validate_settings()
    uvicorn.run(app, host="0.0.0.0", port=port)
