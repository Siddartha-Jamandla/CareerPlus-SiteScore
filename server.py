#!/usr/bin/env python3
"""
SiteScore — by CareerPlus+ — a full-stack product (Python stdlib only).
Created by CareerPlus+.

Full-stack: vanilla JS frontend -> Python stdlib REST API -> SQLite.
Auth: register/login with PBKDF2 password hashing, HttpOnly session cookie.
Users only see their own projects. Demo/admin login details are not
published — change them before sharing a live link.

Agents:
  * Planner   — turns a target URL + requirements text into ~27 test cases.
  * Executor  — runs real tools: HTTP fetch, parallel link/image crawl,
                robots.txt / sitemap / favicon / OG / JSON-LD audit.
  * Verifier  — turns tool evidence into pass/fail + severity + a fix
                suggestion per case, plus an overall Score 0-100 and Grade A-F.

Run with:  python3 server.py        (serves on http://localhost:8001)
No third-party dependencies. Data lives in testing_agent.db (SQLite).
No API keys or credentials are used or needed.
"""

import gzip
import hashlib
import ipaddress
import socket
import hmac
import html as html_lib
import json
import secrets
from http.cookies import SimpleCookie
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.1"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "testing_agent.db")
PUBLIC_DIR = os.path.join(BASE_DIR, "public")
PORT = int(os.environ.get("PORT", "8001"))
HOST = "0.0.0.0"

# One lock serialises runs / generation so SQLite never sees concurrent writes.
DB_LOCK = threading.Lock()

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    expires TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER REFERENCES users(id),
    name TEXT NOT NULL,
    target_url TEXT NOT NULL,
    requirements TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS test_cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    title TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'general',
    severity TEXT NOT NULL DEFAULT 'medium',
    check_type TEXT NOT NULL,
    check_value TEXT NOT NULL DEFAULT '',
    expected TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS test_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    status TEXT NOT NULL DEFAULT 'running',
    started_at TEXT NOT NULL,
    finished_at TEXT,
    total INTEGER NOT NULL DEFAULT 0,
    passed INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    score REAL,
    grade TEXT,
    category_scores TEXT
);
CREATE TABLE IF NOT EXISTS results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES test_runs(id),
    test_case_id INTEGER,
    test_case_title TEXT NOT NULL,
    status TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'medium',
    details TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    fix TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS agent_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    run_id INTEGER REFERENCES test_runs(id),
    agent TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

# v2 columns added to pre-v2 databases (fresh DBs already have them via SCHEMA).
_MIGRATIONS = [
    ("projects", "user_id", "INTEGER"),
    ("test_runs", "score", "REAL"),
    ("test_runs", "grade", "TEXT"),
    ("test_runs", "category_scores", "TEXT"),
    ("results", "fix", "TEXT NOT NULL DEFAULT ''"),
    ("users", "is_admin", "INTEGER NOT NULL DEFAULT 0"),
]


def now_iso():
    """Current UTC time as an ISO-8601 string (used for every timestamp)."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    with DB_LOCK:
        conn = connect()
        try:
            conn.executescript(SCHEMA)
            # Safe migration for databases created by v1 (no score columns).
            for table, column, coltype in _MIGRATIONS:
                existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
                if column not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {coltype}")
                    print(f"Migrated: added {table}.{column}", flush=True)
            conn.commit()
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Auth — PBKDF2 password hashing + HttpOnly session cookies (stdlib only)
# ---------------------------------------------------------------------------

SESSION_COOKIE = "ta_session"
SESSION_DAYS = 7
DEMO_EMAIL = "demo@careerplus.plus"
DEMO_PASSWORD = os.environ.get("SITESCORE_DEMO_PASSWORD") or None
DEMO_NAME = "Demo User"
ADMIN_EMAIL = "admin@careerplus.plus"
ADMIN_PASSWORD = os.environ.get("SITESCORE_ADMIN_PASSWORD") or None
ADMIN_NAME = "SiteScore Admin"


def _hash_password(password):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return f"{salt.hex()}${dk.hex()}"


def _verify_password(password, stored):
    try:
        salt_hex, dk_hex = stored.split("$", 1)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                 bytes.fromhex(salt_hex), 200_000)
        return hmac.compare_digest(dk.hex(), dk_hex)
    except Exception:
        return False



def _is_strong_password(password):
    """Somewhat stronger: at least 8 chars, with a letter and a number."""
    return (len(password) >= 8
            and any(c.isalpha() for c in password)
            and any(c.isdigit() for c in password))

def _public_user(user):
    return {"id": user["id"], "name": user["name"], "email": user["email"],
            "is_admin": bool(user.get("is_admin")),
            "created_at": user["created_at"]}


def seed_admin_user(conn):
    """Create the admin user if missing (demo only — change its password)."""
    row = conn.execute("SELECT * FROM users WHERE email=?", (ADMIN_EMAIL,)).fetchone()
    if row:
        if not row["is_admin"]:
            conn.execute("UPDATE users SET is_admin=1 WHERE id=?", (row["id"],))
        if ADMIN_PASSWORD and not _verify_password(ADMIN_PASSWORD, row["password_hash"]):
            conn.execute("UPDATE users SET password_hash=? WHERE id=?",
                         (_hash_password(ADMIN_PASSWORD), row["id"]))
        conn.commit()
        return row["id"]
    cur = conn.execute(
        "INSERT INTO users (name, email, password_hash, is_admin, created_at)"
        " VALUES (?, ?, ?, 1, ?)",
        (ADMIN_NAME, ADMIN_EMAIL, _hash_password(ADMIN_PASSWORD or secrets.token_urlsafe(32)), now_iso()))
    conn.commit()
    print(f"Seeded admin user {ADMIN_EMAIL}", flush=True)
    return cur.lastrowid


def _delete_user_data(conn, user_id):
    """Delete a user's projects, runs, results, logs, cases, sessions, user."""
    pids = [r[0] for r in conn.execute("SELECT id FROM projects WHERE user_id=?", (user_id,))]
    for pid in pids:
        rids = [r[0] for r in conn.execute("SELECT id FROM test_runs WHERE project_id=?", (pid,))]
        for rid in rids:
            conn.execute("DELETE FROM results WHERE run_id=?", (rid,))
            conn.execute("DELETE FROM agent_logs WHERE run_id=?", (rid,))
        conn.execute("DELETE FROM agent_logs WHERE project_id=?", (pid,))
        conn.execute("DELETE FROM test_runs WHERE project_id=?", (pid,))
        conn.execute("DELETE FROM test_cases WHERE project_id=?", (pid,))
    conn.execute("DELETE FROM projects WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM users WHERE id=?", (user_id,))
    conn.commit()


def _create_session(conn, user_id):
    token = secrets.token_urlsafe(48)
    expires = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                            time.gmtime(time.time() + SESSION_DAYS * 86400))
    conn.execute("INSERT INTO sessions (token, user_id, expires, created_at)"
                 " VALUES (?, ?, ?, ?)", (token, user_id, expires, now_iso()))
    conn.commit()
    return token, expires


def _session_cookie_header(token):
    return (f"{SESSION_COOKIE}={token}; HttpOnly; Path=/; "
            f"Max-Age={SESSION_DAYS * 86400}; SameSite=Lax")


def seed_demo_user(conn):
    """Create the demo user if missing; assign ownerless projects to them."""
    row = conn.execute("SELECT * FROM users WHERE email=?", (DEMO_EMAIL,)).fetchone()
    if row:
        demo_id = row["id"]
        if DEMO_PASSWORD and not _verify_password(DEMO_PASSWORD, row["password_hash"]):
            conn.execute("UPDATE users SET password_hash=? WHERE id=?",
                         (_hash_password(DEMO_PASSWORD), demo_id))
    else:
        cur = conn.execute(
            "INSERT INTO users (name, email, password_hash, created_at)"
            " VALUES (?, ?, ?, ?)",
            (DEMO_NAME, DEMO_EMAIL, _hash_password(DEMO_PASSWORD or secrets.token_urlsafe(32)), now_iso()))
        conn.commit()
        demo_id = cur.lastrowid
        print(f"Seeded demo user {DEMO_EMAIL}", flush=True)
    conn.execute("UPDATE projects SET user_id=? WHERE user_id IS NULL", (demo_id,))
    conn.commit()
    return demo_id



def log_agent(conn, project_id, run_id, agent, message):
    """Write one visible agent step (Planner / Executor / Verifier)."""
    conn.execute(
        "INSERT INTO agent_logs (project_id, run_id, agent, message, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (project_id, run_id, agent, message, now_iso()),
    )
    conn.commit()
    print(f"[{agent}] {message}", flush=True)


# ---------------------------------------------------------------------------
# Real test tools (Executor)
# ---------------------------------------------------------------------------

USER_AGENT = {
    "User-Agent": ("Mozilla/5.0 (compatible; SiteScore/1.1; "
                   "+https://careerplussitescore.pythonanywhere.com/)"),
    "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
    "Accept-Encoding": "gzip",
    "Accept-Language": "en",
}
FETCH_TIMEOUT = 12
LINK_TIMEOUT = 5
MAX_LINKS = 30
MAX_IMAGES_CHECKED = 10
MAX_BODY_BYTES = 2 * 1024 * 1024


class FetchBlocked(RuntimeError):
    """Target cannot be fetched safely / host or hosting blocked it."""


def _assert_public_url(url):
    """SSRF guard: http(s) only, host must resolve to public IPs only."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise FetchBlocked("Only public http:// or https:// URLs can be audited.")
    host = parsed.hostname.lower()
    if host in ("localhost",) or host.endswith((".local", ".internal")):
        raise FetchBlocked("Local/internal addresses cannot be audited.")
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80),
                                   proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise FetchBlocked(f"Could not resolve {host} — check the URL is correct and the site is online.") from exc
    # Explicit internal ranges. (Not `not ip.is_global`: some hosts/proxies
    # resolve public names into 198.18.0.0/15 or CGNAT space; those are not
    # internal services. IP-literal URLs must still be globally routable.)
    _blocked = [ipaddress.ip_network(n) for n in (
        "0.0.0.0/8", "10.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16",
        "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24", "192.168.0.0/16",
        "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
        "::1/128", "64:ff9b::/96", "100::/64", "2001:db8::/32",
        "fc00::/7", "fe80::/10", "ff00::/8")]
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None and not literal.is_global:
        raise FetchBlocked("Local/private network addresses cannot be audited.")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if any(ip.version == net.version and ip in net for net in _blocked):
            raise FetchBlocked("Local/private network addresses cannot be audited.")
    return parsed


class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _assert_public_url(newurl)  # re-validate every redirect hop
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_GuardedRedirect())


def _read_capped(resp):
    body = resp.read(MAX_BODY_BYTES + 1)[:MAX_BODY_BYTES]
    if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
        try:
            body = gzip.decompress(body)
        except Exception:
            pass
    return body


def _fetch_once(url, timeout):
    _assert_public_url(url)
    req = urllib.request.Request(url, headers=USER_AGENT)
    started = time.monotonic()
    with _OPENER.open(req, timeout=timeout) as resp:
        return (resp.status, dict(resp.headers), _read_capped(resp),
                int((time.monotonic() - started) * 1000), resp.geturl())


class PageAuditParser(HTMLParser):
    """Single-pass audit of a fetched page: title/meta/OG/JSON-LD, headings,
    images, forms + labels, aria attributes, internal/external links, text."""

    def __init__(self, base_url):
        super().__init__()
        self.base_url = base_url
        self.base_host = urllib.parse.urlparse(base_url).netloc
        self.title = ""
        self._in_title = False
        self.description = ""
        self.viewport = ""
        self.lang = ""
        self.charset = ""
        self.canonical = ""
        self.favicon = ""
        self.og = {}
        self.json_ld_count = 0
        self.h1_count = 0
        self.h2_count = 0
        self.images_total = 0
        self.images_missing_alt = 0
        self.img_srcs = []
        self.forms_count = 0
        self.inputs_total = 0
        self.inputs_without_label = 0
        self.labels_count = 0
        self.aria_count = 0
        self.links = []          # same-origin, de-duplicated, in page order
        self._seen_links = set()
        self.external_links = []
        self._seen_external = set()
        self.text_parts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        for key in attrs:
            if key.startswith("aria-"):
                self.aria_count += 1
        if tag == "html":
            self.lang = (attrs.get("lang") or "").strip()
        elif tag == "title":
            self._in_title = True
        elif tag == "meta":
            if attrs.get("charset"):
                self.charset = attrs["charset"].strip()
            elif (attrs.get("http-equiv") or "").lower() == "content-type":
                m = re.search(r"charset=([\w-]+)", attrs.get("content") or "", re.I)
                if m:
                    self.charset = m.group(1)
            name = (attrs.get("name") or "").lower()
            prop = (attrs.get("property") or "").lower()
            if name == "description":
                self.description = attrs.get("content", "")
            elif name == "viewport":
                self.viewport = attrs.get("content", "")
            elif prop.startswith("og:") or name.startswith("twitter:"):
                self.og[prop or name] = attrs.get("content", "")
        elif tag == "link":
            rel = (attrs.get("rel") or "").lower()
            href = (attrs.get("href") or "").strip()
            if "canonical" in rel and href:
                self.canonical = urllib.parse.urljoin(self.base_url, href)
            if ("icon" in rel) and href:
                self.favicon = urllib.parse.urljoin(self.base_url, href)
        elif tag == "script":
            if (attrs.get("type") or "").lower() == "application/ld+json":
                self.json_ld_count += 1
        elif tag == "h1":
            self.h1_count += 1
        elif tag == "h2":
            self.h2_count += 1
        elif tag == "img":
            self.images_total += 1
            if not (attrs.get("alt") or "").strip():
                self.images_missing_alt += 1
            src = (attrs.get("src") or "").strip()
            if src and not src.startswith("data:"):
                self.img_srcs.append(urllib.parse.urljoin(self.base_url, src))
        elif tag == "form":
            self.forms_count += 1
        elif tag == "input":
            if (attrs.get("type") or "").lower() != "hidden":
                self.inputs_total += 1
                if not attrs.get("aria-label") and not attrs.get("aria-labelledby") \
                        and not attrs.get("id"):
                    self.inputs_without_label += 1
        elif tag == "label":
            self.labels_count += 1
        elif tag == "a":
            href = (attrs.get("href") or "").strip()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                return
            absolute = urllib.parse.urljoin(self.base_url, href)
            parsed = urllib.parse.urlparse(absolute)
            if parsed.scheme not in ("http", "https"):
                return
            clean = urllib.parse.urldefrag(absolute)[0]
            if parsed.netloc == self.base_host:
                if clean not in self._seen_links and len(self.links) < MAX_LINKS:
                    self._seen_links.add(clean)
                    self.links.append(clean)
            else:
                if clean not in self._seen_external and len(self.external_links) < 50:
                    self._seen_external.add(clean)
                    self.external_links.append(clean)

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        text = data.strip()
        if text:
            self.text_parts.append(text)


def fetch_url(url, timeout=FETCH_TIMEOUT):
    """Fetch one URL. Returns (status, headers, body, elapsed_ms, final_url).

    On a connection-level https failure, retries once over http (and vice
    versa) so sites with broken TLS / no TLS still get an honest audit.
    Raises FetchBlocked with a plain-language reason when unreachable —
    e.g. free hosting whose outbound whitelist blocks the target host.
    """
    try:
        return _fetch_once(url, timeout)
    except urllib.error.HTTPError as exc:
        body = b""
        try:
            body = _read_capped(exc)
        except Exception:
            pass
        return exc.code, dict(exc.headers or {}), body, 0, exc.geturl() or url
    except FetchBlocked:
        raise
    except Exception as exc:
        parsed = urllib.parse.urlparse(url)
        alt_scheme = "http" if parsed.scheme == "https" else "https"
        alt = urllib.parse.urlunparse(parsed._replace(scheme=alt_scheme))
        try:
            return _fetch_once(alt, timeout)
        except urllib.error.HTTPError as exc2:
            return exc2.code, dict(exc2.headers or {}), b"", 0, exc2.geturl() or alt
        except Exception:
            raise FetchBlocked(
                f"Could not fetch {parsed.hostname}. The site may be offline, "
                "blocking automated checks, or unreachable from this server's "
                "hosting (free hosts only allow some outbound sites). "
                "No score was faked — try again, or audit a different URL."
            ) from exc


def fetch_optional(url, timeout=5):
    """Best-effort fetch for robots.txt / sitemap / favicon. Never raises."""
    try:
        status, _h, body, _ms, _final = fetch_url(url, timeout=timeout)
        return status, body
    except Exception:
        return None, b""


def check_link(url):
    """HEAD a link (fall back to GET); return (ok, status_or_error)."""
    for method in ("HEAD", "GET"):
        try:
            _assert_public_url(url)
            req = urllib.request.Request(url, headers=USER_AGENT, method=method)
            with _OPENER.open(req, timeout=LINK_TIMEOUT) as resp:
                return resp.status < 400, resp.status
        except urllib.error.HTTPError as exc:
            if method == "HEAD" and exc.code in (403, 405, 501):
                continue  # many hosts refuse HEAD; verify with GET
            return exc.code < 400, exc.code
        except Exception:
            continue
    return False, "unreachable"


def check_links_parallel(urls, max_workers=10):
    """Check many URLs at once. Returns {url: (ok, status)}."""
    if not urls:
        return {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        outcomes = list(pool.map(check_link, urls))
    return dict(zip(urls, outcomes))


def audit_target(target_url):
    """Executor's main tool: fetch the page once, audit it, crawl its links
    (in parallel), and probe robots.txt / sitemap.xml / favicon.

    Returns a dict of evidence every check_type below consumes.
    """
    status, headers, body, elapsed_ms, final_url = fetch_url(target_url)
    lowered = {k.lower(): v for k, v in headers.items()}
    page_html = body.decode("utf-8", errors="replace")
    parser = PageAuditParser(final_url)
    parser.feed(page_html)

    parsed = urllib.parse.urlparse(final_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"

    # robots.txt / sitemap.xml probes (best effort, never fatal).
    robots_status, robots_body = fetch_optional(origin + "/robots.txt")
    robots_present = robots_status == 200
    robots_has_sitemap = b"sitemap" in robots_body.lower()
    sitemap_status, _ = fetch_optional(origin + "/sitemap.xml")
    sitemap_present = sitemap_status == 200
    if robots_present and robots_has_sitemap and not sitemap_present:
        # A sitemap URL is advertised in robots.txt — count that as present.
        sitemap_present = True

    # Favicon: the page's declared icon if any, else /favicon.ico.
    fav_url = parser.favicon or (origin + "/favicon.ico")
    fav_status, _ = fetch_optional(fav_url)
    favicon_present = fav_status == 200

    # Parallel link + image checks (max 10 workers).
    broken_links = []
    if status == 200 and parser.links:
        checked = check_links_parallel(parser.links)
        for link in parser.links:
            ok, code = checked.get(link, (False, "unreachable"))
            if not ok:
                broken_links.append({"url": link, "status": code})

    broken_images = []
    img_srcs = [s for s in parser.img_srcs[:MAX_IMAGES_CHECKED]
                if s.startswith(("http://", "https://"))]
    if img_srcs:
        checked_imgs = check_links_parallel(img_srcs)
        for src in img_srcs:
            ok, code = checked_imgs.get(src, (False, "unreachable"))
            if not ok:
                broken_images.append({"url": src, "status": code})

    return {
        "url": final_url,
        "requested_url": target_url,
        "status": status,
        "response_time_ms": elapsed_ms,
        "headers": lowered,
        "page_size_kb": round(len(body) / 1024, 1),
        "title": parser.title.strip(),
        "title_length": len(parser.title.strip()),
        "description": parser.description.strip(),
        "description_length": len(parser.description.strip()),
        "viewport": parser.viewport.strip(),
        "lang": parser.lang,
        "charset": parser.charset,
        "canonical": parser.canonical,
        "favicon": parser.favicon,
        "favicon_present": favicon_present,
        "og": parser.og,
        "og_count": len(parser.og),
        "json_ld_count": parser.json_ld_count,
        "robots_present": robots_present,
        "robots_has_sitemap": robots_has_sitemap,
        "sitemap_present": sitemap_present,
        "h1_count": parser.h1_count,
        "h2_count": parser.h2_count,
        "images_total": parser.images_total,
        "images_missing_alt": parser.images_missing_alt,
        "broken_images": broken_images,
        "forms_count": parser.forms_count,
        "inputs_total": parser.inputs_total,
        "inputs_without_label": parser.inputs_without_label,
        "labels_count": parser.labels_count,
        "aria_count": parser.aria_count,
        "links_checked": parser.links,
        "links_total": len(parser.links),
        "broken_links": broken_links,
        "external_links_total": len(parser.external_links),
        "page_text": " ".join(parser.text_parts),
        "is_https": parsed.scheme == "https",
    }


# ---------------------------------------------------------------------------
# Planner — generate test cases from URL + requirements
# ---------------------------------------------------------------------------

# (title, category, severity, check_type, expected) — 27 base checks.
BASE_CASES = [
    ("Homepage loads", "availability", "high", "homepage_load",
     "Target URL returns HTTP 200"),
    ("Homepage loads fast (under 2 seconds)", "performance", "medium", "response_time",
     "Response time under 2000 ms"),
    ("Page size under 500 KB", "performance", "low", "page_size",
     "HTML page smaller than 500 KB"),
    ("Site is served over HTTPS", "security", "high", "https",
     "URL uses https://"),
    ("Security headers are present", "security", "high", "security_headers",
     "X-Content-Type-Options, X-Frame-Options and CSP are set"),
    ("HSTS header is present", "security", "medium", "hsts",
     "Strict-Transport-Security header is set"),
    ("robots.txt is present", "seo", "low", "robots_txt",
     "Site serves /robots.txt with HTTP 200"),
    ("sitemap.xml is present", "seo", "low", "sitemap",
     "Site serves /sitemap.xml (or advertises one in robots.txt)"),
    ("Favicon is present", "metadata", "low", "favicon",
     "Site serves a favicon (declared <link rel=icon> or /favicon.ico)"),
    ("Canonical link is present", "seo", "low", "canonical",
     "Page has a <link rel=canonical>"),
    ("Open Graph tags are present", "metadata", "low", "og_tags",
     "Page has og:title / og:description (for social sharing)"),
    ("Structured data (JSON-LD) is present", "seo", "low", "structured_data",
     "Page has a <script type=application/ld+json> block"),
    ("lang attribute is present", "accessibility", "medium", "lang_attr",
     "<html> has a lang attribute (e.g. lang=\"en\")"),
    ("Charset is declared", "metadata", "medium", "charset",
     "Page declares a charset (e.g. <meta charset=\"UTF-8\">)"),
    ("Title length is 10–70 characters", "seo", "medium", "title_length",
     "<title> is between 10 and 70 characters"),
    ("Description length is 50–160 characters", "seo", "medium", "description_length",
     "Meta description is between 50 and 160 characters"),
    ("Meta title is present", "seo", "medium", "meta_title",
     "Page has a non-empty <title>"),
    ("Meta description is present", "seo", "low", "meta_description",
     "Page has a meta description"),
    ("H1 heading is present", "seo", "medium", "h1",
     "Page has at least one <h1>"),
    ("Exactly one H1 heading", "seo", "medium", "single_h1",
     "Page has exactly one <h1> (not zero, not several)"),
    ("All internal links return 200", "links", "high", "internal_links",
     "Every same-origin link (up to 30) returns HTTP 200"),
    ("No broken images", "images", "high", "broken_images",
     "Every <img> src (up to 10 checked) returns HTTP 200"),
    ("Images have alt text", "accessibility", "medium", "images_alt",
     "Every <img> has a non-empty alt attribute"),
    ("Form inputs have labels", "forms", "medium", "form_labels",
     "Every visible form input has a label, id or aria-label"),
    ("Forms are present", "functionality", "low", "forms_present",
     "Page contains at least one <form>"),
    ("Viewport meta tag is present (mobile-friendly)", "mobile", "medium", "viewport",
     "Page has a viewport meta tag"),
    ("ARIA attributes are used", "accessibility", "low", "aria_attributes",
     "Page uses at least one aria-* attribute"),
]

# Keyword in requirements -> extra case (title, category, severity, check_type, check_value)
KEYWORD_CASES = [
    (("login", "sign in", "signin"), "Login form is present", "functionality", "high",
     "forms_present", ""),
    (("signup", "sign up", "register", "contact"), "Signup / contact form is present",
     "functionality", "medium", "forms_present", ""),
    (("fast", "performance", "speed", "load time"), "Page loads fast (under 2 seconds)",
     "performance", "medium", "response_time", ""),
    (("secure", "security", "https"), "Site is served over HTTPS",
     "security", "high", "https", ""),
    (("mobile", "responsive"), "Viewport meta tag is present (mobile-friendly)",
     "mobile", "medium", "viewport", ""),
    (("image", "photo", "picture"), "Images have alt text",
     "accessibility", "medium", "images_alt", ""),
    (("link", "navigation", "nav", "menu"), "All internal links return 200",
     "links", "high", "internal_links", ""),
    (("seo", "title", "description", "search"), "Meta title and description are present",
     "seo", "medium", "meta_title_description", ""),
    (("robots",), "robots.txt is present", "seo", "low", "robots_txt", ""),
    (("sitemap",), "sitemap.xml is present", "seo", "low", "sitemap", ""),
    (("favicon", "icon"), "Favicon is present", "metadata", "low", "favicon", ""),
    (("canonical",), "Canonical link is present", "seo", "low", "canonical", ""),
    (("social", "open graph", "og:", "share"), "Open Graph tags are present",
     "metadata", "low", "og_tags", ""),
    (("structured", "schema", "json-ld", "rich result"), "Structured data (JSON-LD) is present",
     "seo", "low", "structured_data", ""),
    (("accessible", "accessibility", "aria", "screen reader"), "ARIA attributes are used",
     "accessibility", "low", "aria_attributes", ""),
    (("label",), "Form inputs have labels", "forms", "medium", "form_labels", ""),
    (("hsts", "transport security"), "HSTS header is present",
     "security", "medium", "hsts", ""),
    (("language", "lang"), "lang attribute is present",
     "accessibility", "medium", "lang_attr", ""),
    (("broken image", "image load"), "No broken images",
     "images", "high", "broken_images", ""),
]


def plan_test_cases(requirements):
    """Planner: base suite + keyword cases + one case per requirement line.

    Requirement lines become keyword-presence cases: the Verifier checks
    whether the line's meaningful words actually appear on the page.
    """
    cases = [dict(zip(
        ("title", "category", "severity", "check_type", "expected"), row))
        for row in BASE_CASES]
    seen_titles = {c["title"] for c in cases}

    req = (requirements or "").strip()
    req_lower = req.lower()

    for keywords, title, category, severity, check_type, _ in KEYWORD_CASES:
        if any(k in req_lower for k in keywords) and title not in seen_titles:
            cases.append({"title": title, "category": category, "severity": severity,
                          "check_type": check_type, "expected": title})
            seen_titles.add(title)

    stopwords = {"the", "and", "for", "with", "should", "must", "page", "site",
                 "website", "user", "users", "when", "that", "this", "have", "has"}
    for line in req.splitlines():
        line = line.strip(" -•\t")
        if len(line) < 4:
            continue
        # If the line matches a known check (e.g. "fast" -> response time,
        # "title" -> meta tags), verify it with that real check instead of
        # merely looking for the words in the page text.
        line_lower = line.lower()
        mapped = None
        for keywords, _t, _c, _s, check_type, _v in KEYWORD_CASES:
            if any(k in line_lower for k in keywords):
                mapped = check_type
                break
        if mapped:
            check_type, check_value = mapped, ""
        else:
            words = [w.strip(".,;:!?()\"'").lower() for w in re.split(r"\s+", line)]
            keywords = [w for w in words if len(w) > 3 and w not in stopwords][:5]
            if not keywords:
                continue
            check_type, check_value = "keyword_presence", ",".join(keywords)
        title = f"Requirement met: {line[:80]}"
        if title in seen_titles:
            continue
        expected = (f"Page mentions: {check_value}" if check_type == "keyword_presence"
                    else f"Verified by '{check_type}' check")
        cases.append({"title": title, "category": "requirement", "severity": "medium",
                      "check_type": check_type, "check_value": check_value,
                      "expected": expected})
        seen_titles.add(title)
        if len(cases) >= 30:
            break
    return cases


# ---------------------------------------------------------------------------
# Verifier — one check function per check_type, each with a fix suggestion
# ---------------------------------------------------------------------------

SECURITY_HEADERS = ["x-content-type-options", "x-frame-options",
                    "content-security-policy"]

# Fix suggestion shown for every failing check.
FIXES = {
    "homepage_load": "Check the server is up, the domain/DNS is correct, and the URL has no typo — then retry.",
    "response_time": "Speed up the page: compress images, enable caching/CDN, and trim render-blocking scripts.",
    "page_size": "Shrink the page under 500 KB: compress/minify HTML, CSS and JS, and lazy-load heavy media.",
    "https": "Serve the site over HTTPS — get a free certificate (e.g. Let's Encrypt) and redirect http:// to https://.",
    "security_headers": "Add security headers on the server: X-Content-Type-Options: nosniff, X-Frame-Options: SAMEORIGIN, and a Content-Security-Policy.",
    "hsts": "Add the header Strict-Transport-Security: max-age=31536000; includeSubDomains on HTTPS responses.",
    "robots_txt": "Add a /robots.txt file at the site root, e.g. 'User-agent: *\\nAllow: /\\nSitemap: https://yoursite/sitemap.xml'.",
    "sitemap": "Generate a sitemap.xml listing your pages and link it from robots.txt (or serve it at /sitemap.xml).",
    "favicon": "Add <link rel=\"icon\" href=\"/favicon.ico\"> in <head> and place a favicon.ico at the site root.",
    "canonical": "Add <link rel=\"canonical\" href=\"https://yoursite/page-url\"> in <head> with the page's own full URL.",
    "og_tags": "Add Open Graph tags in <head>: og:title, og:description, og:image and og:url.",
    "structured_data": "Add a <script type=\"application/ld+json\"> block with Schema.org data (e.g. WebSite / Organization).",
    "lang_attr": "Add a lang attribute: <html lang=\"en\"> (use your page's language code).",
    "charset": "Add <meta charset=\"UTF-8\"> as the first tag inside <head>.",
    "title_length": "Rewrite the <title> to 10–70 characters — short, descriptive, with the main keyword first.",
    "description_length": "Write a meta description of 50–160 characters summarising the page: <meta name=\"description\" content=\"...\">.",
    "meta_title": "Add a <title> inside <head> describing the page.",
    "meta_description": "Add <meta name=\"description\" content=\"A one-sentence summary of this page.\"> in <head>.",
    "meta_title_description": "Add both a <title> and a <meta name=\"description\"> in <head>.",
    "h1": "Add one <h1> near the top of the page with the page's main heading.",
    "single_h1": "Use exactly one <h1> per page — change extra H1s to <h2>.",
    "internal_links": "Fix or remove the broken internal link(s) listed in the details.",
    "broken_images": "Fix the broken <img> src(s): correct the file path or re-upload the missing image.",
    "images_alt": "Add a descriptive alt attribute to every <img>, e.g. <img src=\"...\" alt=\"Team photo\">.",
    "form_labels": "Give every input a label: <label for=\"email\">Email</label><input id=\"email\"> or an aria-label.",
    "forms_present": "Add a <form> to the page if users should be able to submit anything (contact, login, search).",
    "viewport": "Add <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"> in <head>.",
    "aria_attributes": "Add aria attributes where needed, e.g. aria-label on icon buttons and aria-expanded on menus.",
    "keyword_presence": "Add the missing keyword(s) to the page's visible text.",
}


def verify_case(case, evidence):
    """Return (passed: bool, details: str, fix: str) for one test case.

    fix is the FIXES entry for the check when it fails, else ''.
    """
    check = case["check_type"]
    ok, details = True, ""
    if check == "homepage_load":
        ok = evidence["status"] == 200
        details = f"HTTP {evidence['status']} from {evidence['url']}"
    elif check == "response_time":
        ms = evidence["response_time_ms"]
        ok = ms < 2000
        details = f"Response time {ms} ms (limit 2000 ms)"
    elif check == "page_size":
        kb = evidence["page_size_kb"]
        ok = kb < 500
        details = f"Page size {kb} KB (limit 500 KB)"
    elif check == "https":
        ok = evidence["is_https"]
        details = "Served over HTTPS" if ok else "Not served over HTTPS"
    elif check == "security_headers":
        missing = [h for h in SECURITY_HEADERS if h not in evidence["headers"]]
        ok = not missing
        details = ("X-Content-Type-Options, X-Frame-Options and CSP all present" if ok
                   else f"Missing security headers: {', '.join(missing)}")
    elif check == "hsts":
        ok = "strict-transport-security" in evidence["headers"]
        details = ("HSTS header present" if ok
                   else "No Strict-Transport-Security header found")
    elif check == "robots_txt":
        ok = evidence["robots_present"]
        details = "robots.txt served (HTTP 200)" if ok else "No /robots.txt (not HTTP 200)"
    elif check == "sitemap":
        ok = evidence["sitemap_present"]
        details = "sitemap.xml found" if ok else "No /sitemap.xml and none advertised in robots.txt"
    elif check == "favicon":
        ok = evidence["favicon_present"]
        details = "Favicon served (HTTP 200)" if ok else "No favicon found (declared icon or /favicon.ico)"
    elif check == "canonical":
        ok = bool(evidence["canonical"])
        details = (f"Canonical: {evidence['canonical']}" if ok
                   else "No <link rel=canonical> found")
    elif check == "og_tags":
        og = evidence["og"]
        ok = bool(og.get("og:title")) and bool(og.get("og:description"))
        details = (f"Open Graph tags present ({evidence['og_count']} og:/twitter: tags)" if ok
                   else f"Open Graph incomplete — found {evidence['og_count']} og:/twitter: tags, need og:title + og:description")
    elif check == "structured_data":
        n = evidence["json_ld_count"]
        ok = n >= 1
        details = f"Found {n} JSON-LD block(s)" if ok else "No <script type=application/ld+json> found"
    elif check == "lang_attr":
        ok = bool(evidence["lang"])
        details = f"lang=\"{evidence['lang']}\"" if ok else "No lang attribute on <html>"
    elif check == "charset":
        ok = bool(evidence["charset"])
        details = f"Charset: {evidence['charset']}" if ok else "No charset declared"
    elif check == "title_length":
        n = evidence["title_length"]
        ok = 10 <= n <= 70
        details = f"Title is {n} characters (ideal 10–70)"
    elif check == "description_length":
        n = evidence["description_length"]
        ok = 50 <= n <= 160
        details = f"Description is {n} characters (ideal 50–160)"
    elif check == "meta_title":
        ok = bool(evidence["title"])
        details = (f"Title: \"{evidence['title'][:80]}\"" if ok else "No <title> found")
    elif check == "meta_description":
        ok = bool(evidence["description"])
        details = (f"Description: \"{evidence['description'][:100]}\""
                   if ok else "No meta description found")
    elif check == "meta_title_description":
        ok = bool(evidence["title"]) and bool(evidence["description"])
        details = (f"Title: \"{evidence['title'][:60]}\"; "
                   f"description: \"{evidence['description'][:60]}\""
                   if ok else
                   f"Title present: {bool(evidence['title'])}; "
                   f"description present: {bool(evidence['description'])}")
    elif check == "h1":
        n = evidence["h1_count"]
        ok = n >= 1
        details = f"Found {n} <h1> heading(s)"
    elif check == "single_h1":
        n = evidence["h1_count"]
        ok = n == 1
        details = f"Found {n} <h1> heading(s) (exactly 1 expected)"
    elif check == "internal_links":
        broken = evidence["broken_links"]
        if not evidence["links_total"]:
            ok, details = True, "No same-origin links found to check"
        elif broken:
            shown = "; ".join(f"{b['url']} -> {b['status']}" for b in broken[:5])
            ok, details = False, f"{len(broken)} of {evidence['links_total']} links broken: {shown}"
        else:
            ok, details = True, f"All {evidence['links_total']} internal links returned 200"
    elif check == "broken_images":
        broken = evidence["broken_images"]
        if not evidence["images_total"]:
            ok, details = True, "No images on the page"
        elif broken:
            shown = "; ".join(f"{b['url']} -> {b['status']}" for b in broken[:5])
            ok, details = False, f"{len(broken)} image(s) broken: {shown}"
        else:
            ok, details = True, f"All {evidence['images_total']} image(s) load OK"
    elif check == "images_alt":
        total, missing = evidence["images_total"], evidence["images_missing_alt"]
        if total == 0:
            ok, details = True, "No images on the page"
        else:
            ok = missing == 0
            details = f"{total - missing} of {total} images have alt text" + (
                f"; {missing} missing alt text" if missing else "")
    elif check == "form_labels":
        if not evidence["forms_count"]:
            ok, details = True, "No forms on the page — nothing to label"
        else:
            missing = evidence["inputs_without_label"]
            ok = missing == 0
            details = (f"All {evidence['inputs_total']} input(s) labelled" if ok
                       else f"{missing} of {evidence['inputs_total']} input(s) without a label/id/aria-label")
    elif check == "forms_present":
        n = evidence["forms_count"]
        ok = n >= 1
        details = f"Found {n} form(s) on the page"
    elif check == "viewport":
        ok = bool(evidence["viewport"])
        details = (f"Viewport: {evidence['viewport']}" if ok
                   else "No viewport meta tag found")
    elif check == "aria_attributes":
        n = evidence["aria_count"]
        ok = n >= 1
        details = f"Found {n} aria-* attribute(s)" if ok else "No aria-* attributes found"
    elif check == "keyword_presence":
        keywords = [k for k in (case["check_value"] or "").split(",") if k]
        text = evidence["page_text"].lower()
        found = [k for k in keywords if k.lower() in text]
        missing = [k for k in keywords if k.lower() not in text]
        ok = not missing
        details = (f"Keywords found: {', '.join(found) or 'none'}"
                   + (f"; missing: {', '.join(missing)}" if missing else ""))
    else:
        return False, f"Unknown check type: {check}", FIXES.get(check, "")
    return ok, details, ("" if ok else FIXES.get(check, ""))


# ---------------------------------------------------------------------------
# Scoring — weighted by severity, 0-100, Grade A-F, per-category scores
# ---------------------------------------------------------------------------

SEVERITY_WEIGHT = {"high": 3, "medium": 2, "low": 1}


def grade_for(score):
    if score >= 90:
        return "A"
    if score >= 80:
        return "B"
    if score >= 70:
        return "C"
    if score >= 60:
        return "D"
    return "F"


def compute_scores(scored):
    """scored: list of dicts with category, severity, status ('pass'/'fail').

    Returns (score_0_100, grade, {category: pct})."""
    if not scored:
        return 0.0, "F", {}
    total_w = sum(SEVERITY_WEIGHT.get(s.get("severity", "medium"), 2) for s in scored)
    earned_w = sum(SEVERITY_WEIGHT.get(s.get("severity", "medium"), 2)
                   for s in scored if s.get("status") == "pass")
    score = round(100.0 * earned_w / total_w, 1) if total_w else 0.0
    by_cat = {}
    for s in scored:
        cat = s.get("category", "general")
        by_cat.setdefault(cat, [0, 0])
        by_cat[cat][1] += 1
        if s.get("status") == "pass":
            by_cat[cat][0] += 1
    category_scores = {c: round(100.0 * p / t, 1) if t else 0.0
                       for c, (p, t) in sorted(by_cat.items())}
    return score, grade_for(score), category_scores


# ---------------------------------------------------------------------------
# Service layer (used by the HTTP handlers and by seeding)
# ---------------------------------------------------------------------------

def get_project(conn, project_id, user_id=None):
    if user_id is None:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    else:
        row = conn.execute("SELECT * FROM projects WHERE id = ? AND user_id = ?",
                           (project_id, user_id)).fetchone()
    return dict(row) if row else None


def generate_cases(conn, project, run_id=None):
    """Planner step: (re)build the project's test cases from its requirements."""
    cases = plan_test_cases(project["requirements"])
    log_agent(conn, project["id"], run_id, "Planner",
              f"Analysing {project['target_url']} and requirements "
              f"({len(project['requirements'] or '')} chars)…")
    conn.execute("DELETE FROM test_cases WHERE project_id = ?", (project["id"],))
    for case in cases:
        conn.execute(
            "INSERT INTO test_cases (project_id, title, category, severity,"
            " check_type, check_value, expected, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (project["id"], case["title"], case["category"], case["severity"],
             case["check_type"], case.get("check_value", ""), case["expected"], now_iso()))
    conn.commit()
    log_agent(conn, project["id"], run_id, "Planner",
              f"Generated {len(cases)} test cases: "
              + ", ".join(c["title"] for c in cases[:6])
              + ("…" if len(cases) > 6 else ""))
    return cases


def run_suite(conn, project):
    """Full agentic run: Planner -> Executor -> Verifier, all logged.

    Returns the run id. Scores the run (weighted 0-100 + Grade A-F) and
    stores score / grade / per-category scores on the test_runs row.
    """
    started = now_iso()
    cur = conn.execute(
        "INSERT INTO test_runs (project_id, status, started_at, total, passed, failed)"
        " VALUES (?, 'running', ?, 0, 0, 0)", (project["id"], started))
    run_id = cur.lastrowid
    conn.commit()

    log_agent(conn, project["id"], run_id, "Planner",
              f"Starting run #{run_id} for '{project['name']}' "
              f"against {project['target_url']}")
    cases = conn.execute(
        "SELECT * FROM test_cases WHERE project_id = ? ORDER BY id",
        (project["id"],)).fetchall()
    if not cases:
        generate_cases(conn, project, run_id=run_id)
        cases = conn.execute(
            "SELECT * FROM test_cases WHERE project_id = ? ORDER BY id",
            (project["id"],)).fetchall()
    else:
        log_agent(conn, project["id"], run_id, "Planner",
                  f"Using {len(cases)} existing test cases")

    # Executor: gather evidence once, reuse it for every case.
    log_agent(conn, project["id"], run_id, "Executor",
              f"Fetching {project['target_url']}…")
    try:
        evidence = audit_target(project["target_url"])
    except Exception as exc:
        log_agent(conn, project["id"], run_id, "Executor",
                  f"Fetch failed: {exc}")
        conn.execute(
            "UPDATE test_runs SET status='failed', finished_at=?, score=0, grade='F',"
            " category_scores='{}' WHERE id=?",
            (now_iso(), run_id))
        conn.commit()
        raise

    log_agent(conn, project["id"], run_id, "Executor",
              f"Fetched in {evidence['response_time_ms']} ms (HTTP {evidence['status']}, "
              f"{evidence['page_size_kb']} KB); found {evidence['links_total']} internal links, "
              f"{evidence['external_links_total']} external links, "
              f"{evidence['images_total']} images, {evidence['forms_count']} forms, "
              f"{evidence['h1_count']} H1; robots.txt: {evidence['robots_present']}, "
              f"sitemap: {evidence['sitemap_present']}, favicon: {evidence['favicon_present']}")
    if evidence["broken_links"]:
        log_agent(conn, project["id"], run_id, "Executor",
                  f"Crawl found {len(evidence['broken_links'])} broken link(s)")
    if evidence["broken_images"]:
        log_agent(conn, project["id"], run_id, "Executor",
                  f"Crawl found {len(evidence['broken_images'])} broken image(s)")

    # Verifier: one verdict (+ fix) per case.
    passed = failed = 0
    scored = []
    for case in cases:
        case = dict(case)
        t0 = time.monotonic()
        ok, details, fix = verify_case(case, evidence)
        duration_ms = int((time.monotonic() - t0) * 1000)
        status = "pass" if ok else "fail"
        if ok:
            passed += 1
        else:
            failed += 1
        scored.append({"category": case["category"], "severity": case["severity"],
                       "status": status})
        conn.execute(
            "INSERT INTO results (run_id, test_case_id, test_case_title, status,"
            " severity, details, duration_ms, created_at, fix)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, case["id"], case["title"], status, case["severity"],
             details, duration_ms, now_iso(), fix))
        log_agent(conn, project["id"], run_id, "Verifier",
                  f"{'PASS' if ok else 'FAIL'} [{case['severity']}] {case['title']} — {details}"
                  + (f" | Fix: {fix}" if fix else ""))
    conn.commit()

    score, grade, category_scores = compute_scores(scored)
    conn.execute(
        "UPDATE test_runs SET status='completed', finished_at=?, total=?, passed=?, failed=?,"
        " score=?, grade=?, category_scores=? WHERE id=?",
        (now_iso(), len(cases), passed, failed, score, grade,
         json.dumps(category_scores), run_id))
    conn.commit()
    log_agent(conn, project["id"], run_id, "Verifier",
              f"Run #{run_id} complete: {passed} passed, {failed} failed "
              f"out of {len(cases)} cases — Score {score}/100 (Grade {grade})")
    return run_id


def run_to_dict(conn, run_row):
    run = dict(run_row)
    results = [dict(r) for r in conn.execute(
        "SELECT * FROM results WHERE run_id = ? ORDER BY id", (run["id"],))]
    logs = [dict(r) for r in conn.execute(
        "SELECT * FROM agent_logs WHERE run_id = ? ORDER BY id", (run["id"],))]
    run["results"] = results
    run["agent_logs"] = logs
    # category_scores is stored as a JSON string; expose it as an object.
    raw = run.get("category_scores")
    if isinstance(raw, str):
        try:
            run["category_scores"] = json.loads(raw)
        except ValueError:
            run["category_scores"] = {}
    elif raw is None:
        run["category_scores"] = {}
    return run


def seed_demo():
    """First-run seed: demo user + demo project on example.com with a run."""
    conn = connect()
    try:
        demo_id = seed_demo_user(conn)
        seed_admin_user(conn)
        # A previous server killed mid-run leaves a 'running' row forever;
        # mark it failed so stats/history stay honest, then re-run if needed.
        conn.execute(
            "UPDATE test_runs SET status='failed', finished_at=? WHERE status='running'",
            (now_iso(),))
        conn.commit()
        count = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        if not count:
            print("Seeding demo project (example.com)…", flush=True)
            conn.execute(
                "INSERT INTO projects (user_id, name, target_url, requirements, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (demo_id, "Example.com Demo", "https://example.com",
                 "Homepage must load fast and be secure.\n"
                 "All internal links must work.\n"
                 "Images must have alt text for accessibility.\n"
                 "Page must have a title and description for SEO.",
                 now_iso()))
            conn.commit()
        row = conn.execute("SELECT * FROM projects WHERE user_id=? ORDER BY id LIMIT 1",
                           (demo_id,)).fetchone() or conn.execute(
            "SELECT * FROM projects ORDER BY id LIMIT 1").fetchone()
        project = dict(row)
        completed = conn.execute(
            "SELECT COUNT(*) FROM test_runs WHERE project_id=? AND status='completed'",
            (project["id"],)).fetchone()[0]
        if completed:
            return
        if not conn.execute(
                "SELECT COUNT(*) FROM test_cases WHERE project_id=?",
                (project["id"],)).fetchone()[0]:
            generate_cases(conn, project)
        try:
            run_suite(conn, project)
            print("Demo run completed.", flush=True)
        except Exception as exc:  # offline seed: keep project + cases, no run
            print(f"Demo run failed ({exc}); project and cases are seeded.", flush=True)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# HTTP layer
# ---------------------------------------------------------------------------

def normalize_url(raw):
    raw = str(raw or "").strip()
    if not raw:
        raise ValueError("target_url is required")
    if not re.match(r"^https?://", raw, re.IGNORECASE):
        raw = "https://" + raw
    parsed = urllib.parse.urlparse(raw)
    if not parsed.hostname or "." not in parsed.hostname:
        raise ValueError("Enter a valid website URL, e.g. https://example.com")
    if parsed.username or parsed.password:
        raise ValueError("URLs with embedded credentials are not allowed")
    return raw


def build_report_html(project, run):
    """Printable HTML report for a project's latest run."""
    esc = html_lib.escape
    score = run.get("score")
    grade = run.get("grade") or "–"
    score_txt = f"{score}/100" if score is not None else "–"
    cat_scores = run.get("category_scores") or {}
    results = run.get("results") or []
    failures = [r for r in results if r.get("status") == "fail"]
    passes = [r for r in results if r.get("status") == "pass"]
    grade_class = {"A": "grade-a", "B": "grade-b", "C": "grade-c",
                   "D": "grade-d", "F": "grade-f"}.get(grade, "grade-f")

    cat_rows = "".join(
        f'<div class="cat-row"><span class="cat-name">{esc(cat)}</span>'
        f'<div class="bar"><div class="bar-fill" style="width:{pct}%"></div></div>'
        f'<span class="cat-pct">{pct}%</span></div>'
        for cat, pct in sorted(cat_scores.items()))
    fail_rows = "".join(
        f'<tr><td>{esc(r["test_case_title"])}</td>'
        f'<td><span class="badge sev-{esc(r.get("severity", "medium"))}">{esc(r.get("severity", ""))}</span></td>'
        f'<td>{esc(r.get("details", ""))}</td>'
        f'<td>{esc(r.get("fix") or "—")}</td></tr>'
        for r in failures)
    pass_items = "".join(f"<li>✓ {esc(r['test_case_title'])}</li>" for r in passes)

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SiteScore Report — {esc(project['name'])}</title>
<style>
body{{font-family:system-ui,sans-serif;max-width:900px;margin:2rem auto;padding:0 1rem;color:#111}}
h1{{font-size:1.6rem}} .muted{{color:#666}}
.scorebox{{display:flex;gap:1rem;align-items:center;border:2px solid #ddd;border-radius:12px;padding:1rem;margin:1rem 0}}
.grade{{font-size:3rem;font-weight:800;width:90px;height:90px;border-radius:50%;display:flex;align-items:center;justify-content:center;color:#fff}}
.grade-a{{background:#16a34a}} .grade-b{{background:#65a30d}} .grade-c{{background:#ca8a04}}
.grade-d{{background:#ea580c}} .grade-f{{background:#dc2626}}
.cat-row{{display:flex;align-items:center;gap:.5rem;margin:.35rem 0}}
.cat-name{{width:140px;text-transform:capitalize}} .cat-pct{{width:48px;text-align:right}}
.bar{{flex:1;height:12px;background:#eee;border-radius:6px;overflow:hidden}}
.bar-fill{{height:100%;background:#2563eb}}
table{{width:100%;border-collapse:collapse;font-size:.9rem;margin-top:.5rem}}
th,td{{text-align:left;padding:.5rem;border-bottom:1px solid #ddd;vertical-align:top}}
.badge{{border-radius:999px;padding:.1rem .6rem;font-size:.8rem;font-weight:700}}
.sev-high{{background:#fee2e2}} .sev-medium{{background:#fef3c7}} .sev-low{{background:#dbeafe}}
@media print{{button{{display:none}}}}
@media (max-width:560px){{body{{margin:1rem auto}}h1{{font-size:1.3rem}}.scorebox{{flex-wrap:wrap}}.grade{{width:72px;height:72px;font-size:2.2rem}}.cat-name{{width:96px}}table{{display:block;overflow-x:auto}}th,td{{white-space:normal;min-width:90px}}}}
p.muted{{overflow-wrap:anywhere}}
</style></head><body>
<button onclick="window.print()">Print / Save as PDF</button>
<h1>SiteScore Report — {esc(project['name'])}</h1>
<p class="muted">{esc(project['target_url'])} · Run #{run['id']} · {esc(run.get('started_at') or '')}</p>
<div class="scorebox"><div class="grade {grade_class}">{esc(grade)}</div>
<div><strong style="font-size:1.5rem">Score {esc(score_txt)}</strong><br>
{run.get('passed', 0)} passed · {run.get('failed', 0)} failed · {run.get('total', 0)} checks</div></div>
<h2>Scores by category</h2>{cat_rows or '<p class="muted">No category scores yet.</p>'}
<h2>Failures &amp; fixes ({len(failures)})</h2>
{f'<table><thead><tr><th>Check</th><th>Severity</th><th>Details</th><th>Fix</th></tr></thead><tbody>{fail_rows}</tbody></table>' if failures else '<p>No failures — every check passed.</p>'}
<h2>Passed checks ({len(passes)})</h2><ul>{pass_items}</ul>
<p class="muted">Generated by SiteScore · by CareerPlus+ · Python stdlib only · Planner → Executor → Verifier</p>
</body></html>"""


_RATE = {}
_RATE_LOCK = threading.Lock()


def _rate_limited(key, limit, window=3600):
    now = time.time()
    with _RATE_LOCK:
        hits = [t for t in _RATE.get(key, []) if now - t < window]
        if len(hits) >= limit:
            _RATE[key] = hits
            return True
        hits.append(now)
        _RATE[key] = hits
        return False


def guest_audit(raw_url):
    """No-login audit: same 27 checks + score, nothing stored."""
    target = normalize_url(raw_url)
    evidence = audit_target(target)
    results, scored = [], []
    for title, category, severity, check_type, expected in BASE_CASES:
        case = {"title": title, "category": category, "severity": severity,
                "check_type": check_type, "check_value": "", "expected": expected}
        ok, details, fix = verify_case(case, evidence)
        results.append({"title": title, "category": category, "severity": severity,
                        "status": "pass" if ok else "fail", "details": details,
                        "fix": fix})
        scored.append({"category": category, "severity": severity,
                       "status": "pass" if ok else "fail"})
    score, grade, category_scores = compute_scores(scored)
    return {"url": evidence["url"], "requested_url": target, "score": score,
            "grade": grade, "passed": sum(1 for r in results if r["status"] == "pass"),
            "failed": sum(1 for r in results if r["status"] == "fail"),
            "total": len(results), "category_scores": category_scores,
            "response_time_ms": evidence["response_time_ms"],
            "http_status": evidence["status"], "results": results}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    # -- helpers ------------------------------------------------------------
    def _security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; "
                         "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                         "connect-src 'self'; frame-ancestors 'self'")
        if (self.headers.get("X-Forwarded-Proto") or "").lower() == "https":
            self.send_header("Strict-Transport-Security", "max-age=31536000")

    def _send_json(self, status, payload, extra_headers=None):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self._security_headers()
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _session_token(self):
        raw = self.headers.get("Cookie") or ""
        try:
            jar = SimpleCookie()
            jar.load(raw)
        except Exception:
            return None
        morsel = jar.get(SESSION_COOKIE)
        return morsel.value if morsel else None

    def _current_user(self):
        """Return the logged-in user dict, or None. Opens/closes its own conn."""
        token = self._session_token()
        if not token:
            return None
        conn = connect()
        try:
            row = conn.execute(
                "SELECT u.* FROM users u JOIN sessions s ON s.user_id=u.id "
                "WHERE s.token=? AND s.expires > ?", (token, now_iso())).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def _require_auth(self):
        user = self._current_user()
        if not user:
            self._send_json(401, {"error": "Login required"})
            return None
        return user

    def _send_html(self, status, page):
        body = page.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path, content_type):
        with open(path, "rb") as fh:
            body = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=3600")
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("Bad Content-Length")
        if length > 65536:
            raise ValueError("Request body too large")
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ValueError("Request body is not valid JSON")
        if not isinstance(data, dict):
            raise ValueError("Request body must be a JSON object")
        return data

    def _client_ip(self):
        # PythonAnywhere/WSGI passes the real client IP via X-Real-IP (wsgi.py).
        return (self.headers.get("X-Real-IP") or self.client_address[0] or "?").strip()

    def log_message(self, fmt, *args):  # keep the console readable
        print(f"{self.address_string()} {fmt % args}", flush=True)

    # -- routing ------------------------------------------------------------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]

        try:
            if not parts:
                return self._send_file(os.path.join(PUBLIC_DIR, "index.html"), "text/html; charset=utf-8")
            if parts[0] == "api":
                return self._handle_api_get(parts)
            if parts == ["favicon.ico"]:
                return self._send_file(os.path.join(PUBLIC_DIR, "favicon.png"), "image/png")
            # Static frontend files.
            filename = os.path.abspath(os.path.join(PUBLIC_DIR, *parts))
            if os.path.isfile(filename) and os.path.commonpath([filename, PUBLIC_DIR]) == PUBLIC_DIR:
                ctype = {".css": "text/css", ".js": "text/javascript",
                         ".png": "image/png", ".ico": "image/x-icon",
                         ".svg": "image/svg+xml", ".txt": "text/plain; charset=utf-8",
                         ".xml": "application/xml"}.get(
                    os.path.splitext(filename)[1].lower(), "text/html; charset=utf-8")
                return self._send_file(filename, ctype)
            return self._send_json(404, {"error": "Not found"})
        except FileNotFoundError:
            return self._send_json(404, {"error": "Not found"})
        except Exception as exc:
            return self._send_json(500, {"error": str(exc)})

    def _handle_api_get(self, parts):
        # GET /api/health — public
        if parts == ["api", "health"]:
            conn = connect()
            try:
                conn.execute("SELECT 1").fetchone()
                return self._send_json(200, {"status": "ok", "service": "sitescore",
                                             "version": VERSION, "time": now_iso()})
            finally:
                conn.close()

        # GET /api/auth/me
        if parts == ["api", "auth", "me"]:
            user = self._require_auth()
            if not user:
                return
            return self._send_json(200, {"user": _public_user(user)})

        # All other /api/* endpoints require a valid session.
        user = self._require_auth()
        if not user:
            return

        # GET /api/profile — own profile + totals
        if parts == ["api", "profile"]:
            conn = connect()
            try:
                total_projects = conn.execute("SELECT COUNT(*) FROM projects WHERE user_id=?", (user["id"],)).fetchone()[0]
                total_runs = conn.execute("SELECT COUNT(*) FROM test_runs WHERE project_id IN (SELECT id FROM projects WHERE user_id=?)", (user["id"],)).fetchone()[0]
                scores = [r[0] for r in conn.execute("SELECT score FROM test_runs WHERE status='completed' AND score IS NOT NULL AND project_id IN (SELECT id FROM projects WHERE user_id=?)", (user["id"],)).fetchall() if r[0] is not None]
                return self._send_json(200, {"user": _public_user(user),
                    "total_projects": total_projects, "total_runs": total_runs,
                    "best_score": max(scores) if scores else None,
                    "avg_score": round(sum(scores)/len(scores), 1) if scores else None})
            finally:
                conn.close()

        # GET /api/reports — all runs across my projects
        if parts == ["api", "reports"]:
            conn = connect()
            try:
                rows = conn.execute(
                    "SELECT t.*, p.name AS project_name, p.target_url AS target_url FROM test_runs t "
                    "JOIN projects p ON t.project_id=p.id WHERE p.user_id=? ORDER BY t.id DESC",
                    (user["id"],)).fetchall()
                return self._send_json(200, {"runs": [dict(r) for r in rows]})
            finally:
                conn.close()

        # Admin endpoints — 403 unless the caller is an admin
        if parts[:2] == ["api", "admin"]:
            if not user.get("is_admin"):
                return self._send_json(403, {"error": "Admin only"})
            conn = connect()
            try:
                if parts == ["api", "admin", "stats"]:
                    total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
                    total_projects = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
                    total_runs = conn.execute("SELECT COUNT(*) FROM test_runs").fetchone()[0]
                    scores = [r[0] for r in conn.execute("SELECT score FROM test_runs WHERE status='completed' AND score IS NOT NULL").fetchall() if r[0] is not None]
                    recent = [dict(r) for r in conn.execute("SELECT id, name, email, is_admin, created_at FROM users ORDER BY id DESC LIMIT 5")]
                    return self._send_json(200, {"total_users": total_users,
                        "total_projects": total_projects, "total_runs": total_runs,
                        "avg_score": round(sum(scores)/len(scores), 1) if scores else None,
                        "recent_users": recent})
                if parts == ["api", "admin", "users"]:
                    rows = conn.execute(
                        "SELECT u.id, u.name, u.email, u.is_admin, u.created_at, "
                        "(SELECT COUNT(*) FROM projects p WHERE p.user_id=u.id) AS project_count "
                        "FROM users u ORDER BY u.id").fetchall()
                    return self._send_json(200, {"users": [dict(r) for r in rows]})
            finally:
                conn.close()
            return self._send_json(404, {"error": "Not found"})

        # GET /api/stats
        if parts == ["api", "stats"]:
            conn = connect()
            try:
                total_runs = conn.execute("SELECT COUNT(*) FROM test_runs WHERE project_id IN (SELECT id FROM projects WHERE user_id=?)", (user["id"],)).fetchone()[0]
                total_results = conn.execute("SELECT COUNT(*) FROM results r JOIN test_runs t ON r.run_id=t.id JOIN projects p ON t.project_id=p.id WHERE p.user_id=?", (user["id"],)).fetchone()[0]
                passed = conn.execute(
                    "SELECT COUNT(*) FROM results r JOIN test_runs t ON r.run_id=t.id JOIN projects p ON t.project_id=p.id WHERE p.user_id=? AND r.status='pass'", (user["id"],)).fetchone()[0]
                failed = conn.execute(
                    "SELECT COUNT(*) FROM results r JOIN test_runs t ON r.run_id=t.id JOIN projects p ON t.project_id=p.id WHERE p.user_id=? AND r.status='fail'", (user["id"],)).fetchone()[0]
                # Open failures = failures in each project's latest completed run.
                open_failures = 0
                for (pid,) in conn.execute("SELECT id FROM projects WHERE user_id=?", (user["id"],)):
                    row = conn.execute(
                        "SELECT failed FROM test_runs WHERE project_id=? "
                        "AND status='completed' ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
                    if row:
                        open_failures += row[0]
                pass_rate = round(passed / total_results * 100, 1) if total_results else 0
                # v2: average + best score across completed runs that have one.
                score_rows = conn.execute(
                    "SELECT score FROM test_runs WHERE status='completed' AND score IS NOT NULL"
                    " AND project_id IN (SELECT id FROM projects WHERE user_id=?)",
                    (user["id"],)).fetchall()
                scores = [r[0] for r in score_rows if r[0] is not None]
                avg_score = round(sum(scores) / len(scores), 1) if scores else None
                best_score = max(scores) if scores else None
                return self._send_json(200, {
                    "total_projects": conn.execute("SELECT COUNT(*) FROM projects WHERE user_id=?", (user["id"],)).fetchone()[0],
                    "total_runs": total_runs, "total_results": total_results,
                    "passed": passed, "failed": failed,
                    "pass_rate": pass_rate, "open_failures": open_failures,
                    "avg_score": avg_score, "best_score": best_score,
                    "avg_grade": grade_for(avg_score) if avg_score is not None else None})
            finally:
                conn.close()

        # GET /api/projects
        if parts == ["api", "projects"]:
            conn = connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM projects WHERE user_id=? ORDER BY id DESC",
                    (user["id"],)).fetchall()
                projects = []
                for row in rows:
                    p = dict(row)
                    p["test_case_count"] = conn.execute(
                        "SELECT COUNT(*) FROM test_cases WHERE project_id=?",
                        (p["id"],)).fetchone()[0]
                    p["run_count"] = conn.execute(
                        "SELECT COUNT(*) FROM test_runs WHERE project_id=?",
                        (p["id"],)).fetchone()[0]
                    last = conn.execute(
                        "SELECT * FROM test_runs WHERE project_id=? ORDER BY id DESC LIMIT 1",
                        (p["id"],)).fetchone()
                    p["last_run"] = dict(last) if last else None
                    projects.append(p)
                return self._send_json(200, {"projects": projects})
            finally:
                conn.close()

        # /api/projects/{id}/...
        if len(parts) >= 3 and parts[0] == "api" and parts[1] == "projects":
            try:
                project_id = int(parts[2])
            except ValueError:
                return self._send_json(400, {"error": "Invalid project id"})
            conn = connect()
            try:
                project = get_project(conn, project_id, user["id"])
                if not project:
                    return self._send_json(404, {"error": "Project not found"})

                if len(parts) == 3:  # GET /api/projects/{id}
                    project["test_cases"] = [dict(r) for r in conn.execute(
                        "SELECT * FROM test_cases WHERE project_id=? ORDER BY id",
                        (project_id,))]
                    project["agent_logs"] = [dict(r) for r in conn.execute(
                        "SELECT * FROM agent_logs WHERE project_id=? ORDER BY id DESC LIMIT 50",
                        (project_id,))]
                    return self._send_json(200, project)

                if len(parts) == 4 and parts[3] == "runs":
                    runs = [dict(r) for r in conn.execute(
                        "SELECT * FROM test_runs WHERE project_id=? ORDER BY id DESC",
                        (project_id,))]
                    return self._send_json(200, {"runs": runs})

                if len(parts) == 5 and parts[3] == "runs":
                    try:
                        run_id = int(parts[4])
                    except ValueError:
                        return self._send_json(400, {"error": "Invalid run id"})
                    row = conn.execute(
                        "SELECT * FROM test_runs WHERE id=? AND project_id=?",
                        (run_id, project_id)).fetchone()
                    if not row:
                        return self._send_json(404, {"error": "Run not found"})
                    return self._send_json(200, run_to_dict(conn, row))

                if len(parts) == 4 and parts[3] == "report":
                    row = conn.execute(
                        "SELECT * FROM test_runs WHERE project_id=? AND status='completed'"
                        " ORDER BY id DESC LIMIT 1", (project_id,)).fetchone()
                    if not row:
                        return self._send_html(200, build_report_html(
                            project, {"id": 0, "score": None, "grade": "–",
                                      "started_at": "", "passed": 0, "failed": 0,
                                      "total": 0, "results": [], "category_scores": {}}))
                    return self._send_html(200, build_report_html(project, run_to_dict(conn, row)))

                if len(parts) == 4 and parts[3] == "export":
                    data = dict(project)
                    data["test_cases"] = [dict(r) for r in conn.execute(
                        "SELECT * FROM test_cases WHERE project_id=? ORDER BY id", (project_id,))]
                    data["runs"] = []
                    for r in conn.execute(
                            "SELECT * FROM test_runs WHERE project_id=? ORDER BY id",
                            (project_id,)):
                        data["runs"].append(run_to_dict(conn, r))
                    body = json.dumps(data, indent=2).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Disposition",
                                     f'attachment; filename="sitescore-project-{project_id}.json"')
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
            finally:
                conn.close()

        return self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        try:
            body = self._read_json()
        except ValueError as exc:
            return self._send_json(400, {"error": str(exc)})

        # --- Guest audit (public, rate-limited, nothing stored) ---
        if parts == ["api", "guest", "audit"]:
            if _rate_limited("guest:" + self._client_ip(), 10):
                return self._send_json(429, {"error": "Too many guest audits from this connection — please wait a bit, or sign in for unlimited saved projects."})
            try:
                return self._send_json(200, guest_audit(body.get("url") or body.get("target_url")))
            except (ValueError, FetchBlocked) as exc:
                return self._send_json(422, {"error": str(exc)})
            except Exception as exc:
                return self._send_json(502, {"error": f"Audit failed: {exc}"})
        # --- Auth endpoints (public except change-*, logout) ---
        if parts == ["api", "auth", "register"]:
            return self._handle_auth_register(body)
        if parts == ["api", "auth", "login"]:
            return self._handle_auth_login(body)
        if parts == ["api", "auth", "logout"]:
            return self._handle_auth_logout()
        if parts in (["api", "auth", "change-password"], ["api", "auth", "change-name"]):
            user = self._require_auth()
            if not user:
                return
            if parts[2] == "change-password":
                return self._handle_change_password(user, body)
            return self._handle_change_name(user, body)
        if parts == ["api", "auth", "delete-account"]:
            user = self._require_auth()
            if not user:
                return
            conn = connect()
            try:
                _delete_user_data(conn, user["id"])
            finally:
                conn.close()
            return self._send_json(200, {"ok": True},
                                   {"Set-Cookie": f"{SESSION_COOKIE}=; HttpOnly; Path=/; Max-Age=0; SameSite=Lax"})
        # Admin POST actions
        if len(parts) == 5 and parts[:3] == ["api", "admin", "users"] and parts[4] in ("make-admin", "remove-admin", "delete"):
            user = self._require_auth()
            if not user:
                return
            if not user.get("is_admin"):
                return self._send_json(403, {"error": "Admin only"})
            try:
                target_id = int(parts[3])
            except ValueError:
                return self._send_json(400, {"error": "Invalid user id"})
            conn = connect()
            try:
                row = conn.execute("SELECT * FROM users WHERE id=?", (target_id,)).fetchone()
                if not row:
                    return self._send_json(404, {"error": "User not found"})
                if parts[4] == "delete":
                    if target_id == user["id"]:
                        return self._send_json(400, {"error": "You cannot delete your own account here — use Profile > Delete my account"})
                    if row["email"] == DEMO_EMAIL:
                        return self._send_json(400, {"error": "The demo user cannot be deleted"})
                    _delete_user_data(conn, target_id)
                    return self._send_json(200, {"ok": True})
                if parts[4] == "remove-admin" and target_id == user["id"]:
                    return self._send_json(400, {"error": "You cannot remove your own admin rights"})
                conn.execute("UPDATE users SET is_admin=? WHERE id=?",
                             (1 if parts[4] == "make-admin" else 0, target_id))
                conn.commit()
                return self._send_json(200, {"ok": True})
            finally:
                conn.close()
        # All other POST /api/* endpoints require a valid session.
        user = self._require_auth()
        if not user:
            return

        try:
            # POST /api/bulk — test up to 5 URLs in one call.
            if parts == ["api", "bulk"]:
                urls = body.get("urls")
                requirements = str(body.get("requirements") or "").strip()
                if not isinstance(urls, list) or not urls:
                    return self._send_json(400, {"error": "urls must be a non-empty list"})
                if len(urls) > 5:
                    return self._send_json(400, {"error": "bulk test supports up to 5 URLs"})
                results = []
                for raw_url in urls:
                    try:
                        target_url = normalize_url(raw_url)
                    except ValueError as exc:
                        results.append({"url": str(raw_url), "status": "error",
                                        "error": str(exc)})
                        continue
                    host = urllib.parse.urlparse(target_url).netloc
                    with DB_LOCK:
                        conn = connect()
                        try:
                            cur = conn.execute(
                                "INSERT INTO projects (user_id, name, target_url, requirements, created_at)"
                                " VALUES (?, ?, ?, ?, ?)",
                                (user["id"], f"Bulk — {host}", target_url, requirements, now_iso()))
                            project = get_project(conn, cur.lastrowid)
                            conn.commit()
                            try:
                                run_id = run_suite(conn, project)
                            except Exception as exc:
                                results.append({"url": target_url, "project_id": project["id"],
                                              "status": "error", "error": f"Run failed: {exc}"})
                                continue
                            row = conn.execute(
                                "SELECT * FROM test_runs WHERE id=?", (run_id,)).fetchone()
                            run = run_to_dict(conn, row)
                            results.append({
                                "url": target_url, "project_id": project["id"],
                                "run_id": run_id, "status": "completed",
                                "score": run.get("score"), "grade": run.get("grade"),
                                "passed": run.get("passed"), "failed": run.get("failed"),
                                "total": run.get("total"),
                                "category_scores": run.get("category_scores") or {}})
                        finally:
                            conn.close()
                return self._send_json(200, {"results": results, "count": len(results)})

            # POST /api/projects
            if parts == ["api", "projects"]:
                name = str(body.get("name") or "").strip()
                if not name:
                    return self._send_json(400, {"error": "name is required"})
                try:
                    target_url = normalize_url(body.get("target_url"))
                except ValueError as exc:
                    return self._send_json(400, {"error": str(exc)})
                requirements = str(body.get("requirements") or "").strip()
                with DB_LOCK:
                    conn = connect()
                    try:
                        cur = conn.execute(
                            "INSERT INTO projects (user_id, name, target_url, requirements, created_at)"
                            " VALUES (?, ?, ?, ?, ?)",
                            (user["id"], name, target_url, requirements, now_iso()))
                        conn.commit()
                        project = get_project(conn, cur.lastrowid)
                    finally:
                        conn.close()
                return self._send_json(201, project)

            # POST /api/projects/{id}/generate  |  /run
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "projects" \
                    and parts[3] in ("generate", "run"):
                try:
                    project_id = int(parts[2])
                except ValueError:
                    return self._send_json(400, {"error": "Invalid project id"})
                with DB_LOCK:
                    conn = connect()
                    try:
                        project = get_project(conn, project_id, user["id"])
                        if not project:
                            return self._send_json(404, {"error": "Project not found"})
                        if parts[3] == "generate":
                            generate_cases(conn, project)
                            cases = [dict(r) for r in conn.execute(
                                "SELECT * FROM test_cases WHERE project_id=? ORDER BY id",
                                (project_id,))]
                            return self._send_json(200, {"test_cases": cases})
                        # run: may take seconds (real HTTP); run inline, client waits.
                        try:
                            run_id = run_suite(conn, project)
                        except Exception as exc:
                            return self._send_json(502, {"error": f"Run failed: {exc}"})
                        row = conn.execute(
                            "SELECT * FROM test_runs WHERE id=?", (run_id,)).fetchone()
                        return self._send_json(200, run_to_dict(conn, row))
                    finally:
                        conn.close()
        except Exception as exc:
            return self._send_json(500, {"error": str(exc)})
        return self._send_json(404, {"error": "Not found"})


    # -- auth handlers ------------------------------------------------------
    def _handle_auth_register(self, body):
        name = str(body.get("name") or "").strip()
        email = str(body.get("email") or "").strip().lower()
        password = body.get("password") or ""
        if not name:
            return self._send_json(400, {"error": "name is required"})
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            return self._send_json(400, {"error": "a valid email is required"})
        if not _is_strong_password(password):
            return self._send_json(400, {"error": "password must be at least 8 characters, with a letter and a number"})
        conn = connect()
        try:
            if conn.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
                return self._send_json(400, {"error": "an account with this email already exists"})
            cur = conn.execute(
                "INSERT INTO users (name, email, password_hash, created_at)"
                " VALUES (?, ?, ?, ?)",
                (name, email, _hash_password(password), now_iso()))
            conn.commit()
            user = dict(conn.execute("SELECT * FROM users WHERE id=?",
                                     (cur.lastrowid,)).fetchone())
            token, _exp = _create_session(conn, user["id"])
        finally:
            conn.close()
        return self._send_json(201, {"user": _public_user(user)},
                               {"Set-Cookie": _session_cookie_header(token)})

    def _handle_auth_login(self, body):
        if _rate_limited("login:" + self._client_ip(), 30):
            return self._send_json(429, {"error": "Too many sign-in attempts — please wait a bit."})
        email = str(body.get("email") or "").strip().lower()
        password = body.get("password") or ""
        conn = connect()
        try:
            row = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if not row or not _verify_password(password, row["password_hash"]):
                return self._send_json(401, {"error": "invalid email or password"})
            user = dict(row)
            token, _exp = _create_session(conn, user["id"])
        finally:
            conn.close()
        return self._send_json(200, {"user": _public_user(user)},
                               {"Set-Cookie": _session_cookie_header(token)})

    def _handle_auth_logout(self):
        token = self._session_token()
        if token:
            conn = connect()
            try:
                conn.execute("DELETE FROM sessions WHERE token=?", (token,))
                conn.commit()
            finally:
                conn.close()
        return self._send_json(200, {"ok": True},
                               {"Set-Cookie": f"{SESSION_COOKIE}=; HttpOnly; Path=/; Max-Age=0; SameSite=Lax"})

    def _handle_change_password(self, user, body):
        current = body.get("current_password") or ""
        new = body.get("new_password") or ""
        if not _is_strong_password(new):
            return self._send_json(400, {"error": "new password must be at least 8 characters, with a letter and a number"})
        conn = connect()
        try:
            row = conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
            if not row or not _verify_password(current, row["password_hash"]):
                return self._send_json(400, {"error": "current password is incorrect"})
            conn.execute("UPDATE users SET password_hash=? WHERE id=?",
                         (_hash_password(new), user["id"]))
            conn.commit()
        finally:
            conn.close()
        return self._send_json(200, {"ok": True})

    def _handle_change_name(self, user, body):
        name = str(body.get("name") or "").strip()
        if not name:
            return self._send_json(400, {"error": "name is required"})
        conn = connect()
        try:
            conn.execute("UPDATE users SET name=? WHERE id=?", (name, user["id"]))
            conn.commit()
            row = conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
        finally:
            conn.close()
        return self._send_json(200, {"user": _public_user(dict(row))})

    def do_HEAD(self):
        parsed = urllib.parse.urlparse(self.path)
        parts = [x for x in parsed.path.split("/") if x]
        if not parts or parts == ["favicon.ico"]:
            path = os.path.join(PUBLIC_DIR, "index.html" if not parts else "favicon.png")
            ctype = "text/html; charset=utf-8" if not parts else "image/png"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(os.path.getsize(path)))
            self._security_headers(); self.end_headers(); return
        self.send_response(404); self.send_header("Content-Length", "0")
        self._security_headers(); self.end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self._security_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()


def main():
    init_db()
    seed_demo()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"SiteScore running at http://localhost:{PORT}", flush=True)
    print("Press Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.", flush=True)


if __name__ == "__main__":
    main()
