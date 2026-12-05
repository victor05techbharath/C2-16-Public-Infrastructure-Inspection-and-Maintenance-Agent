# Ward Asset Sentinel

Risk-based inspection and maintenance for public infrastructure.
Asset > Inspection > Condition > Risk > Maintenance > Resolution > History.

## Run it (needs Python 3.10 or newer)

    python -m venv .venv
    .venv\Scripts\activate          # Windows
    source .venv/bin/activate       # Mac or Linux
    pip install -r requirements.txt
    python run.py

Open http://localhost:5000. Sample data is created on the first run. Delete the `data` folder to start again.
The website is already built, so Node.js is not needed to run it.

## Demo accounts

| Role | Username | Password |
|---|---|---|
| Public | citizen | citizen123 |
| Employee | officer | officer123 |
| Admin | admin | admin123 |
| Technicians | electric, civil, pump, sanitation, fire | tech12345 |

These passwords are public. Change the list in `seed.py` before putting the site on a network.

## Turn on the AI agent

Create an API key at https://console.anthropic.com (API use is billed separately), then set it before starting:

    set ANTHROPIC_API_KEY=your-key           # Windows Command Prompt
    $env:ANTHROPIC_API_KEY="your-key"        # Windows PowerShell
    export ANTHROPIC_API_KEY=your-key        # Mac or Linux

`AI_MODEL` changes the model. Without a key the fixed rules run and the Agent tab says so.
With a key, complaint text, asset records and proof photos you ask it to check are sent to the AI service.

## 2-minute demo script

1. `citizen`: report "Light off again" on Streetlight, pole 14, with a photo.
2. `officer`: open the streetlight. Show the risk breakdown and the recurring-asset recommendation.
3. `electric`: add a note and a photo, mark the work done.
4. `officer`: Verify work, tick "replaced" if it was, then Verify and close.
5. `citizen`: My complaints shows Resolved.
6. `admin`: Agent tab, run it. Show Work orders, Map and Schedule.

Use two different browsers (or private windows) to stay signed in as two people.

## Layout

    ward/risk.py      risk score and rules
    ward/service.py   workflow
    ward/agent.py     AI agent and its tools
    ward/app.py       API, logins, permissions, uploads
    ward/schema.sql   database tables
    frontend/src/     React source
    static/           built website
    tests/            tests (run: python -m pytest)

After editing `frontend/src`, rebuild with `npm install` and `npm run build`.

## Not finished or simplified

- The AI agent has been tested with a stand-in model only, never with the real service.
- The map is a drawn schematic of a fictional ward, not real geography. Complaint GPS opens in OpenStreetMap.
- SQLite instead of PostgreSQL/PostGIS, and Flask instead of FastAPI.
- No notifications, password reset, translated screens, or editing/removing users and assets.
- `python run.py` uses Flask's development server. A public deployment needs a production server, HTTPS
  (set `HTTPS=1` for secure cookies), changed passwords, sign-up limits and backups.
