# AI-Powered Smart Parking and Toll Management System

Final-year B.Tech CSE major project. It is one system that combines toll collection and smart parking for a
simulated smart-city transport facility. It runs entirely on a laptop in **Simulation Mode**: toll gates, IoT
parking sensors, vehicle arrivals and payments are virtual, so you don't need any hardware, paid API or internet
connection. All amounts are in Indian Rupees (₹) with Indian digit grouping (₹1,23,456.00).

## What this project does

**The problem:** toll plazas and parking areas usually run as two separate, manual systems. Every vehicle stops twice, nobody can see which slots are free, bills are error-prone, and managers have no data to plan for busy hours.

**The solution:** one web app that handles a vehicle from the toll gate to the exit receipt.

- 🚗 **Vehicle entry and toll:** checks the Indian number plate (typed or read by OCR), calculates the toll from vehicle type and route, and simulates FASTag/UPI/Card/Cash payment. The same toll is never charged twice.
- 🅿️ **Smart parking:** gives the vehicle the best free slot automatically, never double-booked, and shows a live colour-coded slot grid.
- 🧾 **Exit and billing:** parking fee with a 10-minute free grace period, hourly rates, a daily maximum and 18% GST, then one combined toll + parking receipt.
- 🤖 **AI:**
  - Machine learning forecasts parking demand.
  - It predicts how long each vehicle will stay, so long stays are parked further in.
  - It flags unusual visits for review.
  - Each model is tested against a simple baseline and falls back safely when there is not enough data.
- 📱 **SMS to vehicle owners:** registration, toll-paid and exit receipt messages. They are simulated in the app, or sent as real SMS through an Android phone acting as the gateway.
- 📊 **Dashboard, reports and admin:** live KPIs, revenue and traffic analytics, CSV export, and editable rates and slots.

**Tech stack:** Python · Streamlit · SQLite · Pandas · Plotly · scikit-learn · EasyOCR/OpenCV (optional)

**Run it:** on Windows, double-click `run.bat`. It installs everything and starts the app. Details are below.

## Integrated workflow

```
Vehicle Entry → Classification → Toll Calculation → Toll Payment (simulated) → Smart Slot Allocation
→ Duration Tracking → Vehicle Exit → Parking Fee → Combined Bill → Payment (simulated) → Slot Release → DB Update
```

### Two trip types

On the Vehicle Entry page the operator chooses one of two trip types:

| Trip type | What happens | Charges |
|---|---|---|
| **🅿️ Toll + Parking** | Pay toll → gate opens → nearest suitable slot → park → exit → parking fee → combined receipt | Toll at entry + parking at exit |
| **➡️ Toll only (pass-through)** | Pay toll → gate opens → vehicle drives straight on; a toll receipt is issued immediately | Toll only |

Toll-only trips:

- never use a slot and never appear as "inside"
- are not counted in the parking occupancy the AI model learns from
- still count in toll revenue

If parking is full, a vehicle can still pass through on a toll-only trip.

The toll and parking modules share the same `vehicles`, `parking_records` and transaction tables. Each entry
and exit runs inside a single SQLite transaction:

- **No double toll.** `toll_transactions.record_id` is `UNIQUE`, and a vehicle that is already inside is blocked.
- **No double allocation.** Slots are claimed with `UPDATE … WHERE status='Available'` under `BEGIN IMMEDIATE`. Partial unique indexes also allow only one active visit per vehicle and per slot.
- **No toll when parking is full.** If no suitable slot is free, the gate stays closed and nothing is charged.

## Project structure

```
AI_Smart_Parking_Toll/
├── app.py                  # Streamlit UI – 8 pages (sidebar navigation)
├── core.py                 # Database, billing, allocation, simulation, ML, OCR
├── run.bat                 # one-click setup + start on any Windows laptop
├── requirements.txt
├── README.md
├── .streamlit/config.toml  # theme + offline settings
├── tests/test_workflow.py  # end-to-end workflow + OCR tests
├── sample_plates/          # synthetic number-plate images for OCR demo/testing
├── presentation/           # 16-slide PowerPoint deck with speaker notes
└── data/smart_parking.db   # created automatically on first run (persists)
```

## Quick start on any Windows laptop: `run.bat`

1. Copy the whole project folder to the laptop.
2. **Double-click `run.bat`.**

It runs these steps one by one and explains each:

1. Checks for Python 3.10+. If Python is missing, it **offers to install Python 3.12 automatically**:
   - It asks first.
   - It installs for the current user only, so no admin rights are needed.
   - It uses `winget`, or the official python.org installer if winget is not available.
   - It then continues setup in the same window.
2. Creates a private environment (`.venv`).
3. Installs the packages. The first time takes a few minutes and needs internet.
4. Optionally installs OCR (about 1 GB). It asks **only once**, and defaults to No.
5. Optionally runs the self-test, only when you start it with `run.bat --test`.
6. Starts the app at http://localhost:8501. If that port is busy, it uses the next one and prints the address.

**The first run is the slow one** (a few minutes), because it downloads about 60 packages. **Later runs start in about 8 seconds:** packages are only reinstalled when `requirements.txt` changes, and the OCR question is never asked again.

| Command | What it does |
|---|---|
| `run.bat` | Normal start |
| `run.bat --test` | Also runs the self-test (1–2 minutes) before starting |
| `run.bat --check` | Installs and runs the self-test, without starting the app and without questions |
| `run.bat --reinstall` | Forces the packages to be installed again |

A `.venv` copied from another laptop is detected and rebuilt.

On a new Wi-Fi network, the phone's address for real SMS may change. Update it under **Admin Panel → SMS outbox**.

## Deploying online (Streamlit Community Cloud) with real SMS

1. Put the project on **GitHub**. The `.gitignore` already keeps these out of the repository:
   - the database
   - `data/sms_gateway.json` (laptop SMS settings with the password)
   - `.streamlit/secrets.toml`
   - `.venv`
2. On **share.streamlit.io**:
   - Click **Create app** and choose the repository, branch `main` and file `app.py`.
   - Under **Advanced settings**, choose **Python 3.12**.
   - Click **Deploy**.
3. **Real SMS from the online app:** a cloud server cannot reach your phone on home Wi-Fi, so it uses SMS Gateway for Android's **cloud relay**.
   - On the phone, in the SMS Gateway app, switch on **Cloud Server** and start the service. The phone needs mobile data or Wi-Fi. Note the **Cloud Server** username and password.
   - In the Streamlit Cloud app, go to **Settings → Secrets** and paste the following. The same template is under **Admin Panel → SMS outbox → "Streamlit Cloud: secrets template"**.
     ```toml
     [sms_gateway]
     enabled = true
     mode = "cloud"
     username = "CLOUD-USERNAME"
     password = "CLOUD-PASSWORD"
     daily_limit = 30      # max real SMS per day (0 = no limit)
     pin = "choose-a-pin"  # asked in the sidebar before real SMS are sent ("" = no PIN)
     ```
   - Online, the settings come from Secrets and are read-only in the Admin Panel.
   - The **SMS PIN** and **daily limit** stop strangers with the link from using your SIM. Tell the teacher the PIN during the demo.
   - Messages go through SMS Gateway's public relay (api.sms-gate.app) to your phone, which sends them from your SIM.
4. **Things that work differently in the free cloud:**
   - The data resets when the app restarts. Fresh sample data is created automatically.
   - OCR is not installed.
   - There is no login, so share the link only with people you trust.

On the laptop nothing changes: the Admin Panel settings and local Wi-Fi mode still work. The cloud relay can also be used on the laptop, under **Connection → Cloud relay**.

## Manual installation (Windows)

1. Install Python 3.10 or newer from python.org and tick **"Add Python to PATH"**.
2. Open PowerShell in the project folder and create a virtual environment (optional but recommended):

```powershell
python -m venv .venv
```

```powershell
.\.venv\Scripts\Activate.ps1
```

3. Install the dependencies:

```powershell
pip install -r requirements.txt
```

4. Run the application:

```powershell
streamlit run app.py
```

The app opens at http://localhost:8501. On first launch it creates `data/smart_parking.db` and generates 30
days of realistic sample history (about 3,000 visits) plus vehicles that are currently parked.

### Optional: number-plate OCR

```powershell
pip install easyocr opencv-python-headless
```

**Two OCR engines.** The app uses whichever is available and shows the active engine on the Vehicle Entry page:

| Where | Engine | How it gets installed |
|---|---|---|
| Laptop | **EasyOCR** (deep learning, most accurate) | `run.bat` step 4, or the command above |
| Online (Streamlit Cloud) | **Tesseract** (light) | Automatically: `packages.txt` installs the Tesseract program and `requirements.txt` installs `pytesseract` |

Tesseract is less accurate than EasyOCR on blurry or angled photos, so the operator always checks the plate before admitting the vehicle. Both engines use the same Indian-plate rules: state codes, two-line plates, removing the "IND" strip text, and fixing look-alike characters.

OCR is optional. Without it, the Vehicle Entry page shows a notice and you type the number manually. EasyOCR
pulls in PyTorch (a large download, CPU build is fine). The first time you read a plate, it also downloads its
model weights (about 100 MB, a few minutes), so that one read needs internet. After that it works offline and
reads a plate in about 1–3 seconds.

How it works (`core.read_plate`):

1. EasyOCR reads a denoised grayscale image. If that gives no valid plate, it retries with a 2× upscale, then with the original colour image.
2. The "IND" text from the plate's blue strip is ignored. Detected text is put in reading order line by line, so two-line plates work.
3. The app looks for the longest valid Indian registration number in that text. Validation requires a real state/UT code (DL, MH, KA, …) or the Bharat series (22BH1234AA).
4. If none is found, it corrects common look-alike characters based on their position, for example O→0 in the digit part and 0→O in the letter part. Corrected results are flagged in the UI.

The plate it reads fills the registration field for the operator to check. Visits admitted this way are stored
with `entry_method = 'OCR'`.

Test images in `sample_plates/` are synthetic (generated, not real vehicles): clean, Bharat-series, two-line,
yellow commercial, and a rotated, blurred photo-style plate. All of them are read correctly. Real photos with
glare, dirt, odd angles or decorative fonts will be less reliable, so the operator should always confirm the
number.

### Run the tests

```powershell
python tests/test_workflow.py
```

The tests run on a temporary database and check:

- entry → toll → allocation → exit → bill → slot release
- duplicate blocking and the grace period
- overflow allocation and the parking-full refusal
- slot add and remove
- rate, route and settings validation
- persistence after re-initialisation
- ML training and the fallback when there is not enough data
- plate-text parsing and correction
- OCR on every image in `sample_plates/` (skipped if EasyOCR isn't installed)

## Modules

| Page | Highlights |
|---|---|
| **Dashboard** | KPIs from SQLite: registered vehicles, inside, total, occupied and available slots, today's toll and parking revenue. Charts: zone occupancy, 7-day revenue, hourly arrivals, category mix. Also shows recent transactions and a live event feed |
| **Vehicle Entry** | Manual or OCR plate entry with Indian format validation; registry lookup; category, route, gate and payment mode; live toll quote and recommended slot; duplicate blocking; animated gate. Optional **owner mobile number** for SMS receipts. An optional *simulation clock* back-dates an arrival so you can demo parking fees |
| **Smart Parking** | Colour-coded slot grid (green = free, red = occupied) showing plate and time parked. Virtual sensor sweep reconciles the database. Rule-based recommendation per category. Admin add/remove slots |
| **Toll Management** | Toll calculator, category × route tariff matrix, editable rates and routes. Collection history with date, category, route and text filters, charts and CSV export |
| **Vehicle Exit & Billing** | Search by full or partial plate. Live bill preview, simulated payment, slot release, combined receipt (TXT and printable HTML), past-receipt reprint |
| **AI Prediction** | Three tabs. **Demand forecast:** occupancy and arrivals for the next 3–24 h. **Stay prediction & overstays:** expected parking time per vehicle, model accuracy, a "try a prediction" box and overstay alerts. **Anomaly detection:** unusual visits flagged for review, each with a plain-English reason |
| **Reports & Analytics** | Daily, weekly and monthly revenue; occupancy trend; peak hours and day × hour heatmap; category distribution; toll and parking statistics; CSV downloads |
| **Admin Panel** | Slots, toll rates and routes, parking charges (grace period and GST), vehicle records, payments, event log, **SMS outbox** (phone-style view of every message sent to owners), traffic generator, and **Reset Simulation** (type `RESET` to confirm) |

## Charging rules (all editable)

| Category | Toll base rate | Parking / hour | Parking daily max | Slot types allowed (in preference order) |
|---|---|---|---|---|
| Bike | ₹25 | ₹10 | ₹80 | Bike → Car |
| Car | ₹95 | ₹30 | ₹300 | Car → Heavy |
| Bus | ₹320 | ₹80 | ₹800 | Heavy |
| Truck | ₹510 | ₹100 | ₹1,000 | Heavy |

- **Toll** = base rate × route multiplier, rounded to the nearest ₹5. The default routes have multipliers of 0.6, 1.0, 1.25 and 1.5. The toll is collected once, at the entry gate.
- **Parking** is free within the grace period (default 10 minutes). After that, every started hour is charged at the category's hourly rate, plus GST (default 18%).
- **Daily maximum:** each full 24 hours costs at most the category's daily max. Leftover hours are charged hourly, but never more than one more day's max. Set the daily max to 0 to switch it off. Car examples (₹30/h, ₹300/day):

  | Parked | Parking (before GST) |
  |---|---|
  | 5 h | 5 × ₹30 = ₹150 (below the max) |
  | 24 h | ₹300 instead of ₹720 |
  | 30 h | ₹300 + 6 × ₹30 = ₹480 |
  | 46 h | ₹300 + ₹300 (22 h capped) = ₹600 |

  The bill and receipt show which days were capped. Managers change the max in the **Parking daily max (₹)** column under **Admin Panel → Toll rates & routes**. Databases from older versions get this column automatically when the app starts, with the default values above.
- **Combined bill** = toll (already paid at entry) + parking. Only the parking amount is collected at exit.

## AI / ML: what is actually ML and what isn't

- **ML (scikit-learn `RandomForestRegressor`).** The model learns hourly occupancy and hourly arrivals from the real `parking_records` table. Features are hour, day of week, weekend flag, cyclic hour encoding, and the value at the same hour on the previous day. It is evaluated on a chronological 20% hold-out (MAE and R², compared with a naive "same hour yesterday" baseline), then refit on all the data. The UI labels this output **ACTUAL ML PREDICTION**.
- **Fallback.** With fewer than 72 usable hourly samples (about 4 days of history), the app doesn't train a model. It shows the historical average per hour instead, labelled **FALLBACK – NOT ML**. To see this, reset to an empty facility.
- **ML stay-duration prediction (`RandomForestRegressor`).** At the entry gate, it predicts how long the vehicle will park. It uses the vehicle type, arrival hour and day, and that vehicle's own past visits (only visits *before* the one being predicted, so it can't peek at the future).
  - The Entry page shows the expected stay and an estimated bill.
  - **Smart slots:** if the predicted stay is 4 hours or more, the vehicle gets the farthest free slot of the right type, which keeps slots near the gate free for quick visits. Shorter stays get the nearest slot, as before.
  - **Testing and fallback:** the model is tested on the newest 20% of visits against a simple guess (the typical stay for that vehicle type). The app only uses the model if it beats that guess. Otherwise it falls back to the vehicle's own average or the typical stay for its type, labelled **FALLBACK – NOT ML**.
  - **Overstay alerts** list parked vehicles that have stayed more than twice as long as expected, and over 2 hours more.
- **ML anomaly detection (`IsolationForest`, unsupervised).** It learns what normal completed visits look like and flags about 2% for a person to review.
  - It looks at stay length and parking charge compared with the vehicle's own type, plus same-day repeat visits.
  - Each flag gets a plain-English reason, for example "long stay for a Bike (8 h 19 min, typical 1 h 42 min)".
  - A flag means "check this one", not proof of fraud.
- **Auto insights (Reports page).** Plain-English findings comparing the last 7 days with the week before: revenue change, busiest hour and day, biggest change in vehicle type, average stay, FASTag share and peak occupancy. These are **statistics turned into sentences**. No language model or internet is used.
- **Rule-based.** The basic slot choice (the right slot type, nearest or farthest) is a rule, and billing uses fixed formulas. Vehicle classification is chosen by the operator, or taken from the registry for known vehicles. The app does not classify vehicles from images.

Sample data now includes realistic stay habits: each vehicle has its own typical stay, morning arrivals stay longer and evening arrivals stay shorter. Data generated by older versions has no such patterns. On that data the stay model correctly falls back, and **Admin → Simulation & reset → Load fresh 30-day sample data** brings the patterns in.

## Database (SQLite, auto-created)

| Table | Contents |
|---|---|
| `settings` | Simulation and charge settings |
| `rates` | Category toll and parking rates |
| `routes` | Toll routes and multipliers |
| `vehicles` | Vehicle registry (unique plates) |
| `parking_slots` | Slots, current occupancy and virtual sensor time (soft delete keeps history) |
| `parking_records` | One row per trip (FKs: vehicle, route, slot). `visit_type` is `Parking` or `TollOnly`; toll-only trips have no slot and status `Passed`. Older databases are upgraded automatically on startup |
| `toll_transactions` | One per visit (UNIQUE `record_id`) |
| `parking_transactions` | Parking fee breakdown with GST |
| `payments` | Combined receipt: toll, parking, total and amount collected |
| `event_log` | Virtual gate, sensor, payment and admin events |
| `notifications` | Simulated SMS outbox: messages sent to vehicle owners (registration, toll paid, parking receipt) |

### Owner SMS notifications (simulated)

If the operator enters the owner's mobile number at the entry gate, the owner is messaged. The number is optional and must be a valid Indian 10-digit number; `+91` and `0` prefixes are accepted. Messages are sent at three points:

1. **First registration:** a welcome message confirming the number.
2. **Toll paid at entry:** the amount, route, transaction reference and allocated slot (or "toll-only trip").
3. **Vehicle exits:** "has exited the parking – exit gate opened", the time parked, the full combined bill (toll + parking + GST = total) and the receipt number.

The number is saved with the vehicle, so returning vehicles are messaged automatically. Entering a new number sends a confirmation to it. A vehicle that entered without a number can still get the exit SMS: the Exit page has its own optional mobile field, pre-filled with the saved number, and says before payment where the SMS will go.

Every message is stored in the `notifications` table first and shown in a phone-style view. The view appears after entry and exit, and under **Admin Panel → SMS outbox**.

#### Real SMS to a real phone (optional, free, no paid API)

Messages can also be delivered **for real, in real time**, through your own Android phone. The phone acts as an SMS gateway on your Wi-Fi, so the SMS comes from your SIM and your SMS plan applies. This is meant for demos, e.g. the teacher enters their own number and receives the receipt.

1. On an Android phone (5.0+) with a SIM, install the free open-source app **SMS Gateway for Android** ([sms-gate.app](https://sms-gate.app)) and allow it to send SMS.
2. In the app: **Home → Local Server on → Start Service**. Note the local address (e.g. `http://192.168.1.20:8080`), username and password shown there.
3. Connect the laptop to the **same Wi-Fi** as the phone, or to the phone's hotspot.
4. In the web app: **Admin Panel → SMS outbox → Real SMS through your Android phone**. Enter the address, username and password, switch on **Send real SMS**, and save.
5. Click **Check connection**, then **Send test SMS** to your own number.

How it behaves:

- Two kinds of gateway app are supported, and the app type is detected automatically when you save:
  - SMS Gateway for Android: `POST /message`, with username and password.
  - Simple gateway apps: `POST /send-sms` with `{"phone": "+91…", "message": "…"}`, no login.
- A typo like `192.168.1.36.8080` (a dot instead of a colon before the port) is fixed automatically.
- A live **"Real SMS" badge** shows whether a real SMS would go out right now. It appears in the sidebar, under the mobile field on Vehicle Entry, on the Exit page and in the setup panel. Its states are 🟢 ready, 🔴 phone not reachable, 🟠 wrong login and ⚪ off. The phone is checked through `/health` (never an SMS) at most every 30 seconds. Click **Recheck phone** after restarting the gateway app.
- Messages are sent right after each entry or exit is saved. The outbox shows each message's status: *Sent to phone*, or *Failed* with the reason.
- If the phone is off or unreachable, the entry or exit still completes and the message stays in the outbox. Real SMS is **off by default**, so the app works fully offline.
- **Only real gate actions send real SMS.** The traffic simulator uses random numbers and never sends.
- The settings are stored in `data/sms_gateway.json`, which is excluded from git.
- Every SMS is kept as **one plain-text SMS** (160 characters or less, `Rs.` instead of ₹, as banks do in SMS). The ₹ sign would force Unicode and split each message into 4–5 parts. The app's screens and receipts still use ₹.
- With SMS Gateway for Android, the app waits about 2 seconds for the phone's **real result** (`GET /messages/{id}`). A message the phone could not send shows as *Failed* with the reason and the fix, e.g. "the gateway app has no permission to send SMS".

All queries are parameterised. Data persists in `data/smart_parking.db` across restarts. To start completely
fresh, delete that file, or use **Admin → Simulation & reset**.

## Limitations (honest notes)

- All hardware is simulated: there are no real cameras, RFID/FASTag readers, sensors or payment gateways, and no real money is charged.
- OCR is optional and depends on EasyOCR and image quality. Its first use needs internet once to download the model.
- Forecasts depend on the simulated history. With real deployment data the model would need retraining and monitoring.
- The app is designed for a single operator and a local SQLite database. It has no user login or role management.
