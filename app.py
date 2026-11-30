"""AI-Powered Smart Parking and Toll Management System - Streamlit UI (Simulation Mode).

Run:  streamlit run app.py
"""
import importlib
import os
import random
import time
from datetime import datetime, timedelta

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

import core

# Streamlit re-runs this script on every interaction but keeps imported modules in memory. If core.py is
# edited while the server is running, reload it (and re-run its DB migrations) so app.py and core.py never
# get out of step - otherwise new UI code can ask for things the old core does not have (e.g. KeyError).
if getattr(core, "_SOURCE_MTIME", None) != os.path.getmtime(core.__file__):
    core = importlib.reload(core)
    core.init_db(seed=False)
    st.cache_resource.clear()  # models trained by the old code must be retrained with the new code
    st.cache_data.clear()
inr = core.inr

st.set_page_config(page_title="Smart Parking & Toll | AI", page_icon="🅿️", layout="wide")

CSS = """
<style>
.block-container {padding-top: 1.6rem; padding-bottom: 2rem;}
.app-header {display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px;
  padding:14px 20px; border-radius:16px; margin-bottom:18px;
  background:linear-gradient(120deg,#0f172a 0%,#1e3a8a 55%,#0e7490 100%); color:#fff;}
.app-header h1 {font-size:1.45rem; margin:0; font-weight:700; color:#fff;}
.app-header p {margin:2px 0 0; opacity:.8; font-size:.88rem;}
.sim-badge {background:linear-gradient(90deg,#f59e0b,#ef4444); color:#fff; padding:5px 12px; border-radius:999px;
  font-weight:700; font-size:.72rem; letter-spacing:.08em;}
.kpi {border:1px solid rgba(128,128,128,.22); border-left:5px solid var(--accent); border-radius:14px;
  padding:12px 16px; background:rgba(128,128,128,.06); min-height:96px;}
.kpi .label {font-size:.72rem; text-transform:uppercase; letter-spacing:.07em; opacity:.72;}
.kpi .value {font-size:clamp(1.05rem, 1.6vw, 1.6rem); font-weight:700; line-height:1.25; margin-top:3px; white-space:nowrap;}
.kpi .sub {font-size:.76rem; opacity:.65;}
.section-title {font-size:1.02rem; font-weight:700; margin:.6rem 0 .3rem;}
.slot-grid {display:grid; grid-template-columns:repeat(auto-fill,minmax(96px,1fr)); gap:8px; margin-bottom:14px;}
.slot {border-radius:10px; padding:8px 6px; color:#fff; text-align:center; font-size:.74rem; min-height:66px;
  box-shadow:0 1px 3px rgba(0,0,0,.18);}
.slot b {font-size:.86rem; display:block;}
.slot.free {background:linear-gradient(160deg,#16a34a,#15803d);}
.slot.busy {background:linear-gradient(160deg,#dc2626,#991b1b);}
.slot .reg {font-family:Consolas,monospace; font-weight:600; font-size:.78rem;}
.gate {border-radius:14px; padding:16px; text-align:center; font-weight:700; color:#fff; font-size:1.05rem;}
.gate.open {background:linear-gradient(120deg,#16a34a,#0d9488);}
.gate.closed {background:linear-gradient(120deg,#b91c1c,#7f1d1d);}
.pill {display:inline-block; padding:2px 10px; border-radius:999px; font-size:.72rem; font-weight:700; color:#fff;}
.pill.ml {background:#7c3aed;} .pill.rule {background:#0891b2;} .pill.fb {background:#d97706;}
.bill {border:1px solid rgba(128,128,128,.3); border-radius:14px; padding:16px 20px; background:rgba(128,128,128,.05);}
.bill table {width:100%; border-collapse:collapse;} .bill td {padding:5px 2px; border-bottom:1px dashed rgba(128,128,128,.3);}
.bill td:last-child {text-align:right; font-weight:600;}
.bill .total td {font-size:1.15rem; font-weight:800; border-bottom:none; border-top:2px solid rgba(128,128,128,.6);}
section[data-testid="stSidebar"] .stRadio label {padding:3px 0;}
</style>
"""
st.markdown(CSS, unsafe_allow_html=True)

# Streamlit's searchable dropdowns stay open when the field is tapped again. This makes them toggle:
# tap to open, tap the field again to close, tap again to reopen. Picking an option works as before.
DROPDOWN_TOGGLE_JS = """
<script>
(() => {
  if (window.__sptmsDropdownToggle) return;  // install once per browser tab
  window.__sptmsDropdownToggle = true;
  let closingInput = null, timer = null;
  const close = () => {
    clearTimeout(timer);
    const input = closingInput;
    closingInput = null;
    if (!input) return;
    // Close the menu the same way a tap outside it does, then drop focus so the next tap reopens it.
    ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'].forEach((t) =>
      document.body.dispatchEvent(new MouseEvent(t, { bubbles: true, cancelable: true, view: window })));
    input.blur();
  };
  const onPress = (e) => {
    if (!e.isTrusted) return;  // ignore the synthetic events dispatched by close()
    const select = e.target.closest && e.target.closest('[data-baseweb="select"]');
    if (e.type === 'pointerdown') {
      const input = select && select.querySelector('input');
      closingInput = input && input.getAttribute('aria-expanded') === 'true' ? input : null;
      if (closingInput) timer = setTimeout(close, 500);  // fallback if the browser sends no click
    }
    if (!closingInput || !select) return;
    // Swallow the whole tap (down, up, click) so the dropdown does not reopen itself.
    e.preventDefault();
    e.stopPropagation();
    if (e.type === 'click') close();
  };
  ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'touchend', 'click'].forEach((t) =>
    document.addEventListener(t, onPress, { capture: true, passive: false }));
})();
</script>
"""
st.html(DROPDOWN_TOGGLE_JS, unsafe_allow_javascript=True)

COLORS = {"Bike": "#0891b2", "Car": "#2563eb", "Bus": "#d97706", "Truck": "#dc2626"}
MONEY = st.column_config.NumberColumn(format="₹%.2f")


@st.cache_resource(show_spinner="Initialising database and sample data...")
def boot():
    core.init_db()
    return True


boot()


def load_sms_secrets():
    """Online (Streamlit Cloud): SMS settings come from Settings → Secrets ([sms_gateway] table).
    On a laptop there is no secrets file, so the settings saved in the Admin Panel are used instead."""
    try:
        conf = st.secrets.get("sms_gateway")
    except Exception:  # StreamlitSecretNotFoundError: no secrets.toml - the normal case on a laptop
        conf = None
    core.use_gateway_settings(dict(conf) if conf else None)


load_sms_secrets()


# --------------------------------------------------------------------------- UI helpers
def header(title, subtitle):
    st.markdown(f"<div class='app-header'><div><h1>{title}</h1><p>{subtitle}</p></div>"
                f"<span class='sim-badge'>● SIMULATION MODE</span></div>", unsafe_allow_html=True)


def kpis(items):
    cols = st.columns(len(items))
    for col, (label, value, sub, color) in zip(cols, items):
        col.markdown(f"<div class='kpi' style='--accent:{color}'><div class='label'>{label}</div>"
                     f"<div class='value'>{value}</div><div class='sub'>{sub}</div></div>", unsafe_allow_html=True)


def section(text):
    st.markdown(f"<div class='section-title'>{text}</div>", unsafe_allow_html=True)


def chart(fig, height=330):
    fig.update_layout(height=height, margin=dict(l=10, r=10, t=40, b=10), legend_title_text="")
    st.plotly_chart(fig, width="stretch")


def search_table(df, key, money_cols=(), height=360, placeholder="Search..."):
    """Dataframe with a free-text filter across all columns."""
    term = st.text_input("Search", key=f"search_{key}", placeholder=placeholder, label_visibility="collapsed")
    if term:
        mask = df.astype(str).apply(lambda c: c.str.contains(term, case=False, regex=False)).any(axis=1)
        df = df[mask]
    st.caption(f"{len(df):,} record(s)")
    st.dataframe(df, width="stretch", hide_index=True, height=height,
                 column_config={c: MONEY for c in money_cols})
    return df


def csv_button(df, label, filename, key):
    st.download_button(label, df.to_csv(index=False).encode("utf-8-sig"), filename, "text/csv", key=key)


def run_action(fn, *args, success=None, **kwargs):
    """Run a DB action and show a friendly error instead of a traceback.
    Returns the result (True if the action returns nothing) or None on failure."""
    try:
        result = fn(*args, **kwargs)
        if success:
            st.session_state["flash"] = ("ok", success)
        return True if result is None else result
    except ValueError as exc:
        st.error(f"⚠️ {exc}")
    except Exception as exc:  # unexpected - keep the app alive and show the reason
        st.error(f"Unexpected error: {exc.__class__.__name__}: {exc}")
    return None


def show_flash():
    msg = st.session_state.pop("flash", None)
    if msg:
        (st.success if msg[0] == "ok" else st.warning)(msg[1])


def sms_phone(mobile, messages, height=None):
    """Phone-style view of the simulated SMS a vehicle owner receives (native Streamlit elements only)."""
    with st.container(border=True, width=440):
        st.markdown(f"**:material/smartphone: {core.fmt_mobile(mobile)}**")
        st.caption("Also sent as a real SMS through your Android phone" if core.load_sms_gateway()["enabled"]
                   else "Simulated SMS · real SMS is off (Admin Panel → SMS outbox to switch it on)")
        with (st.container(height=height) if height else st.container()):
            for when, text in messages:
                with st.chat_message("SPT", avatar=":material/sms:"):
                    st.markdown(text)
                    st.caption(when)


@st.cache_data(ttl=30, show_spinner=False)
def sms_status(config_key):
    """Phone gateway status, re-checked at most every 30 s (or when the settings change)."""
    return core.gateway_status()


def current_sms_status():
    cfg = core.load_sms_gateway()
    return sms_status((cfg["enabled"], cfg["url"], cfg["api"], cfg["username"]))


SMS_BADGES = {"ready": ("Real SMS: ready", "green", ":material/send_to_mobile:"),
              "unreachable": ("Real SMS: phone not reachable", "red", ":material/mobile_off:"),
              "login": ("Real SMS: wrong login", "orange", ":material/lock:"),
              "off": ("Real SMS: off (simulated)", "gray", ":material/sms:")}


def sms_badge():
    """Live indicator of whether a real SMS would go out right now. Hover for details."""
    state, detail = current_sms_status()
    label, color, icon = SMS_BADGES[state]
    st.badge(label, icon=icon, color=color, help=detail)
    return state, detail


def delivery_note(results):
    """Show what happened to the real SMS (if the phone gateway is on)."""
    if not results:
        return
    sent = [r for r in results if r["ok"]]
    failed = [r for r in results if not r["ok"]]
    if failed:
        sms_status.clear()  # the phone just failed: refresh the badge instead of showing a stale "ready"
    if sent:
        st.success(f"{len(sent)} real SMS handed to your phone for sending.", icon=":material/send_to_mobile:")
    for r in failed:
        if r["detail"].startswith(("SMS PIN", "daily limit")):  # blocked on purpose, not an error
            st.info(f"Real SMS not sent: {r['detail']}. The message is kept in the outbox.", icon=":material/lock:")
        else:
            st.warning(f"Real SMS failed: {r['detail']}. The message is kept in the outbox.",
                       icon=":material/sms_failed:")


SECRETS_TEMPLATE = '''[sms_gateway]
enabled = true
mode = "cloud"              # SMS Gateway for Android > Cloud Server
username = "CLOUD-USERNAME" # from the app's Cloud Server card
password = "CLOUD-PASSWORD"
daily_limit = 30            # max real SMS per day (0 = no limit)
pin = "choose-a-pin"        # needed before a real SMS is sent ("" = no PIN)'''


def ui_sms_gateway():
    cfg = core.load_sms_gateway()
    from_secrets = core.gateway_settings_from_secrets()
    title = ("📲 Real SMS through your Android phone: **ON**" if cfg["enabled"]
             else "📲 Real SMS through your Android phone (optional, currently off)")
    with st.expander(title, expanded=not cfg["enabled"]):
        state, detail = sms_badge()
        st.caption(detail)
        limit = int(cfg.get("daily_limit") or 0)
        st.caption(f"Real SMS sent today: {core.sms_sent_today()} / {limit if limit else 'no limit'}"
                   + (" · SMS PIN required" if cfg.get("pin") else ""))
        if from_secrets:
            st.info("These SMS settings come from **Streamlit Secrets** (online deployment), so they cannot be "
                    "changed here. Edit them in your Streamlit Cloud app: **Settings → Secrets**.",
                    icon=":material/key:")
        else:
            st.markdown(
                "**Same Wi-Fi (local):**\n"
                "1. On an **Android phone (5.0+) with a SIM**, run **SMS Gateway for Android** (sms-gate.app) or any "
                "simple gateway app with **POST /send-sms** - and allow it to send SMS.\n"
                "2. In the app: **Home → Local Server on → Start Service**. Keep this laptop on the **same Wi-Fi** "
                "(or the phone's hotspot).\n"
                "3. Type the phone's **address**, e.g. `http://192.168.1.36:8080`. The app type is detected "
                "automatically.\n\n"
                "**Cloud relay (anywhere, e.g. the online version):** in SMS Gateway for Android switch on **Cloud "
                "Server** instead, choose **Cloud relay** below and use the **Cloud Server** username and password. "
                "The phone needs mobile data or Wi-Fi; the laptop can be on any network.\n\n"
                "Then switch on **Send real SMS**, save, click **Check connection** and **Send test SMS**.")
        st.caption("Each message is a normal SMS from your SIM, so your SMS plan applies. Only real gate actions "
                   "(Vehicle Entry and Exit pages) send real SMS - the traffic simulator never does. If the phone "
                   "is off or unreachable, the entry/exit still completes and the message stays in the outbox. "
                   "For a public link, set a daily limit and an SMS PIN so strangers cannot use your SIM.")
        if not from_secrets:
            with st.form("sms_gateway_form"):
                enabled = st.toggle("Send real SMS", value=cfg["enabled"])
                modes = ["Same Wi-Fi (local)", "Cloud relay (anywhere)"]
                mode = st.segmented_control("Connection", modes,
                                            default=modes[1] if cfg["api"] == "cloud" else modes[0])
                url = st.text_input("Phone address (local) - leave empty for the cloud relay",
                                    value="" if cfg["api"] == "cloud" and cfg["url"] == core.CLOUD_URL else cfg["url"],
                                    placeholder="http://192.168.1.36:8080")
                c1, c2 = st.columns(2)
                username = c1.text_input("Username (SMS Gateway for Android)", value=cfg["username"])
                password = c2.text_input("Password (SMS Gateway for Android)", value=cfg["password"], type="password")
                c3, c4 = st.columns(2)
                daily_limit = c3.number_input("Daily limit of real SMS (0 = no limit)", 0, 1000, limit, step=5)
                pin = c4.text_input("SMS PIN (optional - asked before real SMS)", value=cfg.get("pin", ""),
                                    type="password")
                if st.form_submit_button("Save settings", type="primary"):
                    api = "cloud" if mode == modes[1] else None
                    saved = run_action(core.save_sms_gateway, enabled, url, username, password, api=api,
                                       daily_limit=daily_limit, pin=pin)
                    if isinstance(saved, dict):
                        st.session_state["flash"] = ("ok", f"SMS gateway saved: {saved['url']} · "
                                                           f"{core.GATEWAY_APIS[saved['api']]}")
                        sms_status.clear()
                        st.rerun()
        if cfg["url"]:
            st.caption(f"In use: `{cfg['url']}` · {core.GATEWAY_APIS.get(cfg['api'], '')}")
        c1, c2, c3 = st.columns([1, 1.3, 1], vertical_alignment="bottom")
        if c1.button("Check connection", width="stretch", key="sms_check"):
            sms_status.clear()
            ok, detail = core.check_sms_gateway()
            (st.success if ok else st.error)(detail)
        test_no = c2.text_input("Test number", placeholder="98765 43210", key="sms_test_no")
        if c3.button("Send test SMS", width="stretch", key="sms_test"):
            res = run_action(core.send_test_sms, test_no, pin=st.session_state.get("sms_pin"))
            if isinstance(res, tuple):
                ok, detail = res
                (st.success if ok else st.error)(("Test SMS " + detail) if ok else f"Test SMS not sent: {detail}")
        with st.popover("Streamlit Cloud: secrets template", icon=":material/key:"):
            st.caption("Paste into your Streamlit Cloud app: Settings → Secrets (never into GitHub).")
            st.code(SECRETS_TEMPLATE, language="toml")


def ui_sms_outbox():
    ui_sms_gateway()
    st.caption("Every message is stored here first - exactly what the vehicle owner receives. With the phone gateway "
               "on, it is also sent as a real SMS and its status is shown.")
    n = core.get_notifications(limit=1000)
    if n.empty:
        st.info("No messages yet. Enter the owner's mobile number on Vehicle Entry, or simulate traffic, to send "
                "payment SMS.")
        return
    left, right = st.columns([1, 1.35])
    with left:
        phones = n.drop_duplicates("mobile")
        options = {r.mobile: f"{core.fmt_mobile(r.mobile)} · {r.reg_no}" for r in phones.itertuples()}
        mobile = st.selectbox("Phone", list(options), format_func=options.get, key="sms_outbox_phone")
        mine = n[n["mobile"] == mobile].sort_values("notif_id")
        sms_phone(mobile, [(r.sent_at, r.message) for r in mine.itertuples()], height=460)
    with right:
        phones_n = n["mobile"].nunique()
        st.markdown(f"**{len(n):,} message{'s' if len(n) != 1 else ''} to {phones_n:,} "
                    f"phone{'s' if phones_n != 1 else ''}**")
        table = n.assign(mobile=n["mobile"].map(core.fmt_mobile)).drop(columns=["notif_id", "channel", "record_id"])
        shown = search_table(table, "admin_sms", height=460, placeholder="Search mobile, registration, receipt...")
        csv_button(shown, "⬇️ Download SMS log (CSV)", "sms_outbox.csv", "dl_sms")


def route_options():
    routes = core.get_routes()
    return {int(r.route_id): f"{r.name} ({r.distance_km:g} km, ×{r.toll_multiplier:g})" for r in routes.itertuples()}


# --------------------------------------------------------------------------- shared admin widgets
def ui_slot_manager():
    slots = core.get_slots()
    c1, c2 = st.columns(2)
    with c1, st.form("add_slots_form", clear_on_submit=True):
        st.markdown("**➕ Add parking slots**")
        zones = sorted(slots["zone"].unique().tolist())
        zone = st.text_input("Zone (existing or new letter)", value=zones[-1] if zones else "A", max_chars=2)
        slot_type = st.selectbox("Slot type", core.SLOT_TYPES, index=1)
        count = st.number_input("Number of slots", 1, 50, 2)
        if st.form_submit_button("Add slots", type="primary"):
            ids = run_action(core.add_slots, zone, slot_type, count)
            if ids:
                st.session_state["flash"] = ("ok", f"Added {len(ids)} slot(s): {', '.join(ids)}")
                st.rerun()
    with c2, st.form("remove_slots_form"):
        st.markdown("**➖ Remove parking slots**")
        free = slots.loc[slots["status"] == "Available", "slot_id"].tolist()
        chosen = st.multiselect("Available slots to remove", free, help="Occupied slots cannot be removed.")
        st.caption("Removed slots are retired (soft delete) so past visit records stay intact.")
        if st.form_submit_button("Remove selected"):
            if not chosen:
                st.warning("Select at least one slot.")
            else:
                removed = run_action(core.remove_slots, chosen)
                if removed:
                    st.session_state["flash"] = ("ok", f"Removed slot(s): {', '.join(removed)}")
                    st.rerun()


def ui_rate_config():
    rates = pd.DataFrame(core.get_rates().values())[["category", "toll_base", "parking_hourly", "daily_cap", "updated_at"]]
    st.markdown("**Vehicle category rates (₹)**")
    edited = st.data_editor(
        rates, hide_index=True, width="stretch", key="rate_editor", disabled=["category", "updated_at"],
        column_config={"category": "Category",
                       "toll_base": st.column_config.NumberColumn("Toll base rate (₹)", min_value=0, max_value=10000, step=5, format="₹%.2f"),
                       "parking_hourly": st.column_config.NumberColumn("Parking per hour (₹)", min_value=0, max_value=5000, step=5, format="₹%.2f"),
                       "daily_cap": st.column_config.NumberColumn("Parking daily max (₹)", min_value=0, max_value=50000, step=10, format="₹%.2f",
                                                                  help="Most a vehicle pays for parking per 24 h. 0 = no daily maximum."),
                       "updated_at": "Last updated"})
    st.caption("Daily max: each full 24 h costs at most this amount; leftover hours are charged hourly but never "
               "more than one more day's max. Set 0 for pure hourly billing.")
    if st.button("💾 Save rates", type="primary", key="save_rates"):
        if edited[["toll_base", "parking_hourly", "daily_cap"]].isna().any().any():
            st.error("All rates must have a value.")
        elif run_action(core.update_rates, edited.to_dict("records"), success="Rates saved"):
            st.rerun()

    st.markdown("**Toll routes** — toll = category base rate × route multiplier, rounded to nearest ₹5")
    routes = core.get_routes(active_only=False)
    routes["active"] = routes["active"].astype(bool)
    edited_routes = st.data_editor(
        routes, hide_index=True, width="stretch", num_rows="dynamic", key="route_editor", disabled=["route_id"],
        column_config={"route_id": "ID", "name": "Route name",
                       "distance_km": st.column_config.NumberColumn("Distance (km)", min_value=0.1, step=0.5),
                       "toll_multiplier": st.column_config.NumberColumn("Multiplier", min_value=0.1, max_value=10, step=0.05),
                       "active": st.column_config.CheckboxColumn("Active")})
    st.caption("Add a row for a new route. To retire a route untick Active (rows are not deleted, to preserve history).")
    if st.button("💾 Save routes", key="save_routes"):
        rows = [{k: (None if pd.isna(v) else v) for k, v in r.items()} for r in edited_routes.to_dict("records")]
        if run_action(core.save_routes, rows, success="Routes saved"):
            st.rerun()


def ui_parking_charges():
    s = core.get_settings()
    with st.form("parking_settings"):
        c1, c2 = st.columns(2)
        grace = c1.number_input("Free grace period (minutes)", 0, 120, int(s["grace_minutes"]))
        gst = c2.number_input("GST on parking (%)", 0.0, 28.0, float(s["parking_gst_percent"]), step=1.0)
        st.caption("Billing rule: free within grace period; otherwise every started hour is charged at the "
                   "category's hourly rate, limited by the category's daily maximum, plus GST. Hourly rates and "
                   "daily maximums are edited in the rate table (Toll rates & routes tab).")
        if st.form_submit_button("Save parking charges", type="primary"):
            if run_action(core.update_parking_settings, grace, gst, success="Parking charges saved"):
                st.rerun()


# --------------------------------------------------------------------------- pages
def page_dashboard():
    header("Smart Transportation Command Centre", "Integrated toll plaza + smart parking facility overview")
    show_flash()
    k = core.dashboard_kpis()
    avail = k["total_slots"] - k["occupied"]
    occ_pct = k["occupied"] / k["total_slots"] * 100 if k["total_slots"] else 0
    kpis([("Registered vehicles", f"{k['registered']:,}", "Unique plates in registry", "#6366f1"),
          ("Vehicles inside", k["inside"], f"{k['entries_today']} entries / {k['exits_today']} exits today", "#0ea5e9"),
          ("Total slots", k["total_slots"], "Active parking bays", "#64748b"),
          ("Occupied", k["occupied"], f"{occ_pct:.0f}% occupancy", "#dc2626")])
    st.write("")
    kpis([("Available", avail, "Free bays right now", "#16a34a"),
          ("Toll revenue today", inr(k["toll_today"]), f"Incl. {k['pass_today']} toll-only pass-through", "#f59e0b"),
          ("Parking revenue today", inr(k["parking_today"]), "Incl. GST, collected at exit", "#8b5cf6"),
          ("Total revenue today", inr(k["toll_today"] + k["parking_today"]), "Toll + parking", "#0d9488")])

    c1, c2 = st.columns([1.1, 1])
    with c1:
        slots = core.get_slots()
        zone = slots.groupby(["zone", "slot_type", "status"]).size().reset_index(name="slots")
        zone["zone_label"] = "Zone " + zone["zone"] + " (" + zone["slot_type"] + ")"
        fig = px.bar(zone, x="zone_label", y="slots", color="status", title="Live occupancy by zone",
                     color_discrete_map={"Available": "#16a34a", "Occupied": "#dc2626"}, labels={"zone_label": ""})
        chart(fig)
    with c2:
        since = (datetime.now() - timedelta(days=6)).strftime("%Y-%m-%d")
        rev = core.query(
            "SELECT d, SUM(toll) AS Toll, SUM(parking) AS Parking FROM ("
            " SELECT substr(paid_at,1,10) d, amount toll, 0 parking FROM toll_transactions WHERE substr(paid_at,1,10)>=?"
            " UNION ALL SELECT substr(created_at,1,10), 0, amount FROM parking_transactions WHERE substr(created_at,1,10)>=?"
            ") GROUP BY d ORDER BY d", (since, since))
        fig = px.bar(rev.melt("d", var_name="Stream", value_name="Revenue"), x="d", y="Revenue", color="Stream",
                     title="Revenue - last 7 days (₹)", labels={"d": ""},
                     color_discrete_map={"Toll": "#f59e0b", "Parking": "#8b5cf6"})
        fig.update_yaxes(tickprefix="₹")
        chart(fig)

    c3, c4 = st.columns([1.1, 1])
    with c3:
        today = datetime.now().strftime("%Y-%m-%d")
        hourly = core.query("SELECT CAST(substr(entry_time,12,2) AS INTEGER) hour, category, COUNT(*) n "
                            "FROM parking_records WHERE substr(entry_time,1,10)=? GROUP BY hour, category", (today,))
        fig = px.bar(hourly, x="hour", y="n", color="category", title="Today's arrivals by hour",
                     color_discrete_map=COLORS, labels={"n": "Vehicles", "hour": "Hour of day"})
        fig.update_xaxes(dtick=2, range=[-0.5, 23.5])
        chart(fig)
    with c4:
        mix = core.query("SELECT category, COUNT(*) n FROM parking_records WHERE status='Inside' GROUP BY category")
        fig = px.pie(mix, names="category", values="n", hole=0.55, title="Vehicles inside by category",
                     color="category", color_discrete_map=COLORS)
        chart(fig)

    c5, c6 = st.columns([1.4, 1])
    with c5:
        section("🧾 Recent transactions")
        recent = core.query(
            "SELECT * FROM (SELECT t.paid_at AS time, 'Toll' AS type, v.reg_no, t.category, t.amount, t.payment_mode, t.txn_ref "
            "FROM toll_transactions t JOIN vehicles v ON v.vehicle_id=t.vehicle_id "
            "UNION ALL SELECT p.paid_at, 'Parking', v.reg_no, r.category, p.parking_amount, p.payment_mode, p.txn_ref "
            "FROM payments p JOIN vehicles v ON v.vehicle_id=p.vehicle_id JOIN parking_records r ON r.record_id=p.record_id) "
            "ORDER BY time DESC LIMIT 12")
        st.dataframe(recent, width="stretch", hide_index=True, height=330, column_config={"amount": MONEY})
    with c6:
        section("📡 Live event feed (virtual gates, sensors, payments)")
        events = core.query("SELECT ts, source, message FROM event_log ORDER BY event_id DESC LIMIT 12")
        st.dataframe(events, width="stretch", hide_index=True, height=330)


def page_entry():
    header("Vehicle Entry & Toll Gate", "Entry → classification → toll → payment → gate → slot allocation or pass-through")
    show_flash()
    last = st.session_state.get("last_entry")
    if last:
        g1, g2 = st.columns([1, 2])
        g1.markdown(f"<div class='gate open'>🚦 TOLL GATE {last['gate_id']}<br>▲ BARRIER OPEN</div>", unsafe_allow_html=True)
        toll_line = (f"Toll **{inr(last['toll_amount'])}** paid via {last['payment_mode']} (ref `{last['txn_ref']}`) "
                     f"on {last['route_name']}  \n")
        if last["visit_type"] == "TollOnly":
            g2.success(f"**{last['reg_no']}** ({last['category']}) passed through at {last['entry_time']}  \n" + toll_line
                       + "➡️ **Toll only** - no parking slot used, no parking charge. Trip complete.")
            receipt = core.get_toll_receipt(last["record_id"])
            if receipt:
                d1, d2 = g2.columns(2)
                d1.download_button("⬇️ Toll receipt (TXT)", core.toll_receipt_text(receipt).encode("utf-8"),
                                   f"{receipt['receipt_no']}.txt", "text/plain", key="toll_txt_last", width="stretch")
                d2.download_button("⬇️ Toll receipt (HTML)", core.toll_receipt_html(receipt).encode("utf-8"),
                                   f"{receipt['receipt_no']}.html", "text/html", key="toll_html_last", width="stretch")
        else:
            g2.success(f"**{last['reg_no']}** ({last['category']}) admitted at {last['entry_time']}  \n" + toll_line
                       + f"Allocated slot **{last['slot_id']}** · Zone {last['zone']} · {last['distance_m']} m from gate · "
                         f"{last['fit']}")
        with g2:
            if last.get("sms"):
                st.markdown(f"**:material/sms: {len(last['sms'])} SMS sent to the owner**")
                sms_phone(last["sms_to"], [(last["entry_time"], text) for text in last["sms"]])
                delivery_note(last.get("sms_delivery"))
            else:
                st.caption("No mobile number on file for this vehicle - add one at entry to send SMS receipts.")
        if st.button("Clear and admit next vehicle"):
            st.session_state.pop("last_entry", None)
            st.rerun()
        st.divider()

    left, right = st.columns([1.15, 1])
    with left:
        section("1 · Vehicle identification")
        ocr_ok, ocr_msg = core.ocr_status()
        with st.expander("📷 Optional: number plate image (OCR)", expanded=False):
            img = st.file_uploader("Upload plate image", type=["jpg", "jpeg", "png"], key="plate_img")
            if ocr_ok:
                st.caption(f"OCR engine: {ocr_msg}")
            else:
                st.info(f"Plate scanning is not available here - {ocr_msg}  \nOn a laptop, `run.bat` step 4 "
                        "installs EasyOCR. Typing the number works everywhere.", icon=":material/info:")
            if img is not None:
                st.image(img, width=320)
                if ocr_ok and st.button("🔍 Read plate with OCR"):
                    with st.spinner("Reading the plate (the first scan can take longer while the OCR engine loads)..."):
                        res = run_action(core.read_plate, img.getvalue())
                    if res:
                        if res["plate"]:
                            st.session_state["entry_reg"] = res["plate"]
                            st.session_state["entry_method"] = "OCR"
                            note = (" - not a valid Indian plate, please correct it." if not res["valid"] else
                                    " - look-alike characters were auto-corrected, please verify." if res["corrected"] else
                                    " - please verify before admitting.")
                            st.session_state["flash"] = ("ok" if res["valid"] and not res["corrected"] else "warn",
                                                         f"OCR read **{res['plate']}** (confidence {res['confidence']:.0%}, "
                                                         f"raw text: {' '.join(res['raw'])}){note}")
                            st.rerun()
                        st.warning("No text found on the image. Please type the number manually.")
        reg_raw = st.text_input("Vehicle registration number", key="entry_reg", placeholder="e.g. DL01AB1234",
                                max_chars=15)
        reg_ok, reg_info = core.validate_reg(reg_raw) if reg_raw else (False, "")
        reg = reg_info if reg_ok else ""
        known = core.find_vehicle(reg) if reg_ok else None
        active = core.active_record(reg) if reg_ok else None
        if reg_raw and not reg_ok:
            st.error(reg_info)
        elif known:
            st.info(f"Registered vehicle · {known['category']} · first seen {known['registered_at']} · last seen {known['last_seen']}")
        elif reg_ok:
            st.caption("New vehicle - it will be added to the registry on entry.")
        known_mobile = core.fmt_mobile(known["owner_mobile"]) if known and known.get("owner_mobile") else ""
        mobile_raw = st.text_input("Owner mobile number (optional)", value=known_mobile, key=f"mobile_{reg or 'new'}",
                                   placeholder="e.g. 98765 43210",
                                   help="Payment confirmations and receipts are sent to this number by SMS "
                                        "(simulated - no real SMS is sent). Saved for the vehicle's next visits.")
        mobile_error = None
        try:
            core.normalize_mobile(mobile_raw)
        except ValueError as exc:
            mobile_error = str(exc)
            st.error(mobile_error)
        if mobile_raw and not mobile_error:
            sms_state, sms_detail = sms_badge()
            if sms_state in ("unreachable", "login"):
                st.caption(sms_detail)

        section("2 · Trip type, classification & route")
        visit_type = st.radio("Trip type", list(core.VISIT_TYPES), horizontal=True, format_func=lambda v: (
            "🅿️ Toll + Parking" if v == "Parking" else "➡️ Toll only - go straight (no parking)"),
            help="Toll only: pay toll and drive on. Toll + Parking: pay toll, get a slot, pay parking at exit.")
        toll_only = visit_type == "TollOnly"
        c1, c2 = st.columns(2)
        default_cat = core.CATEGORIES.index(known["category"]) if known else 1
        category = c1.selectbox("Vehicle category", core.CATEGORIES, index=default_cat, key=f"cat_{reg or 'new'}")
        routes = route_options()
        route_id = c2.selectbox("Route / toll plaza", list(routes), format_func=routes.get)
        c3, c4 = st.columns(2)
        pay_mode = c3.selectbox("Toll payment mode", core.PAYMENT_MODES, help="Payment is simulated locally.")
        gate = c4.selectbox("Entry lane / gate", core.GATES)
        mins_ago = 0
        with st.expander("🕒 Simulation clock (optional)"):
            mins_ago = st.number_input("Vehicle arrived this many minutes ago", 0, 4320, 0, step=15,
                                       help="Back-date the entry (up to 3 days) to demonstrate parking fees and the "
                                            "daily maximum without waiting. 0 = now. 1440 = 24 h.")
        if known and category != known["category"]:
            st.warning(f"Registry lists this vehicle as {known['category']}; category will be updated to {category}.")

    with right:
        section("3 · Toll calculation" + ("" if toll_only else " & slot recommendation"))
        toll = core.calc_toll(category, route_id)
        arrival = datetime.now() - timedelta(minutes=int(mins_ago))
        stay = None if toll_only else core.predict_stay(stay_model(), reg or "", category, arrival)
        slot = None if toll_only else core.recommend_slot(category, expected_min=stay["minutes"])
        if toll_only:
            kpis([("Applicable toll", inr(toll["amount"]), f"{inr(toll['base_rate'])} × {toll['multiplier']:g}", "#f59e0b"),
                  ("Parking", "Not needed", "Pass-through · no slot, no parking fee", "#64748b")])
            st.caption("Total to pay = toll only. The vehicle drives straight on after the gate opens.")
        else:
            kpis([("Applicable toll", inr(toll["amount"]), f"{inr(toll['base_rate'])} × {toll['multiplier']:g}", "#f59e0b"),
                  ("Recommended slot", slot["slot_id"] if slot else "FULL",
                   (f"Zone {slot['zone']} · {slot['distance_m']} m" if slot else "No suitable slot"),
                   "#16a34a" if slot else "#dc2626")])
            rate, settings = core.get_rates()[category], core.get_settings()
            estimate = core.compute_parking_fee(stay["minutes"], rate["parking_hourly"], settings["grace_minutes"],
                                                settings["parking_gst_percent"], rate["daily_cap"])
            kpis([("AI expected stay", core.fmt_duration(stay["minutes"]), stay["basis"], "#7c3aed"),
                  ("Estimated parking", inr(estimate["amount"]), "Incl. GST · final fee is calculated at exit", "#8b5cf6")])
            pill = ("<span class='pill ml'>AI STAY PREDICTION</span>" if stay["method"] == "ML"
                    else "<span class='pill fb'>FALLBACK - NOT ML</span>")
            st.markdown(f"{pill} <span class='pill rule'>RULE-BASED SLOT</span> "
                        + ("long stay → farthest free slot of the right type, keeping near slots for quick visits"
                           if stay["long_stay"] else "short stay → nearest free slot of the right type"),
                        unsafe_allow_html=True)
            if slot:
                st.caption(f"Fit: {slot['fit']}")
        blocked = None
        if active:
            blocked = f"Duplicate entry blocked - {reg} is already inside at slot {active['slot_id']} since {active['entry_time']}."
        elif reg_ok and not toll_only and not slot:
            blocked = (f"Parking full for {category}. Gate stays closed - choose 'Toll only' if the vehicle is "
                       "passing through.")
        if blocked:
            st.markdown("<div class='gate closed'>🚦 GATE CLOSED</div>", unsafe_allow_html=True)
            st.error(blocked)
        else:
            st.markdown("<div class='gate closed' style='opacity:.75'>🚦 GATE CLOSED · awaiting toll payment</div>",
                        unsafe_allow_html=True)
        st.write("")
        if st.button("✅ Pay toll & go" if toll_only else "✅ Pay toll & open gate", type="primary", width="stretch",
                     disabled=not reg_ok or bool(blocked) or bool(mobile_error)):
            steps = st.empty()
            for msg in ["📡 Reading vehicle at gate...", f"💳 Processing {pay_mode} payment of {inr(toll['amount'])}...",
                        "🚧 Raising barrier..."]:
                steps.info(msg)
                time.sleep(0.35)
            entry_time = datetime.now() - timedelta(minutes=int(mins_ago)) if mins_ago else None
            info = run_action(core.process_entry, reg, category, route_id, pay_mode,
                              entry_method=st.session_state.get("entry_method", "Manual"),
                              entry_time=entry_time, gate_id=gate, visit_type=visit_type,
                              expected_stay_min=stay["minutes"] if stay else None, owner_mobile=mobile_raw,
                              sms_pin=st.session_state.get("sms_pin"))
            steps.empty()
            if info:
                st.session_state["last_entry"] = info
                st.session_state.pop("entry_method", None)
                st.session_state.pop("entry_reg", None)
                st.rerun()


def page_parking():
    header("Smart Parking Management", "Virtual IoT sensor grid · automatic nearest-slot allocation")
    show_flash()
    slots = core.get_slots()
    total, occ = len(slots), int((slots["status"] == "Occupied").sum())
    by_type = slots.groupby("slot_type")["status"].apply(lambda s: f"{(s == 'Available').sum()} / {len(s)} free")
    kpis([("Total slots", total, "Active bays", "#64748b"), ("Occupied", occ, f"{occ / max(total, 1):.0%}", "#dc2626"),
          ("Available", total - occ, "Ready to allocate", "#16a34a")] +
         [(f"{t} slots", by_type.get(t, "0 / 0 free"), "Availability", "#0891b2") for t in core.SLOT_TYPES])

    c1, c2, c3 = st.columns([2, 1.3, 1])
    zones = c1.multiselect("Zones", sorted(slots["zone"].unique()), default=sorted(slots["zone"].unique()))
    status = c2.radio("Show", ["All", "Available", "Occupied"], horizontal=True)
    if c3.button("📡 Run sensor sweep", width="stretch"):
        res = core.sensor_sweep()
        st.session_state["flash"] = ("ok" if not res["fixes"] else "warn",
                                     f"Scanned {res['scanned']} virtual sensors - "
                                     + ("all slots consistent." if not res["fixes"] else "; ".join(res["fixes"])))
        st.rerun()
    st.markdown("🟩 Available &nbsp; 🟥 Occupied &nbsp;·&nbsp; slots are ordered by distance from the entry gate")
    now = datetime.now()
    view = slots[slots["zone"].isin(zones)]
    if status != "All":
        view = view[view["status"] == status]
    for zone, grp in view.groupby("zone"):
        free = int((grp["status"] == "Available").sum())
        section(f"Zone {zone} · {grp['slot_type'].iloc[0]} · {free}/{len(grp)} free")
        cells = []
        for s in grp.itertuples():
            if s.status == "Occupied" and isinstance(s.reg_no, str):
                mins = (now - core.parse_ts(s.entry_time)).total_seconds() / 60
                cells.append(f"<div class='slot busy' title='{s.category} since {s.entry_time}'><b>{s.slot_id}</b>"
                             f"<span class='reg'>{s.reg_no}</span><br>{core.fmt_duration(mins)}</div>")
            else:
                cells.append(f"<div class='slot free' title='{s.distance_m} m from gate'><b>{s.slot_id}</b>"
                             f"FREE<br>{s.distance_m} m</div>")
        st.markdown(f"<div class='slot-grid'>{''.join(cells)}</div>", unsafe_allow_html=True)
    if view.empty:
        st.info("No slots match the selected filters.")

    with st.expander("🔎 Rule-based slot recommendation by category"):
        recs = []
        for cat in core.CATEGORIES:
            s = core.recommend_slot(cat)
            recs.append({"Category": cat, "Allowed slot types": " → ".join(core.COMPATIBLE_SLOTS[cat]),
                         "Recommended slot": s["slot_id"] if s else "FULL", "Distance (m)": s["distance_m"] if s else None,
                         "Fit": s["fit"] if s else "No suitable slot"})
        st.dataframe(pd.DataFrame(recs), hide_index=True, width="stretch")
    with st.expander("🛠️ Administrator: add / remove parking slots"):
        ui_slot_manager()


def page_toll():
    header("Toll Management", "Category-based tolling across simulated routes")
    show_flash()
    rates, routes = core.get_rates(), core.get_routes()
    matrix = pd.DataFrame({r.name: {c: core.toll_amount(rates[c]["toll_base"], r.toll_multiplier) for c in rates}
                           for r in routes.itertuples()})
    tab1, tab2, tab3 = st.tabs(["📜 Collection history", "🧮 Toll calculator & tariff", "⚙️ Configure rates & routes"])
    with tab2:
        c1, c2 = st.columns([1, 1.4])
        with c1:
            section("Quick toll calculator")
            cat = st.selectbox("Vehicle category", core.CATEGORIES, index=1, key="calc_cat")
            opts = route_options()
            rid = st.selectbox("Route", list(opts), format_func=opts.get, key="calc_route")
            t = core.calc_toll(cat, rid)
            kpis([("Toll payable", inr(t["amount"]), f"{inr(t['base_rate'])} × {t['multiplier']:g} → nearest ₹5", "#f59e0b")])
        with c2:
            section("Tariff matrix (₹) - category × route")
            fig = px.imshow(matrix, text_auto=True, color_continuous_scale="YlOrRd", aspect="auto")
            fig.update_layout(coloraxis_showscale=False)
            chart(fig, 300)
    with tab3:
        ui_rate_config()
    with tab1:
        hist = core.query(
            "SELECT t.toll_id, t.paid_at, v.reg_no, t.category, ro.name AS route, t.base_rate, t.multiplier, t.amount, "
            "t.payment_mode, t.gate_id, t.txn_ref, CASE r.visit_type WHEN 'TollOnly' THEN 'Toll only' "
            "ELSE 'Toll + Parking' END AS trip_type, r.status AS visit_status FROM toll_transactions t "
            "JOIN vehicles v ON v.vehicle_id=t.vehicle_id JOIN routes ro ON ro.route_id=t.route_id "
            "JOIN parking_records r ON r.record_id=t.record_id ORDER BY t.paid_at DESC")
        hist["date"] = pd.to_datetime(hist["paid_at"]).dt.date
        c1, c2, c3 = st.columns([1.3, 1.3, 1.3])
        today = datetime.now().date()
        dr = c1.date_input("Date range", (today - timedelta(days=6), today), key="toll_dates")
        cats = c2.multiselect("Category", core.CATEGORIES, default=core.CATEGORIES, key="toll_cats")
        rts = c3.multiselect("Route", sorted(hist["route"].unique()), default=sorted(hist["route"].unique()), key="toll_routes")
        if isinstance(dr, (list, tuple)):
            start, end = (dr[0], dr[-1]) if dr else (today, today)
        else:
            start = end = dr
        f = hist[(hist["date"] >= start) & (hist["date"] <= end) & hist["category"].isin(cats) & hist["route"].isin(rts)]
        kpis([("Toll collected", inr(f["amount"].sum()), f"{start} → {end}", "#f59e0b"),
              ("Transactions", f"{len(f):,}", "Toll crossings", "#2563eb"),
              ("Average toll", inr(f["amount"].mean() if len(f) else 0), "Per vehicle", "#0d9488"),
              ("FASTag share", f"{(f['payment_mode'] == 'FASTag').mean():.0%}" if len(f) else "-", "Of transactions", "#7c3aed")])
        g1, g2 = st.columns(2)
        with g1:
            fig = px.bar(f.groupby("category", as_index=False)["amount"].sum(), x="category", y="amount", color="category",
                         color_discrete_map=COLORS, title="Toll revenue by category", labels={"amount": "₹"})
            fig.update_yaxes(tickprefix="₹")
            chart(fig, 290)
        with g2:
            fig = px.pie(f.groupby("route", as_index=False)["amount"].sum(), names="route", values="amount", hole=0.5,
                         title="Toll revenue by route")
            chart(fig, 290)
        section("Toll transaction history")
        shown = search_table(f.drop(columns=["date"]), "toll", money_cols=["amount", "base_rate"],
                             placeholder="Search by registration, txn ref, gate...")
        csv_button(shown, "⬇️ Download toll history (CSV)", "toll_transactions.csv", "dl_toll")
        with st.expander("🧾 Reprint a toll-only (pass-through) receipt"):
            passes = core.query("SELECT r.record_id, v.reg_no, t.amount, t.paid_at FROM parking_records r "
                                "JOIN vehicles v ON v.vehicle_id=r.vehicle_id JOIN toll_transactions t ON t.record_id=r.record_id "
                                "WHERE r.visit_type='TollOnly' ORDER BY t.paid_at DESC LIMIT 300")
            if passes.empty:
                st.info("No toll-only trips yet.")
            else:
                opts = {int(r.record_id): f"{r.reg_no} · {inr(r.amount)} · {r.paid_at}" for r in passes.itertuples()}
                rid = st.selectbox("Trip", list(opts), format_func=opts.get, key="toll_reprint")
                b = core.get_toll_receipt(rid)
                st.code(core.toll_receipt_text(b), language=None)
                d1, d2 = st.columns(2)
                d1.download_button("⬇️ Toll receipt (TXT)", core.toll_receipt_text(b).encode("utf-8"),
                                   f"{b['receipt_no']}.txt", "text/plain", key="toll_txt_hist", width="stretch")
                d2.download_button("⬇️ Toll receipt (HTML)", core.toll_receipt_html(b).encode("utf-8"),
                                   f"{b['receipt_no']}.html", "text/html", key="toll_html_hist", width="stretch")


def bill_card(b, final=False):
    rows = [("Vehicle", f"{b['reg_no']} ({b['category']})"), ("Route", b["route_name"]), ("Parking slot", b["slot_id"]),
            ("Entry time", b["entry_time"]), ("Exit time", b["exit_time"]),
            ("Parking duration", core.fmt_duration(b["duration_min"])),
            (f"Toll ({inr(b['toll_base'])} × {b['multiplier']:g}) · paid at entry via {b['toll_mode']}", inr(b["toll_amount"])),
            (f"Parking ({core.parking_fee_label(b)})", inr(b["base_amount"])),
            (f"GST @ {b['gst_percent']:g}%", inr(b["gst_amount"])), ("Parking total", inr(b["parking_amount"]))]
    body = "".join(f"<tr><td>{k}</td><td>{v}</td></tr>" for k, v in rows)
    due = (f"<tr><td>Paid now via {b['payment_mode']} · ref {b['txn_ref']}</td><td>{inr(b['amount_collected_now'])}</td></tr>"
           if final else f"<tr><td>Amount payable now (parking only - toll already paid)</td><td>{inr(b['parking_amount'])}</td></tr>")
    title = f"Receipt {b['receipt_no']}" if final else "Bill preview (live)"
    st.markdown(f"<div class='bill'><b>{title}</b><table>{body}<tr class='total'><td>TOTAL (Toll + Parking)</td>"
                f"<td>{inr(b['total_amount'])}</td></tr>{due}</table></div>", unsafe_allow_html=True)


def receipt_downloads(b, key):
    c1, c2 = st.columns(2)
    c1.download_button("⬇️ Receipt (TXT)", core.receipt_text(b).encode("utf-8"), f"{b['receipt_no']}.txt",
                       "text/plain", key=f"txt_{key}", width="stretch")
    c2.download_button("⬇️ Receipt (HTML / print)", core.receipt_html(b).encode("utf-8"), f"{b['receipt_no']}.html",
                       "text/html", key=f"html_{key}", width="stretch")


def page_exit():
    header("Vehicle Exit & Billing", "Parking fee calculation · combined toll + parking bill · simulated payment")
    show_flash()
    last = st.session_state.get("last_receipt")
    if last:
        c1, c2 = st.columns([1.3, 1])
        with c1:
            bill_card(last, final=True)
        with c2:
            st.markdown("<div class='gate open'>🚦 EXIT GATE<br>▲ BARRIER OPEN</div>", unsafe_allow_html=True)
            st.success(f"Payment successful. Slot **{last['slot_id']}** released and visit closed.")
            receipt_downloads(last, "last")
            if last.get("sms"):
                st.markdown("**:material/sms: Exit SMS with the receipt sent to the owner**")
                sms_phone(last["sms_to"], [(last["exit_time"], last["sms"])])
                delivery_note(last.get("sms_delivery"))
            else:
                st.caption("No mobile number on file - the receipt was not sent by SMS.")
            if st.button("Process next vehicle", width="stretch"):
                st.session_state.pop("last_receipt", None)
                st.rerun()
        st.divider()

    inside = core.query("SELECT v.reg_no, r.slot_id, r.entry_time, r.category FROM parking_records r "
                        "JOIN vehicles v ON v.vehicle_id=r.vehicle_id WHERE r.status='Inside' ORDER BY v.reg_no")
    section(f"Search vehicle ({len(inside)} currently inside)")
    term = core.normalize_reg(st.text_input("Registration number", placeholder="Type full or partial number, e.g. DL01"))
    matches = inside[inside["reg_no"].str.contains(term, regex=False)] if term else inside
    if matches.empty:
        st.warning(f"No vehicle matching '{term}' is currently inside." if term else "No vehicles are inside.")
        receipts_history()
        return
    exact = term in matches["reg_no"].values
    labels = {r.reg_no: f"{r.reg_no} · {r.category} · slot {r.slot_id} · since {r.entry_time}" for r in matches.itertuples()}
    reg = st.selectbox("Select vehicle", list(labels), format_func=labels.get,
                       index=list(labels).index(term) if exact else 0)
    bill = core.preview_exit(reg)
    if bill is None:
        st.error("This vehicle has no active visit (it may have just exited).")
        return
    c1, c2 = st.columns([1.3, 1])
    with c1:
        bill_card(bill)
    with c2:
        kpis([("Parked for", core.fmt_duration(bill["duration_min"]), f"Grace {core.get_settings()['grace_minutes']:g} min", "#0ea5e9"),
              ("Payable now", inr(bill["parking_amount"]), "Toll already collected", "#8b5cf6")])
        st.write("")
        mode = st.selectbox("Payment mode (simulated)", core.PAYMENT_MODES, index=1)
        saved_mobile = (core.find_vehicle(reg) or {}).get("owner_mobile")
        mobile_raw = st.text_input("Owner mobile number for the exit SMS (optional)", value=core.fmt_mobile(saved_mobile),
                                   key=f"exit_mobile_{reg}", placeholder="e.g. 98765 43210",
                                   help="The exit confirmation and receipt are sent here by SMS (simulated). "
                                        "A new number is saved for the vehicle's next visits.")
        mobile_error = None
        try:
            exit_to = core.normalize_mobile(mobile_raw)
        except ValueError as exc:
            exit_to, mobile_error = None, str(exc)
            st.error(mobile_error)
        if exit_to:
            sms_state, sms_detail = current_sms_status()
            how = {"ready": "as a real SMS from your phone", "off": "by SMS (simulated - real SMS is off)"}.get(
                sms_state, "- but the phone gateway is not ready, so the SMS will stay in the outbox")
            st.caption(f":material/sms: Exit confirmation and receipt will be sent to **{core.fmt_mobile(exit_to)}** {how}.")
            if sms_state in ("unreachable", "login"):
                st.warning(sms_detail, icon=":material/mobile_off:")
        elif not mobile_error:
            st.caption("No mobile number - add one above to send the exit SMS and receipt.")
        if st.button("💳 Confirm payment & release slot", type="primary", width="stretch", disabled=bool(mobile_error)):
            with st.spinner(f"Processing {mode} payment of {inr(bill['parking_amount'])}..."):
                time.sleep(0.5)
                receipt = run_action(core.process_exit, reg, mode, owner_mobile=mobile_raw,
                                     sms_pin=st.session_state.get("sms_pin"))
            if receipt:
                st.session_state["last_receipt"] = receipt
                st.rerun()
    receipts_history()


def receipts_history():
    with st.expander("🧾 Reprint a past receipt"):
        recent = core.query("SELECT p.record_id, p.receipt_no, v.reg_no, p.total_amount, p.paid_at FROM payments p "
                            "JOIN vehicles v ON v.vehicle_id=p.vehicle_id ORDER BY p.paid_at DESC LIMIT 300")
        if recent.empty:
            st.info("No receipts yet.")
            return
        opts = {int(r.record_id): f"{r.receipt_no} · {r.reg_no} · {inr(r.total_amount)} · {r.paid_at}" for r in recent.itertuples()}
        rid = st.selectbox("Receipt", list(opts), format_func=opts.get)
        b = core.get_receipt(rid)
        if b:
            st.code(core.receipt_text(b), language=None)
            receipt_downloads(b, "hist")


def page_ai():
    header("AI Prediction & Monitoring", "Demand forecasting · stay-duration prediction · anomaly detection")
    show_flash()
    tab1, tab2, tab3 = st.tabs(["📈 Demand forecast", "⏱️ Stay prediction & overstays", "🚨 Anomaly detection"])
    with tab1:
        ai_demand_tab()
    with tab2:
        ai_stay_tab()
    with tab3:
        ai_anomaly_tab()


def ai_stay_tab():
    model = stay_model()
    if model["mode"] == "ml":
        better = (1 - model["mae"] / model["baseline_mae"]) * 100 if model["baseline_mae"] else 0
        st.markdown("<span class='pill ml'>ACTUAL ML PREDICTION</span> RandomForestRegressor predicts how long each "
                    "vehicle will park, from its category, arrival time and its own past visits.", unsafe_allow_html=True)
        kpis([("Training visits", f"{model['n_train']:,}", f"{model['n_test']:,} newest visits held out", "#7c3aed"),
              ("Average error (MAE)", core.fmt_duration(model["mae"]), "On the held-out visits", "#2563eb"),
              ("Simple guess error", core.fmt_duration(model["baseline_mae"]), "Typical stay for the vehicle type", "#64748b"),
              ("Improvement", f"{better:.0f}%", "AI vs simple guess", "#16a34a" if better > 0 else "#dc2626")])
    else:
        st.markdown("<span class='pill fb'>FALLBACK - NOT ML</span> Using the vehicle's own average stay, or the "
                    "typical stay for its type.", unsafe_allow_html=True)
        st.warning(f"{model['reason']} The ML model is used automatically once it beats the simple guess on "
                   "enough history.")
        if "mae" in model:
            st.caption("Tip: data created by older versions of this app has no stay habits to learn. Admin Panel → "
                       "Simulation & reset → 'Load fresh 30-day sample data' gives realistic patterns.")
    st.caption(f"How it is used: at the Vehicle Entry gate the expected stay and an estimated bill are shown. "
               f"Stays predicted at {core.fmt_duration(core.LONG_STAY_MIN)} or more get the farthest free slot of the "
               "right type, so slots near the gate stay free for quick visits.")

    c1, c2 = st.columns([1, 1.2])
    with c1:
        section("🔮 Try a prediction")
        reg = core.normalize_reg(st.text_input("Registration (optional)", key="stay_reg", placeholder="e.g. DL01AB1234"))
        cat = st.selectbox("Vehicle category", core.CATEGORIES, index=1, key="stay_cat")
        hour = st.slider("Arrival hour", 0, 23, datetime.now().hour, key="stay_hour")
        when = datetime.now().replace(hour=hour, minute=0, second=0)
        p = core.predict_stay(model, reg, cat, when)
        slot = core.recommend_slot(cat, expected_min=p["minutes"])
        st.success(f"Expected stay **{core.fmt_duration(p['minutes'])}** ({p['basis']}) → "
                   + (f"slot **{slot['slot_id']}** ({slot['distance_m']} m from gate)" if slot else "no free slot"))
    with c2:
        if model["mode"] == "ml":
            names = {"veh_prev_mean": "vehicle's past average stay", "veh_prev_visits": "number of past visits",
                     "hour": "arrival hour", "hour_sin": "time of day (sin)", "hour_cos": "time of day (cos)",
                     "dow": "day of week", "is_weekend": "weekend", "cat_code": "vehicle type"}
            imp = pd.DataFrame([(names[k], v) for k, v in model["importance"].items()], columns=["feature", "importance"])
            fig = px.bar(imp.sort_values("importance"), x="importance", y="feature", orientation="h",
                         title="What the stay model relies on", color_discrete_sequence=["#7c3aed"])
            chart(fig, 300)

    section("⏰ Overstay alerts")
    late = core.overstay_alerts(model)
    if late.empty:
        st.success("No overstays - every parked vehicle is within its expected time.")
    else:
        st.warning(f"{len(late)} vehicle(s) have stayed more than twice as long as expected (and 2 h+ over).")
        show = late.assign(expected=late["expected_min"].map(core.fmt_duration),
                           parked_for=late["elapsed_min"].map(core.fmt_duration),
                           over_by=late["over_by_min"].map(core.fmt_duration))
        st.dataframe(show[["reg_no", "category", "slot_id", "entry_time", "expected", "parked_for", "over_by"]],
                     hide_index=True, width="stretch")


def ai_anomaly_tab():
    res = get_anomalies(completed_signature())
    if res["mode"] != "ml":
        st.markdown("<span class='pill fb'>NOT ENOUGH DATA</span>", unsafe_allow_html=True)
        st.info(f"{res['reason']} Anomaly detection starts automatically once there is enough history.")
        return
    rows = res["rows"]
    st.markdown("<span class='pill ml'>ACTUAL ML DETECTION</span> IsolationForest (unsupervised) learns what normal "
                "visits look like and flags the most unusual ~2% for a human to review. Each visit is compared with "
                "others of the same vehicle type.", unsafe_allow_html=True)
    kpis([("Visits scanned", f"{res['n']:,}", "Completed parking visits", "#2563eb"),
          ("Flagged for review", f"{len(rows):,}", f"{len(rows) / res['n'] * 100:.1f}% of visits", "#dc2626"),
          ("Long-stay flags", int(rows["reason"].str.contains("long stay").sum()), "Possible abandoned / forgotten vehicles", "#f59e0b"),
          ("Same-day repeat flags", int(rows["reason"].str.contains("same day").sum()), "Possible plate misuse / errors", "#7c3aed")])
    st.caption("A flag is not proof of fraud - it means 'look at this one'. Reasons are generated by comparing the "
               "visit with the typical range for its vehicle type.")
    shown = search_table(rows.assign(duration=rows["duration_min"].map(core.fmt_duration)).drop(columns=["duration_min"]),
                         "anomalies", money_cols=["parking_amount"], placeholder="Search registration, reason...")
    csv_button(shown, "⬇️ Download flagged visits (CSV)", "anomalies.csv", "dl_anom")


def ai_demand_tab():
    trained = get_trained(visits_signature() + (datetime.now().strftime("%Y-%m-%d %H"),))
    capacity = core.dashboard_kpis()["total_slots"]
    hours = st.slider("Forecast horizon (hours)", 3, 24, 12)
    fc = core.forecast_demand(trained, hours, capacity)
    is_ml = trained["mode"] == "ml"
    if is_ml:
        st.markdown("<span class='pill ml'>ACTUAL ML PREDICTION</span> RandomForestRegressor trained on hourly occupancy "
                    "and arrivals derived from the parking_records table.", unsafe_allow_html=True)
        mo, ma = trained["models"]["occupancy"], trained["models"]["arrivals"]
        kpis([("Training samples", f"{trained['n_train']:,} h", f"{trained['n_test']} h held out (last 20%)", "#7c3aed"),
              ("Occupancy MAE", f"{mo['mae']:.2f} veh", f"Naive (same hour yesterday): {mo['baseline_mae']:.2f}", "#2563eb"),
              ("Occupancy R²", f"{mo['r2']:.2f}", "On chronological hold-out", "#0d9488"),
              ("Arrivals MAE", f"{ma['mae']:.2f} veh/h", f"R² {ma['r2']:.2f} · naive {ma['baseline_mae']:.2f}", "#f59e0b")])
    else:
        st.markdown("<span class='pill fb'>FALLBACK - NOT ML</span> Not enough history to train a reliable model.",
                    unsafe_allow_html=True)
        st.warning(f"{trained['reason']} Showing a statistical baseline (average per hour of day) instead. "
                   "Generate traffic or reset with sample data to enable the ML model.")

    series = trained["series"]
    recent = series[series["ts"] >= series["ts"].max() - pd.Timedelta(hours=48)] if not series.empty else series
    fig = go.Figure()
    if not recent.empty:
        fig.add_scatter(x=recent["ts"], y=recent["occupancy"], name="Actual occupancy", line=dict(color="#2563eb", width=2))
    fig.add_scatter(x=fc["ts"], y=fc["pred_occupancy"].round(1), name="Predicted occupancy",
                    line=dict(color="#7c3aed" if is_ml else "#d97706", width=3, dash="dash"))
    fig.add_hline(y=capacity, line_dash="dot", line_color="#dc2626", annotation_text=f"Capacity {capacity}")
    fig.update_layout(title="Occupancy: last 48 h actual vs. forecast", yaxis_title="Vehicles parked")
    chart(fig, 380)

    c1, c2 = st.columns([1.2, 1])
    with c1:
        fig = px.bar(fc, x="ts", y="pred_arrivals", title="Predicted arrivals per hour (demand)",
                     labels={"pred_arrivals": "Vehicles / hour", "ts": ""},
                     color_discrete_sequence=["#7c3aed" if is_ml else "#d97706"])
        chart(fig, 300)
    with c2:
        if is_ml:
            imp = pd.DataFrame(trained["models"]["occupancy"]["importance"].items(), columns=["feature", "importance"])
            fig = px.bar(imp.sort_values("importance"), x="importance", y="feature", orientation="h",
                         title="Feature importance (occupancy model)", color_discrete_sequence=["#0d9488"])
            chart(fig, 300)
        else:
            st.info("Feature importance is shown once the ML model is trained.")
    table = fc.assign(ts=fc["ts"].dt.strftime("%d %b %H:%M"), pred_occupancy=fc["pred_occupancy"].round(1),
                      pred_arrivals=fc["pred_arrivals"].round(1))
    table["outlook"] = pd.cut(table["pred_occupancy_pct"], [-1, 60, 85, 1000], labels=["Normal", "Busy", "Near full"])
    st.dataframe(table.rename(columns={"ts": "Hour", "pred_occupancy": "Predicted occupancy", "pred_occupancy_pct": "Occupancy %",
                                       "pred_arrivals": "Predicted arrivals", "method": "Method", "outlook": "Outlook"}),
                 hide_index=True, width="stretch")

    section("🅿️ Slot recommendation")
    st.markdown("<span class='pill rule'>RULE-BASED (not ML)</span> nearest available slot of the best-fitting type; "
                "the ML forecast is used only to add a capacity advisory. At the entry gate the slot also uses the AI "
                "stay prediction (see the Stay prediction tab).", unsafe_allow_html=True)
    cat = st.selectbox("Vehicle category", core.CATEGORIES, index=1, key="ai_cat")
    slot = core.recommend_slot(cat)
    peak = fc.loc[fc["pred_occupancy_pct"].idxmax()]
    c1, c2 = st.columns(2)
    if slot:
        c1.success(f"Recommended slot **{slot['slot_id']}** (Zone {slot['zone']}, {slot['slot_type']}, "
                   f"{slot['distance_m']} m from gate) - {slot['fit']}")
    else:
        c1.error(f"No suitable slot available for {cat}.")
    advisory = ("high demand expected - consider directing vehicles to overflow zones" if peak["pred_occupancy_pct"] > 85
                else "moderate demand expected" if peak["pred_occupancy_pct"] > 60 else "comfortable capacity expected")
    c2.info(f"Peak forecast: **{peak['pred_occupancy_pct']:.0f}%** at {peak['ts']:%H:%M} - {advisory}.")


# Note: cache parameters must NOT start with "_" - Streamlit ignores those when caching, so the model
# would never retrain. The signature changes whenever visits are added, which triggers retraining.
@st.cache_resource(show_spinner="Training demand model...", max_entries=2)
def get_trained(signature):
    return core.train_demand_models()


@st.cache_resource(show_spinner="Training stay-duration model...", max_entries=2)
def get_stay_model(signature):
    return core.train_stay_model()


@st.cache_data(show_spinner="Scanning visits for anomalies...", max_entries=2)
def get_anomalies(signature):
    return core.detect_anomalies()


@st.cache_data(max_entries=2, ttl=600)
def get_insights(signature):
    return core.generate_insights()


def visits_signature():
    """Changes whenever a visit starts or ends - used to know when the AI models must be retrained."""
    return tuple(core.query("SELECT COUNT(*) n, MAX(entry_time) e, MAX(exit_time) x FROM parking_records").iloc[0].tolist())


def completed_signature():
    """Changes only when a parking visit is completed (exit) - stay model and anomaly scan learn from those."""
    return tuple(core.query("SELECT COUNT(*) n, MAX(exit_time) x FROM parking_records "
                            "WHERE status='Exited'").iloc[0].tolist())


def stay_model():
    return get_stay_model(completed_signature())


def page_reports():
    header("Reports & Analytics", "All figures computed live from the SQLite database")
    show_flash()
    toll = core.query("SELECT t.paid_at AS ts, t.category, ro.name AS route, t.amount, t.payment_mode FROM toll_transactions t "
                      "JOIN routes ro ON ro.route_id=t.route_id")
    park = core.query("SELECT pt.created_at AS ts, r.category, pt.duration_min, pt.billable_hours, pt.base_amount, "
                      "pt.gst_amount, pt.amount FROM parking_transactions pt JOIN parking_records r ON r.record_id=pt.record_id")
    visits = core.query("SELECT r.record_id, v.reg_no, r.category, r.slot_id, r.entry_time, r.exit_time, r.duration_min, "
                        "r.status, r.entry_method, CASE r.visit_type WHEN 'TollOnly' THEN 'Toll only' "
                        "ELSE 'Toll + Parking' END AS trip_type "
                        "FROM parking_records r JOIN vehicles v ON v.vehicle_id=r.vehicle_id")
    if visits.empty:
        st.info("No data yet. Admit vehicles or reset the simulation with sample data.")
        return
    for df in (toll, park):
        df["ts"] = pd.to_datetime(df["ts"])
    visits["entry_time"] = pd.to_datetime(visits["entry_time"])

    kpis([("Total toll revenue", inr(toll["amount"].sum()), f"{len(toll):,} crossings", "#f59e0b"),
          ("Total parking revenue", inr(park["amount"].sum()), f"GST {inr(park['gst_amount'].sum())}", "#8b5cf6"),
          ("Total trips", f"{len(visits):,}", f"{(visits['trip_type'] == 'Toll only').sum():,} toll-only · "
                                               f"{visits['reg_no'].nunique():,} vehicles", "#2563eb"),
          ("Avg parking time", core.fmt_duration(park["duration_min"].mean() if len(park) else 0), "Completed visits", "#0d9488")])

    with st.container(border=True):
        st.markdown("**🧠 Auto insights** · last 7 days vs the 7 days before")
        st.markdown("\n".join(f"- {line}" for line in get_insights(visits_signature())))
        st.caption("Written automatically from the database figures (statistics turned into sentences) - "
                   "no external AI service and no internet needed.")

    tab1, tab2, tab3, tab4 = st.tabs(["💰 Revenue", "🅿️ Occupancy & traffic", "🚗 Categories", "⬇️ Downloads"])
    with tab1:
        period = st.radio("Period", ["Daily", "Weekly", "Monthly"], horizontal=True)
        freq = {"Daily": "D", "Weekly": "W-MON", "Monthly": "MS"}[period]
        rev = pd.concat([toll.set_index("ts")["amount"].resample(freq).sum().rename("Toll"),
                         park.set_index("ts")["amount"].resample(freq).sum().rename("Parking")], axis=1).fillna(0)
        rev["Total"] = rev["Toll"] + rev["Parking"]
        rev.index.name = "period"
        rev = rev.reset_index()
        rev["period"] = rev["period"].dt.strftime("%d %b %Y" if period != "Monthly" else "%b %Y")
        fig = px.bar(rev, x="period", y=["Toll", "Parking"], title=f"{period} revenue (₹)", barmode="stack",
                     color_discrete_map={"Toll": "#f59e0b", "Parking": "#8b5cf6"}, labels={"value": "₹", "period": ""})
        fig.update_yaxes(tickprefix="₹")
        chart(fig, 360)
        st.dataframe(rev, hide_index=True, width="stretch", column_config={c: MONEY for c in ["Toll", "Parking", "Total"]})
        csv_button(rev, f"⬇️ Download {period.lower()} revenue (CSV)", f"revenue_{period.lower()}.csv", "dl_rev")
        c1, c2 = st.columns(2)
        with c1:
            ts = toll.groupby("payment_mode")["amount"].agg(["sum", "count", "mean"]).reset_index()
            ts.columns = ["Payment mode", "Toll collected", "Transactions", "Average"]
            section("Toll collection statistics")
            st.dataframe(ts, hide_index=True, width="stretch", column_config={"Toll collected": MONEY, "Average": MONEY})
        with c2:
            ps = park.groupby("category").agg(Revenue=("amount", "sum"), Visits=("amount", "count"),
                                              Avg_fee=("amount", "mean"), Avg_hours=("billable_hours", "mean")).reset_index()
            section("Parking revenue statistics")
            st.dataframe(ps.round(2), hide_index=True, width="stretch", column_config={"Revenue": MONEY, "Avg_fee": MONEY})
    with tab2:
        series = core.hourly_series()
        days = st.slider("Days to show", 1, 30, 7)
        cut = series[series["ts"] >= series["ts"].max() - pd.Timedelta(days=days)]
        fig = px.area(cut, x="ts", y="occupancy", title="Hourly parking occupancy trend", labels={"occupancy": "Vehicles", "ts": ""},
                      color_discrete_sequence=["#2563eb"])
        chart(fig, 320)
        c1, c2 = st.columns(2)
        with c1:
            peak = visits.groupby(visits["entry_time"].dt.hour).size().reset_index(name="arrivals")
            peak.columns = ["hour", "arrivals"]
            top = peak.nlargest(3, "arrivals")["hour"].tolist()
            fig = px.bar(peak, x="hour", y="arrivals", title=f"Peak traffic hours (top: {', '.join(f'{h:02d}:00' for h in top)})",
                         color="arrivals", color_continuous_scale="Blues")
            fig.update_layout(coloraxis_showscale=False)
            chart(fig, 320)
        with c2:
            heat = visits.assign(day=visits["entry_time"].dt.day_name().str[:3], hour=visits["entry_time"].dt.hour)
            pivot = heat.pivot_table(index="day", columns="hour", values="record_id", aggfunc="count", fill_value=0)
            pivot = pivot.reindex([d for d in ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"] if d in pivot.index])
            fig = px.imshow(pivot, aspect="auto", color_continuous_scale="YlOrRd", title="Arrivals heatmap (day × hour)")
            chart(fig, 320)
    with tab3:
        c1, c2 = st.columns(2)
        with c1:
            fig = px.pie(visits, names="category", hole=0.5, title="Vehicle category distribution (all visits)",
                         color="category", color_discrete_map=COLORS)
            chart(fig)
        with c2:
            cat = visits.dropna(subset=["duration_min"]).groupby("category", as_index=False)["duration_min"].mean()
            cat["hours"] = (cat["duration_min"] / 60).round(2)
            fig = px.bar(cat, x="category", y="hours", color="category", color_discrete_map=COLORS,
                         title="Average parking duration (hours)")
            chart(fig)
        trips = visits.groupby(["trip_type", "category"], as_index=False).size()
        fig = px.bar(trips, x="category", y="size", color="trip_type", barmode="group",
                     title="Trip type by category: toll + parking vs toll only (pass-through)",
                     labels={"size": "Trips", "trip_type": ""},
                     color_discrete_map={"Toll + Parking": "#2563eb", "Toll only": "#f59e0b"})
        chart(fig)
    with tab4:
        st.markdown("Export raw records for external analysis (UTF-8 CSV, amounts in ₹).")
        c1, c2, c3 = st.columns(3)
        with c1:
            csv_button(visits, "⬇️ Visit records", "visit_records.csv", "dl_visits")
        with c2:
            csv_button(toll, "⬇️ Toll transactions", "toll_transactions.csv", "dl_toll_all")
        with c3:
            csv_button(park, "⬇️ Parking transactions", "parking_transactions.csv", "dl_park")


def page_admin():
    header("Admin Panel", "Facility configuration, records and simulation control")
    show_flash()
    tabs = st.tabs(["🅿️ Slots", "🛣️ Toll rates & routes", "💰 Parking charges", "🚗 Vehicles", "🧾 Transactions",
                    "📡 Event log", "📱 SMS outbox", "🎛️ Simulation & reset"])
    with tabs[0]:
        ui_slot_manager()
        slots = core.get_slots(include_inactive=True)
        slots["active"] = slots["active"].map({1: "Active", 0: "Removed"})
        search_table(slots, "admin_slots", placeholder="Search slot, zone, vehicle...")
    with tabs[1]:
        ui_rate_config()
    with tabs[2]:
        ui_parking_charges()
    with tabs[3]:
        v = core.query("SELECT v.vehicle_id, v.reg_no, v.category, v.owner_mobile, v.registered_at, v.last_seen, "
                       "COUNT(r.record_id) AS visits, "
                       "MAX(CASE WHEN r.status='Inside' THEN 'Inside' ELSE '' END) AS status FROM vehicles v "
                       "LEFT JOIN parking_records r ON r.vehicle_id=v.vehicle_id GROUP BY v.vehicle_id ORDER BY v.last_seen DESC")
        v["status"] = v["status"].replace("", "Outside")
        v["owner_mobile"] = v["owner_mobile"].map(core.fmt_mobile)  # handles missing numbers (None / NaN)
        shown = search_table(v, "admin_vehicles", placeholder="Search registration, category...")
        csv_button(shown, "⬇️ Download vehicles (CSV)", "vehicles.csv", "dl_veh")
    with tabs[4]:
        p = core.query("SELECT p.receipt_no, v.reg_no, r.category, r.entry_time, r.exit_time, ROUND(r.duration_min,1) AS duration_min, "
                       "p.toll_amount, p.parking_amount, p.total_amount, p.payment_mode, p.txn_ref, p.status, p.paid_at "
                       "FROM payments p JOIN vehicles v ON v.vehicle_id=p.vehicle_id JOIN parking_records r ON r.record_id=p.record_id "
                       "ORDER BY p.paid_at DESC")
        shown = search_table(p, "admin_pay", money_cols=["toll_amount", "parking_amount", "total_amount"],
                             placeholder="Search receipt, registration, txn ref...")
        csv_button(shown, "⬇️ Download payments (CSV)", "payments.csv", "dl_pay")
    with tabs[5]:
        e = core.query("SELECT event_id, ts, source, message, record_id FROM event_log ORDER BY event_id DESC LIMIT 2000")
        search_table(e, "admin_events", placeholder="Search events...")
    with tabs[6]:
        ui_sms_outbox()
    with tabs[7]:
        c1, c2 = st.columns(2)
        with c1, st.form("sim_form"):
            st.markdown("**🚗 Virtual traffic generator**")
            arr = st.number_input("Random arrivals", 0, 40, 8)
            ex = st.number_input("Random exits", 0, 40, 5)
            if st.form_submit_button("Generate traffic", type="primary"):
                r = core.simulate_traffic(int(arr), int(ex))
                st.session_state["flash"] = ("ok", f"Entered {len(r['entered'])}, exited {len(r['exited'])}, "
                                                   f"rejected {len(r['rejected'])}. " + "; ".join(r["rejected"][:3]))
                st.rerun()
        with c2, st.form("reset_form"):
            st.markdown("**⚠️ Reset simulation data**")
            mode = st.radio("After reset", ["Load fresh 30-day sample data", "Start with an empty facility"])
            defaults = st.checkbox("Also restore default rates, routes and settings")
            confirm = st.text_input("Type RESET to confirm")
            if st.form_submit_button("Reset simulation"):
                if confirm.strip() != "RESET":
                    st.error("Type RESET (in capitals) to confirm.")
                else:
                    n = run_action(core.reset_simulation, mode.startswith("Load"), defaults)
                    if n is not None:
                        for cached in (get_trained, get_stay_model, get_anomalies, get_insights):
                            cached.clear()
                        for k in ["last_entry", "last_receipt"]:
                            st.session_state.pop(k, None)
                        st.session_state["flash"] = ("ok", f"Simulation reset. {n:,} sample visits generated.")
                        st.rerun()
        st.caption(f"Database file: `{core.DB_PATH}` - data persists across restarts.")


# --------------------------------------------------------------------------- navigation
PAGES = {
    "📊 Dashboard": page_dashboard,
    "🚗 Vehicle Entry": page_entry,
    "🅿️ Smart Parking": page_parking,
    "🛣️ Toll Management": page_toll,
    "🧾 Vehicle Exit & Billing": page_exit,
    "🤖 AI Prediction": page_ai,
    "📈 Reports & Analytics": page_reports,
    "⚙️ Admin Panel": page_admin,
}

with st.sidebar:
    st.markdown("## 🅿️ SmartPark & Toll")
    st.caption("AI-Powered Smart Parking and Toll Management System")
    page = st.radio("Navigation", list(PAGES), label_visibility="collapsed")
    st.divider()
    k = core.dashboard_kpis()
    st.markdown(f"**Live status** · {datetime.now():%d %b %Y, %H:%M}")
    st.progress(k["occupied"] / k["total_slots"] if k["total_slots"] else 0.0,
                text=f"Occupancy {k['occupied']}/{k['total_slots']}")
    st.caption(f"Today: {inr(k['toll_today'] + k['parking_today'])} collected · {k['inside']} inside")
    sms_side_state, _ = sms_badge()
    sms_cfg = core.load_sms_gateway()
    if sms_cfg["enabled"] and sms_cfg.get("pin"):
        st.text_input("SMS PIN", type="password", key="sms_pin", placeholder="needed for real SMS",
                      help="Real SMS are only sent after the SMS PIN is entered (protects your SIM on a public link).")
        st.caption(":material/lock_open: Real SMS unlocked" if st.session_state.get("sms_pin") == sms_cfg["pin"]
                   else ":material/lock: Real SMS locked - enter the PIN")
    if sms_side_state != "off" and st.button("Recheck phone", key="sms_recheck", type="tertiary",
                                             icon=":material/refresh:"):
        sms_status.clear()
        st.rerun()
    if st.button("⚡ Simulate traffic burst", width="stretch", help="3-6 random arrivals and 2-4 random exits"):
        r = core.simulate_traffic(random.randint(3, 6), random.randint(2, 4))
        st.session_state["flash"] = ("ok", f"Traffic burst: {len(r['entered'])} entered, {len(r['exited'])} exited"
                                           + (f", {len(r['rejected'])} rejected" if r["rejected"] else "") + ".")
        st.rerun()
    st.divider()
    st.caption("🧪 Simulation Mode - virtual toll gates, IoT sensors and payments. No hardware or internet required.")
    st.caption("💻 Developed by:  \n"
               "Vikramjit Singh (12301562)  \n"
               "& Piyush Joshi (12300889)")

PAGES[page]()
