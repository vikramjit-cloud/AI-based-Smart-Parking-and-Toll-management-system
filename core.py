"""Core logic for the AI-Powered Smart Parking and Toll Management System (Simulation Mode).

Everything that touches the database, billing, slot allocation, virtual hardware, sample data
and the machine-learning model lives here, so the Streamlit UI (app.py) stays thin and the
workflow can be tested without a browser.
"""
import base64
import json
import math
import os
import random
import re
import sqlite3
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_SOURCE_MTIME = os.path.getmtime(__file__)  # lets app.py detect that this file changed while the server runs
DB_PATH = os.environ.get("SPTMS_DB", os.path.join(BASE_DIR, "data", "smart_parking.db"))
TS_FMT = "%Y-%m-%d %H:%M:%S"

CATEGORIES = ["Bike", "Car", "Bus", "Truck"]
SLOT_TYPES = ["Bike", "Car", "Heavy"]
# Slot types each category may use, in order of preference (exact fit first, then overflow).
COMPATIBLE_SLOTS = {"Bike": ["Bike", "Car"], "Car": ["Car", "Heavy"], "Bus": ["Heavy"], "Truck": ["Heavy"]}
PAYMENT_MODES = ["FASTag", "UPI", "Card", "Cash"]
GATES = ["G-01", "G-02", "G-03"]

# category: (toll base rate ₹ per crossing, parking ₹ per hour, parking daily maximum ₹) - editable from the UI.
# A daily maximum of 0 means "no cap" (pure hourly billing).
DEFAULT_RATES = {"Bike": (25, 10, 80), "Car": (95, 30, 300), "Bus": (320, 80, 800), "Truck": (510, 100, 1000)}
# (route name, distance km, toll multiplier)
DEFAULT_ROUTES = [
    ("NH-44 City Bypass", 18.0, 1.00),
    ("NH-48 Expressway Link", 32.0, 1.50),
    ("Ring Road Connector", 9.0, 0.60),
    ("Airport Express Corridor", 24.0, 1.25),
]
DEFAULT_SETTINGS = {"grace_minutes": "10", "parking_gst_percent": "18", "seeded": "0"}
# (zone, slot type, number of slots, distance of first slot from the entry gate in metres)
DEFAULT_ZONES = [("A", "Bike", 12, 15), ("B", "Car", 20, 35), ("C", "Car", 16, 90), ("D", "Heavy", 8, 140)]
SLOT_SPACING_M = 4

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(
    key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rates(
    category TEXT PRIMARY KEY,
    toll_base REAL NOT NULL CHECK (toll_base >= 0),
    parking_hourly REAL NOT NULL CHECK (parking_hourly >= 0),
    daily_cap REAL NOT NULL DEFAULT 0 CHECK (daily_cap >= 0),
    updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS routes(
    route_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    distance_km REAL NOT NULL CHECK (distance_km > 0),
    toll_multiplier REAL NOT NULL CHECK (toll_multiplier > 0),
    active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS vehicles(
    vehicle_id INTEGER PRIMARY KEY AUTOINCREMENT,
    reg_no TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    registered_at TEXT NOT NULL,
    last_seen TEXT,
    owner_mobile TEXT);
CREATE TABLE IF NOT EXISTS parking_slots(
    slot_id TEXT PRIMARY KEY,
    zone TEXT NOT NULL,
    slot_type TEXT NOT NULL,
    distance_m INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'Available' CHECK (status IN ('Available', 'Occupied')),
    current_record_id INTEGER REFERENCES parking_records(record_id),
    active INTEGER NOT NULL DEFAULT 1,
    sensor_updated_at TEXT);
__RECORDS_TABLE__;
CREATE UNIQUE INDEX IF NOT EXISTS ux_one_active_visit ON parking_records(vehicle_id) WHERE status = 'Inside';
CREATE UNIQUE INDEX IF NOT EXISTS ux_one_vehicle_per_slot ON parking_records(slot_id) WHERE status = 'Inside';
CREATE INDEX IF NOT EXISTS ix_records_entry ON parking_records(entry_time);
CREATE TABLE IF NOT EXISTS toll_transactions(
    toll_id INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id INTEGER NOT NULL UNIQUE REFERENCES parking_records(record_id),
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(vehicle_id),
    route_id INTEGER NOT NULL REFERENCES routes(route_id),
    category TEXT NOT NULL,
    base_rate REAL NOT NULL,
    multiplier REAL NOT NULL,
    amount REAL NOT NULL CHECK (amount >= 0),
    payment_mode TEXT NOT NULL,
    txn_ref TEXT NOT NULL UNIQUE,
    gate_id TEXT NOT NULL,
    paid_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_toll_paid ON toll_transactions(paid_at);
CREATE TABLE IF NOT EXISTS parking_transactions(
    parking_txn_id INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id INTEGER NOT NULL UNIQUE REFERENCES parking_records(record_id),
    duration_min REAL NOT NULL,
    billable_hours INTEGER NOT NULL,
    hourly_rate REAL NOT NULL,
    daily_cap REAL NOT NULL DEFAULT 0,
    base_amount REAL NOT NULL,
    gst_percent REAL NOT NULL,
    gst_amount REAL NOT NULL,
    amount REAL NOT NULL CHECK (amount >= 0),
    created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_parking_created ON parking_transactions(created_at);
CREATE TABLE IF NOT EXISTS payments(
    payment_id INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_no TEXT NOT NULL UNIQUE,
    record_id INTEGER NOT NULL UNIQUE REFERENCES parking_records(record_id),
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(vehicle_id),
    toll_amount REAL NOT NULL,
    parking_amount REAL NOT NULL,
    total_amount REAL NOT NULL,
    amount_collected_now REAL NOT NULL,
    payment_mode TEXT NOT NULL,
    txn_ref TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,
    paid_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS event_log(
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    source TEXT NOT NULL,
    message TEXT NOT NULL,
    record_id INTEGER);
CREATE INDEX IF NOT EXISTS ix_event_ts ON event_log(ts);
CREATE TABLE IF NOT EXISTS notifications(
    notif_id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(vehicle_id),
    record_id INTEGER,
    mobile TEXT NOT NULL,
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    receipt_no TEXT,
    channel TEXT NOT NULL DEFAULT 'SMS (simulated)',
    status TEXT NOT NULL DEFAULT 'Simulated',
    status_detail TEXT,
    sent_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_notif_mobile ON notifications(mobile, sent_at);
"""
# One row per vehicle visit. visit_type 'Parking' = toll + parking (slot required);
# 'TollOnly' = pass-through traffic that pays toll and drives on (no slot, status 'Passed').
RECORDS_TABLE = """CREATE TABLE IF NOT EXISTS parking_records(
    record_id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(vehicle_id),
    category TEXT NOT NULL,
    route_id INTEGER REFERENCES routes(route_id),
    slot_id TEXT REFERENCES parking_slots(slot_id),
    entry_time TEXT NOT NULL,
    exit_time TEXT,
    duration_min REAL,
    status TEXT NOT NULL CHECK (status IN ('Inside', 'Exited', 'Passed')),
    entry_method TEXT NOT NULL,
    visit_type TEXT NOT NULL DEFAULT 'Parking' CHECK (visit_type IN ('Parking', 'TollOnly')),
    CHECK (visit_type = 'TollOnly' OR slot_id IS NOT NULL))"""
SCHEMA = SCHEMA.replace("__RECORDS_TABLE__", RECORDS_TABLE)
VISIT_TYPES = {"Parking": "Toll + Parking", "TollOnly": "Toll only (pass-through)"}


# --------------------------------------------------------------------------- helpers
@contextmanager
def get_conn():
    """Open a short-lived connection; commit on success, roll back on any error."""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def query(sql, params=()):
    with get_conn() as conn:
        return pd.read_sql_query(sql, conn, params=params)


def now_dt():
    return datetime.now().replace(microsecond=0)


def now_str():
    return now_dt().strftime(TS_FMT)


def parse_ts(value):
    return datetime.strptime(value, TS_FMT)


def inr(amount, decimals=2):
    """Format a number as Indian Rupees with lakh/crore digit grouping, e.g. ₹1,23,456.00."""
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        amount = 0.0
    if math.isnan(amount):
        amount = 0.0
    sign = "-" if amount < 0 else ""
    whole, _, frac = f"{abs(amount):.{decimals}f}".partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = [head[max(i - 2, 0):i] for i in range(len(head), 0, -2)][::-1]
        whole = ",".join(groups) + "," + tail
    return f"{sign}₹{whole}" + (f".{frac}" if frac else "")


def fmt_duration(minutes):
    minutes = int(round(minutes or 0))
    days, rem = divmod(minutes, 1440)
    hours, mins = divmod(rem, 60)
    return (f"{days} d " if days else "") + f"{hours} h {mins} min"


def normalize_reg(reg_no):
    return re.sub(r"[^A-Z0-9]", "", str(reg_no or "").upper())


# Indian state / union-territory RTO codes (current and legacy).
STATE_CODES_ALL = ("AN AP AR AS BR CG CH DD DL DN GA GJ HP HR JH JK KA KL LA LD MH ML MN MP MZ NL OD OR PB PY "
                   "RJ SK TN TR TS UA UK UP WB").split()
_STATE_RE = "(?:" + "|".join(STATE_CODES_ALL) + ")"
REG_PATTERNS = [
    re.compile(rf"^{_STATE_RE}\d{{1,2}}[A-Z]{{0,3}}\d{{1,4}}$"),  # standard: DL01AB1234, MH12A123, KA05MN4321
    re.compile(r"^\d{2}BH\d{4}[A-Z]{1,2}$"),  # Bharat series: 22BH1234AA
]


def validate_reg(reg_no):
    reg = normalize_reg(reg_no)
    if not reg:
        return False, "Registration number is required."
    if not 6 <= len(reg) <= 11:
        return False, "Registration number must be 6-11 letters/digits (e.g. DL01AB1234)."
    if not any(p.match(reg) for p in REG_PATTERNS):
        return False, ("Invalid Indian registration number (must start with a valid state code). "
                       "Examples: DL01AB1234, MH12A123, 22BH1234AA.")
    return True, reg


def make_txn_ref(mode):
    prefix = {"FASTag": "FTG", "UPI": "UPI", "Card": "CRD", "Cash": "CSH"}.get(mode, "TXN")
    return f"{prefix}{uuid.uuid4().hex[:12].upper()}"


def toll_amount(base_rate, multiplier):
    """Toll = category base rate x route multiplier, rounded to the nearest ₹5 (NHAI style)."""
    return float(max(0, math.floor(base_rate * multiplier / 5 + 0.5) * 5))


def compute_parking_fee(duration_min, hourly_rate, grace_minutes, gst_percent, daily_cap=0):
    """Parking is free within the grace period, otherwise every started hour is billed, plus GST.

    With a daily maximum (daily_cap > 0) each full 24 h block costs at most the cap, and the remaining
    hours cost the hourly rate but never more than one more day's cap. daily_cap = 0 disables the cap."""
    duration_min = max(float(duration_min), 0.0)
    hourly_rate, daily_cap = float(hourly_rate), max(float(daily_cap or 0), 0.0)
    hours = 0 if duration_min <= grace_minutes else int(math.ceil(duration_min / 60))
    base = hours * hourly_rate
    if daily_cap > 0:
        full_days, rest = divmod(hours, 24)
        base = full_days * min(daily_cap, 24 * hourly_rate) + min(rest * hourly_rate, daily_cap)
    base = round(base, 2)
    gst = round(base * float(gst_percent) / 100, 2)
    return {"duration_min": round(duration_min, 2), "billable_hours": hours, "hourly_rate": hourly_rate,
            "daily_cap": daily_cap, "base_amount": base, "gst_percent": float(gst_percent), "gst_amount": gst,
            "amount": round(base + gst, 2)}


def parking_fee_label(bill):
    """Readable breakdown of the parking charge, e.g. '30 h, daily max applied: 1 day × ₹300.00 + 6 h × ₹30.00/h'."""
    hours, rate = int(bill["billable_hours"]), float(bill["hourly_rate"])
    cap = float(bill.get("daily_cap") or 0)
    if cap <= 0 or bill["base_amount"] >= round(hours * rate, 2) - 0.005:
        return f"{hours} h × {inr(rate)}/h"
    days, rest = divmod(hours, 24)
    parts = [f"{days} day{'s' if days > 1 else ''} × {inr(min(cap, 24 * rate))}"] if days else []
    if rest:
        parts.append(f"{rest} h capped at {inr(cap)}" if rest * rate > cap else f"{rest} h × {inr(rate)}/h")
    return f"{hours} h, daily max applied: " + " + ".join(parts)


def log_event(conn, source, message, record_id=None, ts=None):
    conn.execute("INSERT INTO event_log(ts, source, message, record_id) VALUES (?,?,?,?)",
                 (ts or now_str(), source, message, record_id))


# --------------------------------------------------------------------------- settings & configuration
def get_settings():
    with get_conn() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    data = {**DEFAULT_SETTINGS, **{r["key"]: r["value"] for r in rows}}
    data["grace_minutes"] = float(data["grace_minutes"])
    data["parking_gst_percent"] = float(data["parking_gst_percent"])
    return data


def set_setting(key, value, conn=None):
    sql = ("INSERT INTO settings(key, value, updated_at) VALUES (?,?,?) "
           "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at")
    if conn is not None:
        conn.execute(sql, (key, str(value), now_str()))
        return
    with get_conn() as c:
        c.execute(sql, (key, str(value), now_str()))


def update_parking_settings(grace_minutes, gst_percent):
    if not 0 <= float(grace_minutes) <= 120:
        raise ValueError("Grace period must be between 0 and 120 minutes.")
    if not 0 <= float(gst_percent) <= 28:
        raise ValueError("GST must be between 0% and 28%.")
    with get_conn() as conn:
        set_setting("grace_minutes", float(grace_minutes), conn)
        set_setting("parking_gst_percent", float(gst_percent), conn)
        log_event(conn, "ADMIN", f"Parking settings updated: grace {grace_minutes} min, GST {gst_percent}%")


def get_rates():
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM rates").fetchall()
    rates = {r["category"]: dict(r) for r in rows}
    return {c: rates[c] for c in CATEGORIES if c in rates}


def update_rates(rate_rows):
    """rate_rows: iterable of dicts with category, toll_base, parking_hourly and optional daily_cap (0 = no cap)."""
    with get_conn() as conn:
        for row in rate_rows:
            cat = row["category"]
            if cat not in CATEGORIES:
                raise ValueError(f"Unknown category: {cat}")
            toll, park = float(row["toll_base"]), float(row["parking_hourly"])
            cap = row.get("daily_cap")
            if cap is None:  # keep the current daily maximum when the caller does not send one
                cap = conn.execute("SELECT daily_cap FROM rates WHERE category=?", (cat,)).fetchone()[0]
            cap = float(cap)
            if not (0 <= toll <= 10000 and 0 <= park <= 5000 and 0 <= cap <= 50000):
                raise ValueError(f"Rates for {cat} are out of range "
                                 "(toll ₹0-10,000, parking ₹0-5,000/h, daily max ₹0-50,000).")
            if 0 < cap < park:
                raise ValueError(f"Daily maximum for {cat} ({inr(cap)}) cannot be less than one hour's parking "
                                 f"({inr(park)}). Use 0 for no daily maximum.")
            conn.execute("UPDATE rates SET toll_base=?, parking_hourly=?, daily_cap=?, updated_at=? WHERE category=?",
                         (toll, park, cap, now_str(), cat))
        log_event(conn, "ADMIN", "Toll and parking rates updated")


def get_routes(active_only=True):
    sql = "SELECT * FROM routes" + (" WHERE active = 1" if active_only else "") + " ORDER BY route_id"
    return query(sql)


def save_routes(route_rows):
    """Insert/update routes from an edited table. Rows without route_id are new routes."""
    with get_conn() as conn:
        for row in route_rows:
            name = str(row.get("name") or "").strip()
            if not name:
                continue
            dist, mult = float(row.get("distance_km") or 0), float(row.get("toll_multiplier") or 0)
            if dist <= 0 or not 0 < mult <= 10:
                raise ValueError(f"Route '{name}': distance must be > 0 and multiplier between 0 and 10.")
            active = row.get("active")
            active = 1 if active is None or (isinstance(active, float) and math.isnan(active)) else int(bool(active))
            rid = row.get("route_id")
            if rid is None or (isinstance(rid, float) and math.isnan(rid)):
                conn.execute("INSERT INTO routes(name, distance_km, toll_multiplier, active) VALUES (?,?,?,?)",
                             (name, dist, mult, active))
            else:
                conn.execute("UPDATE routes SET name=?, distance_km=?, toll_multiplier=?, active=? WHERE route_id=?",
                             (name, dist, mult, active, int(rid)))
        if conn.execute("SELECT COUNT(*) FROM routes WHERE active=1").fetchone()[0] == 0:
            raise ValueError("At least one route must remain active.")
        log_event(conn, "ADMIN", "Toll routes updated")


def calc_toll(category, route_id, conn=None):
    def _calc(c):
        rate = c.execute("SELECT toll_base FROM rates WHERE category=?", (category,)).fetchone()
        route = c.execute("SELECT * FROM routes WHERE route_id=?", (route_id,)).fetchone()
        if rate is None or route is None:
            raise ValueError("Unknown vehicle category or route.")
        return {"base_rate": float(rate["toll_base"]), "multiplier": float(route["toll_multiplier"]),
                "amount": toll_amount(rate["toll_base"], route["toll_multiplier"]), "route_name": route["name"],
                "route_active": bool(route["active"])}
    if conn is not None:
        return _calc(conn)
    with get_conn() as c:
        return _calc(c)


# --------------------------------------------------------------------------- slots
def recommend_slot(category, conn=None, expected_min=None):
    """Nearest available slot of the best-fitting type.

    If the AI stay prediction (expected_min) says the vehicle will stay long (>= LONG_STAY_MIN), it is parked
    in the farthest free slot of that type instead, keeping the slots near the gate free for quick visits.
    Without a prediction this is the plain rule-based nearest-slot choice."""
    long_stay = expected_min is not None and expected_min >= LONG_STAY_MIN

    def _pick(c):
        for rank, slot_type in enumerate(COMPATIBLE_SLOTS[category]):
            order = "distance_m DESC, slot_id DESC" if long_stay else "distance_m, slot_id"
            row = c.execute("SELECT * FROM parking_slots WHERE active=1 AND status='Available' AND slot_type=? "
                            f"ORDER BY {order} LIMIT 1", (slot_type,)).fetchone()
            if row:
                slot = dict(row)
                slot["fit"] = "Exact fit" if rank == 0 else f"Overflow to {slot_type} slot (preferred type full)"
                if expected_min is not None:
                    slot["fit"] += (" · long stay predicted → parked further in" if long_stay
                                    else " · short stay predicted → nearest slot")
                return slot
        return None
    if category not in COMPATIBLE_SLOTS:
        raise ValueError("Invalid vehicle category.")
    if conn is not None:
        return _pick(conn)
    with get_conn() as c:
        return _pick(c)


def get_slots(include_inactive=False):
    return query(
        "SELECT s.slot_id, s.zone, s.slot_type, s.distance_m, s.status, s.active, s.sensor_updated_at, "
        "r.record_id, v.reg_no, r.category, r.entry_time FROM parking_slots s "
        "LEFT JOIN parking_records r ON r.record_id = s.current_record_id AND r.status='Inside' "
        "LEFT JOIN vehicles v ON v.vehicle_id = r.vehicle_id "
        + ("" if include_inactive else "WHERE s.active = 1 ") + "ORDER BY s.zone, s.distance_m, s.slot_id")


def add_slots(zone, slot_type, count):
    zone = str(zone or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{1,2}", zone):
        raise ValueError("Zone must be 1-2 letters (e.g. A, E, AA).")
    if slot_type not in SLOT_TYPES:
        raise ValueError("Invalid slot type.")
    count = int(count)
    if not 1 <= count <= 50:
        raise ValueError("You can add between 1 and 50 slots at a time.")
    with get_conn() as conn:
        rows = conn.execute("SELECT slot_id, slot_type, distance_m FROM parking_slots WHERE zone=?", (zone,)).fetchall()
        types = {r["slot_type"] for r in rows}
        if types and slot_type not in types:
            raise ValueError(f"Zone {zone} holds {', '.join(types)} slots; use a new zone for {slot_type} slots.")
        if rows:
            base = min(r["distance_m"] for r in rows)
            last_no = max(int(r["slot_id"].split("-")[1]) for r in rows)
        else:
            far = conn.execute("SELECT MAX(distance_m) FROM parking_slots").fetchone()[0]
            base, last_no = (far or 0) + 30, 0
        new_ids = []
        for n in range(last_no + 1, last_no + count + 1):
            sid = f"{zone}-{n:02d}"
            conn.execute("INSERT INTO parking_slots(slot_id, zone, slot_type, distance_m, sensor_updated_at) "
                         "VALUES (?,?,?,?,?)", (sid, zone, slot_type, base + (n - 1) * SLOT_SPACING_M, now_str()))
            new_ids.append(sid)
        log_event(conn, "ADMIN", f"Added {count} {slot_type} slot(s) in zone {zone}: {new_ids[0]}..{new_ids[-1]}")
    return new_ids


def remove_slots(slot_ids):
    """Retire slots (soft delete keeps history intact). Occupied slots cannot be removed."""
    removed = []
    with get_conn() as conn:
        for sid in slot_ids:
            row = conn.execute("SELECT status, active FROM parking_slots WHERE slot_id=?", (sid,)).fetchone()
            if row is None or not row["active"]:
                continue
            if row["status"] == "Occupied":
                raise ValueError(f"Slot {sid} is occupied and cannot be removed.")
            conn.execute("UPDATE parking_slots SET active=0 WHERE slot_id=? AND status='Available'", (sid,))
            removed.append(sid)
        if removed:
            log_event(conn, "ADMIN", f"Removed slot(s): {', '.join(removed)}")
    return removed


def sensor_sweep():
    """Virtual IoT sensor scan: reconciles slot status with active parking records."""
    fixes, ts = [], now_str()
    with get_conn() as conn:
        ghost = conn.execute(
            "SELECT s.slot_id FROM parking_slots s LEFT JOIN parking_records r "
            "ON r.record_id = s.current_record_id AND r.status='Inside' "
            "WHERE s.status='Occupied' AND r.record_id IS NULL").fetchall()
        for row in ghost:
            conn.execute("UPDATE parking_slots SET status='Available', current_record_id=NULL WHERE slot_id=?",
                         (row["slot_id"],))
            fixes.append(f"{row['slot_id']}: marked occupied with no vehicle -> released")
        missing = conn.execute(
            "SELECT r.record_id, r.slot_id FROM parking_records r JOIN parking_slots s ON s.slot_id = r.slot_id "
            "WHERE r.status='Inside' AND (s.status <> 'Occupied' OR s.current_record_id IS NOT r.record_id)").fetchall()
        for row in missing:
            conn.execute("UPDATE parking_slots SET status='Occupied', current_record_id=? WHERE slot_id=?",
                         (row["record_id"], row["slot_id"]))
            fixes.append(f"{row['slot_id']}: vehicle detected but slot showed free -> marked occupied")
        scanned = conn.execute("UPDATE parking_slots SET sensor_updated_at=? WHERE active=1", (ts,)).rowcount
        log_event(conn, "SENSOR", f"Sensor sweep: {scanned} slots scanned, {len(fixes)} correction(s)")
    return {"scanned": scanned, "fixes": fixes}


# --------------------------------------------------------------------------- vehicle workflow
def find_vehicle(reg_no):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM vehicles WHERE reg_no=?", (normalize_reg(reg_no),)).fetchone()
    return dict(row) if row else None


def active_record(reg_no, conn=None):
    sql = ("SELECT r.*, v.reg_no FROM parking_records r JOIN vehicles v ON v.vehicle_id = r.vehicle_id "
           "WHERE v.reg_no=? AND r.status='Inside'")
    if conn is not None:
        row = conn.execute(sql, (normalize_reg(reg_no),)).fetchone()
        return dict(row) if row else None
    with get_conn() as c:
        row = c.execute(sql, (normalize_reg(reg_no),)).fetchone()
    return dict(row) if row else None


def process_entry(reg_no, category, route_id, payment_mode, entry_method="Manual", entry_time=None, gate_id="G-01",
                  visit_type="Parking", expected_stay_min=None, owner_mobile=None, deliver=True,
                  sms_pin=None):
    """Entry -> classification -> toll calculation -> toll payment -> slot allocation, in one DB transaction.
    visit_type 'TollOnly' charges the toll and lets the vehicle drive straight through (no slot, no parking fee).
    expected_stay_min (optional, from the AI stay model) lets long stays be parked further from the gate.
    owner_mobile (optional): payment confirmations are sent there as simulated SMS; stored for later visits."""
    mobile = normalize_mobile(owner_mobile)  # raises ValueError for an invalid number
    ok, reg = validate_reg(reg_no)
    if not ok:
        raise ValueError(reg)
    if category not in CATEGORIES:
        raise ValueError("Please select a valid vehicle category.")
    if payment_mode not in PAYMENT_MODES:
        raise ValueError("Please select a valid payment mode.")
    if visit_type not in VISIT_TYPES:
        raise ValueError("Please choose 'Toll + Parking' or 'Toll only'.")
    current = now_dt()
    entry_time = (entry_time or current).replace(microsecond=0)
    if entry_time > current:
        raise ValueError("Entry time cannot be in the future.")
    ts = entry_time.strftime(TS_FMT)

    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")  # serialises concurrent entries -> no double allocation
        route = conn.execute("SELECT * FROM routes WHERE route_id=? AND active=1", (route_id,)).fetchone()
        if route is None:
            raise ValueError("Selected route is not available.")
        vehicle = conn.execute("SELECT * FROM vehicles WHERE reg_no=?", (reg,)).fetchone()
        if vehicle:
            dup = active_record(reg, conn)
            if dup:
                raise ValueError(f"Duplicate entry blocked: {reg} is already inside (slot {dup['slot_id']}, "
                                 f"entered {dup['entry_time']}). Toll is not charged again.")
            last_exit = conn.execute("SELECT MAX(exit_time) FROM parking_records WHERE vehicle_id=?",
                                     (vehicle["vehicle_id"],)).fetchone()[0]
            if last_exit and last_exit > ts:
                raise ValueError(f"Entry time is before this vehicle's last exit ({last_exit}).")
            vehicle_id = vehicle["vehicle_id"]
            conn.execute("UPDATE vehicles SET category=?, last_seen=?, owner_mobile=COALESCE(?, owner_mobile) "
                         "WHERE vehicle_id=?", (category, ts, mobile, vehicle_id))
        else:
            vehicle_id = conn.execute("INSERT INTO vehicles(reg_no, category, registered_at, last_seen, owner_mobile) "
                                      "VALUES (?,?,?,?,?)", (reg, category, ts, ts, mobile)).lastrowid
        old_mobile = vehicle["owner_mobile"] if vehicle else None
        send_to = mobile or old_mobile

        toll = calc_toll(category, route_id, conn)
        toll_only = visit_type == "TollOnly"
        slot = None
        if toll_only:  # pass-through: pay toll, gate opens, vehicle drives on - no slot, no parking bill
            record_id = conn.execute(
                "INSERT INTO parking_records(vehicle_id, category, route_id, slot_id, entry_time, exit_time, status, "
                "entry_method, visit_type) VALUES (?,?,?,NULL,?,?,'Passed',?,'TollOnly')",
                (vehicle_id, category, route_id, ts, ts, entry_method)).lastrowid
        else:
            slot = recommend_slot(category, conn, expected_stay_min)
            if slot is None:
                raise ValueError(f"Parking full for {category}: no suitable slot. Gate stays closed and no toll is "
                                 "charged. (The vehicle can still pass through with 'Toll only'.)")
            record_id = conn.execute(
                "INSERT INTO parking_records(vehicle_id, category, route_id, slot_id, entry_time, status, entry_method,"
                " visit_type) VALUES (?,?,?,?,?,'Inside',?,'Parking')",
                (vehicle_id, category, route_id, slot["slot_id"], ts, entry_method)).lastrowid
            updated = conn.execute("UPDATE parking_slots SET status='Occupied', current_record_id=?, sensor_updated_at=? "
                                   "WHERE slot_id=? AND status='Available' AND active=1",
                                   (record_id, ts, slot["slot_id"])).rowcount
            if updated != 1:
                raise RuntimeError("Slot was allocated by another transaction. Please retry.")
        txn_ref = make_txn_ref(payment_mode)
        conn.execute(
            "INSERT INTO toll_transactions(record_id, vehicle_id, route_id, category, base_rate, multiplier, amount, "
            "payment_mode, txn_ref, gate_id, paid_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (record_id, vehicle_id, route_id, category, toll["base_rate"], toll["multiplier"], toll["amount"],
             payment_mode, txn_ref, gate_id, ts))
        log_event(conn, "TOLL_GATE", f"{reg} ({category}) paid toll {inr(toll['amount'])} via {payment_mode} "
                                     f"on {route['name']} - gate {gate_id} opened"
                                     + (" - pass-through, no parking" if toll_only else ""), record_id, ts)
        if slot:
            log_event(conn, "SENSOR", f"Slot {slot['slot_id']} occupied by {reg}"
                      + (f" (AI expected stay {fmt_duration(expected_stay_min)})" if expected_stay_min else ""),
                      record_id, ts)
        messages, sms_ids = [], []
        if send_to:
            if vehicle is None:
                messages.append(("REGISTERED", f"SmartPark & Toll: Welcome! {reg} ({category}) is registered. "
                                               "Toll and parking receipts will be sent to this number."))
            elif mobile and mobile != old_mobile:
                messages.append(("MOBILE_UPDATED", f"SmartPark & Toll: Receipts for {reg} will now be sent to "
                                                   "this number."))
            # Short, plain-text SMS (<= 160 chars, 'Rs.' not the rupee sign) so it goes as ONE SMS, not 4-5 parts.
            body = (f"SmartPark & Toll: Toll {sms_rs(toll['amount'])} paid ({payment_mode}) for {reg} on "
                    f"{route['name']} at {entry_time:%d-%m %H:%M}. ")
            body += ("Toll-only trip. Safe journey! " if toll_only else
                     f"Slot {slot['slot_id']} ({slot['distance_m']} m from gate). ")
            messages.append(("TOLL_PAID", body + f"Ref {txn_ref}"))
            sms_ids = [send_sms(conn, vehicle_id, record_id, send_to, kind, text, ts) for kind, text in messages]
    delivery = deliver_sms(sms_ids, sms_pin) if deliver else []  # after commit: a slow phone never holds the database

    info = {"record_id": record_id, "reg_no": reg, "category": category, "route_name": route["name"],
            "toll_amount": toll["amount"], "toll_base": toll["base_rate"], "multiplier": toll["multiplier"],
            "payment_mode": payment_mode, "txn_ref": txn_ref, "gate_id": gate_id, "entry_time": ts,
            "new_vehicle": vehicle is None, "visit_type": visit_type, "slot_id": None, "zone": None,
            "slot_type": None, "distance_m": None, "fit": None, "sms_to": send_to,
            "sms": [text for _, text in messages], "sms_delivery": delivery}
    if slot:
        info.update(slot_id=slot["slot_id"], zone=slot["zone"], slot_type=slot["slot_type"],
                    distance_m=slot["distance_m"], fit=slot["fit"])
    return info


def preview_exit(reg_no, exit_time=None):
    """Bill preview for a vehicle currently inside (nothing is written)."""
    with get_conn() as conn:
        rec = active_record(reg_no, conn)
        if rec is None:
            return None
        return _build_bill(conn, rec, exit_time or now_dt())


def _build_bill(conn, rec, exit_time):
    settings = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings")}
    hourly, cap = conn.execute("SELECT parking_hourly, daily_cap FROM rates WHERE category=?",
                               (rec["category"],)).fetchone()
    toll = dict(conn.execute("SELECT * FROM toll_transactions WHERE record_id=?", (rec["record_id"],)).fetchone())
    route = conn.execute("SELECT name FROM routes WHERE route_id=?", (rec["route_id"],)).fetchone()
    entry = parse_ts(rec["entry_time"])
    fee = compute_parking_fee((exit_time - entry).total_seconds() / 60, hourly,
                              float(settings.get("grace_minutes", 10)), float(settings.get("parking_gst_percent", 18)),
                              cap)
    return {"record_id": rec["record_id"], "reg_no": rec["reg_no"], "category": rec["category"],
            "slot_id": rec["slot_id"], "route_name": route["name"] if route else "-", "entry_time": rec["entry_time"],
            "exit_time": exit_time.strftime(TS_FMT), "toll_amount": toll["amount"], "toll_mode": toll["payment_mode"],
            "toll_ref": toll["txn_ref"], "toll_base": toll["base_rate"], "multiplier": toll["multiplier"],
            "gate_id": toll["gate_id"], **{f"parking_{k}" if k == "amount" else k: v for k, v in fee.items()},
            "total_amount": round(toll["amount"] + fee["amount"], 2)}


def process_exit(reg_no, payment_mode, exit_time=None, owner_mobile=None, deliver=True, sms_pin=None):
    """Exit -> parking fee -> combined bill -> simulated payment -> slot release, in one DB transaction.
    The owner gets an exit SMS with the receipt; owner_mobile (optional) adds or updates the number first."""
    mobile = normalize_mobile(owner_mobile)  # raises ValueError for an invalid number
    if payment_mode not in PAYMENT_MODES:
        raise ValueError("Please select a valid payment mode.")
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        rec = active_record(reg_no, conn)
        if rec is None:
            raise ValueError(f"No active parking record found for {normalize_reg(reg_no) or 'this vehicle'}.")
        exit_time = (exit_time or now_dt()).replace(microsecond=0)
        if exit_time < parse_ts(rec["entry_time"]):
            raise ValueError("Exit time cannot be before entry time.")
        bill = _build_bill(conn, rec, exit_time)
        ts = bill["exit_time"]
        conn.execute(
            "INSERT INTO parking_transactions(record_id, duration_min, billable_hours, hourly_rate, daily_cap, "
            "base_amount, gst_percent, gst_amount, amount, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (rec["record_id"], bill["duration_min"], bill["billable_hours"], bill["hourly_rate"], bill["daily_cap"],
             bill["base_amount"],
             bill["gst_percent"], bill["gst_amount"], bill["parking_amount"], ts))
        receipt_no = f"SPT-{exit_time:%Y%m%d}-{rec['record_id']:06d}"
        conn.execute(
            "INSERT INTO payments(receipt_no, record_id, vehicle_id, toll_amount, parking_amount, total_amount, "
            "amount_collected_now, payment_mode, txn_ref, status, paid_at) VALUES (?,?,?,?,?,?,?,?,?,'SUCCESS',?)",
            (receipt_no, rec["record_id"], rec["vehicle_id"], bill["toll_amount"], bill["parking_amount"],
             bill["total_amount"], bill["parking_amount"], payment_mode, make_txn_ref(payment_mode), ts))
        conn.execute("UPDATE parking_records SET exit_time=?, duration_min=?, status='Exited' WHERE record_id=?",
                     (ts, bill["duration_min"], rec["record_id"]))
        conn.execute("UPDATE parking_slots SET status='Available', current_record_id=NULL, sensor_updated_at=? "
                     "WHERE slot_id=? AND current_record_id=?", (ts, rec["slot_id"], rec["record_id"]))
        conn.execute("UPDATE vehicles SET last_seen=? WHERE vehicle_id=?", (ts, rec["vehicle_id"]))
        log_event(conn, "PAYMENT", f"{rec['reg_no']} paid parking {inr(bill['parking_amount'])} via {payment_mode} "
                                   f"(receipt {receipt_no})", rec["record_id"], ts)
        log_event(conn, "SENSOR", f"Slot {rec['slot_id']} released by {rec['reg_no']}", rec["record_id"], ts)
        if mobile:  # number given at the exit gate: save it for future visits
            conn.execute("UPDATE vehicles SET owner_mobile=? WHERE vehicle_id=?", (mobile, rec["vehicle_id"]))
        send_to = conn.execute("SELECT owner_mobile FROM vehicles WHERE vehicle_id=?", (rec["vehicle_id"],)).fetchone()[0]
        sms, sms_id = None, None
        if send_to:
            # Short, plain-text SMS (<= 160 chars) so it is delivered as one SMS; the full bill is in the receipt.
            sms = (f"SmartPark & Toll: {rec['reg_no']} exited {exit_time:%d-%m %H:%M}. "
                   f"Parked {sms_duration(bill['duration_min'])} in {rec['slot_id']}. "
                   f"Paid {sms_rs(bill['parking_amount'])} ({payment_mode}). "
                   f"Total {sms_rs(bill['total_amount'])} incl. toll. Receipt {receipt_no}")
            sms_id = send_sms(conn, rec["vehicle_id"], rec["record_id"], send_to, "PARKING_PAID", sms, ts, receipt_no)
    delivery = deliver_sms([sms_id], sms_pin) if deliver and sms_id else []
    receipt = get_receipt(rec["record_id"])
    receipt.update(sms_to=send_to, sms=sms, sms_delivery=delivery)
    return receipt


def get_receipt(record_id):
    """Rebuild a combined bill/receipt for an exited visit from the database."""
    df = query(
        "SELECT r.record_id, v.reg_no, r.category, r.slot_id, r.entry_time, r.exit_time, r.entry_method, "
        "ro.name AS route_name, t.amount AS toll_amount, t.payment_mode AS toll_mode, t.txn_ref AS toll_ref, "
        "t.base_rate AS toll_base, t.multiplier, t.gate_id, pt.duration_min, pt.billable_hours, pt.hourly_rate, pt.daily_cap, "
        "pt.base_amount, pt.gst_percent, pt.gst_amount, pt.amount AS parking_amount, p.receipt_no, p.total_amount, "
        "p.amount_collected_now, p.payment_mode, p.txn_ref, p.paid_at, p.status AS payment_status "
        "FROM parking_records r JOIN vehicles v ON v.vehicle_id = r.vehicle_id "
        "LEFT JOIN routes ro ON ro.route_id = r.route_id "
        "LEFT JOIN toll_transactions t ON t.record_id = r.record_id "
        "JOIN parking_transactions pt ON pt.record_id = r.record_id "
        "JOIN payments p ON p.record_id = r.record_id WHERE r.record_id = ?", (int(record_id),))
    return None if df.empty else df.iloc[0].to_dict()


def receipt_text(bill):
    w = 52
    line, dline = "-" * w, "=" * w

    def row(label, value):
        return f"{label:<30}{value:>{w - 30}}"
    parts = [dline, "AI-POWERED SMART PARKING & TOLL SYSTEM".center(w), "Combined Receipt - SIMULATION MODE".center(w),
             dline, row("Receipt No", bill["receipt_no"]), row("Vehicle", f"{bill['reg_no']} ({bill['category']})"),
             row("Route", bill["route_name"]), row("Entry time", bill["entry_time"]), row("Exit time", bill["exit_time"]),
             row("Parking duration", fmt_duration(bill["duration_min"])), row("Parking slot", bill["slot_id"]), line,
             "TOLL CHARGE (collected at entry gate)",
             row(f"  {inr(bill['toll_base'])} x {bill['multiplier']:.2f} route factor", inr(bill["toll_amount"])),
             row(f"  Paid via {bill['toll_mode']} at {bill['gate_id']}", bill["toll_ref"]), line, "PARKING CHARGE",
             "  " + parking_fee_label(bill).replace("×", "x"), row("  Parking charge", inr(bill["base_amount"])),
             row(f"  GST @ {bill['gst_percent']:g}%", inr(bill["gst_amount"])),
             row("  Parking total", inr(bill["parking_amount"])), dline,
             row("TOTAL (Toll + Parking)", inr(bill["total_amount"])),
             row("Collected at exit (parking)", inr(bill["amount_collected_now"])),
             row("Payment mode", bill["payment_mode"]), row("Transaction ref", bill["txn_ref"]),
             row("Payment status", bill["payment_status"]), dline,
             "Simulated payment - no real money was charged.".center(w), "All amounts in Indian Rupees (INR).".center(w)]
    return "\n".join(parts)


def receipt_html(bill):
    rows = [("Receipt No", bill["receipt_no"]), ("Vehicle", f"{bill['reg_no']} ({bill['category']})"),
            ("Route", bill["route_name"]), ("Entry time", bill["entry_time"]), ("Exit time", bill["exit_time"]),
            ("Duration", fmt_duration(bill["duration_min"])), ("Parking slot", bill["slot_id"]),
            (f"Toll ({inr(bill['toll_base'])} × {bill['multiplier']:.2f}) – paid at entry via {bill['toll_mode']}",
             inr(bill["toll_amount"])),
            (f"Parking ({parking_fee_label(bill)})", inr(bill["base_amount"])),
            (f"GST @ {bill['gst_percent']:g}% on parking", inr(bill["gst_amount"])),
            ("Collected at exit", f"{inr(bill['amount_collected_now'])} via {bill['payment_mode']}"),
            ("Transaction ref", bill["txn_ref"])]
    body = "".join(f"<tr><td>{k}</td><td style='text-align:right'>{v}</td></tr>" for k, v in rows)
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>Receipt {bill['receipt_no']}</title>
<style>body{{font-family:Segoe UI,Arial,sans-serif;max-width:560px;margin:30px auto;color:#0f172a}}
h2{{margin:0}}table{{width:100%;border-collapse:collapse;margin-top:14px}}td{{padding:7px 4px;border-bottom:1px solid #e2e8f0}}
.total td{{font-weight:700;font-size:18px;border-top:2px solid #0f172a}}.tag{{background:#f59e0b;color:#fff;padding:2px 8px;border-radius:10px;font-size:12px}}
</style></head><body><h2>AI-Powered Smart Parking &amp; Toll System</h2><p>Combined Receipt <span class="tag">SIMULATION MODE</span></p>
<table>{body}<tr class="total"><td>TOTAL (Toll + Parking)</td><td style="text-align:right">{inr(bill['total_amount'])}</td></tr></table>
<p style="font-size:12px;color:#64748b">Simulated payment – no real money was charged. All amounts in Indian Rupees (INR).</p></body></html>"""


def get_toll_receipt(record_id):
    """Toll receipt for a toll-only (pass-through) trip."""
    df = query(
        "SELECT r.record_id, v.reg_no, r.category, r.entry_time, r.visit_type, ro.name AS route_name, "
        "ro.distance_km, t.base_rate AS toll_base, t.multiplier, t.amount AS toll_amount, t.payment_mode, "
        "t.txn_ref, t.gate_id, t.paid_at FROM parking_records r JOIN vehicles v ON v.vehicle_id = r.vehicle_id "
        "JOIN toll_transactions t ON t.record_id = r.record_id JOIN routes ro ON ro.route_id = t.route_id "
        "WHERE r.record_id = ? AND r.visit_type = 'TollOnly'", (int(record_id),))
    if df.empty:
        return None
    b = df.iloc[0].to_dict()
    b["receipt_no"] = f"TOL-{b['paid_at'][:10].replace('-', '')}-{int(b['record_id']):06d}"
    return b


def toll_receipt_text(b):
    w = 52
    row = lambda label, value: f"{label:<26}{str(value):>{w - 26}}"  # noqa: E731
    return "\n".join([
        "=" * w, "AI-POWERED SMART PARKING & TOLL SYSTEM".center(w), "Toll Receipt (pass-through) - SIMULATION MODE".center(w),
        "=" * w, row("Receipt No", b["receipt_no"]), row("Vehicle", f"{b['reg_no']} ({b['category']})"),
        row("Route", b["route_name"]), row("Gate", b["gate_id"]), row("Date & time", b["paid_at"]), "-" * w,
        row(f"Toll {inr(b['toll_base'])} x {b['multiplier']:.2f}", inr(b["toll_amount"])), "=" * w,
        row("TOTAL PAID", inr(b["toll_amount"])), row("Payment mode", b["payment_mode"]),
        row("Transaction ref", b["txn_ref"]), "=" * w, "No parking used - toll only.".center(w),
        "Simulated payment - no real money was charged.".center(w), "All amounts in Indian Rupees (INR).".center(w)])


def toll_receipt_html(b):
    rows = [("Receipt No", b["receipt_no"]), ("Vehicle", f"{b['reg_no']} ({b['category']})"), ("Route", b["route_name"]),
            ("Gate", b["gate_id"]), ("Date &amp; time", b["paid_at"]),
            (f"Toll ({inr(b['toll_base'])} × {b['multiplier']:.2f})", inr(b["toll_amount"])),
            ("Payment", f"{b['payment_mode']} · {b['txn_ref']}")]
    body = "".join(f"<tr><td>{k}</td><td style='text-align:right'>{v}</td></tr>" for k, v in rows)
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>Toll receipt {b['receipt_no']}</title>
<style>body{{font-family:Segoe UI,Arial,sans-serif;max-width:520px;margin:30px auto;color:#0f172a}}
table{{width:100%;border-collapse:collapse;margin-top:14px}}td{{padding:7px 4px;border-bottom:1px solid #e2e8f0}}
.total td{{font-weight:700;font-size:18px;border-top:2px solid #0f172a}}.tag{{background:#f59e0b;color:#fff;padding:2px 8px;border-radius:10px;font-size:12px}}
</style></head><body><h2>AI-Powered Smart Parking &amp; Toll System</h2><p>Toll Receipt – pass-through
<span class="tag">SIMULATION MODE</span></p><table>{body}<tr class="total"><td>TOTAL PAID</td>
<td style="text-align:right">{inr(b['toll_amount'])}</td></tr></table>
<p style="font-size:12px;color:#64748b">No parking used. Simulated payment – no real money was charged.
All amounts in Indian Rupees (INR).</p></body></html>"""


# --------------------------------------------------------------------------- simulation
# --------------------------------------------------------------------------- owner notifications (simulated SMS)
def normalize_mobile(value):
    """Indian mobile number -> 10 digits, or None when left empty. Accepts +91 / 0 prefixes, spaces and dashes."""
    digits = re.sub(r"\D", "", str(value or ""))
    if not digits:
        return None
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if not re.fullmatch(r"[6-9]\d{9}", digits):
        raise ValueError("Enter a valid 10-digit Indian mobile number starting with 6, 7, 8 or 9 (e.g. 98765 43210).")
    return digits


SMS_MAX_CHARS = 160  # one plain-text (GSM-7) SMS; the rupee sign would force Unicode = 70 chars per part


def sms_rs(amount):
    """Rupee amount for SMS text: 'Rs.1,234.50' (Indian grouping, no rupee sign - same style banks use in SMS)."""
    return "Rs." + inr(amount)[1:] if float(amount or 0) >= 0 else "-Rs." + inr(amount)[2:]


def sms_duration(minutes):
    """Compact duration for SMS: '2h 30m', '1d 3h 5m'."""
    minutes = int(round(minutes or 0))
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    return (f"{days}d " if days else "") + f"{hours}h {mins}m"


def sms_safe(text):
    """Make text plain GSM-7 friendly (no rupee sign, smart quotes or dashes) so the phone sends a single-part SMS."""
    for a, b in {"₹": "Rs.", "–": "-", "—": "-", "→": "->", "·": "-", "“": '"', "”": '"', "‘": "'", "’": "'"}.items():
        text = text.replace(a, b)
    return text


def fmt_mobile(digits):
    """'9876543210' -> '+91 98765 43210'. Empty values (None, NaN from pandas, '') give ''."""
    return f"+91 {digits[:5]} {digits[5:]}" if isinstance(digits, str) and digits else ""


def send_sms(conn, vehicle_id, record_id, mobile, kind, message, ts=None, receipt_no=None):
    """Store the SMS in the notifications outbox and return its id. Real delivery (if the phone gateway is
    switched on) happens after the database transaction, in deliver_sms()."""
    message = sms_safe(message)
    if len(message) > SMS_MAX_CHARS:  # e.g. very large amounts: shorten the brand prefix to stay a single SMS
        message = message.replace("SmartPark & Toll: ", "SPT: ", 1)
    notif_id = conn.execute(
        "INSERT INTO notifications(vehicle_id, record_id, mobile, kind, message, receipt_no, sent_at) "
        "VALUES (?,?,?,?,?,?,?)", (vehicle_id, record_id, mobile, kind, message, receipt_no, ts or now_str())).lastrowid
    log_event(conn, "SMS", f"SMS ({kind.replace('_', ' ').lower()}) for {fmt_mobile(mobile)} added to outbox", record_id, ts)
    return notif_id


# ---- real SMS through your own Android phone ("SMS Gateway for Android", local server mode, free, uses your SIM)
GATEWAY_TIMEOUT = 8  # seconds; the entry/exit still completes if the phone does not answer


def sms_gateway_path():
    return os.path.join(os.path.dirname(DB_PATH), "sms_gateway.json")  # next to the database, ignored by git


# Supported ways of reaching the phone that sends the SMS:
GATEWAY_APIS = {"sms-gate": "SMS Gateway for Android on the same Wi-Fi (local server, username + password)",
                "send-sms": "Simple gateway app on the same Wi-Fi (POST /send-sms, no login)",
                "cloud": "SMS Gateway for Android via its cloud relay (works from anywhere, e.g. Streamlit Cloud)"}
CLOUD_URL = "https://api.sms-gate.app/3rdparty/v1"  # public relay of SMS Gateway for Android
_GATEWAY_DEFAULTS = {"enabled": False, "url": "", "username": "", "password": "", "api": "sms-gate",
                     "daily_limit": 0, "pin": ""}
_GATEWAY_OVERRIDE = None  # settings supplied by the host app (Streamlit Secrets on the cloud); wins over the file


def use_gateway_settings(settings):
    """Use these SMS settings instead of data/sms_gateway.json (e.g. from Streamlit Secrets). None = use the file.
    Accepts 'mode' = 'cloud' | 'local' as a friendlier alias for 'api'."""
    global _GATEWAY_OVERRIDE
    if not settings:
        _GATEWAY_OVERRIDE = None
        return
    cfg = dict(_GATEWAY_DEFAULTS)
    cfg.update({k: v for k, v in dict(settings).items() if k in cfg})
    mode = str(dict(settings).get("mode", "")).lower()
    if mode == "cloud":
        cfg["api"] = "cloud"
    if cfg["api"] == "cloud" and not cfg["url"]:
        cfg["url"] = CLOUD_URL
    cfg["daily_limit"] = int(cfg.get("daily_limit") or 0)
    cfg["pin"] = str(cfg.get("pin") or "")
    _GATEWAY_OVERRIDE = cfg


def gateway_settings_from_secrets():
    """True when the SMS settings come from the host (Streamlit Secrets) and cannot be edited in the app."""
    return _GATEWAY_OVERRIDE is not None


def load_sms_gateway():
    if _GATEWAY_OVERRIDE is not None:
        return dict(_GATEWAY_OVERRIDE)
    cfg = dict(_GATEWAY_DEFAULTS)
    try:
        with open(sms_gateway_path(), encoding="utf-8") as fh:
            cfg.update({k: v for k, v in json.load(fh).items() if k in cfg})
    except (OSError, ValueError):
        pass
    return cfg


def normalize_gateway_url(url):
    """Clean up a typed phone address. Returns (base_url, path):
    '192.168.1.36.8080/send-sms' -> ('http://192.168.1.36:8080', '/send-sms')  (dot typed instead of ':' is fixed)."""
    text = str(url or "").strip()
    if not text:
        return "", ""
    if not text.lower().startswith(("http://", "https://")):
        text = "http://" + text
    m = re.fullmatch(r"(https?://)([^/?#]+)([^?#]*)", text, flags=re.IGNORECASE)
    if not m:
        raise ValueError("Phone address should look like http://192.168.1.36:8080 (shown in the gateway app).")
    scheme, host, path = m.group(1).lower(), m.group(2), m.group(3).rstrip("/")
    typo = re.fullmatch(r"(\d{1,3}(?:\.\d{1,3}){3})\.(\d{2,5})", host)  # 192.168.1.36.8080 -> 192.168.1.36:8080
    if typo:
        host = f"{typo.group(1)}:{typo.group(2)}"
    if not re.fullmatch(r"[A-Za-z0-9.\-]+(:\d{1,5})?", host):
        raise ValueError("Phone address should look like http://192.168.1.36:8080 (shown in the gateway app).")
    return scheme + host, path


def detect_gateway_api(base_url):
    """Ask the phone which gateway app it runs, without sending anything: an empty POST /send-sms has no number,
    so a simple gateway answers 400 'missing phone' while SMS Gateway for Android answers 404/401."""
    req = urllib.request.Request(base_url + "/send-sms", data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=GATEWAY_TIMEOUT):
            return "send-sms"
    except urllib.error.HTTPError as exc:
        return "send-sms" if exc.code in (400, 422) else "sms-gate"
    except (urllib.error.URLError, OSError):
        return None  # phone not reachable right now


def save_sms_gateway(enabled, url, username, password, api=None, daily_limit=0, pin=""):
    """Save the SMS settings to data/sms_gateway.json. api='cloud' uses the public relay (url may be left empty)."""
    if gateway_settings_from_secrets():
        raise ValueError("SMS settings come from Streamlit Secrets here - edit them in the app's Secrets settings.")
    if api == "cloud":
        base = normalize_gateway_url(url)[0] if str(url or "").strip() else CLOUD_URL
        path = ""
        if url and "/3rdparty/" in str(url):  # keep a full relay URL as typed
            base = str(url).strip().rstrip("/")
    else:
        base, path = normalize_gateway_url(url)
    if api is None:
        api = ({"/send-sms": "send-sms", "/message": "sms-gate"}.get(path.lower())
               or (detect_gateway_api(base) if base else None) or "sms-gate")
    if api not in GATEWAY_APIS:
        raise ValueError("Unknown gateway type.")
    username, password = str(username or "").strip(), str(password or "")
    if enabled and not base:
        raise ValueError("To switch real SMS on, fill in the phone address shown in the gateway app.")
    if enabled and api in ("sms-gate", "cloud") and not (username and password):
        where = "Cloud Server" if api == "cloud" else "Local Server"
        raise ValueError(f"SMS Gateway for Android needs the username and password from its {where} card.")
    try:
        daily_limit = int(daily_limit or 0)
    except (TypeError, ValueError):
        raise ValueError("Daily SMS limit must be a whole number (0 = no limit).") from None
    if not 0 <= daily_limit <= 1000:
        raise ValueError("Daily SMS limit must be between 0 (no limit) and 1000.")
    pin = str(pin or "").strip()
    cfg = {"enabled": bool(enabled), "url": base, "username": username, "password": password, "api": api,
           "daily_limit": daily_limit, "pin": pin}
    os.makedirs(os.path.dirname(sms_gateway_path()), exist_ok=True)
    with open(sms_gateway_path(), "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
    return cfg


def _gateway_request(cfg, path, body=None, timeout=GATEWAY_TIMEOUT, reply_out=None):
    """One HTTP call to the phone. Returns (ok, detail); the parsed JSON reply is copied into reply_out (a dict)."""
    headers = {"Content-Type": "application/json"}
    if cfg.get("username"):
        token = base64.b64encode(f"{cfg['username']}:{cfg['password']}".encode()).decode()
        headers["Authorization"] = "Basic " + token
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(cfg["url"].rstrip("/") + path, data=data, method="POST" if body is not None else "GET",
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            try:
                reply = json.loads(raw) if raw.strip()[:1] in ("{", "[") else {}
            except ValueError:
                reply = {}
            if isinstance(reply, list):  # e.g. GET /devices returns a list
                reply = {"items": reply}
            if reply_out is not None:
                reply_out.update(reply)
            if reply.get("success") is False:  # simple gateways answer 200 with success:false on errors
                return False, f"phone refused: {reply.get('error') or reply.get('message') or 'unknown error'}"
            state = reply.get("state")
            return True, f"accepted by phone (HTTP {resp.status}{', ' + state if state else ''})"
    except urllib.error.HTTPError as exc:
        try:
            reply = json.loads(exc.read().decode("utf-8", "replace"))
            err = reply.get("error") or reply.get("message") if isinstance(reply, dict) else None
        except (ValueError, OSError):
            err = None
        reason = err or {401: "wrong username or password", 400: "phone rejected the message",
                         404: "this route does not exist on the phone - check the gateway type"}.get(exc.code, exc.reason)
        return False, f"HTTP {exc.code}: {reason}"
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return False, f"phone not reachable ({reason}) - same Wi-Fi? service started?"


def gateway_send(cfg, mobile, text):
    """Ask the phone to send one SMS. Returns (ok, detail); never raises."""
    text = sms_safe(text)
    if cfg.get("api") == "send-sms":
        return _gateway_request(cfg, "/send-sms", {"phone": f"+91{mobile}", "message": text})
    body = {"textMessage": {"text": text}, "phoneNumbers": [f"+91{mobile}"]}
    reply = {}
    ok, detail = _gateway_request(cfg, "/messages", body, reply_out=reply)
    if not ok and detail.startswith("HTTP 404"):  # older app versions only have the legacy /message route
        ok, detail = _gateway_request(cfg, "/message", body, reply_out=reply)
    if ok and reply.get("id"):
        return _follow_message_state(cfg, reply["id"], detail)
    return ok, detail


def explain_phone_error(error):
    """Turn the phone's technical error into an instruction the operator can act on."""
    text = str(error or "unknown error")
    if "SEND_SMS" in text or "permission" in text.lower():
        return ("the gateway app has no permission to send SMS. On the phone: Settings > Apps > SMS Gateway > "
                "Permissions > SMS > Allow (if it is greyed out: App info > ⋮ menu > Allow restricted settings).")
    if "RESULT_ERROR_NO_SERVICE" in text or "no service" in text.lower():
        return "the phone has no mobile network signal."
    if "RESULT_ERROR_GENERIC_FAILURE" in text:
        return "the network refused the SMS (check SIM balance / SMS pack)."
    return text


def _follow_message_state(cfg, msg_id, accepted_detail, wait=2.5):
    """SMS Gateway for Android queues messages; ask it for the real result for a few seconds
    (GET /messages/{id}) so the operator sees 'Failed' with the reason instead of a false 'sent'."""
    deadline, state = time.monotonic() + wait, None
    while time.monotonic() < deadline:
        time.sleep(0.4)
        reply = {}
        ok, _ = _gateway_request(cfg, f"/messages/{msg_id}", timeout=3, reply_out=reply)
        if not ok:
            break  # older versions may not offer the status route - keep the 'accepted' result
        state = reply.get("state")
        errors = [r.get("error") for r in reply.get("recipients") or [] if r.get("error")]
        if state == "Failed":
            return False, "phone could not send it: " + explain_phone_error(errors[0] if errors else None)
        if state in ("Sent", "Delivered"):
            return True, f"sent by phone ({state})"
    return True, accepted_detail + (f" - still {state} on the phone" if state else "")


def _cloud_devices(cfg, timeout):
    """Cloud relay: list the phones linked to this account (GET /devices). Returns (ok, detail, device_count)."""
    reply = {}
    ok, detail = _gateway_request(cfg, "/devices", timeout=timeout, reply_out=reply)
    return ok, detail, len(reply.get("items") or [])


def check_sms_gateway():
    """Contact the phone without sending an SMS (GET /health). Any HTTP answer except 401 means it is reachable."""
    cfg = load_sms_gateway()
    if not cfg["url"]:
        return False, "Phone gateway is not set up yet."
    kind = GATEWAY_APIS.get(cfg.get("api"), "")
    if cfg.get("api") == "cloud":
        ok, detail, devices = _cloud_devices(cfg, GATEWAY_TIMEOUT)
        if not ok:
            return False, ("cloud login rejected - check the Cloud Server username/password"
                           if detail.startswith("HTTP 401") else f"cloud relay not reachable ({detail})")
        return (devices > 0, f"cloud relay reachable, {devices} phone(s) linked · {kind}" if devices else
                "cloud relay reachable, but no phone is linked - switch on Cloud Server in the phone app")
    ok, detail = _gateway_request(cfg, "/health")
    if not ok and detail.startswith("HTTP ") and not detail.startswith("HTTP 401"):
        return True, f"phone reachable ({detail}) · {kind}"
    return ok, (f"phone reachable · {kind}" if ok else detail)


def gateway_status(timeout=1.5):
    """Quick status for the UI badge, never sends an SMS: returns (state, detail) where state is
    'off' (real SMS switched off), 'ready', 'login' (wrong username/password) or 'unreachable'."""
    cfg = load_sms_gateway()
    if not (cfg["enabled"] and cfg["url"]):
        return "off", "Real SMS is off - messages stay in the in-app SMS outbox."
    if cfg.get("api") == "cloud":
        ok, detail, devices = _cloud_devices(cfg, timeout)
        if detail.startswith("HTTP 401"):
            return "login", "The cloud relay rejected the Cloud Server username or password."
        if not ok:
            return "unreachable", f"Cloud relay not reachable ({detail}). Messages are kept in the outbox meanwhile."
        if not devices:
            return "unreachable", ("No phone is linked to the cloud account. On the phone: SMS Gateway app > "
                                   "Cloud Server on > Start Service, with mobile data or Wi-Fi.")
        return "ready", (f"Cloud relay ready ({devices} phone linked) - every number entered gets a real SMS"
                         + (" after the SMS PIN is entered." if cfg.get("pin") else "."))
    ok, detail = _gateway_request(cfg, "/health", timeout=timeout)
    if detail.startswith("HTTP 401"):
        return "login", f"The phone at {cfg['url']} answers, but the username or password is wrong."
    if ok or detail.startswith("HTTP "):  # any HTTP answer means the gateway app is running
        return "ready", f"Phone gateway ready at {cfg['url']} - every number entered gets a real SMS."
    return "unreachable", (f"Phone not reachable at {cfg['url']}. Open the gateway app and start its server; "
                           "keep the phone on the same Wi-Fi. Messages are kept in the outbox meanwhile.")


def _sms_guard(cfg, pin):
    """Protection for public deployments. Returns a reason string if a real SMS must NOT be sent, else None."""
    if cfg.get("pin") and str(pin or "").strip() != str(cfg["pin"]):
        return "SMS PIN missing or wrong - enter it in the sidebar to allow real SMS"
    limit = int(cfg.get("daily_limit") or 0)
    if limit and sms_sent_today() >= limit:
        return f"daily limit of {limit} real SMS reached - resets at midnight"
    return None


def _sms_counter_key():
    return f"sms_real_count_{now_dt():%Y-%m-%d}"


def sms_sent_today():
    """Real SMS attempts made today (for the daily limit)."""
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (_sms_counter_key(),)).fetchone()
    return int(row[0]) if row else 0


def _count_sms_attempt():
    with get_conn() as conn:
        set_setting(_sms_counter_key(), sms_sent_today() + 1, conn)


def send_test_sms(mobile, pin=None):
    """User-triggered test message to check the setup (respects the SMS PIN and the daily limit)."""
    number = normalize_mobile(mobile)
    if not number:
        raise ValueError("Enter the mobile number that should receive the test SMS.")
    cfg = load_sms_gateway()
    if not cfg["url"]:
        raise ValueError("Save the phone gateway settings first.")
    blocked = _sms_guard(cfg, pin)
    if blocked:
        return False, blocked
    _count_sms_attempt()
    return gateway_send(cfg, number, "SmartPark & Toll: Test message - real SMS delivery from the parking system works.")


def deliver_sms(notif_ids, pin=None):
    """Real-time delivery of queued outbox messages through the phone gateway, if it is switched on.
    Each message's status is stored; failures never stop the parking workflow. The SMS PIN and the
    daily limit (both optional) protect a public deployment from people texting random numbers."""
    notif_ids = [i for i in notif_ids if i]
    cfg = load_sms_gateway()
    if not notif_ids or not cfg["enabled"]:
        return []
    with get_conn() as conn:
        rows = conn.execute(f"SELECT notif_id, mobile, message FROM notifications WHERE notif_id IN "
                            f"({','.join('?' * len(notif_ids))}) ORDER BY notif_id", notif_ids).fetchall()
    results = []
    for row in rows:
        blocked = _sms_guard(cfg, pin)
        if blocked:
            with get_conn() as conn:
                conn.execute("UPDATE notifications SET status='Not sent', status_detail=? WHERE notif_id=?",
                             (blocked, row["notif_id"]))
            results.append({"notif_id": row["notif_id"], "ok": False, "detail": blocked})
            continue
        _count_sms_attempt()
        ok, detail = gateway_send(cfg, row["mobile"], row["message"])
        status = "Sent to phone" if ok else "Failed"
        with get_conn() as conn:
            conn.execute("UPDATE notifications SET status=?, status_detail=?, channel='SMS via Android phone' "
                         "WHERE notif_id=?", (status, detail, row["notif_id"]))
            log_event(conn, "SMS", f"Real SMS to {fmt_mobile(row['mobile'])}: {status.lower()} - {detail}")
        results.append({"notif_id": row["notif_id"], "ok": ok, "detail": detail})
    return results


def get_notifications(mobile=None, limit=500):
    sql = ("SELECT n.notif_id, n.sent_at, n.mobile, v.reg_no, n.kind, n.status, n.status_detail, n.message, "
           "n.receipt_no, n.record_id, n.channel "
           "FROM notifications n JOIN vehicles v ON v.vehicle_id = n.vehicle_id")
    params = []
    if mobile:
        sql += " WHERE n.mobile = ?"
        params.append(normalize_mobile(mobile))
    sql += " ORDER BY n.notif_id DESC LIMIT ?"
    params.append(int(limit))
    return query(sql, tuple(params))


def random_mobile(rng=random):
    return f"{rng.choice('6789')}{rng.randint(0, 999999999):09d}"


STATE_CODES = ["DL", "HR", "UP", "PB", "CH", "RJ", "MH", "KA", "TN", "GJ", "MP", "WB"]


def random_plate(rng=random):
    letters = "ABCDEFGHJKLMNPRSTUVWXYZ"
    return f"{rng.choice(STATE_CODES)}{rng.randint(1, 99):02d}{rng.choice(letters)}{rng.choice(letters)}{rng.randint(1000, 9999)}"


def simulate_traffic(arrivals=5, exits=3):
    """Virtual traffic generator: random exits of parked vehicles, then random arrivals at the toll plaza."""
    result = {"entered": [], "exited": [], "rejected": []}
    inside = query("SELECT v.reg_no FROM parking_records r JOIN vehicles v ON v.vehicle_id=r.vehicle_id "
                   "WHERE r.status='Inside' ORDER BY r.entry_time")
    candidates = inside["reg_no"].tolist()[: max(exits * 3, exits)]  # favour vehicles parked longest
    for reg in random.sample(candidates, min(exits, len(candidates))):
        try:
            bill = process_exit(reg, random.choices(PAYMENT_MODES, [0.2, 0.5, 0.2, 0.1])[0], deliver=False)
            result["exited"].append(f"{reg} ({inr(bill['parking_amount'])})")
        except ValueError as exc:
            result["rejected"].append(str(exc))
    routes = get_routes()["route_id"].tolist()
    known = query("SELECT v.reg_no, v.category FROM vehicles v WHERE NOT EXISTS (SELECT 1 FROM parking_records r "
                  "WHERE r.vehicle_id=v.vehicle_id AND r.status='Inside') ORDER BY RANDOM() LIMIT 50")
    for _ in range(arrivals):
        if not known.empty and random.random() < 0.4:
            pick = known.sample(1).iloc[0]
            reg, cat = pick["reg_no"], pick["category"]
            known = known[known["reg_no"] != reg]
        else:
            reg, cat = random_plate(), random.choices(CATEGORIES, [0.3, 0.5, 0.08, 0.12])[0]
        visit = "TollOnly" if random.random() < PASS_THROUGH_SHARE else "Parking"
        mobile = random_mobile() if random.random() < 0.7 and find_vehicle(reg) is None else None
        try:
            info = process_entry(reg, cat, random.choice(routes), random.choices(PAYMENT_MODES, [0.7, 0.15, 0.08, 0.07])[0],
                                 entry_method="Simulated", gate_id=random.choice(GATES), visit_type=visit,
                                 owner_mobile=mobile, deliver=False)  # random numbers: never real SMS
            result["entered"].append(f"{reg} -> {info['slot_id'] or 'pass-through'}")
        except ValueError as exc:
            result["rejected"].append(str(exc))
    return result


# Average weekday arrivals per hour of day (used only to generate sample history).
HOURLY_PROFILE = [0.6, 0.4, 0.3, 0.3, 0.5, 1.2, 2.5, 5, 8, 9, 7, 6, 6, 6.5, 5.5, 5.5, 6.5, 8.5, 9, 7, 5, 3.5, 2, 1.2]
DURATION_GAMMA = {"Bike": (2, 50, 15), "Car": (2, 75, 20), "Bus": (2, 45, 30), "Truck": (2, 90, 30)}
PASS_THROUGH_SHARE = 0.35  # share of simulated toll traffic that does not park


def generate_sample_data(days=30, seed=42):
    """Create a realistic, internally consistent history of visits for the last `days` days."""
    rng = np.random.default_rng(seed)
    prng = random.Random(seed)
    now = now_dt()
    start = (now - timedelta(days=days)).replace(hour=0, minute=0, second=0)
    with get_conn() as conn:
        rates = {r["category"]: dict(r) for r in conn.execute("SELECT * FROM rates")}
        settings = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings")}
        grace, gst = float(settings.get("grace_minutes", 10)), float(settings.get("parking_gst_percent", 18))
        routes = [dict(r) for r in conn.execute("SELECT * FROM routes WHERE active=1")]
        slots = [dict(r) for r in conn.execute("SELECT * FROM parking_slots WHERE active=1 ORDER BY distance_m, slot_id")]
        if not routes or not slots:
            return 0
        fleet, seen, habit = [], set(), {}
        while len(fleet) < 450:
            plate = random_plate(prng)
            if plate not in seen:
                seen.add(plate)
                fleet.append((plate, prng.choices(CATEGORIES, [0.3, 0.5, 0.08, 0.12])[0]))
                habit[plate] = prng.lognormvariate(0, 0.4)  # each vehicle's personal tendency to stay short/long

        arrivals = []
        day = start
        while day < now:
            factor = 0.75 if day.weekday() >= 5 else 1.0
            for hour, lam in enumerate(HOURLY_PROFILE):
                for kind, rate in (("park", 1.25), ("pass", 1.25 * PASS_THROUGH_SHARE / (1 - PASS_THROUGH_SHARE))):
                    for _ in range(rng.poisson(lam * rate * factor)):
                        t = day + timedelta(hours=hour, minutes=int(rng.integers(0, 60)), seconds=int(rng.integers(0, 60)))
                        if t < now:
                            arrivals.append((t, kind))
            day += timedelta(days=1)
        arrivals.sort()

        slot_free_at = {s["slot_id"]: start for s in slots}
        vehicle_busy, vehicle_ids, created = {}, {}, 0
        for t, kind in arrivals:
            reg, cat = fleet[int(rng.integers(0, len(fleet)))]
            if vehicle_busy.get(reg, start) > t:
                continue
            if kind == "pass":  # toll-only traffic: pays toll and drives straight through
                ts = t.strftime(TS_FMT)
                if reg not in vehicle_ids:
                    vehicle_ids[reg] = conn.execute(
                        "INSERT INTO vehicles(reg_no, category, registered_at, last_seen) VALUES (?,?,?,?)",
                        (reg, cat, ts, ts)).lastrowid
                vid, route = vehicle_ids[reg], routes[int(rng.integers(0, len(routes)))]
                rid = conn.execute(
                    "INSERT INTO parking_records(vehicle_id, category, route_id, slot_id, entry_time, exit_time, status,"
                    " entry_method, visit_type) VALUES (?,?,?,NULL,?,?,'Passed','Sample','TollOnly')",
                    (vid, cat, route["route_id"], ts, ts)).lastrowid
                mode = prng.choices(PAYMENT_MODES, [0.7, 0.15, 0.08, 0.07])[0]
                conn.execute(
                    "INSERT INTO toll_transactions(record_id, vehicle_id, route_id, category, base_rate, multiplier, amount,"
                    " payment_mode, txn_ref, gate_id, paid_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (rid, vid, route["route_id"], cat, rates[cat]["toll_base"], route["toll_multiplier"],
                     toll_amount(rates[cat]["toll_base"], route["toll_multiplier"]), mode, make_txn_ref(mode),
                     prng.choice(GATES), ts))
                conn.execute("UPDATE vehicles SET last_seen=MAX(COALESCE(last_seen,''), ?) WHERE vehicle_id=?", (ts, vid))
                created += 1
                continue
            k, scale, minimum = DURATION_GAMMA[cat]
            # Realistic habits: morning arrivals (office) stay longer, evening arrivals shorter, and each vehicle
            # has its own typical stay - this is the pattern the stay-duration model can learn.
            day_part = 1.5 if 7 <= t.hour <= 10 else 0.7 if 17 <= t.hour <= 21 else 1.0
            duration = min((float(rng.gamma(k, scale)) + minimum) * day_part * habit[reg], 720)
            slot = next((s for st in COMPATIBLE_SLOTS[cat] for s in slots
                         if s["slot_type"] == st and slot_free_at[s["slot_id"]] <= t), None)
            if slot is None:
                continue  # facility full for this category -> vehicle turned away
            exit_t = (t + timedelta(minutes=duration)).replace(microsecond=0)
            inside = exit_t > now
            slot_free_at[slot["slot_id"]] = exit_t if not inside else datetime.max
            vehicle_busy[reg] = exit_t if not inside else datetime.max
            ts = t.strftime(TS_FMT)
            if reg not in vehicle_ids:
                vehicle_ids[reg] = conn.execute(
                    "INSERT INTO vehicles(reg_no, category, registered_at, last_seen) VALUES (?,?,?,?)",
                    (reg, cat, ts, ts)).lastrowid
            vid = vehicle_ids[reg]
            route = routes[int(rng.integers(0, len(routes)))]
            rid = conn.execute(
                "INSERT INTO parking_records(vehicle_id, category, route_id, slot_id, entry_time, exit_time, duration_min,"
                " status, entry_method) VALUES (?,?,?,?,?,?,?,?, 'Sample')",
                (vid, cat, route["route_id"], slot["slot_id"], ts, None if inside else exit_t.strftime(TS_FMT),
                 None if inside else round(duration, 2), "Inside" if inside else "Exited")).lastrowid
            toll_mode = prng.choices(PAYMENT_MODES, [0.7, 0.15, 0.08, 0.07])[0]
            toll_amt = toll_amount(rates[cat]["toll_base"], route["toll_multiplier"])
            conn.execute(
                "INSERT INTO toll_transactions(record_id, vehicle_id, route_id, category, base_rate, multiplier, amount,"
                " payment_mode, txn_ref, gate_id, paid_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (rid, vid, route["route_id"], cat, rates[cat]["toll_base"], route["toll_multiplier"], toll_amt,
                 toll_mode, make_txn_ref(toll_mode), prng.choice(GATES), ts))
            if inside:
                conn.execute("UPDATE parking_slots SET status='Occupied', current_record_id=?, sensor_updated_at=? "
                             "WHERE slot_id=?", (rid, ts, slot["slot_id"]))
                log_event(conn, "SENSOR", f"Slot {slot['slot_id']} occupied by {reg}", rid, ts)
            else:
                ets = exit_t.strftime(TS_FMT)
                fee = compute_parking_fee(duration, rates[cat]["parking_hourly"], grace, gst, rates[cat]["daily_cap"])
                conn.execute(
                    "INSERT INTO parking_transactions(record_id, duration_min, billable_hours, hourly_rate, daily_cap,"
                    " base_amount, gst_percent, gst_amount, amount, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (rid, fee["duration_min"], fee["billable_hours"], fee["hourly_rate"], fee["daily_cap"],
                     fee["base_amount"],
                     fee["gst_percent"], fee["gst_amount"], fee["amount"], ets))
                pay_mode = prng.choices(PAYMENT_MODES, [0.2, 0.5, 0.2, 0.1])[0]
                conn.execute(
                    "INSERT INTO payments(receipt_no, record_id, vehicle_id, toll_amount, parking_amount, total_amount,"
                    " amount_collected_now, payment_mode, txn_ref, status, paid_at) VALUES (?,?,?,?,?,?,?,?,?,'SUCCESS',?)",
                    (f"SPT-{exit_t:%Y%m%d}-{rid:06d}", rid, vid, toll_amt, fee["amount"], round(toll_amt + fee["amount"], 2),
                     fee["amount"], pay_mode, make_txn_ref(pay_mode), ets))
            conn.execute("UPDATE vehicles SET last_seen=MAX(COALESCE(last_seen,''), ?) WHERE vehicle_id=?",
                         (ts if inside else exit_t.strftime(TS_FMT), vid))
            created += 1
        log_event(conn, "SYSTEM", f"Sample data generated: {created} visits over the last {days} days")
    return created


# --------------------------------------------------------------------------- database lifecycle
def _create_default_slots(conn):
    ts = now_str()
    for zone, slot_type, count, base in DEFAULT_ZONES:
        for n in range(1, count + 1):
            conn.execute("INSERT OR IGNORE INTO parking_slots(slot_id, zone, slot_type, distance_m, sensor_updated_at) "
                         "VALUES (?,?,?,?,?)", (f"{zone}-{n:02d}", zone, slot_type, base + (n - 1) * SLOT_SPACING_M, ts))


def _migrate_records_table(conn):
    """Upgrade databases created before toll-only trips existed (adds visit_type, allows no slot).
    SQLite cannot alter constraints, so the table is rebuilt with all rows and ids preserved."""
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='parking_records'").fetchone()[0]
    if "visit_type" in sql:
        return
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    cols = "record_id, vehicle_id, category, route_id, slot_id, entry_time, exit_time, duration_min, status, entry_method"
    conn.executescript(
        "BEGIN; DROP INDEX IF EXISTS ux_one_active_visit; DROP INDEX IF EXISTS ux_one_vehicle_per_slot; "
        "DROP INDEX IF EXISTS ix_records_entry; "
        + RECORDS_TABLE.replace("parking_records(", "parking_records_new(", 1) + "; "
        f"INSERT INTO parking_records_new({cols}) SELECT {cols} FROM parking_records; "
        "DROP TABLE parking_records; ALTER TABLE parking_records_new RENAME TO parking_records; COMMIT;")
    conn.executescript(SCHEMA)  # recreate the indexes
    if conn.execute("PRAGMA foreign_key_check").fetchall():
        raise RuntimeError("Database migration failed a foreign-key check.")
    conn.execute("PRAGMA foreign_keys = ON")


def _migrate(conn):
    """Upgrade databases created by older versions (adds the parking daily-maximum columns)."""
    if "daily_cap" not in {r["name"] for r in conn.execute("PRAGMA table_info(rates)")}:
        conn.execute("ALTER TABLE rates ADD COLUMN daily_cap REAL NOT NULL DEFAULT 0")
        for cat, (_, _, cap) in DEFAULT_RATES.items():
            conn.execute("UPDATE rates SET daily_cap=? WHERE category=?", (cap, cat))
    if "daily_cap" not in {r["name"] for r in conn.execute("PRAGMA table_info(parking_transactions)")}:
        conn.execute("ALTER TABLE parking_transactions ADD COLUMN daily_cap REAL NOT NULL DEFAULT 0")
    if "owner_mobile" not in {r["name"] for r in conn.execute("PRAGMA table_info(vehicles)")}:
        conn.execute("ALTER TABLE vehicles ADD COLUMN owner_mobile TEXT")
    notif_cols = {r["name"] for r in conn.execute("PRAGMA table_info(notifications)")}
    if "status" not in notif_cols:
        conn.execute("ALTER TABLE notifications ADD COLUMN status TEXT NOT NULL DEFAULT 'Simulated'")
    if "status_detail" not in notif_cols:
        conn.execute("ALTER TABLE notifications ADD COLUMN status_detail TEXT")


def init_db(seed=True):
    """Create tables and default configuration if missing; generate sample history on first run."""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with get_conn() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        _migrate_records_table(conn)
        ts = now_str()
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute("INSERT OR IGNORE INTO settings(key, value, updated_at) VALUES (?,?,?)", (key, value, ts))
        _migrate(conn)
        for cat, (toll, park, cap) in DEFAULT_RATES.items():
            conn.execute("INSERT OR IGNORE INTO rates(category, toll_base, parking_hourly, daily_cap, updated_at) "
                         "VALUES (?,?,?,?,?)", (cat, toll, park, cap, ts))
        if conn.execute("SELECT COUNT(*) FROM routes").fetchone()[0] == 0:
            conn.executemany("INSERT INTO routes(name, distance_km, toll_multiplier) VALUES (?,?,?)", DEFAULT_ROUTES)
        if conn.execute("SELECT COUNT(*) FROM parking_slots").fetchone()[0] == 0:
            _create_default_slots(conn)
        seeded = conn.execute("SELECT value FROM settings WHERE key='seeded'").fetchone()[0] == "1"
    if seed and not seeded:
        generate_sample_data()
        set_setting("seeded", "1")


def reset_simulation(with_sample=True, restore_defaults=False):
    """Wipe all simulation data (vehicles, visits, transactions, events) and rebuild the facility."""
    with get_conn() as conn:
        for table in ["notifications", "event_log", "payments", "parking_transactions", "toll_transactions"]:
            conn.execute(f"DELETE FROM {table}")
        conn.execute("UPDATE parking_slots SET current_record_id=NULL")
        for table in ["parking_records", "vehicles", "parking_slots"]:
            conn.execute(f"DELETE FROM {table}")
        if restore_defaults:
            for table in ["rates", "routes", "settings"]:
                conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM sqlite_sequence WHERE name NOT IN ('routes')" if not restore_defaults
                     else "DELETE FROM sqlite_sequence")
    init_db(seed=False)
    set_setting("seeded", "1")
    created = generate_sample_data() if with_sample else 0
    with get_conn() as conn:
        log_event(conn, "SYSTEM", f"Simulation reset ({'with' if with_sample else 'without'} sample data"
                                  f"{', defaults restored' if restore_defaults else ''})")
    return created


# --------------------------------------------------------------------------- dashboard
def dashboard_kpis():
    today = now_dt().strftime("%Y-%m-%d")
    with get_conn() as conn:
        one = lambda sql, p=(): conn.execute(sql, p).fetchone()[0] or 0  # noqa: E731
        return {
            "registered": one("SELECT COUNT(*) FROM vehicles"),
            "inside": one("SELECT COUNT(*) FROM parking_records WHERE status='Inside'"),
            "total_slots": one("SELECT COUNT(*) FROM parking_slots WHERE active=1"),
            "occupied": one("SELECT COUNT(*) FROM parking_slots WHERE active=1 AND status='Occupied'"),
            "toll_today": one("SELECT SUM(amount) FROM toll_transactions WHERE substr(paid_at,1,10)=?", (today,)),
            "parking_today": one("SELECT SUM(amount) FROM parking_transactions WHERE substr(created_at,1,10)=?", (today,)),
            "entries_today": one("SELECT COUNT(*) FROM parking_records WHERE visit_type='Parking' "
                                 "AND substr(entry_time,1,10)=?", (today,)),
            "exits_today": one("SELECT COUNT(*) FROM parking_records WHERE visit_type='Parking' "
                               "AND substr(exit_time,1,10)=?", (today,)),
            "pass_today": one("SELECT COUNT(*) FROM parking_records WHERE visit_type='TollOnly' "
                              "AND substr(entry_time,1,10)=?", (today,)),
        }


# --------------------------------------------------------------------------- AI / ML demand prediction
BASE_FEATURES = ["hour", "dow", "is_weekend", "hour_sin", "hour_cos"]
MIN_TRAINING_ROWS = 72  # at least 3 days of hourly samples (after the 24 h lag) before ML is used


def hourly_series():
    """Actual hourly parking occupancy (vehicles inside at the top of each hour) and parking arrivals.
    Toll-only pass-through trips are excluded - they never use a slot."""
    rec = query("SELECT entry_time, exit_time FROM parking_records WHERE visit_type='Parking'")
    if rec.empty:
        return pd.DataFrame({"ts": pd.Series(dtype="datetime64[ns]"), "occupancy": pd.Series(dtype=float),
                             "arrivals": pd.Series(dtype=float)})
    entries = pd.to_datetime(rec["entry_time"])
    exits = pd.to_datetime(rec["exit_time"]).dropna()
    hours = pd.date_range(entries.min().floor("h"), pd.Timestamp(now_dt()).floor("h"), freq="h")
    hv = hours.values.astype("datetime64[ns]")
    e_sorted = np.sort(entries.values.astype("datetime64[ns]"))
    x_sorted = np.sort(exits.values.astype("datetime64[ns]"))
    occ = np.searchsorted(e_sorted, hv, side="right") - np.searchsorted(x_sorted, hv, side="right")
    arr = entries.dt.floor("h").value_counts().reindex(hours, fill_value=0).values
    return pd.DataFrame({"ts": hours, "occupancy": occ.astype(float), "arrivals": arr.astype(float)})


def _features(df):
    df = df.copy()
    df["hour"] = df["ts"].dt.hour
    df["dow"] = df["ts"].dt.dayofweek
    df["is_weekend"] = (df["dow"] >= 5).astype(int)
    df["hour_sin"] = np.sin(2 * np.pi * df["hour"] / 24)
    df["hour_cos"] = np.cos(2 * np.pi * df["hour"] / 24)
    return df


def train_demand_models():
    """Train RandomForest models for occupancy and arrivals; fall back to a statistical baseline if data is thin."""
    series = hourly_series()
    result = {"series": series, "n_records": int(series["arrivals"].sum()) if not series.empty else 0}
    hist = _features(series.iloc[:-1]) if len(series) > 1 else _features(series)  # drop the running hour
    for target in ["occupancy", "arrivals"]:
        hist[f"lag24_{target}"] = hist[target].shift(24)
    hist = hist.dropna()
    if len(hist) < MIN_TRAINING_ROWS or hist["arrivals"].sum() < 20:
        result.update(mode="fallback", reason=f"Only {len(hist)} usable hourly samples "
                      f"(need at least {MIN_TRAINING_ROWS}, i.e. about 4 days of history).")
        return result
    from sklearn.ensemble import RandomForestRegressor
    from sklearn.metrics import mean_absolute_error, r2_score
    models, split = {}, int(len(hist) * 0.8)
    for target in ["occupancy", "arrivals"]:
        cols = BASE_FEATURES + [f"lag24_{target}"]
        X, y = hist[cols], hist[target]
        model = RandomForestRegressor(n_estimators=120, max_depth=12, min_samples_leaf=2, random_state=42)
        model.fit(X.iloc[:split], y.iloc[:split])
        pred = model.predict(X.iloc[split:])
        metrics = {"mae": float(mean_absolute_error(y.iloc[split:], pred)),
                   "r2": float(r2_score(y.iloc[split:], pred)) if y.iloc[split:].nunique() > 1 else float("nan"),
                   "baseline_mae": float(mean_absolute_error(y.iloc[split:], X.iloc[split:][f"lag24_{target}"]))}
        model.fit(X, y)  # refit on all data for forecasting
        models[target] = {"model": model, "cols": cols, **metrics,
                          "importance": dict(zip(cols, model.feature_importances_.round(4)))}
    result.update(mode="ml", models=models, n_train=len(hist), n_test=len(hist) - split)
    return result


def forecast_demand(trained, hours=12, capacity=1):
    """Predict occupancy and arrivals for the next `hours` hours (max 24, limited by the 24 h lag feature)."""
    hours = int(min(max(hours, 1), 24))
    series = trained["series"]
    start = pd.Timestamp(now_dt()).floor("h") + pd.Timedelta(hours=1)
    future = _features(pd.DataFrame({"ts": pd.date_range(start, periods=hours, freq="h")}))
    profile = (series.assign(hour=series["ts"].dt.hour).groupby("hour")[["occupancy", "arrivals"]].mean()
               if not series.empty else pd.DataFrame(columns=["occupancy", "arrivals"]))
    if trained["mode"] == "ml":
        lookup = series.set_index("ts")
        for target in ["occupancy", "arrivals"]:
            lag = future["ts"] - pd.Timedelta(hours=24)
            vals = lookup[target].reindex(lag).values
            fill = future["hour"].map(profile[target]).fillna(0).values
            future[f"lag24_{target}"] = np.where(np.isnan(vals), fill, vals)
            m = trained["models"][target]
            future[f"pred_{target}"] = m["model"].predict(future[m["cols"]])
        method = "ML - RandomForestRegressor"
    else:
        for target in ["occupancy", "arrivals"]:
            future[f"pred_{target}"] = future["hour"].map(profile[target]).fillna(0) if not profile.empty else 0.0
        method = "Fallback - historical hourly average (statistical, not ML)"
    future["pred_occupancy"] = future["pred_occupancy"].clip(0, capacity)
    future["pred_arrivals"] = future["pred_arrivals"].clip(lower=0)
    future["pred_occupancy_pct"] = (future["pred_occupancy"] / max(capacity, 1) * 100).round(1)
    future["method"] = method
    return future[["ts", "pred_occupancy", "pred_occupancy_pct", "pred_arrivals", "method"]]


# --------------------------------------------------------------------------- AI: stay-duration prediction
DEFAULT_STAY_MIN = {"Bike": 115, "Car": 170, "Bus": 120, "Truck": 210}  # only used when there is no history at all
LONG_STAY_MIN = 240  # predicted stays of 4 h or more are parked further in (near slots kept for quick turnover)
MIN_STAY_TRAINING = 150  # completed parking visits needed before the ML model is trusted
STAY_FEATURES = ["cat_code", "hour", "dow", "is_weekend", "hour_sin", "hour_cos", "veh_prev_visits", "veh_prev_mean"]
CAT_CODE = {c: i for i, c in enumerate(CATEGORIES)}


def _stay_frame(df, medians):
    """Feature table for the stay model. df needs: ts, category, veh_prev_visits, veh_prev_mean (may be NaN)."""
    df = _features(df)
    df["cat_code"] = df["category"].map(CAT_CODE)
    df["veh_prev_mean"] = df["veh_prev_mean"].fillna(df["category"].map(medians))
    return df


def train_stay_model():
    """Learn how long a vehicle will stay from category, arrival time and that vehicle's own past visits.
    Falls back to per-category medians (statistical, not ML) when there is not enough history."""
    hist = query("SELECT v.reg_no, r.category, r.entry_time, r.duration_min FROM parking_records r "
                 "JOIN vehicles v ON v.vehicle_id = r.vehicle_id WHERE r.visit_type='Parking' AND r.status='Exited' "
                 "AND r.duration_min IS NOT NULL ORDER BY r.entry_time")
    hist["ts"] = pd.to_datetime(hist["entry_time"])
    medians = {c: float(hist.loc[hist["category"] == c, "duration_min"].median()) if (hist["category"] == c).any()
               else float(DEFAULT_STAY_MIN[c]) for c in CATEGORIES}
    by_vehicle = hist.groupby("reg_no")["duration_min"].agg(["count", "mean"]) if not hist.empty else pd.DataFrame()
    result = {"medians": medians, "vehicle_stats": by_vehicle, "n": len(hist)}
    if len(hist) < MIN_STAY_TRAINING:
        result.update(mode="fallback", reason=f"Only {len(hist)} completed parking visits "
                                              f"(need at least {MIN_STAY_TRAINING}).")
        return result
    from sklearn.ensemble import RandomForestRegressor
    from sklearn.metrics import mean_absolute_error
    g = hist.groupby("reg_no")["duration_min"]
    hist["veh_prev_visits"] = g.cumcount()  # visits *before* this one (no peeking at the future)
    hist["veh_prev_mean"] = g.transform(lambda s: s.shift().expanding().mean())
    split = int(len(hist) * 0.8)
    train_medians = hist.iloc[:split].groupby("category")["duration_min"].median().to_dict()
    df = _stay_frame(hist, {**medians, **train_medians})
    X, y = df[STAY_FEATURES], np.log1p(df["duration_min"])  # log: stays are skewed (many short, few very long)
    model = RandomForestRegressor(n_estimators=120, max_depth=10, min_samples_leaf=5, random_state=42)
    model.fit(X.iloc[:split], y.iloc[:split])
    actual = df["duration_min"].iloc[split:]
    pred = np.expm1(model.predict(X.iloc[split:]))
    baseline = df["category"].iloc[split:].map({**medians, **train_medians})
    mae, baseline_mae = float(mean_absolute_error(actual, pred)), float(mean_absolute_error(actual, baseline))
    result.update(n_train=split, n_test=len(df) - split, mae=mae, baseline_mae=baseline_mae)
    if mae >= baseline_mae:  # only use the ML model if it actually beats the simple guess on unseen visits
        result.update(mode="fallback", reason=f"The ML model was not more accurate than the simple guess on this data "
                                              f"(error {fmt_duration(mae)} vs {fmt_duration(baseline_mae)}).")
        return result
    model.fit(X, y)  # refit on all data for live predictions
    result.update(mode="ml", model=model, importance=dict(zip(STAY_FEATURES, model.feature_importances_.round(4))))
    return result


def predict_stays(trained, rows):
    """rows: DataFrame with reg_no, category, ts. Returns predicted stay in minutes for each row."""
    rows = rows.copy()
    stats = trained["vehicle_stats"]
    known = rows["reg_no"].isin(stats.index) if not stats.empty else pd.Series(False, index=rows.index)
    rows["veh_prev_visits"] = np.where(known, rows["reg_no"].map(stats["count"]) if not stats.empty else 0, 0)
    rows["veh_prev_mean"] = rows["reg_no"].map(stats["mean"]) if not stats.empty else np.nan
    if trained["mode"] == "ml":
        df = _stay_frame(rows, trained["medians"])
        return np.expm1(trained["model"].predict(df[STAY_FEATURES]))
    # Fallback: the vehicle's own average if it has 2+ visits, otherwise the category median.
    own = rows["veh_prev_mean"].where(rows["veh_prev_visits"] >= 2)
    return own.fillna(rows["category"].map(trained["medians"])).to_numpy(dtype=float)


def predict_stay(trained, reg_no, category, entry_time=None):
    """Expected stay for one vehicle arriving now (or at entry_time)."""
    reg = normalize_reg(reg_no)
    row = pd.DataFrame({"reg_no": [reg], "category": [category], "ts": [pd.Timestamp(entry_time or now_dt())]})
    minutes = float(max(predict_stays(trained, row)[0], 1))
    stats = trained["vehicle_stats"]
    visits = int(stats["count"].get(reg, 0)) if not stats.empty else 0
    basis = f"{visits} past visit(s) of this vehicle" if visits else f"no history for this vehicle - {category} pattern"
    return {"minutes": round(minutes), "method": "ML" if trained["mode"] == "ml" else "Fallback",
            "long_stay": minutes >= LONG_STAY_MIN, "basis": basis}


def overstay_alerts(trained):
    """Parked vehicles that have stayed far longer than the AI expected (more than 2x and 2 h over)."""
    inside = query("SELECT v.reg_no, r.category, r.slot_id, r.entry_time FROM parking_records r "
                   "JOIN vehicles v ON v.vehicle_id = r.vehicle_id WHERE r.status='Inside' AND r.visit_type='Parking'")
    if inside.empty:
        return inside.assign(expected_min=[], elapsed_min=[], over_by_min=[])
    inside["ts"] = pd.to_datetime(inside["entry_time"])
    inside["expected_min"] = predict_stays(trained, inside).round()
    inside["elapsed_min"] = ((pd.Timestamp(now_dt()) - inside["ts"]).dt.total_seconds() / 60).round()
    inside["over_by_min"] = inside["elapsed_min"] - inside["expected_min"]
    late = inside[(inside["elapsed_min"] > 2 * inside["expected_min"]) & (inside["over_by_min"] > 120)]
    return late.drop(columns=["ts"]).sort_values("over_by_min", ascending=False)


# --------------------------------------------------------------------------- AI: anomaly detection
MIN_ANOMALY_ROWS = 100


def detect_anomalies(contamination=0.02):
    """Flag unusual completed parking visits with an IsolationForest (unsupervised ML) and explain each flag."""
    df = query("SELECT r.record_id, v.reg_no, r.category, r.slot_id, r.entry_time, r.exit_time, r.duration_min, "
               "p.toll_amount, p.parking_amount, p.payment_mode, p.receipt_no FROM parking_records r "
               "JOIN vehicles v ON v.vehicle_id = r.vehicle_id JOIN payments p ON p.record_id = r.record_id "
               "WHERE r.visit_type='Parking' AND r.duration_min IS NOT NULL")
    if len(df) < MIN_ANOMALY_ROWS:
        return {"mode": "fallback", "n": len(df), "rows": df.iloc[0:0],
                "reason": f"Only {len(df)} completed parking visits (need at least {MIN_ANOMALY_ROWS})."}
    from sklearn.ensemble import IsolationForest
    ts = pd.to_datetime(df["entry_time"])
    df["hour"] = ts.dt.hour
    df["visits_that_day"] = df.groupby([df["reg_no"], ts.dt.date])["record_id"].transform("count")
    # Each value is compared with the median of its own vehicle category, so a Truck is not "unusual"
    # just because Trucks pay more than Bikes. Arrival hour and toll are left out of the model on purpose:
    # night travel and expensive routes are normal; they are only mentioned in the explanation.
    def rel(col):
        return np.log1p(df[col]) - np.log1p(df.groupby("category")[col].transform("median"))
    feats = pd.DataFrame({"duration_vs_typical": rel("duration_min"), "parking_vs_typical": rel("parking_amount"),
                          "visits_that_day": df["visits_that_day"]})
    model = IsolationForest(n_estimators=200, contamination=contamination, random_state=42).fit(feats)
    df["anomaly_score"] = (-model.score_samples(feats)).round(3)  # higher = more unusual
    flagged = df[model.predict(feats) == -1].copy()

    # Plain-English reasons: compare each flagged visit with the normal range for the same vehicle category.
    grp = df.groupby("category")
    lo, hi, mid = grp.quantile(0.05, numeric_only=True), grp.quantile(0.95, numeric_only=True), grp.median(numeric_only=True)
    hour_share = df["hour"].value_counts(normalize=True)

    def explain(r):
        c, reasons = r["category"], []
        if r["duration_min"] > hi.at[c, "duration_min"]:
            reasons.append(f"long stay for a {c} ({fmt_duration(r['duration_min'])}, typical "
                           f"{fmt_duration(mid.at[c, 'duration_min'])})")
        elif r["duration_min"] < lo.at[c, "duration_min"]:
            reasons.append(f"very short stay for a {c} ({fmt_duration(r['duration_min'])})")
        if r["parking_amount"] > hi.at[c, "parking_amount"]:
            reasons.append(f"high parking charge ({inr(r['parking_amount'])}, typical {inr(mid.at[c, 'parking_amount'])})")
        if r["toll_amount"] > hi.at[c, "toll_amount"]:
            reasons.append(f"high toll ({inr(r['toll_amount'])})")
        if hour_share.get(r["hour"], 0) < 0.015:
            reasons.append(f"rare entry time ({r['entry_time'][11:16]})")
        if r["visits_that_day"] >= 3:
            reasons.append(f"{int(r['visits_that_day'])} visits on the same day")
        return "; ".join(reasons) or "unusual combination of time, duration and charges"

    flagged["reason"] = flagged.apply(explain, axis=1) if not flagged.empty else []
    flagged = flagged.sort_values("anomaly_score", ascending=False)
    return {"mode": "ml", "n": len(df), "rows": flagged[["record_id", "receipt_no", "reg_no", "category", "slot_id",
                                                           "entry_time", "exit_time", "duration_min", "parking_amount",
                                                           "anomaly_score", "reason"]]}


# --------------------------------------------------------------------------- auto insights for reports
def generate_insights():
    """Plain-English findings computed from the database (last 7 days vs the 7 days before).
    These are statistics turned into sentences - no external AI service is used."""
    now = pd.Timestamp(now_dt())
    w1, w2 = now - pd.Timedelta(days=7), now - pd.Timedelta(days=14)
    toll = query("SELECT paid_at AS ts, amount, payment_mode FROM toll_transactions")
    park = query("SELECT created_at AS ts, amount, duration_min FROM parking_transactions")
    trips = query("SELECT entry_time AS ts, category, visit_type FROM parking_records")
    if trips.empty:
        return ["No trips recorded yet - admit vehicles or load sample data to see insights."]
    for df in (toll, park, trips):
        df["ts"] = pd.to_datetime(df["ts"])
    this = lambda df: df[df["ts"] > w1]  # noqa: E731
    prev = lambda df: df[(df["ts"] > w2) & (df["ts"] <= w1)]  # noqa: E731

    def change(a, b):
        if b == 0:
            return "no data for the previous week to compare"
        pct = (a - b) / b * 100
        return f"{'up' if pct >= 0 else 'down'} **{abs(pct):.0f}%** from {inr(b, 0)} the week before"

    out = []
    rev_now = this(toll)["amount"].sum() + this(park)["amount"].sum()
    rev_prev = prev(toll)["amount"].sum() + prev(park)["amount"].sum()
    out.append(f"💰 Revenue in the last 7 days was **{inr(rev_now, 0)}**, {change(rev_now, rev_prev)}.")
    if rev_now:
        share = this(park)["amount"].sum() / rev_now * 100
        out.append(f"🧾 Parking brought in **{share:.0f}%** of that revenue and tolls **{100 - share:.0f}%**.")

    t_now, t_prev = this(trips), prev(trips)
    if not t_now.empty:
        peak_h = int(t_now["ts"].dt.hour.value_counts().idxmax())
        line = f"⏰ The busiest arrival hour this week was **{peak_h:02d}:00–{(peak_h + 1) % 24:02d}:00**"
        if not t_prev.empty:
            prev_h = int(t_prev["ts"].dt.hour.value_counts().idxmax())
            line += (" - the same as last week." if prev_h == peak_h
                     else f" - it moved from {prev_h:02d}:00 last week.")
        out.append(line)
        out.append(f"📅 The busiest day was **{t_now['ts'].dt.day_name().value_counts().idxmax()}**.")
        counts_now = t_now["category"].value_counts()
        counts_prev = t_prev["category"].value_counts()
        changes = {c: (counts_now.get(c, 0) - counts_prev.get(c, 0)) / counts_prev[c] * 100
                   for c in CATEGORIES if counts_prev.get(c, 0) >= 5}
        if changes:
            c, pct = max(changes.items(), key=lambda kv: abs(kv[1]))
            if abs(pct) >= 10:
                out.append(f"🚗 **{c}** trips are {'up' if pct > 0 else 'down'} **{abs(pct):.0f}%** week on week - "
                           "the biggest change of any vehicle type.")
        pass_share = (t_now["visit_type"] == "TollOnly").mean() * 100
        if pass_share > 0:
            out.append(f"➡️ **{pass_share:.0f}%** of this week's {len(t_now):,} trips were toll-only pass-through.")

    p_now, p_prev = this(park), prev(park)
    if not p_now.empty:
        line = f"🅿️ Average parking time was **{fmt_duration(p_now['duration_min'].mean())}**"
        if not p_prev.empty:
            diff = p_now["duration_min"].mean() - p_prev["duration_min"].mean()
            line += f" ({'+' if diff >= 0 else '-'}{fmt_duration(abs(diff))} vs last week)"
        out.append(line + ".")
    tl_now = this(toll)
    if not tl_now.empty:
        out.append(f"💳 FASTag handled **{(tl_now['payment_mode'] == 'FASTag').mean() * 100:.0f}%** of toll payments.")

    series = hourly_series()
    week = series[series["ts"] > w1] if not series.empty else series
    if not week.empty:
        with get_conn() as conn:
            capacity = conn.execute("SELECT COUNT(*) FROM parking_slots WHERE active=1").fetchone()[0] or 1
        peak = week.loc[week["occupancy"].idxmax()]
        pct = peak["occupancy"] / capacity * 100
        out.append(f"📈 Peak occupancy was **{int(peak['occupancy'])} of {capacity} slots ({pct:.0f}%)** on "
                   f"{peak['ts']:%a %d %b at %H:%M}" + (" - close to full, consider more slots." if pct >= 85 else "."))
    if len(out) == 1 and rev_now == 0:
        out.append("ℹ️ There was no activity in the last 7 days.")
    return out


# --------------------------------------------------------------------------- optional OCR
_OCR_ENGINE = "unchecked"
OCR_ENGINES = {"easyocr": "EasyOCR (deep learning, most accurate)",
               "tesseract": "Tesseract (light OCR, used in the online version)"}


def ocr_engine():
    """Which OCR engine is available: 'easyocr' (laptop, preferred), 'tesseract' (light, e.g. Streamlit Cloud
    via packages.txt) or None. Checked once per process."""
    global _OCR_ENGINE
    if _OCR_ENGINE != "unchecked":
        return _OCR_ENGINE
    _OCR_ENGINE = None
    try:
        import cv2  # noqa: F401
        import easyocr  # noqa: F401
        _OCR_ENGINE = "easyocr"
    except Exception:  # ImportError or a broken native install
        try:
            import pytesseract
            pytesseract.get_tesseract_version()  # the tesseract program itself must be installed too
            _OCR_ENGINE = "tesseract"
        except Exception:
            pass
    return _OCR_ENGINE


def ocr_status():
    """Returns (available, message). OCR is optional; the system works without it."""
    engine = ocr_engine()
    if engine:
        return True, OCR_ENGINES[engine]
    return False, "no OCR engine is installed here. Type the number manually."


_OCR_READER = None


_TO_LETTER = str.maketrans("0125684", "OIZSBGA")  # digit look-alikes -> letters
_TO_DIGIT = str.maketrans("OQDILZSBGAT", "00011258647")  # letter look-alikes -> digits


def _coerce_plate(s):
    """Fix OCR look-alike characters using the position rules of Indian plates (LL DD LLL DDDD)."""
    for d in (2, 1):
        for n_letters in (2, 1, 3, 0):
            if len(s) == 2 + d + n_letters + 4:
                c = (s[:2].translate(_TO_LETTER) + s[2:2 + d].translate(_TO_DIGIT)
                     + s[2 + d:2 + d + n_letters].translate(_TO_LETTER) + s[2 + d + n_letters:].translate(_TO_DIGIT))
                if validate_reg(c)[0]:
                    return c
    if len(s) in (9, 10) and s[2:4].translate(_TO_LETTER) == "BH":  # Bharat series 22BH1234AA
        c = s[:2].translate(_TO_DIGIT) + "BH" + s[4:8].translate(_TO_DIGIT) + s[8:].translate(_TO_LETTER)
        if validate_reg(c)[0]:
            return c
    return None


def _find_plate(text):
    """Valid Indian plate inside the OCR text. Returns (plate, corrected).

    The longest plate readable as-is wins, unless a longer look-alike-corrected plate EXTENDS it without
    changing any of its characters - e.g. 'KA05MN432I' -> 'KA05MN4321' (only the misread last character is
    fixed), but 'INDDL01AB1234' stays 'DL01AB1234' (a 'correction' to 'DD10IAB1234' would alter good text)."""
    spans = [(i, n) for n in range(min(len(text), 11), 5, -1) for i in range(len(text) - n + 1)]
    raw = next(((i, n) for i, n in spans if validate_reg(text[i:i + n])[0]), None)
    fix = next(((i, n, f) for i, n in spans if (f := _coerce_plate(text[i:i + n]))), None)
    if raw and fix:
        (ri, rn), (fi, fn, fixed) = raw, fix
        extends = fn > rn and fi <= ri and fi + fn >= ri + rn and fixed[ri - fi:ri - fi + rn] == text[ri:ri + rn]
        return (fixed, True) if extends else (text[ri:ri + rn], False)
    if raw:
        return text[raw[0]:raw[0] + raw[1]], False
    if fix:
        return fix[2], True
    return None, False


def _reading_order(results):
    """Drop the 'IND' strip text and order detections line by line (top to bottom, left to right)."""
    items = []
    for box, text, conf in results:
        t = normalize_reg(text)
        if not t or t == "IND":
            continue
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        items.append({"t": t, "c": float(conf), "x": min(xs), "yc": (min(ys) + max(ys)) / 2, "h": max(ys) - min(ys)})
    lines = []
    for it in sorted(items, key=lambda i: i["yc"]):
        if lines and abs(it["yc"] - lines[-1][-1]["yc"]) < 0.5 * max(it["h"], lines[-1][-1]["h"]):
            lines[-1].append(it)
        else:
            lines.append([it])
    return [it for line in lines for it in sorted(line, key=lambda i: i["x"])]


def read_plate(image_bytes):
    """Read a number plate from an uploaded image with the best available engine (EasyOCR, else Tesseract).
    Returns {'plate', 'valid', 'corrected', 'confidence', 'raw', 'engine'}."""
    engine = ocr_engine()
    if engine == "easyocr":
        result = _read_plate_easyocr(image_bytes)
    elif engine == "tesseract":
        result = _read_plate_tesseract(image_bytes)
    else:
        raise ValueError("No OCR engine is installed here - please type the number.")
    result["engine"] = engine
    return result


def _plate_candidate(words):
    """words: [(text, confidence 0-1)] in reading order -> the same result shape for every OCR engine."""
    words = [(normalize_reg(t), c) for t, c in words]
    words = [(t, c) for t, c in words if t and t != "IND"]  # drop the blue 'IND' strip text
    if not words:
        return None
    joined = "".join(t for t, _ in words)
    plate, corrected = _find_plate(joined)
    return {"plate": plate or joined[:11], "valid": plate is not None, "corrected": corrected,
            "confidence": float(np.mean([c for _, c in words])), "raw": [t for t, _ in words]}


def _read_plate_tesseract(image_bytes):
    """Light OCR for the online version: Tesseract on a few cleaned-up versions of the image
    (grayscale, 2x upscale, contrast stretch, black/white), trying line and block layouts."""
    import io

    import pytesseract
    from PIL import Image, ImageOps, UnidentifiedImageError
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(image_bytes))).convert("L")
    except (UnidentifiedImageError, OSError):
        raise ValueError("Could not decode the image. Upload a JPG or PNG file.") from None
    if img.width < 1000:
        img = img.resize((img.width * 2, img.height * 2), Image.LANCZOS)
    stretched = ImageOps.autocontrast(img, cutoff=2)
    cut = int(np.mean(np.asarray(stretched)))
    variants = [stretched, stretched.point(lambda p: 255 if p > cut else 0), img]
    allow = "-c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    best = {"plate": "", "valid": False, "corrected": False, "confidence": 0.0, "raw": []}
    rank = lambda r: (r["valid"], not r["corrected"], r["confidence"])  # noqa: E731
    for variant in variants:
        for psm in (6, 7, 11):  # block of text, single line, sparse text
            data = pytesseract.image_to_data(variant, config=f"--psm {psm} {allow}",
                                             output_type=pytesseract.Output.DICT)
            lines = {}
            for i, text in enumerate(data["text"]):
                conf = float(data["conf"][i])
                if text.strip() and conf >= 0:
                    key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
                    lines.setdefault(key, []).append((data["top"][i], data["left"][i], text, conf / 100))
            ordered = sorted(lines.values(), key=lambda ws: min(w[0] for w in ws))  # top to bottom
            words = [(t, c) for ws in ordered for _, _, t, c in sorted(ws, key=lambda w: w[1])]  # left to right
            cand = _plate_candidate(words)
            if cand and rank(cand) > rank(best):
                best = cand
            if best["valid"] and not best["corrected"]:
                return best
    return best


def _read_plate_easyocr(image_bytes):
    """EasyOCR: tries a denoised grayscale image, a 2x upscale and the original colour image, and returns
    the first result that forms a valid Indian registration number (preferring one that needed no correction)."""
    global _OCR_READER
    import cv2
    import easyocr
    img = cv2.imdecode(np.frombuffer(image_bytes, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("Could not decode the image. Upload a JPG or PNG file.")
    if _OCR_READER is None:
        _OCR_READER = easyocr.Reader(["en"], gpu=False, verbose=False)
    gray = cv2.bilateralFilter(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), 11, 17, 17)
    variants = [gray, img]
    if max(img.shape[:2]) < 1200:
        variants.insert(1, cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC))
    best = {"plate": "", "valid": False, "corrected": False, "confidence": 0.0, "raw": []}
    rank = lambda r: (r["valid"], not r["corrected"], r["confidence"])  # noqa: E731
    for variant in variants:
        items = _reading_order(_OCR_READER.readtext(variant, allowlist="ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 "))
        if not items:
            continue
        joined = "".join(i["t"] for i in items)
        plate, corrected = _find_plate(joined)
        cand = {"plate": plate or joined[:11], "valid": plate is not None, "corrected": corrected,
                "confidence": float(np.mean([i["c"] for i in items])), "raw": [i["t"] for i in items]}
        if rank(cand) > rank(best):
            best = cand
        if best["valid"] and not best["corrected"]:
            break
    return best
