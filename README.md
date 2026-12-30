# SiteScore — Agentic AI Website Tester

**Created by CareerPlus+**

> **Live:** https://careerplussitescore.pythonanywhere.com/
> **GitHub:** https://github.com/Siddartha-Jamandla/CareerPlus-SiteScore
> **User manual:** see the *SiteScore User Manual* PDF delivered with this
> project — a complete step-by-step guide anyone can follow on their own
> (sign in, run a test, read the score, bulk test, reports, profile,
> admin, troubleshooting).

A **complete full-stack product** that tests any website automatically —
with **user accounts, 27 checks, an overall Score 0–100 + Grade A–F,
per-category scores, fix suggestions for every failure, parallel link
checking, bulk testing of up to 5 URLs, and a printable HTML report.**

Seeded demo/admin passwords are **not** in the code: set `SITESCORE_DEMO_PASSWORD` / `SITESCORE_ADMIN_PASSWORD` environment variables on the host to set/rotate them (otherwise a random unguessable password is generated on first seed).

## Product overview

- **Guest audit (no sign-up)** — paste a URL on the landing page and get the full 27-check score/report instantly (rate-limited, nothing saved).
- **Sign up / sign in** — every user gets a private account; you only ever
  see your own projects, runs and scores.
- **Landing page** — "Test any website in seconds" with the 3 key features,
  shown to logged-out visitors, with a Get started button that opens sign-in.
- **Sub-pages** (hash routing, no reload) — **Dashboard** (stats + quick
  test + latest run), **Projects** (create, search, test, bulk), **Reports**
  (all runs with score/grade, filter by project, sort by score/date),
  **Profile** (your details + totals + settings + delete account), and
  **Admin** (admins only, see below).
- **Theme** — Light / Dark / System toggle in the header, saved in
  localStorage, System follows your OS. Dark is a proper dark version of
  the same design, not an inversion.
- **Mobile responsive** — breakpoints at 1024 / 900 / 768 / 560 / 360px,
  tested down to 320px: nav scrolls horizontally on small screens, header
  stacks, stats go 2 then 1 column, project grid becomes one column,
  tables scroll inside their own wrapper (never squished), buttons go
  full-width on mobile (except buttons inside tables), tap targets are
  44px or taller, inputs are 16px so iOS never auto-zooms on focus, and
  nothing overflows horizontally at 320px. The printable report has its
  own viewport tag and mobile layout too.
- **Colour grading** — indigo → violet gradient on the SiteScore name and
  primary buttons, soft tinted backgrounds per score/category.
- **Profile page** — name, email, member since, total projects/runs, best
  and average score; edit name, change password, delete your account.
- **Admin panel** (admins only) — total users/projects/runs, average score,
  user list with project counts, make/remove admin, delete users (never
  yourself or the demo user).
- **Account settings** — change your display name and your password.
- **Demo account** (demo only): a seeded demo account exists — its login
  details are not published here. Change its password in Account settings
  after signing in.
- **Admin account** (demo only): a seeded admin account exists — its login
  details are not published here. Change its password before sharing any
  live link.

## Architecture

```
Browser (vanilla HTML/CSS/JS, public/)
        │  fetch + HttpOnly session cookie (ta_session)
        ▼
Python stdlib REST API (server.py — http.server, no Flask/Django)
  Auth: PBKDF2-HMAC-SHA256 password hashing (200k iterations, random salt)
        + random session tokens, 7-day expiry
  Agents: Planner → Executor → Verifier
        ▼
SQLite (testing_agent.db — users, sessions, projects, test_cases,
        test_runs, results, agent_logs)
```

## Auth flow

```
Register  POST /api/auth/register {name, email, password ≥ 8 chars}
          → 201 + Set-Cookie: ta_session=… (HttpOnly, 7 days)
Login     POST /api/auth/login {email, password}
          → 200 + Set-Cookie: ta_session=…
Me        GET  /api/auth/me            → {user} (401 if not signed in)
Logout    POST /api/auth/logout        → clears the session + cookie
Change    POST /api/auth/change-password {current_password, new_password}
          POST /api/auth/change-name {name}
```

Every `/api/*` endpoint except `GET /api/health` and the auth
register/login endpoints requires a valid session — otherwise `401
{"error": "Login required"}`. The frontend checks `/api/auth/me` on
load: signed in → dashboard, signed out → landing + sign-in form.

Three agents work as a pipeline:

| Agent | Job |
|---|---|
| 🧠 **Planner** | Turns the target URL + requirements text into ~27 test cases (base suite + keyword cases + one case per requirement line). |
| ⚙️ **Executor** | Runs real tools: fetches the URL (status + response time + page size), crawls up to 30 same-origin links and up to 10 images **in parallel** (10 workers), audits robots.txt, sitemap.xml, favicon, canonical, Open Graph tags, JSON-LD, lang, charset, headings, forms + labels, and aria attributes. |
| ✅ **Verifier** | Turns the Executor's evidence into pass/fail per test case, with a severity (high / medium / low), a **fix suggestion for every failure**, and a weighted **Score 0–100 + Grade A–F** (high = 3 pts, medium = 2, low = 1) plus per-category scores. Every step is written to the agent log with a timestamp and shown live in the UI. |

## Tech

- **Backend:** Python 3 standard library only (`http.server`, `sqlite3`, `urllib`, `html.parser`, `concurrent.futures`, `hashlib`, `hmac`, `secrets`) — no pip packages, no Flask/Django.
- **Database:** SQLite (`testing_agent.db`, created automatically). Older databases are migrated safely on startup — `users`/`sessions` tables, `projects.user_id`, `score`/`grade`/`category_scores` on `test_runs`, and `fix` on `results` are added if missing; ownerless projects are assigned to the demo user.
- **Frontend:** Vanilla HTML/CSS/JS in `public/` (`index.html`, `app.js`, `styles.css`), served by the backend. Light professional UI, Created by CareerPlus+.
- **No API keys or credentials** are used or needed. No secrets: the only env var read is `PORT` (set automatically by Render).

## Setup & run

```bash
cd agentic-ai-projects/testing-agent
python3 server.py
```

Then open **http://localhost:8001** in a browser and sign in with the
your own account from the sign-in page (or the seeded demo account, whose
login details are not published here).

The server listens on port **8001** (or `$PORT` if set, e.g. on Render).
Stop it with `Ctrl+C`.

## Deployment

Free, no card — see **[DEPLOYMENT.md](DEPLOYMENT.md)** for step-by-step
guides for **PythonAnywhere** (WSGI via `wsgi.py`, recommended — the
SQLite file persists) and **Render** (via `render.yaml`, `python
server.py`, free tier sleeps when idle and its disk is ephemeral).

## What it does

1. **Create a test project** — name, target URL, requirements (one per line in the textarea).
2. **Generate test cases** — the Planner builds the 27-check suite (below), plus keyword cases from your requirements (e.g. "secure" → HTTPS check, "sitemap" → sitemap check) and one "Requirement met: …" case per requirement line.
3. **Run the suite** — watch the agent log as Planner → Executor → Verifier work, then see the big **Score / Grade card**, per-category bars, and a results table where every failure carries a 🛠 fix suggestion.
4. **Bulk Test** — paste up to 5 URLs (one per line) in the Bulk Test box; each gets its own project, full run, score and grade, with an "Open project" button per URL.
5. **Printable report** — click **📄 View report** on any project (or `GET /api/projects/{id}/report`) for a clean HTML report with score, grade, category bars, and failures with fixes. Print it or save as PDF from the browser.
6. **Dashboard** — total runs, pass rate, checks passed, open failures, and average score.
7. **Run history** — every past run; click **View** to re-open its results and agent log.
8. **Export JSON** — downloads the project with its test cases, runs, results (including fixes) and agent logs.

## The 27 checks

| # | Check | Category | Severity |
|---|---|---|---|
| 1 | Homepage loads (HTTP 200) | availability | high |
| 2 | Loads fast (under 2 seconds) | performance | medium |
| 3 | Page size under 500 KB | performance | low |
| 4 | Served over HTTPS | security | high |
| 5 | Security headers present (X-Content-Type-Options, X-Frame-Options, CSP) | security | high |
| 6 | HSTS header present | security | medium |
| 7 | robots.txt present | seo | low |
| 8 | sitemap.xml present (or advertised in robots.txt) | seo | low |
| 9 | Favicon present | metadata | low |
| 10 | Canonical link present | seo | low |
| 11 | Open Graph tags present (og:title + og:description) | metadata | low |
| 12 | Structured data (JSON-LD) present | seo | low |
| 13 | lang attribute present | accessibility | medium |
| 14 | Charset declared | metadata | medium |
| 15 | Title length 10–70 characters | seo | medium |
| 16 | Description length 50–160 characters | seo | medium |
| 17 | Meta title present | seo | medium |
| 18 | Meta description present | seo | low |
| 19 | H1 heading present | seo | medium |
| 20 | Exactly one H1 heading | seo | medium |
| 21 | All internal links return 200 (up to 30, checked in parallel) | links | high |
| 22 | No broken images (up to 10 checked in parallel) | images | high |
| 23 | Images have alt text | accessibility | medium |
| 24 | Form inputs have labels | forms | medium |
| 25 | Forms are present | functionality | low |
| 26 | Viewport meta tag present (mobile-friendly) | mobile | medium |
| 27 | ARIA attributes are used | accessibility | low |

Scoring: weighted by severity (high 3, medium 2, low 1). Grade: A ≥ 90, B ≥ 80, C ≥ 70, D ≥ 60, F < 60.

## Seed data

On first run the app seeds one demo project — **Example.com Demo** targeting
`https://example.com` — with generated test cases and a completed run, so the
dashboard is not empty. (If the machine is offline at first start, the project
and cases are still seeded; just press **Run test suite** once online.)

> Note: `example.com` is a minimal page with no forms, no security headers,
> no meta description, no robots.txt/sitemap/favicon, and no JSON-LD — so the
> demo run honestly scores in the 50s–60s with several failures and fixes.
> That is the Verifier doing its job, not a bug.

## API

| Method | Endpoint | Description |
|---|---|---|
| GET | `/api/health` | **Public.** `{"status": "ok", "version": "1.0", ...}` health check |
| POST | `/api/auth/register` | Create account — `{name, email, password}` (≥ 8 chars) → `201 {user}` + session cookie |
| POST | `/api/auth/login` | Sign in — `{email, password}` → `200 {user}` + session cookie (401 on wrong credentials) |
| POST | `/api/auth/logout` | Sign out — deletes the session, clears the cookie |
| GET | `/api/auth/me` | Current user — `{user}` (401 if not signed in) |
| POST | `/api/auth/change-password` | `{current_password, new_password}` (≥ 8 chars) |
| POST | `/api/auth/change-name` | `{name}` → updated `{user}` |
| POST | `/api/auth/delete-account` | Delete your account + all your projects/runs (logs out) |
| GET | `/api/profile` | Your profile + totals: projects, runs, best/avg score |
| GET | `/api/reports` | All your runs across projects (project name, score, grade) |
| GET | `/api/admin/stats` | **Admin only** (403 otherwise): total users/projects/runs, avg score, recent users |
| GET | `/api/admin/users` | **Admin only**: users with project counts (never password hashes) |
| POST | `/api/admin/users/{id}/make-admin` | **Admin only** |
| POST | `/api/admin/users/{id}/remove-admin` | **Admin only** (not yourself) |
| POST | `/api/admin/users/{id}/delete` | **Admin only** (not yourself, not the demo user) |
| GET | `/api/stats` | Dashboard stats for *your* projects: total runs, pass rate, open failures, `avg_score`, `best_score`, `avg_grade` |
| GET | `/api/projects` | List *your* projects (with case/run counts + last run incl. score/grade) |
| POST | `/api/projects` | Create a project for *you* — `{name, target_url, requirements}` |
| GET | `/api/projects/{id}` | One project, with test cases + recent agent logs |
| POST | `/api/projects/{id}/generate` | Planner (re)generates test cases |
| POST | `/api/projects/{id}/run` | Run the full suite; returns the run with `score`, `grade`, `category_scores`, results (each with `fix`) + agent logs |
| GET | `/api/projects/{id}/runs` | Run history for a project (each run has score/grade) |
| GET | `/api/projects/{id}/runs/{run_id}` | One run with results + agent logs |
| GET | `/api/projects/{id}/export` | Download the whole project as JSON |
| GET | `/api/projects/{id}/report` | **NEW** — printable HTML report: score, grade, category bars, failures with fixes |
| POST | `/api/bulk` | **NEW** — `{urls: ["https://a.com", "https://b.com"], requirements: "..."}` — up to 5 URLs; returns per-URL `{url, project_id, run_id, score, grade, passed, failed, total, category_scores}` |

## How the agent works

```
Create project ──▶ Planner: requirements ──▶ test_cases (SQLite, 27 base)
                        │
Run suite ──▶ Planner: pick cases
              Executor: fetch URL once → parse HTML → parallel-crawl ≤30 links
                        + ≤10 images → probe robots.txt / sitemap / favicon
              Verifier: each case's check_type against the evidence
                        → results (pass/fail + severity + details + fix)
                        → weighted Score 0–100 + Grade A–F + category scores
                        → agent_logs (every step, timestamped)
```

Check types: `homepage_load`, `response_time`, `page_size`, `https`,
`security_headers`, `hsts`, `robots_txt`, `sitemap`, `favicon`, `canonical`,
`og_tags`, `structured_data`, `lang_attr`, `charset`, `title_length`,
`description_length`, `meta_title`, `meta_description`,
`meta_title_description`, `h1`, `single_h1`, `internal_links`,
`broken_images`, `images_alt`, `form_labels`, `forms_present`, `viewport`,
`aria_attributes`, `keyword_presence`.

## Project layout

```
testing-agent/
├── server.py              # Backend + agents + auth + admin + API + static serving
├── wsgi.py                # PythonAnywhere WSGI entry point (replays requests via Handler)
├── requirements.txt       # Stdlib only — no dependencies (explicit empty file)
├── render.yaml            # Render free web service (python server.py, $PORT)
├── DEPLOYMENT.md          # Free deployment guides: PythonAnywhere + Render
├── testing_agent.db       # SQLite data (auto-created, older DBs migrated)
├── README.md
└── public/
    ├── index.html         # Landing + sign-in/register + Dashboard/Projects/Reports/Profile/Admin pages + theme toggle
    ├── app.js             # Frontend logic incl. auth session check
    └── styles.css         # Light professional styling
```

## Example (curl)

```bash
curl http://localhost:8001/api/health

curl -X POST http://localhost:8001/api/projects \
  -H 'Content-Type: application/json' \
  -d '{"name":"My Site","target_url":"https://example.com",
       "requirements":"Homepage must load fast.\nAll links must work."}'

curl -X POST http://localhost:8001/api/projects/2/generate
curl -X POST http://localhost:8001/api/projects/2/run
curl http://localhost:8001/api/projects/2/runs
curl http://localhost:8001/api/projects/2/export

# bulk test (up to 5 URLs) and printable report
curl -X POST http://localhost:8001/api/bulk \
  -H 'Content-Type: application/json' \
  -d '{"urls":["https://example.com","https://example.org"],"requirements":"Homepage must load fast."}'
curl http://localhost:8001/api/projects/2/report
```

---

**Created by CareerPlus+** — SiteScore.
