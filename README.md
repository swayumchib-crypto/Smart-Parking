# SmartPark

SmartPark uses a Python/FastAPI backend, a scikit-learn occupancy model, and the existing HTML/CSS/JavaScript dashboard. It uses SQLite locally and PostgreSQL when `DATABASE_URL` is configured.

## Run on Windows

1. Install Python 3.11 or newer.
2. From the project directory, create the virtual environment if needed, then activate it:

   ```powershell
   if (-not (Test-Path .venv\Scripts\python.exe)) { py -3 -m venv .venv }
   .\.venv\Scripts\Activate.ps1
   ```

3. Install the Python dependencies:

   ```powershell
   python -m pip install -r requirements.txt
   ```

4. Copy `.env.example` to `.env` and set:
   - `DEVICE_API_KEY` to a private random ASCII value of at least 32 characters.
   - `ADMIN_USERNAME`, `ADMIN_EMAIL`, and a private `ADMIN_PASSWORD` of at least 16 characters. The first admin account is created at startup when the database has no admin account. Keep these credentials private.
   - Leave `ADMIN_LOCAL_ONLY=true` to limit the admin panel and its APIs to the server computer. Open it at `http://localhost:3000/admin`.
   - Keep `COOKIE_SECURE=false` for local HTTP. Set it to `true` when the app is served over HTTPS.
   - `PUBLIC_BASE_URL` is used to form the Google OAuth callback URL. Keep the local default unless you configure Google sign-in.
5. Start the entire app:

   ```powershell
   python server.py
   ```

6. Open `http://localhost:3000`.

The backend serves the public dashboard and API from one Python process. By default, it creates or reuses `data/parking.db`; existing local SQLite sensor data is preserved. Public users register at the home page and can only view public parking information and their own reservations. The admin panel is a separate page at `/admin`; it is not linked from the public dashboard.

### Optional sample spaces

To populate the dashboard with 20 illustrative spaces and seven days of sample history while keeping the physical sensor on A01 real, run this once:

```powershell
python seed_demo_data.py
```

Sample spaces are visibly labeled and cannot be booked or accept device readings. In the admin panel under **Slots & zones**, an administrator can manually set a sample space to available or unavailable for a presentation, or return it to its sample simulation. Real sensor spaces remain sensor-controlled. These presentation overrides affect only the current displayed status; they do not change synthetic history, analytics history, or model training. The seed command is idempotent and refuses to overwrite an existing real slot.

### Optional Google sign-in

Create a Google OAuth web client and configure its authorized redirect URI as `{PUBLIC_BASE_URL}/auth/google/callback`. Set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in the local `.env`; do not commit or share the credentials. Google sign-in stays disabled when either value is blank.

### Publishing the public dashboard

The deployment uses Netlify for the public static dashboard, Render Free for the FastAPI service, and Supabase Free for PostgreSQL storage. Netlify's build script publishes only `index.html`, the public dashboard scripts, and styles; it excludes `admin.html` and `js/admin.js`. API and OAuth paths are proxied through Netlify to Render, so browser sessions remain same-origin. Netlify cannot run this FastAPI app or provide its database.

1. Push the project to a Git provider connected to both Render and Netlify. Keep `.env`, `data/`, and `firmware/SmartParkSensor/config.h` out of the repository; they are ignored by `.gitignore`.
2. Create a Supabase project on its free plan. Copy its PostgreSQL connection URI; use the transaction pooler URI if your network requires IPv4, and require SSL (`sslmode=require`).
3. In Render, create a Blueprint from the repository root using `render.yaml` ([Blueprint guide](https://render.com/docs/blueprint-spec)). Set `DATABASE_URL` to the Supabase URI and enter a strong, unique `ADMIN_USERNAME`, `ADMIN_EMAIL`, and `ADMIN_PASSWORD`. Render generates `DEVICE_API_KEY`. Set `PUBLIC_BASE_URL` to the Netlify site URL after the site exists. The service uses HTTPS cookies and `ADMIN_LOCAL_ONLY=false`; all admin APIs still require an authenticated administrator account. The backend creates its PostgreSQL schema automatically.
4. The hosted database starts empty; the laptop's SQLite database is not copied. If you want the 20 illustrative spaces and sample history, temporarily set the Supabase URI as `DATABASE_URL` in your ignored local `.env`, then run `python seed_demo_data.py` once. It configures A01 as real and keeps all sample readings separate. Remove the URI from `.env` afterward if you want local commands to use SQLite again.
5. In Netlify, create a site from the same repository and use the repository root. Set the build environment variable `SMARTPARK_API_ORIGIN` to the Render service origin, such as `https://smartpark-api.onrender.com` (no path or trailing slash). `netlify.toml` runs the public-only build and uses [Netlify proxy rewrites](https://docs.netlify.com/manage/routing/redirects/rewrites-proxies/). The generated Netlify site returns 404 for `/admin` and `/api/admin/*`; open the separate administrator console at `https://<render-service>.onrender.com/admin`.
6. If using Google sign-in, set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in Render and register `{PUBLIC_BASE_URL}/auth/google/callback` as the OAuth callback URL. The callback is proxied through Netlify.
7. For the physical sensor, set `SERVER_URL` in the ignored `firmware/SmartParkSensor/config.h` to `https://<render-service>.onrender.com/api/readings` and copy `DEVICE_API_KEY` from Render's environment settings. The firmware verifies HTTPS using the included ISRG Root X1 certificate. Do not use `setInsecure()` or publish the device key.

The hosted admin console is protected by administrator login and is not included in the public Netlify site. Because the hosted backend is behind a proxy, `ADMIN_LOCAL_ONLY` must be false there; keep the admin password private and unique. The laptop's local server and database remain independent of the hosted production database unless `DATABASE_URL` is set locally. Both free providers have limits: Render services sleep when idle and cold starts can take about a minute; Supabase Free has storage and inactivity-pause limits that can change. This setup is suitable for a presentation or small pilot, not a high-availability production service.

## Connect the ESP32

The ESP32 firmware is in `firmware/SmartParkSensor/SmartParkSensor.ino`. Copy `firmware/SmartParkSensor/config.example.h` to `firmware/SmartParkSensor/config.h` and edit the copy. Git ignores `config.h` so Wi-Fi credentials and the API key are not committed. Open the sketch in the Arduino IDE, select an ESP32 board and its USB port, then set the connection values in `config.h` and calibrate the threshold in the sketch:

- `WIFI_SSID` and `WIFI_PASSWORD`: the Wi-Fi network shared with the computer running SmartPark.
- `SERVER_URL`: for local testing, `http://<computer-LAN-IP>:3000/api/readings`; for the hosted server, `https://<render-service>.onrender.com/api/readings`. Do not use `localhost` or `127.0.0.1` on the ESP32.
- `DEVICE_API_KEY`: the private value from `.env` locally, or Render's `DEVICE_API_KEY` in production.
- `SLOT_ID`: one slot ID matching `A01`–`A99`, `B01`–`B99`, or `C01`–`C99`.

The sketch uses GPIO 4 for TRIG and GPIO 2 for ECHO, matching the supplied wiring. HTTPS connections verify the server using the ISRG Root X1 certificate in `config.example.h` and synchronize the ESP32 clock with NTP; local HTTP connections are supported for LAN testing only. Power the HC-SR04 from 5 V and connect its ground to ESP32 ground. **Do not connect the HC-SR04 ECHO pin directly to the ESP32**: it outputs 5 V, while ESP32 GPIO inputs are 3.3 V. Use a resistor voltage divider or logic-level shifter on ECHO.

The firmware measures the distance and sends an authenticated JSON `POST` every 15 seconds, for example:

```json
{
  "slotId": "A01",
  "distanceCm": 18.4
}
```

Configure each slot's occupancy threshold (2–400 cm) in the admin panel under **Slots & zones**. The server marks distances below the configured threshold as occupied; thresholds are not set in the firmware.

To find the computer's LAN IPv4 address on Windows, run `ipconfig` and use the IPv4 address of the Wi-Fi/Ethernet adapter on the same network as the ESP32. Allow inbound TCP port 3000 through Windows Firewall for that private network if prompted. Do not expose this dashboard or device API directly to the public internet.

## Forecast behavior

The Python backend records a 15-minute occupancy snapshot while real sensor readings are fresh. The public dashboard shows the Ridge regression model's next-six-hour availability forecast when enough real history is available, plus average busyness by weekday from real snapshots over the previous four weeks. The model requires at least seven days of recent snapshots and 100 usable samples. Until then, the API reports that it is collecting data and does not fabricate model output. Synthetic sample history is excluded from the weekly graph and forecast training. Validation MAE/RMSE are measured on the latest chronological 20% holdout; they are not a guarantee of future performance.

For presentations before the model is trained, the public dashboard displays randomly generated, clearly labeled presentation-demo values for the forecast and weekly graph. These values are generated in the browser only; they are not live readings, model output, stored history, or used by bookings or training. The predictions API continues to report the real model's status and data only.

Keep the server running and the ESP32 reporting during the initial data-collection period. Restarting the server does not delete the database, but periods when it is stopped are not sampled. Set the computer's time zone to the facility's local time before collecting training data.

## Tests

Run the model tests from the activated virtual environment:

```powershell
python -m unittest discover -s test -p "test_*.py"
```

Run the Netlify public-bundle checks with Node.js:

```powershell
node --test test/test_netlify_build.js
```
