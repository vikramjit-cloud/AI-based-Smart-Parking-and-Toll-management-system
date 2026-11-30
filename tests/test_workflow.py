"""End-to-end check of the integrated workflow on a throw-away database.

Run:  python tests/test_workflow.py      (or: python -m pytest tests)
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import core  # noqa: E402


def fresh_db(seed):
    core.DB_PATH = os.path.join(tempfile.mkdtemp(), "test.db")
    core.init_db(seed=seed)


def expect_error(fn, *args, text="", **kwargs):
    try:
        fn(*args, **kwargs)
    except ValueError as exc:
        assert text.lower() in str(exc).lower(), exc
        return str(exc)
    raise AssertionError(f"{fn.__name__} should have failed")


def test_entry_to_exit_workflow():
    fresh_db(seed=False)
    route = int(core.get_routes().iloc[1]["route_id"])  # NH-48 Expressway Link, multiplier 1.5
    before = core.dashboard_kpis()

    # Entry -> classification -> toll -> payment -> nearest slot
    info = core.process_entry("dl 01 ab 1234", "Car", route, "FASTag", entry_time=datetime.now() - timedelta(minutes=150))
    assert info["reg_no"] == "DL01AB1234"
    assert info["toll_amount"] == core.toll_amount(95, 1.5) == 145.0  # 142.5 -> nearest ₹5
    assert info["slot_id"] == "B-01" and info["fit"] == "Exact fit"
    k = core.dashboard_kpis()
    assert k["inside"] == before["inside"] + 1 and k["occupied"] == before["occupied"] + 1

    # Duplicate entry is blocked and no second toll is written
    expect_error(core.process_entry, "DL01AB1234", "Car", route, "UPI", text="duplicate")
    assert core.query("SELECT COUNT(*) n FROM toll_transactions WHERE record_id=?", (info["record_id"],)).n[0] == 1

    # Next car gets the next-nearest slot; no double allocation
    info2 = core.process_entry("MH12XY9876", "Car", route, "UPI")
    assert info2["slot_id"] == "B-02"

    # Exit -> fee -> combined bill -> payment -> slot release
    preview = core.preview_exit("DL01AB1234")
    assert preview["billable_hours"] == 3  # 150 min -> 3 started hours
    bill = core.process_exit("DL01AB1234", "UPI")
    assert bill["base_amount"] == 90.0 and bill["gst_amount"] == 16.2 and bill["parking_amount"] == 106.2
    assert bill["total_amount"] == 145.0 + 106.2 and bill["amount_collected_now"] == 106.2
    assert bill["receipt_no"].startswith("SPT-")
    slot = core.query("SELECT status, current_record_id FROM parking_slots WHERE slot_id='B-01'").iloc[0]
    assert slot["status"] == "Available" and slot["current_record_id"] is None
    assert core.active_record("DL01AB1234") is None
    expect_error(core.process_exit, "DL01AB1234", "UPI", text="no active")
    assert "TOTAL (Toll + Parking)" in core.receipt_text(bill) and "₹251.20" in core.receipt_text(bill)
    assert core.get_receipt(bill["record_id"])["receipt_no"] == bill["receipt_no"]

    # Freed slot is reused for the next car (nearest first); re-entry charges a fresh toll for the new visit
    again = core.process_entry("DL01AB1234", "Car", route, "Cash")
    assert again["slot_id"] == "B-01" and again["record_id"] != info["record_id"]

    # Grace period: exit within 10 minutes costs nothing
    assert core.process_exit("MH12XY9876", "Card")["parking_amount"] == 0.0


def test_validation_overflow_and_slots():
    fresh_db(seed=False)
    route = int(core.get_routes().iloc[0]["route_id"])
    for bad in ["", "HELLO", "1234567", "DL01AB12345"]:
        assert not core.validate_reg(bad)[0], bad
    assert core.validate_reg("22BH1234AA")[0] and core.validate_reg("ka05mn4321")[0]
    expect_error(core.process_entry, "DL01AB1234", "Tractor", route, "UPI", text="category")
    expect_error(core.process_entry, "DL01AB1234", "Car", route, "UPI",
                 entry_time=datetime.now() + timedelta(hours=1), text="future")

    # Fill all 8 heavy slots, then a truck is refused without being charged
    for i in range(8):
        core.process_entry(f"HR55T{1000 + i}", "Truck", route, "FASTag")
    tolls = core.query("SELECT COUNT(*) n FROM toll_transactions").n[0]
    expect_error(core.process_entry, "HR55T2000", "Bus", route, "FASTag", text="parking full")
    assert core.query("SELECT COUNT(*) n FROM toll_transactions").n[0] == tolls

    # Bikes overflow into car slots when bike zone is full
    for i in range(12):
        core.process_entry(f"PB10B{1000 + i}", "Bike", route, "UPI")
    assert "Overflow" in core.process_entry("PB10B5555", "Bike", route, "UPI")["fit"]

    # Slot admin: add, cannot remove occupied, can remove free
    new = core.add_slots("E", "Heavy", 2)
    assert new == ["E-01", "E-02"]
    expect_error(core.remove_slots, ["D-01"], text="occupied")
    assert core.remove_slots(["E-02"]) == ["E-02"]
    assert core.sensor_sweep()["fixes"] == []

    # Configuration: rates, routes and parking charges are editable and validated
    core.update_rates([{"category": "Car", "toll_base": 100, "parking_hourly": 40}])
    assert core.calc_toll("Car", route)["amount"] == 100.0 and core.get_rates()["Car"]["parking_hourly"] == 40
    core.save_routes([{"route_id": None, "name": "Test Route", "distance_km": 5, "toll_multiplier": 0.5, "active": None}])
    assert len(core.get_routes()) == 5
    core.update_parking_settings(15, 12)
    assert core.get_settings()["grace_minutes"] == 15
    expect_error(core.update_parking_settings, 500, 0, text="grace")
    expect_error(core.update_rates, [{"category": "Car", "toll_base": -5, "parking_hourly": 10}], text="range")


def test_seeded_data_ml_fallback_and_reset():
    fresh_db(seed=True)
    k = core.dashboard_kpis()
    assert k["registered"] > 100 and k["inside"] == k["occupied"] > 0
    trained = core.train_demand_models()
    assert trained["mode"] == "ml"
    fc = core.forecast_demand(trained, 12, k["total_slots"])
    assert len(fc) == 12 and fc["pred_occupancy"].between(0, k["total_slots"]).all()
    sim = core.simulate_traffic(5, 3)
    assert len(sim["entered"]) + len(sim["rejected"]) == 5

    # Persistence: re-initialising (= app restart) keeps data and does not re-seed
    n_before = core.query("SELECT COUNT(*) n FROM parking_records").n[0]
    core.init_db()
    assert core.query("SELECT COUNT(*) n FROM parking_records").n[0] == n_before

    # Empty facility -> AI falls back gracefully instead of crashing
    core.reset_simulation(with_sample=False)
    trained = core.train_demand_models()
    assert trained["mode"] == "fallback"
    assert len(core.forecast_demand(trained, 6, 56)) == 6
    core.process_entry("DL01AB1234", "Car", int(core.get_routes().iloc[0]["route_id"]), "UPI")
    assert core.train_demand_models()["mode"] == "fallback"


def test_toll_only_pass_through():
    fresh_db(seed=False)
    route = int(core.get_routes().iloc[1]["route_id"])  # multiplier 1.5
    k0 = core.dashboard_kpis()

    # Pass-through: toll charged once, gate opens, no slot, no parking bill, nothing "inside"
    info = core.process_entry("GJ01ZZ4455", "Truck", route, "FASTag", visit_type="TollOnly")
    assert info["slot_id"] is None and info["toll_amount"] == core.toll_amount(510, 1.5) == 765.0
    k1 = core.dashboard_kpis()
    assert k1["occupied"] == k0["occupied"] and k1["inside"] == k0["inside"] and k1["pass_today"] == 1
    assert k1["toll_today"] == k0["toll_today"] + 765.0
    assert core.active_record("GJ01ZZ4455") is None and core.preview_exit("GJ01ZZ4455") is None
    expect_error(core.process_exit, "GJ01ZZ4455", "UPI", text="no active")
    assert core.query("SELECT COUNT(*) n FROM parking_transactions").n[0] == 0
    receipt = core.get_toll_receipt(info["record_id"])
    assert receipt["receipt_no"].startswith("TOL-") and "₹765.00" in core.toll_receipt_text(receipt)

    # The same vehicle can pass again later, and can also choose to park on another trip
    core.process_entry("GJ01ZZ4455", "Truck", route, "UPI", visit_type="TollOnly")
    parked = core.process_entry("GJ01ZZ4455", "Truck", route, "UPI", visit_type="Parking")
    assert parked["slot_id"] == "D-01"
    # ...but while parked inside it cannot also be at the toll gate
    expect_error(core.process_entry, "GJ01ZZ4455", "Truck", route, "UPI", visit_type="TollOnly", text="duplicate")
    assert core.process_exit("GJ01ZZ4455", "Cash")["toll_amount"] == 765.0

    # When heavy parking is full, trucks are refused for parking but may still pass through
    for i in range(8):
        core.process_entry(f"HR55T{1000 + i}", "Truck", route, "FASTag")
    expect_error(core.process_entry, "HR55T2000", "Truck", route, "FASTag", text="parking full")
    assert core.process_entry("HR55T2000", "Truck", route, "FASTag", visit_type="TollOnly")["slot_id"] is None
    expect_error(core.process_entry, "HR55T3000", "Truck", route, "FASTag", visit_type="Flying", text="toll only")

    # Pass-through traffic is excluded from parking occupancy/arrivals used by the ML model
    assert core.hourly_series()["arrivals"].sum() == 9  # 1 parked GJ01 visit + 8 trucks


def test_migration_from_old_schema():
    """A database created before toll-only trips existed is upgraded in place without losing rows."""
    core.DB_PATH = os.path.join(tempfile.mkdtemp(), "old.db")
    old = core.SCHEMA.replace(core.RECORDS_TABLE, core.RECORDS_TABLE.replace("slot_id TEXT REFERENCES", "slot_id TEXT NOT NULL REFERENCES")
                              .replace(", 'Passed'", "").split(",\n    visit_type")[0] + ")")
    import sqlite3
    conn = sqlite3.connect(core.DB_PATH)
    conn.executescript(old)
    conn.execute("INSERT INTO vehicles(reg_no, category, registered_at) VALUES ('DL01AB1234','Car','2026-01-01 10:00:00')")
    conn.execute("INSERT INTO parking_slots(slot_id, zone, slot_type, distance_m) VALUES ('B-01','B','Car',35)")
    conn.execute("INSERT INTO parking_records(vehicle_id, category, slot_id, entry_time, exit_time, status, entry_method) "
                 "VALUES (1,'Car','B-01','2026-01-01 10:00:00','2026-01-01 11:00:00','Exited','Manual')")
    conn.commit()
    conn.close()
    core.init_db(seed=False)
    rec = core.query("SELECT record_id, visit_type, status FROM parking_records").iloc[0]
    assert rec["record_id"] == 1 and rec["visit_type"] == "Parking" and rec["status"] == "Exited"
    route = int(core.get_routes().iloc[0]["route_id"])
    assert core.process_entry("DL01AB1234", "Car", route, "UPI", visit_type="TollOnly")["record_id"] == 2


def test_daily_maximum():
    fee = core.compute_parking_fee
    assert fee(5 * 60, 30, 10, 0, 300)["base_amount"] == 150.0  # below the cap -> normal hourly price
    assert fee(24 * 60, 30, 10, 0, 300)["base_amount"] == 300.0  # full day -> capped (not ₹720)
    assert fee(30 * 60, 30, 10, 0, 300)["base_amount"] == 480.0  # 1 day cap + 6 h hourly
    assert fee(46 * 60, 30, 10, 0, 300)["base_amount"] == 600.0  # 1 day + 22 h (capped again)
    assert fee(24 * 60, 30, 10, 0, 0)["base_amount"] == 720.0  # cap 0 = pure hourly
    assert fee(24 * 60, 30, 10, 18, 300)["amount"] == 354.0  # ₹300 + 18% GST

    # Full workflow: car parked 30 h is billed with the default ₹300/day cap
    fresh_db(seed=False)
    route = int(core.get_routes().iloc[0]["route_id"])
    core.process_entry("DL08CA3030", "Car", route, "FASTag", entry_time=datetime.now() - timedelta(hours=29, minutes=50))
    bill = core.process_exit("DL08CA3030", "UPI")
    assert bill["billable_hours"] == 30 and bill["base_amount"] == 480.0 and bill["parking_amount"] == 566.4
    assert "daily max applied" in core.parking_fee_label(bill) and "1 day" in core.receipt_text(bill)

    # Manager edits the cap; invalid caps are rejected
    core.update_rates([{"category": "Car", "toll_base": 95, "parking_hourly": 30, "daily_cap": 250}])
    assert core.get_rates()["Car"]["daily_cap"] == 250
    expect_error(core.update_rates, [{"category": "Car", "toll_base": 95, "parking_hourly": 30, "daily_cap": 20}],
                 text="less than one hour")

    # Old databases (without the daily_cap column) are upgraded on start-up
    with core.get_conn() as conn:
        conn.execute("ALTER TABLE rates DROP COLUMN daily_cap")
        conn.execute("ALTER TABLE parking_transactions DROP COLUMN daily_cap")
    core.init_db(seed=False)
    assert core.get_rates()["Car"]["daily_cap"] == 300 and core.get_receipt(bill["record_id"])["daily_cap"] == 0


def test_stay_prediction_smart_slots():
    # Empty history -> statistical fallback, never a crash
    fresh_db(seed=False)
    route = int(core.get_routes().iloc[0]["route_id"])
    model = core.train_stay_model()
    assert model["mode"] == "fallback" and core.predict_stay(model, "DL01AB1234", "Car")["minutes"] > 0

    # Smart slots: short stay -> nearest car slot, long stay -> farthest car slot; no prediction = old rule
    assert core.recommend_slot("Car")["slot_id"] == "B-01"
    assert core.recommend_slot("Car", expected_min=60)["slot_id"] == "B-01"
    assert core.recommend_slot("Car", expected_min=6 * 60)["slot_id"] == "C-16"
    info = core.process_entry("DL07LS7777", "Car", route, "UPI", expected_stay_min=8 * 60)
    assert info["slot_id"] == "C-16" and "long stay" in info["fit"]

    # Seeded history -> real ML model that beats the simple "typical stay for the type" guess
    fresh_db(seed=True)
    model = core.train_stay_model()
    assert model["mode"] == "ml" and model["mae"] < model["baseline_mae"]
    regular = model["vehicle_stats"]["count"].idxmax()
    assert "past visit" in core.predict_stay(model, regular, "Car")["basis"]

    # Overstay alert for a car parked 30 h when a few hours are expected
    route = int(core.get_routes().iloc[0]["route_id"])
    core.process_entry("PB65OS3000", "Car", route, "UPI", entry_time=datetime.now() - timedelta(hours=30))
    assert "PB65OS3000" in core.overstay_alerts(model)["reg_no"].tolist()


def test_anomaly_detection_and_insights():
    fresh_db(seed=False)
    assert core.detect_anomalies()["mode"] == "fallback"  # too little data -> no crash
    assert "No trips" in core.generate_insights()[0]

    fresh_db(seed=True)
    route = int(core.get_routes().iloc[0]["route_id"])
    # A bike parked for ~2.5 days is clearly abnormal
    core.process_entry("UP32AN0001", "Bike", route, "UPI", entry_time=datetime.now() - timedelta(minutes=3600))
    odd = core.process_exit("UP32AN0001", "UPI")
    res = core.detect_anomalies()
    flagged = res["rows"]
    assert res["mode"] == "ml" and odd["record_id"] in flagged["record_id"].tolist()
    assert "long stay" in flagged.set_index("record_id").at[odd["record_id"], "reason"]
    assert len(flagged) < 0.05 * res["n"]  # only a small share is flagged

    insights = core.generate_insights()
    assert len(insights) >= 5 and any("Revenue" in s for s in insights) and all("₹" in insights[0] for _ in [0])


def test_owner_sms_notifications():
    fresh_db(seed=False)
    route = int(core.get_routes().iloc[0]["route_id"])
    # Mobile validation: +91 / 0 prefixes and spaces accepted, invalid numbers rejected, empty = no SMS
    assert core.normalize_mobile("+91 98765-43210") == core.normalize_mobile("09876543210") == "9876543210"
    assert core.normalize_mobile("") is None
    # Formatting must tolerate missing values (pandas gives NaN when only some vehicles have a number)
    assert core.fmt_mobile("9876543210") == "+91 98765 43210"
    assert core.fmt_mobile(float("nan")) == core.fmt_mobile(None) == core.fmt_mobile("") == ""
    for bad in ["12345", "5876543210", "98765 4321"]:
        expect_error(core.normalize_mobile, bad, text="mobile")
    expect_error(core.process_entry, "DL05CK2026", "Car", route, "UPI", owner_mobile="12345", text="mobile")
    assert core.find_vehicle("DL05CK2026") is None  # nothing written for a rejected entry

    # New vehicle with a mobile: registration SMS + toll SMS with the slot
    info = core.process_entry("DL05CK2026", "Car", route, "FASTag", owner_mobile="98765 43210",
                              entry_time=datetime.now() - timedelta(minutes=150))
    assert info["sms_to"] == "9876543210" and len(info["sms"]) == 2
    assert "registered" in info["sms"][0] and "Rs.95.00" in info["sms"][1] and info["slot_id"] in info["sms"][1]
    # Exit: receipt SMS with the full combined bill
    bill = core.process_exit("DL05CK2026", "UPI")
    assert bill["sms_to"] == "9876543210"
    for part in ["DL05CK2026 exited", "Paid Rs.106.20 (UPI)", "Total Rs.201.20", "2h 30m", bill["receipt_no"]]:
        assert part in bill["sms"], part
    # Returning vehicle: messaged automatically without retyping the number; toll-only says so
    again = core.process_entry("DL05CK2026", "Car", route, "Cash", visit_type="TollOnly")
    assert again["sms_to"] == "9876543210" and len(again["sms"]) == 1 and "Toll-only" in again["sms"][0]
    # Changing the number sends a confirmation to the new number
    core.process_entry("DL05CK2026", "Car", route, "UPI", owner_mobile="9123456789", visit_type="TollOnly")
    assert core.find_vehicle("DL05CK2026")["owner_mobile"] == "9123456789"
    kinds = core.get_notifications()["kind"].tolist()
    assert kinds.count("TOLL_PAID") == 3 and "PARKING_PAID" in kinds and "MOBILE_UPDATED" in kinds
    every = core.get_notifications()["message"]
    assert every.str.len().max() <= core.SMS_MAX_CHARS and not every.str.contains("₹").any()  # one plain SMS each
    outbox = core.get_notifications("9876543210")
    assert outbox.loc[outbox["kind"] == "PARKING_PAID", "receipt_no"].iloc[0] == bill["receipt_no"]

    # No mobile -> no SMS, but the workflow is unchanged
    plain = core.process_entry("MH12XY9876", "Car", route, "UPI")
    assert plain["sms_to"] is None and plain["sms"] == [] and core.process_exit("MH12XY9876", "UPI")["sms"] is None

    # Number given only at the exit gate: exit SMS goes there and the number is saved for next time
    core.process_entry("KA05MN4321", "Bike", route, "UPI")
    expect_error(core.process_exit, "KA05MN4321", "UPI", owner_mobile="12345", text="mobile")
    assert core.active_record("KA05MN4321") is not None  # invalid number -> exit refused, nothing changed
    late = core.process_exit("KA05MN4321", "UPI", owner_mobile="+91 70123 45678")
    assert late["sms_to"] == "7012345678" and "KA05MN4321 exited" in late["sms"]
    assert core.find_vehicle("KA05MN4321")["owner_mobile"] == "7012345678"

    # Reset clears the outbox (it references vehicles)
    core.reset_simulation(with_sample=False)
    assert core.get_notifications().empty


def test_real_sms_gateway_with_fake_phone():
    """Real-SMS delivery against a fake Android gateway on localhost (no real SMS is sent by this test)."""
    import base64
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    received = []

    class FakePhone(BaseHTTPRequestHandler):
        def _ok_auth(self):
            return self.headers.get("Authorization") == "Basic " + base64.b64encode(b"sms:secret").decode()

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if not self._ok_auth():
                self.send_response(401); self.end_headers(); return  # noqa: E702
            received.append((self.path, body))
            self.send_response(202); self.send_header("Content-Type", "application/json"); self.end_headers()  # noqa: E702
            self.wfile.write(b'{"id": "m1", "state": "Pending"}')

        def do_GET(self):
            if not self._ok_auth():
                self.send_response(401); self.end_headers(); return  # noqa: E702
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()  # noqa: E702
            if self.path.startswith("/messages/"):  # final state of a queued message, like the real app reports
                self.wfile.write(json.dumps(phone_result).encode())

        def log_message(self, *args):
            pass

    phone_result = {"id": "m1", "state": "Sent", "recipients": [{"state": "Sent"}]}
    server = HTTPServer(("127.0.0.1", 0), FakePhone)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    try:
        fresh_db(seed=True)
        route = int(core.get_routes().iloc[0]["route_id"])
        # Off by default: messages stay in the outbox only
        assert core.process_entry("DL05CK2026", "Car", route, "UPI", owner_mobile="9876543210")["sms_delivery"] == []
        assert received == [] and core.get_notifications()["status"].eq("Simulated").all()

        expect_error(core.save_sms_gateway, True, "", "", "", text="fill in")
        core.save_sms_gateway(True, url, "sms", "secret")
        assert core.check_sms_gateway()[0]

        # Real-time delivery on entry (registration + toll) in the gateway's documented format
        info = core.process_entry("MH14AB2025", "Car", route, "FASTag", owner_mobile="+91 91234 56789")
        assert [r["ok"] for r in info["sms_delivery"]] == [True, True] and len(received) == 2
        path, body = received[-1]
        assert path == "/messages" and body["phoneNumbers"] == ["+919123456789"]
        assert info["sms_delivery"][0]["detail"] == "sent by phone (Sent)"  # real final state, not just "queued"
        assert body["textMessage"]["text"].startswith("SmartPark & Toll: Toll Rs.")
        # The traffic simulator never texts its random numbers
        core.simulate_traffic(arrivals=8, exits=0)  # no random exits: they could pick the test's own car
        assert len(received) == 2
        # Exit receipt is delivered too, and the outbox records the status
        bill = core.process_exit("MH14AB2025", "UPI")
        assert bill["sms_delivery"][0]["ok"] and " exited " in received[-1][1]["textMessage"]["text"]
        sent = core.get_notifications("9123456789")
        assert sent["status"].eq("Sent to phone").all() and len(sent) == 3
        assert core.send_test_sms("9123456789")[0] and len(received) == 4

        # The phone accepts the message but Android blocks it (no SMS permission): shown as Failed with a fix
        phone_result.update(state="Failed", recipients=[{"state": "Failed", "error": "sendSMS: Sending SMS message: "
                                                         "uid 10322 does not have android.permission.SEND_SMS."}])
        ok, detail = core.send_test_sms("9123456789")
        assert not ok and "no permission to send SMS" in detail and "Allow" in detail
        blocked = core.process_entry("UP16CD4321", "Car", route, "UPI", owner_mobile="9988776655")
        assert blocked["slot_id"] and not any(r["ok"] for r in blocked["sms_delivery"])
        assert core.get_notifications("9988776655")["status"].eq("Failed").all()
        phone_result.update(state="Sent", recipients=[{"state": "Sent"}])

        # Wrong password or phone switched off: reported, but entry/exit still complete
        core.save_sms_gateway(True, url, "sms", "wrong")
        assert core.gateway_status()[0] == "login"
        bad = core.process_entry("KA05MN4321", "Bike", route, "UPI", owner_mobile="7012345678")
        assert bad["slot_id"] and not bad["sms_delivery"][0]["ok"] and "password" in bad["sms_delivery"][0]["detail"]
        core.save_sms_gateway(True, "http://127.0.0.1:9", "sms", "secret")  # nothing listens on port 9
        gone = core.process_exit("KA05MN4321", "UPI")
        assert gone["receipt_no"] and not gone["sms_delivery"][0]["ok"]
        assert "not reachable" in gone["sms_delivery"][0]["detail"]
        assert core.get_notifications("7012345678")["status"].eq("Failed").all()
    finally:
        server.shutdown()


def test_simple_send_sms_gateway():
    """Simple gateway apps: POST /send-sms {"phone", "message"}, no login (fake phone on localhost, no real SMS)."""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    received = []

    class SimplePhone(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
            if self.path != "/send-sms":
                self.send_response(404); self.end_headers(); self.wfile.write(b"Route not found"); return  # noqa: E702
            if not body.get("phone") or not body.get("message"):
                self.send_response(400); self.send_header("Content-Type", "application/json"); self.end_headers()  # noqa: E702
                self.wfile.write(b'{"success":false,"error":"Missing phone or message field"}'); return  # noqa: E702
            received.append(body)
            ok = body["phone"] != "+916000000000"  # simulate the phone refusing one number
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()  # noqa: E702
            self.wfile.write(b'{"success":true}' if ok else b'{"success":false,"error":"SIM has no balance"}')

        def do_GET(self):
            self.send_response(200 if self.path == "/health" else 404); self.end_headers(); self.wfile.write(b"OK")  # noqa: E702

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), SimplePhone)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_port
    try:
        fresh_db(seed=False)
        route = int(core.get_routes().iloc[0]["route_id"])
        # Typo with a dot before the port and the /send-sms path is cleaned up; type detected from the path
        assert core.normalize_gateway_url("192.168.1.36.8080/send-sms") == ("http://192.168.1.36:8080", "/send-sms")
        cfg = core.save_sms_gateway(True, f"http://127.0.0.1.{port}/send-sms", "", "")
        assert cfg["url"] == f"http://127.0.0.1:{port}" and cfg["api"] == "send-sms" and cfg["username"] == ""
        # Without a path the type is detected by an empty request (nothing is sent)
        assert core.save_sms_gateway(True, f"127.0.0.1:{port}", "", "")["api"] == "send-sms" and received == []
        assert core.check_sms_gateway()[0]

        info = core.process_entry("DL05CK2026", "Car", route, "UPI", owner_mobile="98765 43210")
        assert all(r["ok"] for r in info["sms_delivery"]) and len(received) == 2
        assert received[-1]["phone"] == "+919876543210" and received[-1]["message"].startswith("SmartPark & Toll: Toll")
        assert core.process_exit("DL05CK2026", "UPI")["sms_delivery"][0]["ok"]
        assert " exited " in received[-1]["message"]
        # The phone's own error text ({"success": false}) is shown and stored
        ok, detail = core.send_test_sms("+91 60000 00000")
        assert not ok and "SIM has no balance" in detail
        # Live status indicator: ready / off / unreachable (never sends an SMS)
        sent_before = len(received)
        assert core.gateway_status()[0] == "ready"
        core.save_sms_gateway(False, f"http://127.0.0.1:{port}", "", "")
        assert core.gateway_status()[0] == "off"
        core.save_sms_gateway(True, "http://127.0.0.1:9", "", "", api="send-sms")  # nothing listens on port 9
        state, detail = core.gateway_status()
        assert state == "unreachable" and "start its server" in detail and len(received) == sent_before
    finally:
        server.shutdown()


def test_cloud_relay_pin_and_daily_limit():
    """Online deployment: SMS Gateway's cloud relay, settings from 'Secrets', SMS PIN and daily limit
    (fake relay on localhost - no real SMS)."""
    import base64
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    received = []
    auth = "Basic " + base64.b64encode(b"cloud-user:cloud-pass").decode()

    class FakeRelay(BaseHTTPRequestHandler):
        def _reply(self, code, obj=None):
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.end_headers()  # noqa: E702
            if obj is not None:
                self.wfile.write(json.dumps(obj).encode())

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.headers.get("Authorization") != auth:
                return self._reply(401, {"message": "unauthorized"})
            received.append((self.path, body))
            self._reply(202, {"id": f"c{len(received)}", "state": "Pending"})

        def do_GET(self):
            if self.headers.get("Authorization") != auth:
                return self._reply(401, {"message": "unauthorized"})
            if self.path.endswith("/devices"):
                return self._reply(200, devices)
            if "/messages/" in self.path:
                return self._reply(200, {"state": "Sent", "recipients": [{"state": "Sent"}]})
            self._reply(404, {"message": "not found"})

        def log_message(self, *args):
            pass

    devices = [{"id": "phone-1", "name": "Android"}]
    server = HTTPServer(("127.0.0.1", 0), FakeRelay)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    relay = f"http://127.0.0.1:{server.server_port}/3rdparty/v1"
    try:
        fresh_db(seed=False)
        route = int(core.get_routes().iloc[0]["route_id"])
        # Settings as they come from Streamlit Secrets ([sms_gateway] table), read-only in the app
        core.use_gateway_settings({"enabled": True, "mode": "cloud", "url": relay, "username": "cloud-user",
                                   "password": "cloud-pass", "daily_limit": 3, "pin": "4321"})
        cfg = core.load_sms_gateway()
        assert cfg["api"] == "cloud" and core.gateway_settings_from_secrets()
        expect_error(core.save_sms_gateway, True, "", "u", "p", text="Secrets")
        assert core.gateway_status()[0] == "ready" and core.check_sms_gateway()[0]

        # No PIN: entry still completes, but no real SMS leaves (protects the SIM on a public link)
        locked = core.process_entry("DL05CK2026", "Car", route, "UPI", owner_mobile="9876543210")
        assert locked["slot_id"] and not any(r["ok"] for r in locked["sms_delivery"]) and received == []
        assert "SMS PIN" in locked["sms_delivery"][0]["detail"]
        assert core.get_notifications("9876543210")["status"].eq("Not sent").all()
        assert not core.send_test_sms("9876543210", pin="0000")[0] and received == []

        # With the PIN: delivered through the relay in SMS Gateway's format, final state followed
        core.process_exit("DL05CK2026", "UPI")
        ok_entry = core.process_entry("MH14AB2025", "Car", route, "UPI", owner_mobile="9123456789", sms_pin="4321")
        assert all(r["ok"] for r in ok_entry["sms_delivery"]) and len(received) == 2
        path, body = received[-1]
        assert path == "/3rdparty/v1/messages" and body["phoneNumbers"] == ["+919123456789"]
        assert ok_entry["sms_delivery"][-1]["detail"] == "sent by phone (Sent)"

        # Daily limit (3): the 3rd real SMS goes out, the 4th is held back
        assert core.process_exit("MH14AB2025", "UPI", sms_pin="4321")["sms_delivery"][0]["ok"]
        assert core.sms_sent_today() == 3 and len(received) == 3
        over = core.send_test_sms("9123456789", pin="4321")
        assert not over[0] and "daily limit" in over[1] and len(received) == 3

        # Phone not linked to the cloud account -> shown as not ready
        devices.clear()
        assert core.gateway_status()[0] == "unreachable"
    finally:
        core.use_gateway_settings(None)  # back to the laptop's own settings file
        server.shutdown()
    assert not core.gateway_settings_from_secrets()


def test_plate_text_parsing():
    assert not core.validate_reg("AB1234")[0]  # not a state code
    assert core._find_plate("INDDL01AB1234") == ("DL01AB1234", False)  # stray IND strip text ignored
    assert core._find_plate("DLO1AB1Z34") == ("DL01AB1234", True)  # O->0, Z->2 by position
    assert core._find_plate("22BH1234AA") == ("22BH1234AA", False)
    assert core._find_plate("HELLOWORLD") == (None, False)
    # A full plate with one misread last character beats a truncated-but-valid one ...
    assert core._find_plate("KA05MN432I") == ("KA05MN4321", True)
    # ... but a 'correction' that would change already-readable characters is rejected ('DD' is a real state code)
    assert core._find_plate("INDDL01AB1234") == ("DL01AB1234", False)


def test_tesseract_light_ocr_logic():
    """Online OCR path (Tesseract) with a simulated pytesseract: reading order, 'IND' strip, look-alike fix."""
    import types
    pages = []  # each call returns the next fake Tesseract page; words are (text, conf, block, line, top, left)

    def image_to_data(image, config="", output_type=None):
        words = pages.pop(0) if pages else []
        keys = ["text", "conf", "block_num", "par_num", "line_num", "top", "left"]
        out = {k: [] for k in keys}
        for text, conf, block, line, top, left in words:
            for k, v in zip(keys, [text, conf, block, 1, line, top, left]):
                out[k].append(v)
        return out

    fake = types.SimpleNamespace(image_to_data=image_to_data, Output=types.SimpleNamespace(DICT="dict"),
                                 get_tesseract_version=lambda: "5.3")
    saved_module, saved_engine = sys.modules.get("pytesseract"), core._OCR_ENGINE
    sys.modules["pytesseract"], core._OCR_ENGINE = fake, "tesseract"
    folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sample_plates")
    image = open(os.path.join(folder, "4_twoline_KA05MN4321.png"), "rb").read()
    try:
        assert core.ocr_status()[0] and "Tesseract" in core.ocr_status()[1]
        # Two-line plate given out of order, with the IND strip and 'I' read instead of '1'
        pages.append([("MN432I", 91, 1, 2, 120, 90), ("KA05", 95, 1, 1, 40, 100), ("IND", 60, 1, 1, 50, 10)])
        res = core.read_plate(image)
        assert res["engine"] == "tesseract" and res["plate"] == "KA05MN4321" and res["valid"] and res["corrected"]
        assert "IND" not in res["raw"] and res["raw"][0] == "KA05"
        # A clean read on a later attempt wins and stops further attempts early
        pages.extend([[("K4O5", 40, 1, 1, 40, 100)], [("KA05", 97, 1, 1, 40, 100), ("MN4321", 96, 1, 2, 120, 90)]])
        res = core.read_plate(image)
        assert res["plate"] == "KA05MN4321" and not res["corrected"] and abs(res["confidence"] - 0.965) < 1e-9
        assert pages == []  # stopped as soon as the clean result was found
        expect_error(core.read_plate, b"not an image", text="decode")
    finally:
        core._OCR_ENGINE = saved_engine
        if saved_module is None:
            sys.modules.pop("pytesseract", None)
        else:
            sys.modules["pytesseract"] = saved_module


def test_ocr_on_sample_plates():
    """Runs only when EasyOCR + OpenCV are installed (OCR is optional)."""
    if not core.ocr_status()[0]:
        print("SKIP test_ocr_on_sample_plates (EasyOCR not installed)")
        return
    folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sample_plates")
    for name in sorted(os.listdir(folder)):
        expected = os.path.splitext(name)[0].rsplit("_", 1)[1]
        with open(os.path.join(folder, name), "rb") as fh:
            result = core.read_plate(fh.read())
        assert result["plate"] == expected and result["valid"], (name, result)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"PASS {name}")
    print("All workflow tests passed.")
