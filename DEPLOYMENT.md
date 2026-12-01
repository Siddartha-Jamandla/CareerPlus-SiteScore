# Deployment — CareerPlus+ SiteScore (Created by CareerPlus+)

Free deployment, no card, no secrets, no API keys. The app is Python
standard library only, with a SQLite database file created automatically.

## Run locally

```bash
cd testing-agent
python3 server.py
# Open http://localhost:8001
# Sign in with the demo account: the demo account (login details not published)
# (demo only — change the password in Profile > Account settings after signing in)
# Admin demo: the admin account (login details not published) (demo only — change before sharing live)
```

Stop with `Ctrl+C`. The database is `testing_agent.db` in this folder.

## Option A — PythonAnywhere (free tier, no card) — recommended

PythonAnywhere serves free Python apps only through WSGI, and this repo
already has a WSGI entry point: `wsgi.py`.

1. Sign up free at pythonanywhere.com (no card).
2. Upload this folder, e.g. to `/home/<your-username>/Testing-Agent`
   (Files tab > Upload, or `git clone` your repo in a Bash console).
3. Web tab > **Add a new web app** > choose **Manual configuration** >
   Python 3.12 (or the newest offered).
4. Set **Source code** to `/home/<your-username>/Testing-Agent` and
   **Working directory** to the same folder.
5. Set the **WSGI configuration file** to
   `/home/<your-username>/Testing-Agent/wsgi.py`
   (open the WSGI file link and replace its contents with
   `from wsgi import application` — the file already exposes
   `application`; the stock Flask stub must be removed).
6. Click **Reload**. Open your `https://<your-username>.pythonanywhere.com`
   site and sign in with the demo account (login details not published).
7. Free-tier note: PythonAnywhere may ask you to log in once every few
   months to keep a free site alive — that is one free login, no payment.

How it works: `wsgi.py` replays each WSGI request through the existing
`server.py` handler, so all routes, auth, static files and the SQLite
database work unchanged. The database file is created on first start.

## Option B — Render (free tier, no card)

1. Push this folder to a GitHub repo.
2. At render.com, **New + > Web Service** > connect the repo.
   Or use the `render.yaml` in this folder (Blueprint deploy).
3. Runtime: **Python**, Build command: `pip install -r requirements.txt`,
   Start command: `python server.py`.
4. Render sets the `PORT` environment variable automatically;
   `server.py` reads it (`PORT = int(os.environ.get("PORT", "8001"))`).
5. Deploy, then open the Render URL and sign in with the demo account.
   Health check: `<your-url>/api/health` returns `{"status": "ok", ...}`.

Free-tier notes: Render free services sleep after inactivity and wake
on the next request (first load can take ~30–60 seconds). The SQLite
file lives on the instance disk — on Render free, the disk is ephemeral,
so accounts/projects are lost if the service restarts or redeploys.
For a permanent database, attach a Render persistent disk (paid) or
use PythonAnywhere (Option A), where the file persists.

## No secrets needed

- No environment variables are required. `PORT` is the only one read,
  and only by Render (PythonAnywhere uses WSGI instead).
- No API keys, no database password, no third-party services.
- Passwords are hashed with PBKDF2-HMAC-SHA256 (200,000 iterations)
  plus a random 16-byte salt, and stored only as hashes.
- Sessions are random 48-byte tokens in an HttpOnly `ta_session` cookie,
  valid for 7 days.
