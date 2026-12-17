import os
import io
import re
import json
import shutil
import tempfile
import threading
import time
import zipfile
from datetime import datetime, timezone
import asyncio
import uuid
import sqlite3
from typing import List, Optional, Literal
from fastapi import FastAPI, HTTPException, UploadFile, File, Query
from fastapi.responses import HTMLResponse, Response, FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from pydantic import BaseModel, field_validator
import httpx
from PIL import Image, ImageOps
from export_pdf import build_pdf, map_view, render_map, prepare_image as pdf_prepare_image
import pdf_fonts
import i18n

# --- CONFIGURATION IMMICH & STOCKAGE LOCAL RÉSERVATIONS ---
IMMICH_URL = os.getenv("IMMICH_URL", "").rstrip("/")
IMMICH_API_KEY = os.getenv("IMMICH_API_KEY", "")
DB_PATH = os.getenv("DB_PATH", "voyages.db")
BOOKING_PHOTOS_DIR = os.getenv("BOOKING_PHOTOS_DIR", "booking_photos")

APP_DIR = os.path.dirname(os.path.abspath(__file__))

os.makedirs(BOOKING_PHOTOS_DIR, exist_ok=True)

app = FastAPI()
app.mount("/static", StaticFiles(directory=os.path.join(APP_DIR, "static")), name="static")

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

# Anciennes valeurs de ressenti/météo -> nouvelles (migration des étapes existantes)
LEGACY_MOODS = {"angry": "tired", "sad": "tired", "ok": "relaxed", "neutral": "relaxed"}
LEGACY_WEATHERS = {"sun": "sunny", "rain": "rainy", "storm": "stormy", "snow": "cloudy", "fog": "cloudy"}


def init_db():
    with get_db() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS trips (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                start_date TEXT,
                end_date TEXT,
                budget_limit REAL DEFAULT 0,
                cover_photo_id TEXT
            );
            CREATE TABLE IF NOT EXISTS entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trip_id INTEGER NOT NULL,
                date TEXT NOT NULL,
                lat REAL NOT NULL,
                lng REAL NOT NULL,
                location_name TEXT,
                title TEXT NOT NULL,
                content TEXT,
                immich_asset_ids TEXT DEFAULT '[]',
                position INTEGER DEFAULT 0,
                mood TEXT,
                weather TEXT,
                FOREIGN KEY(trip_id) REFERENCES trips(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS bookings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trip_id INTEGER NOT NULL,
                type TEXT NOT NULL,
                provider TEXT NOT NULL,
                ref_number TEXT,
                start_datetime TEXT,
                address TEXT,
                notes TEXT,
                photo_filename TEXT,
                FOREIGN KEY(trip_id) REFERENCES trips(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trip_id INTEGER NOT NULL,
                category TEXT NOT NULL,
                label TEXT NOT NULL,
                amount REAL NOT NULL,
                date TEXT NOT NULL,
                receipt_filename TEXT,
                FOREIGN KEY(trip_id) REFERENCES trips(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS days (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trip_id INTEGER NOT NULL,
                date TEXT NOT NULL,
                title TEXT,
                weather TEXT,
                temp TEXT,
                mood TEXT,
                notes TEXT,
                FOREIGN KEY(trip_id) REFERENCES trips(id) ON DELETE CASCADE
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_days_trip_date ON days(trip_id, date);
            CREATE TABLE IF NOT EXISTS activities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trip_id INTEGER NOT NULL,
                entry_id INTEGER,
                date TEXT NOT NULL,
                time TEXT,
                title TEXT NOT NULL,
                category TEXT,
                FOREIGN KEY(trip_id) REFERENCES trips(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS sync_ops (
                op_id TEXT PRIMARY KEY,
                entity TEXT NOT NULL,
                temp_id INTEGER,
                real_id INTEGER
            );
            CREATE INDEX IF NOT EXISTS idx_sync_ops_temp ON sync_ops(entity, temp_id);
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
        """)
        trip_cols = [c["name"] for c in conn.execute("PRAGMA table_info(trips)").fetchall()]
        if "cover_photo_id" not in trip_cols:
            conn.execute("ALTER TABLE trips ADD COLUMN cover_photo_id TEXT")

        entry_cols = [c["name"] for c in conn.execute("PRAGMA table_info(entries)").fetchall()]
        if "position" not in entry_cols:
            conn.execute("ALTER TABLE entries ADD COLUMN position INTEGER DEFAULT 0")
            rows = conn.execute("SELECT id FROM entries ORDER BY date ASC, id ASC").fetchall()
            for idx, r in enumerate(rows):
                conn.execute("UPDATE entries SET position = ? WHERE id = ?", (idx, r["id"]))

        for col in ("time", "category"):
            if col not in entry_cols:
                conn.execute(f"ALTER TABLE entries ADD COLUMN {col} TEXT")
        for col in ("mood", "weather", "temp"):
            if col not in entry_cols:
                conn.execute(f"ALTER TABLE entries ADD COLUMN {col} TEXT")
        for col, legacy in (("mood", LEGACY_MOODS), ("weather", LEGACY_WEATHERS)):
            for old, new in legacy.items():
                conn.execute(f"UPDATE entries SET {col} = ? WHERE {col} = ?", (new, old))

        activity_cols = [c["name"] for c in conn.execute("PRAGMA table_info(activities)").fetchall()]
        if "entry_id" not in activity_cols:
            conn.execute("ALTER TABLE activities ADD COLUMN entry_id INTEGER")
        # Les activités sont propres à une étape : celles créées avant ce lien rejoignent la 1re étape de leur jour.
        conn.execute("""UPDATE activities SET entry_id = (
                SELECT e.id FROM entries e WHERE e.trip_id = activities.trip_id AND e.date = activities.date
                ORDER BY e.position ASC, e.id ASC LIMIT 1)
            WHERE entry_id IS NULL""")

        booking_cols = [c["name"] for c in conn.execute("PRAGMA table_info(bookings)").fetchall()]
        if "photo_filename" not in booking_cols:
            conn.execute("ALTER TABLE bookings ADD COLUMN photo_filename TEXT")

        expense_cols = [c["name"] for c in conn.execute("PRAGMA table_info(expenses)").fetchall()]
        if "receipt_filename" not in expense_cols:
            conn.execute("ALTER TABLE expenses ADD COLUMN receipt_filename TEXT")
        if "entry_id" not in expense_cols:
            conn.execute("ALTER TABLE expenses ADD COLUMN entry_id INTEGER")
            # Les dépenses existantes rejoignent la 1re étape de leur jour (sinon restent « hors étape »).
            conn.execute("""UPDATE expenses SET entry_id = (
                    SELECT e.id FROM entries e WHERE e.trip_id = expenses.trip_id AND e.date = expenses.date
                    ORDER BY e.position ASC, e.id ASC LIMIT 1)""")

init_db()

LOCAL_COVER_PREFIX = "file:"
MAX_IMAGE_SIDE = 1600

def is_local_cover(cover_id: Optional[str]) -> bool:
    return bool(cover_id) and cover_id.startswith(LOCAL_COVER_PREFIX)

def store_upload(content: bytes, original_name: str, prefix: str, allow_pdf: bool = False) -> str:
    """Enregistre un fichier envoyé dans le dossier de stockage et renvoie son nom.
    Images : réduites à 1600 px et converties en WebP (format léger). PDF : conservés tels quels.
    Si l'image est illisible (ex. HEIC), l'original est conservé."""
    ext = os.path.splitext(original_name or "")[1].lower()
    is_pdf = content[:5] == b"%PDF-"
    if is_pdf:
        if not allow_pdf:
            raise HTTPException(status_code=400, detail="Les PDF ne sont pas acceptés ici")
        data, ext = content, ".pdf"
    else:
        try:
            img = ImageOps.exif_transpose(Image.open(io.BytesIO(content)))
            if img.mode in ("RGBA", "LA", "P"):
                background = Image.new("RGB", img.size, (255, 255, 255))
                rgba = img.convert("RGBA")
                background.paste(rgba, mask=rgba.split()[-1])
                img = background
            else:
                img = img.convert("RGB")
            img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
            buf = io.BytesIO()
            img.save(buf, "WEBP", quality=70, method=6)
            data, ext = buf.getvalue(), ".webp"
            if len(data) >= len(content):
                data = content
                ext = os.path.splitext(original_name or "")[1].lower()
                if ext not in [".jpg", ".jpeg", ".png", ".webp", ".heic"]:
                    ext = ".jpg"
        except Exception:
            data = content
            if ext not in [".jpg", ".jpeg", ".png", ".webp", ".heic"]:
                ext = ".jpg"
    filename = f"{prefix}_{uuid.uuid4().hex[:10]}{ext}"
    with open(os.path.join(BOOKING_PHOTOS_DIR, filename), "wb") as out:
        out.write(data)
    return filename

def remove_booking_photo_file(filename: Optional[str]):
    if not filename:
        return
    safe_name = os.path.basename(filename)
    full_path = os.path.join(BOOKING_PHOTOS_DIR, safe_name)
    if os.path.isfile(full_path):
        os.remove(full_path)

# --- MODÈLES PYDANTIC ---
class TripPayload(BaseModel):
    title: str
    start_date: Optional[str] = ""
    end_date: Optional[str] = ""
    budget_limit: float = 0
    cover_photo_id: Optional[str] = None

MoodT = Literal["happy", "amazed", "adventurous", "relaxed", "foodie", "tired"]
WeatherT = Literal["sunny", "partly", "cloudy", "rainy", "windy", "stormy"]
PlaceCategoryT = Literal["stop", "visit", "food", "nature", "lodging"]
ActivityCategoryT = Literal["visit", "nature", "food", "culture", "relax", "transit"]

class MoodWeatherMixin(BaseModel):
    mood: Optional[MoodT] = None
    weather: Optional[WeatherT] = None

    @field_validator("mood", mode="before")
    @classmethod
    def _legacy_mood(cls, v):
        return LEGACY_MOODS.get(v, v)

    @field_validator("weather", mode="before")
    @classmethod
    def _legacy_weather(cls, v):
        return LEGACY_WEATHERS.get(v, v)

class EntryPayload(MoodWeatherMixin):
    trip_id: Optional[int] = None
    date: str
    lat: float
    lng: float
    location_name: Optional[str] = ""
    title: str
    content: Optional[str] = ""
    immich_asset_ids: Optional[List[str]] = []
    position: Optional[int] = None
    time: Optional[str] = ""
    temp: Optional[str] = ""
    category: Optional[PlaceCategoryT] = "stop"

class DayPayload(MoodWeatherMixin):
    trip_id: Optional[int] = None
    date: str
    title: Optional[str] = ""
    temp: Optional[str] = ""
    notes: Optional[str] = ""

class ActivityPayload(BaseModel):
    trip_id: Optional[int] = None
    entry_id: Optional[int] = None
    date: str
    time: Optional[str] = ""
    title: str
    category: Optional[ActivityCategoryT] = "visit"

class ReorderPayload(BaseModel):
    ordered_ids: List[int]

class BookingPayload(BaseModel):
    trip_id: Optional[int] = None
    type: str
    provider: str
    ref_number: Optional[str] = ""
    start_datetime: Optional[str] = ""
    address: Optional[str] = ""
    notes: Optional[str] = ""

class ExpensePayload(BaseModel):
    trip_id: Optional[int] = None
    category: str
    label: str
    amount: float
    date: str
    entry_id: Optional[int] = None

# --- ROUTES PWA (MANIFEST & SERVICE WORKER) ---
# iOS et les navigateurs interrogent ces chemins racine quand aucune icône n'est déclarée ou n'a pu être chargée.
@app.get("/apple-touch-icon.png", include_in_schema=False)
@app.get("/apple-touch-icon-precomposed.png", include_in_schema=False)
def root_apple_touch_icon():
    return FileResponse(os.path.join(APP_DIR, "static", "icons", "apple-touch-icon.png"), media_type="image/png")

@app.get("/favicon.ico", include_in_schema=False)
def root_favicon():
    return FileResponse(os.path.join(APP_DIR, "static", "icons", "icon-192.png"), media_type="image/png")
@app.get("/manifest.webmanifest")
def manifest():
    data = {
        "id": "/voyages",
        "name": "Selftrail",
        "short_name": "Selftrail",
        "start_url": "/voyages",
        "scope": "/",
        "display": "standalone",
        "background_color": "#f2f2f7",
        "theme_color": "#f2f2f7",
        "icons": [
            {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
            {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}
        ]
    }
    return Response(content=json.dumps(data), media_type="application/manifest+json")

@app.get("/sw.js")
def service_worker():
    return FileResponse(
        os.path.join(APP_DIR, "sw.js"),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"}
    )

# --- ROUTES API VOYAGES ---
@app.get("/api/trips")
def list_trips():
    with get_db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM trips ORDER BY start_date DESC, id DESC").fetchall()]

@app.get("/api/trips/{trip_id}")
def get_trip(trip_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Voyage introuvable")
        return dict(row)

@app.post("/api/trips")
def create_trip(trip: TripPayload):
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO trips (title, start_date, end_date, budget_limit, cover_photo_id) VALUES (?, ?, ?, ?, ?)",
            (trip.title, trip.start_date, trip.end_date, trip.budget_limit, trip.cover_photo_id)
        )
        return {"id": cur.lastrowid}

@app.put("/api/trips/{trip_id}")
def update_trip(trip_id: int, trip: TripPayload):
    with get_db() as conn:
        old = conn.execute("SELECT cover_photo_id FROM trips WHERE id = ?", (trip_id,)).fetchone()
        if old and is_local_cover(old["cover_photo_id"]) and old["cover_photo_id"] != trip.cover_photo_id:
            remove_booking_photo_file(old["cover_photo_id"][len(LOCAL_COVER_PREFIX):])
        conn.execute(
            """UPDATE trips SET title = ?, start_date = ?, end_date = ?, budget_limit = ?, cover_photo_id = ?
               WHERE id = ?""",
            (trip.title, trip.start_date, trip.end_date, trip.budget_limit, trip.cover_photo_id, trip_id)
        )
        return {"status": "updated"}

@app.post("/api/trips/{trip_id}/cover")
async def upload_trip_cover(trip_id: int, file: UploadFile = File(...)):
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Fichier image vide")

    with get_db() as conn:
        row = conn.execute("SELECT cover_photo_id FROM trips WHERE id = ?", (trip_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Voyage introuvable")
        filename = store_upload(content, file.filename, f"cover_{trip_id}")
        if is_local_cover(row["cover_photo_id"]):
            remove_booking_photo_file(row["cover_photo_id"][len(LOCAL_COVER_PREFIX):])
        conn.execute("UPDATE trips SET cover_photo_id = ? WHERE id = ?", (LOCAL_COVER_PREFIX + filename, trip_id))
    return {"status": "uploaded", "cover_photo_id": LOCAL_COVER_PREFIX + filename}

@app.get("/api/trips/{trip_id}/cover")
def get_trip_cover(trip_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT cover_photo_id FROM trips WHERE id = ?", (trip_id,)).fetchone()
    if not row or not is_local_cover(row["cover_photo_id"]):
        raise HTTPException(status_code=404, detail="Aucune couverture locale")
    filepath = os.path.join(BOOKING_PHOTOS_DIR, os.path.basename(row["cover_photo_id"][len(LOCAL_COVER_PREFIX):]))
    if not os.path.isfile(filepath):
        raise HTTPException(status_code=404, detail="Fichier introuvable")
    return FileResponse(filepath)

@app.delete("/api/trips/{trip_id}")
def delete_trip(trip_id: int):
    with get_db() as conn:
        cover = conn.execute("SELECT cover_photo_id FROM trips WHERE id = ?", (trip_id,)).fetchone()
        if cover and is_local_cover(cover["cover_photo_id"]):
            remove_booking_photo_file(cover["cover_photo_id"][len(LOCAL_COVER_PREFIX):])
        booking_photos = conn.execute("SELECT photo_filename FROM bookings WHERE trip_id = ?", (trip_id,)).fetchall()
        for bp in booking_photos:
            remove_booking_photo_file(bp["photo_filename"])
        for rc in conn.execute("SELECT receipt_filename FROM expenses WHERE trip_id = ?", (trip_id,)).fetchall():
            remove_booking_photo_file(rc["receipt_filename"])
        conn.execute("DELETE FROM entries WHERE trip_id = ?", (trip_id,))
        conn.execute("DELETE FROM days WHERE trip_id = ?", (trip_id,))
        conn.execute("DELETE FROM activities WHERE trip_id = ?", (trip_id,))
        conn.execute("DELETE FROM bookings WHERE trip_id = ?", (trip_id,))
        conn.execute("DELETE FROM expenses WHERE trip_id = ?", (trip_id,))
        conn.execute("DELETE FROM trips WHERE id = ?", (trip_id,))
    # VACUUM est impossible dans une transaction : on le lance après le commit.
    vacuum_conn = get_db()
    try:
        vacuum_conn.execute("VACUUM")
    except sqlite3.Error:
        pass
    finally:
        vacuum_conn.close()
    return {"status": "deleted"}

# --- ROUTES API JOURNAL / ÉTAPES / ITINÉRAIRE ---
@app.get("/api/trips/{trip_id}/entries")
def list_entries(trip_id: int):
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM entries WHERE trip_id = ? ORDER BY position ASC, date ASC, id ASC",
            (trip_id,)
        ).fetchall()
        res = []
        for r in rows:
            d = dict(r)
            d["immich_asset_ids"] = json.loads(d["immich_asset_ids"] or "[]")
            res.append(d)
        return res

@app.post("/api/entries")
def create_entry(entry: EntryPayload):
    asset_ids = entry.immich_asset_ids or []
    with get_db() as conn:
        max_pos = conn.execute(
            "SELECT COALESCE(MAX(position), -1) AS m FROM entries WHERE trip_id = ?",
            (entry.trip_id,)
        ).fetchone()["m"]
        pos = entry.position if entry.position is not None else (max_pos + 1)
        cur = conn.execute(
            """INSERT INTO entries (trip_id, date, lat, lng, location_name, title, content, immich_asset_ids, position, mood, weather, time, temp, category)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (entry.trip_id, entry.date, entry.lat, entry.lng, entry.location_name,
             entry.title, entry.content, json.dumps(asset_ids), pos, entry.mood, entry.weather, entry.time, entry.temp, entry.category)
        )
        return {"id": cur.lastrowid}

@app.put("/api/trips/{trip_id}/entries/reorder")
def reorder_entries(trip_id: int, payload: ReorderPayload):
    with get_db() as conn:
        for idx, entry_id in enumerate(payload.ordered_ids):
            conn.execute(
                "UPDATE entries SET position = ? WHERE id = ? AND trip_id = ?",
                (idx, entry_id, trip_id)
            )
        return {"status": "reordered"}

@app.put("/api/entries/{entry_id}")
def update_entry(entry_id: int, entry: EntryPayload):
    asset_ids = entry.immich_asset_ids or []
    with get_db() as conn:
        conn.execute(
            """UPDATE entries SET date = ?, lat = ?, lng = ?, location_name = ?, title = ?, content = ?, immich_asset_ids = ?, mood = ?, weather = ?, time = ?, temp = ?, category = ?
               WHERE id = ?""",
            (entry.date, entry.lat, entry.lng, entry.location_name,
             entry.title, entry.content, json.dumps(asset_ids), entry.mood, entry.weather, entry.time, entry.temp, entry.category, entry_id)
        )
        return {"status": "updated"}

@app.delete("/api/entries/{entry_id}")
def delete_entry(entry_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM activities WHERE entry_id = ?", (entry_id,))
        conn.execute("UPDATE expenses SET entry_id = NULL WHERE entry_id = ?", (entry_id,))
        conn.execute("DELETE FROM entries WHERE id = ?", (entry_id,))
        return {"status": "deleted"}

# --- ROUTES API JOURNAL PAR JOUR (infos du jour + activités) ---
@app.get("/api/trips/{trip_id}/days")
def list_days(trip_id: int):
    with get_db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM days WHERE trip_id = ? ORDER BY date ASC", (trip_id,)).fetchall()]

@app.post("/api/days")
def create_day(day: DayPayload):
    # Un seul enregistrement par (voyage, date) : une création sur une date existante la met à jour.
    with get_db() as conn:
        old = conn.execute("SELECT id FROM days WHERE trip_id = ? AND date = ?", (day.trip_id, day.date)).fetchone()
        if old:
            conn.execute(
                "UPDATE days SET title = ?, weather = ?, temp = ?, mood = ?, notes = ? WHERE id = ?",
                (day.title, day.weather, day.temp, day.mood, day.notes, old["id"])
            )
            return {"id": old["id"]}
        cur = conn.execute(
            "INSERT INTO days (trip_id, date, title, weather, temp, mood, notes) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (day.trip_id, day.date, day.title, day.weather, day.temp, day.mood, day.notes)
        )
        return {"id": cur.lastrowid}

@app.put("/api/days/{day_id}")
def update_day(day_id: int, day: DayPayload):
    with get_db() as conn:
        conn.execute(
            "UPDATE days SET title = ?, weather = ?, temp = ?, mood = ?, notes = ? WHERE id = ?",
            (day.title, day.weather, day.temp, day.mood, day.notes, day_id)
        )
        return {"status": "updated"}

@app.delete("/api/days/{day_id}")
def delete_day(day_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM days WHERE id = ?", (day_id,))
        return {"status": "deleted"}

@app.get("/api/trips/{trip_id}/activities")
def list_activities(trip_id: int):
    with get_db() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM activities WHERE trip_id = ? ORDER BY date ASC, time ASC, id ASC", (trip_id,)).fetchall()]

@app.post("/api/activities")
def create_activity(a: ActivityPayload):
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO activities (trip_id, entry_id, date, time, title, category) VALUES (?, ?, ?, ?, ?, ?)",
            (a.trip_id, a.entry_id, a.date, a.time, a.title, a.category)
        )
        return {"id": cur.lastrowid}

@app.put("/api/activities/{activity_id}")
def update_activity(activity_id: int, a: ActivityPayload):
    with get_db() as conn:
        conn.execute(
            "UPDATE activities SET entry_id = COALESCE(?, entry_id), date = ?, time = ?, title = ?, category = ? WHERE id = ?",
            (a.entry_id, a.date, a.time, a.title, a.category, activity_id)
        )
        return {"status": "updated"}

@app.delete("/api/activities/{activity_id}")
def delete_activity(activity_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM activities WHERE id = ?", (activity_id,))
        return {"status": "deleted"}

# --- ROUTES API RÉSERVATIONS & PHOTOS LOCALES ---
@app.get("/api/trips/{trip_id}/bookings")
def list_bookings(trip_id: int):
    with get_db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM bookings WHERE trip_id = ? ORDER BY start_datetime ASC", (trip_id,)).fetchall()]

@app.post("/api/bookings")
def create_booking(b: BookingPayload):
    with get_db() as conn:
        cur = conn.execute(
            """INSERT INTO bookings (trip_id, type, provider, ref_number, start_datetime, address, notes, photo_filename)
               VALUES (?, ?, ?, ?, ?, ?, ?, NULL)""",
            (b.trip_id, b.type, b.provider, b.ref_number, b.start_datetime, b.address, b.notes)
        )
        return {"id": cur.lastrowid}

@app.put("/api/bookings/{booking_id}")
def update_booking(booking_id: int, b: BookingPayload):
    with get_db() as conn:
        conn.execute(
            """UPDATE bookings SET type = ?, provider = ?, ref_number = ?, start_datetime = ?, address = ?, notes = ?
               WHERE id = ?""",
            (b.type, b.provider, b.ref_number, b.start_datetime, b.address, b.notes, booking_id)
        )
        return {"status": "updated"}

@app.delete("/api/bookings/{booking_id}")
def delete_booking(booking_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT photo_filename FROM bookings WHERE id = ?", (booking_id,)).fetchone()
        if row:
            remove_booking_photo_file(row["photo_filename"])
        conn.execute("DELETE FROM bookings WHERE id = ?", (booking_id,))
        return {"status": "deleted"}

@app.post("/api/bookings/{booking_id}/photo")
async def upload_booking_photo(booking_id: int, file: UploadFile = File(...)):
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Fichier vide")

    with get_db() as conn:
        row = conn.execute("SELECT photo_filename FROM bookings WHERE id = ?", (booking_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Réservation introuvable")
        filename = store_upload(content, file.filename, f"booking_{booking_id}", allow_pdf=True)
        remove_booking_photo_file(row["photo_filename"])
        conn.execute("UPDATE bookings SET photo_filename = ? WHERE id = ?", (filename, booking_id))

    return {"status": "uploaded", "photo_filename": filename}

@app.get("/api/bookings/{booking_id}/photo")
def get_booking_photo(booking_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT photo_filename FROM bookings WHERE id = ?", (booking_id,)).fetchone()
        if not row or not row["photo_filename"]:
            raise HTTPException(status_code=404, detail="Aucune photo associée")
        safe_name = os.path.basename(row["photo_filename"])
        filepath = os.path.join(BOOKING_PHOTOS_DIR, safe_name)
        if not os.path.isfile(filepath):
            raise HTTPException(status_code=404, detail="Fichier photo introuvable")
        return FileResponse(filepath)

@app.delete("/api/bookings/{booking_id}/photo")
def delete_booking_photo(booking_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT photo_filename FROM bookings WHERE id = ?", (booking_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Réservation introuvable")
        remove_booking_photo_file(row["photo_filename"])
        conn.execute("UPDATE bookings SET photo_filename = NULL WHERE id = ?", (booking_id,))
    return {"status": "photo_deleted"}

# --- ROUTES API BUDGET ---
@app.get("/api/trips/{trip_id}/expenses")
def list_expenses(trip_id: int):
    with get_db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM expenses WHERE trip_id = ? ORDER BY date DESC", (trip_id,)).fetchall()]

@app.post("/api/expenses")
def create_expense(e: ExpensePayload):
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO expenses (trip_id, entry_id, category, label, amount, date) VALUES (?, ?, ?, ?, ?, ?)",
            (e.trip_id, e.entry_id, e.category, e.label, e.amount, e.date)
        )
        return {"id": cur.lastrowid}

@app.put("/api/expenses/{expense_id}")
def update_expense(expense_id: int, e: ExpensePayload):
    with get_db() as conn:
        conn.execute(
            "UPDATE expenses SET entry_id = COALESCE(?, entry_id), category = ?, label = ?, amount = ?, date = ? WHERE id = ?",
            (e.entry_id, e.category, e.label, e.amount, e.date, expense_id)
        )
        return {"status": "updated"}

@app.delete("/api/expenses/{expense_id}")
def delete_expense(expense_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT receipt_filename FROM expenses WHERE id = ?", (expense_id,)).fetchone()
        if row:
            remove_booking_photo_file(row["receipt_filename"])
        conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
        return {"status": "deleted"}

@app.post("/api/expenses/{expense_id}/receipt")
async def upload_expense_receipt(expense_id: int, file: UploadFile = File(...)):
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Fichier vide")
    with get_db() as conn:
        row = conn.execute("SELECT receipt_filename FROM expenses WHERE id = ?", (expense_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Dépense introuvable")
        filename = store_upload(content, file.filename, f"receipt_{expense_id}", allow_pdf=True)
        remove_booking_photo_file(row["receipt_filename"])
        conn.execute("UPDATE expenses SET receipt_filename = ? WHERE id = ?", (filename, expense_id))
    return {"status": "uploaded", "receipt_filename": filename}

@app.get("/api/expenses/{expense_id}/receipt")
def get_expense_receipt(expense_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT receipt_filename FROM expenses WHERE id = ?", (expense_id,)).fetchone()
    if not row or not row["receipt_filename"]:
        raise HTTPException(status_code=404, detail="Aucune facture")
    path = os.path.join(BOOKING_PHOTOS_DIR, os.path.basename(row["receipt_filename"]))
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Fichier introuvable")
    return FileResponse(path)

@app.delete("/api/expenses/{expense_id}/receipt")
def delete_expense_receipt(expense_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT receipt_filename FROM expenses WHERE id = ?", (expense_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Dépense introuvable")
        remove_booking_photo_file(row["receipt_filename"])
        conn.execute("UPDATE expenses SET receipt_filename = NULL WHERE id = ?", (expense_id,))
    return {"status": "receipt_deleted"}

# --- SYNCHRONISATION HORS-LIGNE ---
# Les ids négatifs sont des ids temporaires créés hors-ligne par le client ; le serveur les convertit
# en vrais ids et mémorise la correspondance (sync_ops) pour rendre le rejeu d'un lot idempotent.
# Règle de conflit : la dernière modification reçue l'emporte.
SYNC_MODELS = {"trips": TripPayload, "entries": EntryPayload, "bookings": BookingPayload, "expenses": ExpensePayload,
               "days": DayPayload, "activities": ActivityPayload}
SYNC_ENTITIES = list(SYNC_MODELS)

class SyncOp(BaseModel):
    op_id: str
    action: Literal["create", "update", "delete", "reorder", "photo_delete"]
    entity: Literal["trips", "entries", "bookings", "expenses", "days", "activities"]
    id: Optional[int] = None
    data: Optional[dict] = None

class SyncPayload(BaseModel):
    ops: List[SyncOp]

def build_snapshot():
    with get_db() as conn:
        entries = []
        for r in conn.execute("SELECT * FROM entries ORDER BY position ASC, date ASC, id ASC").fetchall():
            d = dict(r)
            d["immich_asset_ids"] = json.loads(d["immich_asset_ids"] or "[]")
            entries.append(d)
        return {
            "trips": [dict(r) for r in conn.execute("SELECT * FROM trips").fetchall()],
            "entries": entries,
            "bookings": [dict(r) for r in conn.execute("SELECT * FROM bookings").fetchall()],
            "expenses": [dict(r) for r in conn.execute("SELECT * FROM expenses").fetchall()],
            "days": [dict(r) for r in conn.execute("SELECT * FROM days").fetchall()],
            "activities": [dict(r) for r in conn.execute("SELECT * FROM activities").fetchall()],
        }

def resolve_id(entity: str, value: Optional[int]) -> Optional[int]:
    if value is None or value >= 0:
        return value
    with get_db() as conn:
        row = conn.execute(
            "SELECT real_id FROM sync_ops WHERE entity = ? AND temp_id = ? AND real_id IS NOT NULL",
            (entity, value)
        ).fetchone()
        return row["real_id"] if row else None

def apply_sync_op(op: SyncOp) -> Optional[int]:
    data = dict(op.data or {})
    if data.get("trip_id") is not None:
        data["trip_id"] = resolve_id("trips", data["trip_id"])
        if data["trip_id"] is None:
            raise ValueError("Voyage parent introuvable")
    if data.get("entry_id") is not None:
        data["entry_id"] = resolve_id("entries", data["entry_id"])
        if data["entry_id"] is None:
            raise ValueError("Étape parente introuvable")

    if op.action == "create":
        model = SYNC_MODELS[op.entity](**data)
        creators = {"trips": create_trip, "entries": create_entry, "bookings": create_booking, "expenses": create_expense,
                    "days": create_day, "activities": create_activity}
        return creators[op.entity](model)["id"]

    target_id = resolve_id("trips" if op.action == "reorder" else op.entity, op.id)
    if target_id is None:
        raise ValueError("Élément introuvable sur le serveur")

    if op.action == "update":
        model = SYNC_MODELS[op.entity](**data)
        updaters = {"trips": update_trip, "entries": update_entry, "bookings": update_booking, "expenses": update_expense,
                    "days": update_day, "activities": update_activity}
        updaters[op.entity](target_id, model)
    elif op.action == "delete":
        deleters = {"trips": delete_trip, "entries": delete_entry, "bookings": delete_booking, "expenses": delete_expense,
                    "days": delete_day, "activities": delete_activity}
        deleters[op.entity](target_id)
    elif op.action == "reorder" and op.entity == "entries":
        ids = [resolve_id("entries", i) for i in data.get("ordered_ids", [])]
        reorder_entries(target_id, ReorderPayload(ordered_ids=[i for i in ids if i is not None]))
    elif op.action == "photo_delete" and op.entity == "bookings":
        delete_booking_photo(target_id)
    elif op.action == "photo_delete" and op.entity == "expenses":
        delete_expense_receipt(target_id)
    else:
        raise ValueError("Action non supportée")
    return None

@app.get("/api/snapshot")
def snapshot():
    return build_snapshot()

@app.post("/api/sync")
def sync(payload: SyncPayload):
    id_map = {entity: {} for entity in SYNC_ENTITIES}
    errors = []
    for op in payload.ops:
        with get_db() as conn:
            known = conn.execute("SELECT entity, temp_id, real_id FROM sync_ops WHERE op_id = ?", (op.op_id,)).fetchone()
        if known:
            if known["temp_id"] is not None and known["real_id"] is not None:
                id_map[op.entity][str(known["temp_id"])] = known["real_id"]
            continue
        try:
            real_id = apply_sync_op(op)
        except Exception as e:
            errors.append({"op_id": op.op_id, "action": op.action, "entity": op.entity, "detail": str(e)})
            continue
        temp_id = op.id if op.action == "create" and op.id is not None and op.id < 0 else None
        with get_db() as conn:
            conn.execute(
                "INSERT INTO sync_ops (op_id, entity, temp_id, real_id) VALUES (?, ?, ?, ?)",
                (op.op_id, op.entity, temp_id, real_id)
            )
        if temp_id is not None:
            id_map[op.entity][str(temp_id)] = real_id
    return {"id_map": id_map, "errors": errors, "snapshot": build_snapshot()}

# --- RELAIS DIRECT IMMICH (Zéro stockage local pour les photos du journal) ---
IMMICH_PAGE_SIZE = 100

@app.get("/api/immich/recent")
async def immich_recent(date: Optional[str] = None, page: int = Query(1, ge=1)):
    headers = {"x-api-key": IMMICH_API_KEY, "Accept": "application/json"}
    payload = {"size": IMMICH_PAGE_SIZE, "page": page, "type": "IMAGE"}
    if date:
        payload["takenAfter"] = f"{date}T00:00:00.000Z"
        payload["takenBefore"] = f"{date}T23:59:59.999Z"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.post(f"{IMMICH_URL}/api/search/metadata", json=payload, headers=headers)
            r.raise_for_status()
            data = r.json()
            items = data.get("assets", {}).get("items", [])
            return [{"id": a["id"], "date": a.get("fileCreatedAt", "")} for a in items]
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Erreur connexion Immich: {str(e)}")

@app.get("/api/immich/thumb/{asset_id}")
async def immich_thumb(asset_id: str):
    headers = {"x-api-key": IMMICH_API_KEY}
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.get(f"{IMMICH_URL}/api/assets/{asset_id}/thumbnail?size=thumbnail", headers=headers)
        return Response(content=r.content, media_type=r.headers.get("content-type", "image/jpeg"))

@app.get("/api/immich/full/{asset_id}")
async def immich_full(asset_id: str):
    headers = {"x-api-key": IMMICH_API_KEY}
    async with httpx.AsyncClient(timeout=15.0) as client:
        r = await client.get(f"{IMMICH_URL}/api/assets/{asset_id}/thumbnail?size=preview", headers=headers)
        return Response(content=r.content, media_type=r.headers.get("content-type", "image/jpeg"))

# --- EXPORT PDF ---
async def fetch_immich_preview(client: httpx.AsyncClient, asset_id: str) -> Optional[bytes]:
    try:
        r = await client.get(
            f"{IMMICH_URL}/api/assets/{asset_id}/thumbnail?size=preview",
            headers={"x-api-key": IMMICH_API_KEY},
        )
        return r.content if r.status_code == 200 else None
    except Exception:
        return None

TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
TILE_HEADERS = {"User-Agent": "Selftrail/1.0 (journal auto-heberge)"}

async def build_route_map(entries: list) -> Optional[bytes]:
    """Image de l'itinéraire ; sans accès aux tuiles OSM, le tracé est dessiné sur fond uni."""
    ordered = sorted(entries, key=lambda e: (e.get("date") or "", e.get("position") or 0, e["id"]))
    points = [(e["lat"], e["lng"]) for e in ordered if e.get("lat") is not None and e.get("lng") is not None]
    if not points:
        return None
    view = map_view(points)
    tiles = {}
    sem = asyncio.Semaphore(6)

    async def get_tile(client, key):
        z, x, y = key
        async with sem:
            try:
                r = await client.get(TILE_URL.format(z=z, x=x, y=y))
                if r.status_code == 200:
                    tiles[key] = r.content
            except Exception:
                pass

    async with httpx.AsyncClient(timeout=8.0, headers=TILE_HEADERS) as client:
        await asyncio.gather(*(get_tile(client, k) for k in view["tiles"]))
    return await asyncio.to_thread(render_map, points, view, tiles)

@app.get("/api/pdf/options")
def pdf_options():
    return {
        "defaults": pdf_fonts.DEFAULTS,
        "fonts": [
            {"id": k, "label": v["label"], "desc": v["desc"], "preview": v["preview"],
             "installed": pdf_fonts.is_installed(k),
             "body": pdf_fonts.FAMILIES[v["body"]]["stack"], "heading": pdf_fonts.FAMILIES[v["heading"]]["stack"]}
            for k, v in pdf_fonts.FONTS.items()
        ],
        "accents": [{"id": k, "label": v["label"], "rgb": list(v["rgb"])} for k, v in pdf_fonts.ACCENTS.items()],
        "sizes": [{"id": k, "label": v["label"]} for k, v in pdf_fonts.SIZES.items()],
        "emoji_font": pdf_fonts.emoji_font_path() is not None,
    }

@app.get("/api/fonts.css")
def fonts_css():
    """@font-face des familles installées (servies en local pour l'app et la prévisualisation du PDF)."""
    rules = []
    for fid, spec in pdf_fonts.FAMILIES.items():
        for style in spec["files"]:
            if pdf_fonts.family_path(fid, style):
                rules.append(
                    f"@font-face{{font-family:'{spec['label']}';font-display:swap;"
                    f"font-weight:200 900;font-style:{'italic' if style == 'I' else 'normal'};"
                    f"src:url('/api/fonts/{fid}/{'italic' if style == 'I' else 'regular'}.ttf')}}")
    return Response("\n".join(rules), media_type="text/css", headers={"Cache-Control": "no-cache"})

@app.get("/api/fonts/{family_id}/{style}.ttf")
def font_file(family_id: str, style: str):
    if style not in ("regular", "italic"):
        raise HTTPException(status_code=404, detail="Police introuvable")
    path = pdf_fonts.family_path(family_id, "I" if style == "italic" else "")
    if not path or (style == "italic" and path == pdf_fonts.family_path(family_id, "")):
        raise HTTPException(status_code=404, detail="Police introuvable")
    return FileResponse(path, media_type="font/ttf", headers={"Cache-Control": "public, max-age=86400"})

# --- RÉGLAGES (langue, unité de température, format de l'heure), partagés entre les appareils ---
class SettingsPayload(BaseModel):
    lang: Literal["fr", "en", "es", "de", "it", "pt"] = "fr"
    temp_unit: Literal["C", "F"] = "C"
    time_format: Literal["fr", "en"] = "fr"

def read_settings() -> dict:
    with get_db() as conn:
        stored = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings").fetchall()}
    return {k: (stored.get(k) if stored.get(k) else v) for k, v in i18n.DEFAULT_SETTINGS.items()}

@app.get("/api/settings")
def get_settings():
    return read_settings()

@app.put("/api/settings")
def put_settings(payload: SettingsPayload):
    with get_db() as conn:
        for key, value in payload.model_dump().items():
            conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                         "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
    return payload.model_dump()

@app.get("/api/i18n/{lang}.js")
def i18n_script(lang: str):
    """Dictionnaire de la langue, chargé avant l'interface (window.I18N ; vide pour le français)."""
    if lang not in i18n.LANGS:
        raise HTTPException(status_code=404, detail="Langue inconnue")
    body = "window.I18N = " + json.dumps(i18n.load(lang), ensure_ascii=False) + ";"
    return Response(content=body, media_type="application/javascript", headers={"Cache-Control": "no-cache"})

@app.get("/api/trips/{trip_id}/export.pdf")
async def export_trip_pdf(
    trip_id: int,
    font: str = "jakarta-playfair",
    size: str = "normal",
    accent: str = "terracotta",
    map: bool = True,
    tags: bool = True,
    photos_on: bool = Query(True, alias="photos"),
    numbers: bool = True,
    scope: str = "full",
    day: str = "",
    lang: Optional[str] = None,
    unit: Optional[str] = None,
    time_format: Optional[str] = None,
):
    prefs = read_settings()
    options = {"font": font, "size": size, "accent": accent, "map": map,
               "tags": tags, "photos": photos_on, "numbers": numbers,
               "scope": scope, "day": day,
               "lang": lang if lang in i18n.LANGS else prefs["lang"],
               "unit": unit if unit in i18n.TEMP_UNITS else prefs["temp_unit"],
               "time_format": time_format if time_format in i18n.TIME_FORMATS else prefs["time_format"]}
    with get_db() as conn:
        trip = conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,)).fetchone()
        if not trip:
            raise HTTPException(status_code=404, detail="Voyage introuvable")
        trip = dict(trip)
        entries = [dict(r) for r in conn.execute("SELECT * FROM entries WHERE trip_id = ?", (trip_id,)).fetchall()]
        days = [dict(r) for r in conn.execute("SELECT * FROM days WHERE trip_id = ?", (trip_id,)).fetchall()]
        activities = [dict(r) for r in conn.execute("SELECT * FROM activities WHERE trip_id = ?", (trip_id,)).fetchall()]
        expenses = [dict(r) for r in conn.execute("SELECT * FROM expenses WHERE trip_id = ?", (trip_id,)).fetchall()]
        bookings = [dict(r) for r in conn.execute("SELECT * FROM bookings WHERE trip_id = ?", (trip_id,)).fetchall()]

    booking_images = {}
    for b in bookings:
        name = b.get("photo_filename")
        if name and not name.lower().endswith(".pdf"):
            path = os.path.join(BOOKING_PHOTOS_DIR, os.path.basename(name))
            if os.path.isfile(path):
                with open(path, "rb") as f:
                    img = pdf_prepare_image(f.read(), 600)
                if img:
                    booking_images[b["id"]] = img

    photos = {}
    cover_bytes = None
    async with httpx.AsyncClient(timeout=15.0) as client:
        cover_id = trip.get("cover_photo_id")
        if is_local_cover(cover_id):
            path = os.path.join(BOOKING_PHOTOS_DIR, os.path.basename(cover_id[len(LOCAL_COVER_PREFIX):]))
            if os.path.isfile(path):
                with open(path, "rb") as f:
                    cover_bytes = f.read()
        elif cover_id:
            cover_bytes = await fetch_immich_preview(client, cover_id)

        for e in entries:
            try:
                ids = json.loads(e.get("immich_asset_ids") or "[]")
            except ValueError:
                ids = []
            results = await asyncio.gather(*(fetch_immich_preview(client, a) for a in ids[:4]))
            photos[e["id"]] = [b for b in results if b]

    map_image = await build_route_map(entries) if map else None
    pdf_bytes = await asyncio.to_thread(build_pdf, trip, entries, cover_bytes, photos, map_image, options,
                                       days, activities, expenses, bookings, booking_images)
    safe = "".join(c if (c.isascii() and c.isalnum()) else "_" for c in trip["title"]).strip("_") or "voyage"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{safe}.pdf"'},
    )

# --- SAUVEGARDE / RESTAURATION ---
BACKUP_FORMAT = 1
BACKUP_MAX_BYTES = 1024 ** 3          # taille maximale de l'archive envoyée (1 Go)
BACKUP_MAX_UNPACKED = 2 * 1024 ** 3   # taille maximale une fois décompressée (2 Go)
BACKUP_TABLES = {"trips", "entries", "bookings", "expenses", "days", "activities"}
SAFE_FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,200}$")
SAFETY_SUFFIX = ".avant-restauration"
backup_lock = threading.Lock()


def data_dir() -> str:
    return os.path.dirname(os.path.abspath(DB_PATH))


def photo_files() -> List[str]:
    return sorted(n for n in os.listdir(BOOKING_PHOTOS_DIR)
                  if SAFE_FILE_NAME.match(n) and os.path.isfile(os.path.join(BOOKING_PHOTOS_DIR, n)))


def copy_database(src_path: str, dst_path: str):
    """Copie cohérente d'une base SQLite (API de sauvegarde, sans arrêter l'application)."""
    src = sqlite3.connect(src_path)
    dst = sqlite3.connect(dst_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def remove_quietly(path: str):
    try:
        if os.path.isdir(path):
            shutil.rmtree(path)
        elif os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


# --- MISE À JOUR DEPUIS L'APPLICATION ---
# Le service web n'a aucun droit root : il détecte la dernière release GitHub et dépose un fichier « demande ».
# Une unité systemd root (update-selftrail.sh, installée par install-journal.sh) applique alors la mise à jour.
RELEASE_REPO = "Zoxtac/Selftrail"
RELEASE_API = f"https://api.github.com/repos/{RELEASE_REPO}/releases/latest"
UPDATER_ENABLED = os.getenv("SELFTRAIL_UPDATER") == "1"
VERSION_RE = re.compile(r"^v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})$")
UPDATE_REQUEST = "update-request"
UPDATE_STATUS = "update-status.json"
release_cache = {"at": 0.0, "ok": False, "data": None}
release_lock = asyncio.Lock()


def parse_version(text) -> Optional[tuple]:
    m = VERSION_RE.match(str(text or "").strip())
    return tuple(int(g) for g in m.groups()) if m else None


def current_version() -> str:
    try:
        with open(os.path.join(APP_DIR, "VERSION"), encoding="utf-8") as f:
            v = f.read().strip()
        return v if parse_version(v) else "0.0.0"
    except OSError:
        return "0.0.0"


async def latest_release() -> Optional[dict]:
    """Dernière release publiée (mise en cache : 24 h en cas de succès, 5 min en cas d'échec ; ?refresh=true force la vérification)."""
    async with release_lock:
        age = time.time() - release_cache["at"]
        if release_cache["at"] and age < (86400 if release_cache["ok"] else 300):
            return release_cache["data"]
        data = None
        try:
            async with httpx.AsyncClient(timeout=6) as client:
                r = await client.get(RELEASE_API, headers={"Accept": "application/vnd.github+json",
                                                           "User-Agent": "Selftrail-updater"})
            if r.status_code == 200:
                j = r.json()
                if parse_version(j.get("tag_name")) and not j.get("draft") and not j.get("prerelease"):
                    data = {"tag": j["tag_name"], "version": j["tag_name"].lstrip("v"),
                            "notes": str(j.get("body") or "")[:2000],
                            "url": f"https://github.com/{RELEASE_REPO}/releases/tag/{j['tag_name']}"}
        except (httpx.HTTPError, ValueError):
            data = None
        release_cache.update(at=time.time(), ok=data is not None, data=data)
        return data


def read_update_status() -> Optional[dict]:
    try:
        with open(os.path.join(data_dir(), UPDATE_STATUS), encoding="utf-8") as f:
            st = json.load(f)
        return {"state": str(st.get("state", "")), "tag": str(st.get("tag", "")),
                "message": str(st.get("message", ""))[:200]}
    except (OSError, ValueError):
        return None


def update_pending() -> bool:
    st = read_update_status()
    return os.path.exists(os.path.join(data_dir(), UPDATE_REQUEST)) or bool(st and st["state"] == "running")


@app.get("/api/version")
async def get_version(refresh: bool = False):
    if refresh:
        release_cache["at"] = 0.0
    cur = current_version()
    rel = await latest_release()
    available = bool(rel and parse_version(rel["tag"]) > parse_version(cur))
    return {"current": cur, "latest": rel["version"] if rel else None,
            "update_available": available, "notes": rel["notes"] if rel else "",
            "url": rel["url"] if rel else "", "can_update": UPDATER_ENABLED,
            "updating": update_pending(), "status": read_update_status()}


@app.post("/api/update", status_code=202)
async def start_update():
    if not UPDATER_ENABLED:
        raise HTTPException(status_code=409, detail="La mise à jour automatique n'est pas disponible sur ce serveur")
    release_cache["at"] = 0.0
    rel = await latest_release()
    if not rel or parse_version(rel["tag"]) <= parse_version(current_version()):
        raise HTTPException(status_code=409, detail="Aucune mise à jour disponible")
    if update_pending():
        raise HTTPException(status_code=409, detail="Une mise à jour est déjà en cours")
    # Simple déclencheur : le script root relit lui-même la dernière release, rien de ce fichier n'est exécuté.
    path = os.path.join(data_dir(), UPDATE_REQUEST)
    with open(path, "w", encoding="utf-8") as f:
        f.write(datetime.now(timezone.utc).isoformat(timespec="seconds") + "\n")
    return {"status": "requested", "version": rel["version"]}


@app.get("/api/backup")
def download_backup():
    fd, zip_path = tempfile.mkstemp(prefix=".sauvegarde-", suffix=".zip", dir=data_dir())
    os.close(fd)
    db_copy = zip_path + ".db"
    try:
        with backup_lock:
            copy_database(DB_PATH, db_copy)
            with zipfile.ZipFile(zip_path, "w") as zf:
                manifest = {"app": "Selftrail", "format": BACKUP_FORMAT,
                            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
                zf.writestr("manifest.json", json.dumps(manifest, indent=2))
                zf.write(db_copy, "voyages.db", compress_type=zipfile.ZIP_DEFLATED)
                for name in photo_files():  # images déjà compressées : stockées telles quelles
                    zf.write(os.path.join(BOOKING_PHOTOS_DIR, name), f"booking_photos/{name}",
                             compress_type=zipfile.ZIP_STORED)
    except Exception:
        remove_quietly(zip_path)
        raise
    finally:
        remove_quietly(db_copy)
    filename = f"selftrail-sauvegarde-{datetime.now().strftime('%Y-%m-%d')}.zip"
    return FileResponse(zip_path, media_type="application/zip", filename=filename,
                        background=BackgroundTask(remove_quietly, zip_path))


def extract_backup(upload, work_dir: str) -> str:
    """Contrôle l'archive et l'extrait dans work_dir. Renvoie le chemin de la base extraite."""
    upload.seek(0, os.SEEK_END)
    if upload.tell() > BACKUP_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Archive trop volumineuse")
    upload.seek(0)
    try:
        zf = zipfile.ZipFile(upload)
    except zipfile.BadZipFile:
        raise HTTPException(status_code=400, detail="Fichier ZIP invalide")
    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        names = [i.filename for i in infos]
        if len(names) != len(set(names)) or "manifest.json" not in names or "voyages.db" not in names:
            raise HTTPException(status_code=400, detail="Ce fichier n'est pas une sauvegarde Selftrail")
        for info in infos:
            if info.filename in ("manifest.json", "voyages.db"):
                continue
            folder, _, name = info.filename.partition("/")
            if folder != "booking_photos" or not SAFE_FILE_NAME.match(name):
                raise HTTPException(status_code=400, detail=f"Contenu inattendu dans l'archive : {info.filename}")
        if sum(i.file_size for i in infos) > BACKUP_MAX_UNPACKED:
            raise HTTPException(status_code=413, detail="Archive trop volumineuse une fois décompressée")
        try:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise HTTPException(status_code=400, detail="Manifeste de sauvegarde illisible")
        if not isinstance(manifest, dict) or manifest.get("app") != "Selftrail":
            raise HTTPException(status_code=400, detail="Ce fichier n'est pas une sauvegarde Selftrail")
        if not isinstance(manifest.get("format"), int) or manifest["format"] > BACKUP_FORMAT:
            raise HTTPException(status_code=400, detail="Format de sauvegarde non pris en charge")

        os.makedirs(os.path.join(work_dir, "booking_photos"))
        written = 0
        for info in infos:
            if info.filename == "manifest.json":
                continue
            target = os.path.join(work_dir, *info.filename.split("/"))
            with zf.open(info) as src, open(target, "wb") as dst:
                while chunk := src.read(1024 * 1024):
                    written += len(chunk)  # contrôle réel : la taille annoncée peut être fausse
                    if written > BACKUP_MAX_UNPACKED:
                        raise HTTPException(status_code=413, detail="Archive trop volumineuse une fois décompressée")
                    dst.write(chunk)

    db_path = os.path.join(work_dir, "voyages.db")
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            ok = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        ok, tables = False, set()
    if not ok or not BACKUP_TABLES.issubset(tables):
        raise HTTPException(status_code=400, detail="La base de la sauvegarde est invalide ou endommagée")
    return db_path


def move_files(src_dir: str, dst_dir: str, names: List[str]):
    for name in names:
        os.replace(os.path.join(src_dir, name), os.path.join(dst_dir, name))


@app.post("/api/restore")
def restore_backup(file: UploadFile = File(...)):
    work_dir = tempfile.mkdtemp(prefix=".restauration-", dir=data_dir())
    # Dossiers de travail placés dans BOOKING_PHOTOS_DIR : les déplacements restent sur le même disque.
    incoming = os.path.join(BOOKING_PHOTOS_DIR, ".restauration")
    safety_photos = os.path.join(BOOKING_PHOTOS_DIR, SAFETY_SUFFIX)
    safety_db = DB_PATH + SAFETY_SUFFIX
    try:
        if not backup_lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="Une sauvegarde ou une restauration est déjà en cours")
        try:
            new_db = extract_backup(file.file, work_dir)
            remove_quietly(incoming)
            shutil.copytree(os.path.join(work_dir, "booking_photos"), incoming)
            new_photos = sorted(os.listdir(incoming))

            # Copie de secours de l'état actuel (remplace la précédente)
            remove_quietly(safety_db)
            copy_database(DB_PATH, safety_db)
            remove_quietly(safety_photos)
            os.makedirs(safety_photos)
            old_photos = photo_files()
            move_files(BOOKING_PHOTOS_DIR, safety_photos, old_photos)
            try:
                move_files(incoming, BOOKING_PHOTOS_DIR, new_photos)
                copy_database(new_db, DB_PATH)
                init_db()  # met à niveau une sauvegarde d'une version antérieure
            except Exception:
                # Retour à l'état d'avant la restauration
                move_files(BOOKING_PHOTOS_DIR, incoming, [n for n in new_photos
                           if os.path.exists(os.path.join(BOOKING_PHOTOS_DIR, n))])
                move_files(safety_photos, BOOKING_PHOTOS_DIR, old_photos)
                copy_database(safety_db, DB_PATH)
                raise
        finally:
            backup_lock.release()
    finally:
        remove_quietly(work_dir)
        remove_quietly(incoming)
    snap = build_snapshot()
    return {"ok": True, "trips": len(snap["trips"]), "photos": len(new_photos)}

# --- PAGES WEB ---
@app.get("/", response_class=HTMLResponse)
@app.get("/voyages", response_class=HTMLResponse)
@app.get("/voyage/{trip_id}", response_class=HTMLResponse)
def index(trip_id: Optional[int] = None):
    with open(os.path.join(APP_DIR, "index.html"), "r", encoding="utf-8") as f:
        return f.read()