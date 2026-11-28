"""Scrape jobs: a sqlite3 store in .engine/data and one worker that runs jobs one at a time.

Each job runs its keywords through neshan.collect in headless Chrome, de-duplicates places
on place_id/data_id, appends them to <id>.csv, and optionally fetches place details/reviews
and crawls business websites for emails, socials, and MX verification.
Standard library only.
"""
import concurrent.futures
import csv
import html as _html
import io
import ipaddress
import json
import math
import os
import re
import shutil
import socket
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone

import browser
import details
import neshan
from cdp import CDPError, Page

csv.field_size_limit(2 ** 31 - 1)

COLUMNS = [
    "input_id", "link", "title", "category", "address", "open_hours", "website",
    "phone", "plus_code", "review_count", "review_rating", "reviews_per_rating",
    "latitude", "longitude", "crowd_id", "status", "descriptions", "thumbnail",
    "timezone", "data_id", "place_id", "images", "user_reviews", "emails",
]
EXTRA = ["categories", "verified"]
SOCIALS = ["instagram", "facebook", "linkedin", "tiktok", "youtube", "x"]
LEAD = ["title", "phone", "emails", "website", "category", "address", "review_rating", "review_count"]

WATCHDOG_GRACE = 90
SITE_WORKERS = 8
SITE_TIMEOUT = 10
SITE_HARD = 30
EMAIL_MIN_SECONDS = 60
BACKOFF = (30, 90)
ROTATE_WAIT = 3
MAX_RESUMES = 3
REVIEWS_MAX = 5
PROXY_FAILED = re.compile(r"\bERR_(?:PROXY|SOCKS|TUNNEL)_|proxy login refused")
TIMED_OUT = re.compile(r"\bERR_(?:CONNECTION_)?TIMED_OUT\b")
RELAUNCHES = 2


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


LANG = re.compile(r"[A-Za-z]{2}")
PROXY_SCHEMES = ("http", "https", "socks5", "socks5h")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _text(v):
    if not isinstance(v, str) or CONTROL.search(v):
        return False
    try:
        v.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _bool(body, key):
    v = body.get(key)
    if v is None:
        return False
    if not isinstance(v, bool):
        raise ValueError(f"invalid {key}: true or false")
    return v


def _int(body, key, default, lo, hi, label):
    v = body.get(key, default)
    if v is None:
        v = default
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ValueError(f"invalid {label}: a whole number from {lo} to {hi}")
    return v


def _coords(lat, lon):
    try:
        if isinstance(lat, bool) or isinstance(lon, bool):
            raise ValueError
        flat, flon = float(lat), float(lon)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("invalid geo coordinates") from None
    if not (math.isfinite(flat) and math.isfinite(flon) and -90 <= flat <= 90 and -180 <= flon <= 180):
        raise ValueError("invalid geo coordinates")
    return f"{flat:.7f}".rstrip("0").rstrip(".") or "0", f"{flon:.7f}".rstrip("0").rstrip(".") or "0"


def _proxies(v):
    if v in (None, ""):
        return []
    if not isinstance(v, list) or len(v) > 100 or not all(isinstance(p, str) for p in v):
        raise ValueError("invalid proxies: a list of proxy URLs")
    for p in v:
        try:
            u = urllib.parse.urlsplit(p.strip())
            _ = u.port
        except ValueError:
            raise ValueError("invalid proxy: use http://, https://, socks5:// or socks5h://host:port") from None
        if u.scheme not in PROXY_SCHEMES or not u.hostname:
            raise ValueError("invalid proxy: use http://, https://, socks5:// or socks5h://host:port")
        if (u.username or u.password) and u.scheme.startswith("socks"):
            raise ValueError("invalid proxy: Chrome cannot log in to a SOCKS5 proxy; use http:// with user:pass")
    return [p.strip() for p in v]


def validate(body):
    if not isinstance(body, dict):
        raise ValueError("the body must be a JSON object")
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("missing name")
    if len(name) > 200 or not _text(name):
        raise ValueError("invalid name: 200 characters at most, no control characters")
    kws = body.get("keywords")
    if not isinstance(kws, list) or not kws:
        raise ValueError("missing keywords")
    if len(kws) > 500 or not all(_text(k) and k.strip() and len(k) <= 500 for k in kws):
        raise ValueError("invalid keywords: 1 to 500 non-empty strings of up to 500 characters")
    lang = body.get("lang") or "fa"
    if not isinstance(lang, str) or not LANG.fullmatch(lang):
        raise ValueError("invalid lang")
    country = body.get("country") or "ir"
    if not isinstance(country, str) or not LANG.fullmatch(country):
        raise ValueError("invalid country")
    lat, lon = body.get("lat"), body.get("lon")
    if (lat in (None, "")) != (lon in (None, "")):
        raise ValueError("missing geo coordinates")
    if lat in (None, ""):
        lat, lon = "35.6892", "51.3890"
    else:
        lat, lon = _coords(lat, lon)
    if body.get("max_time") in (None, 0):
        raise ValueError("missing max time")
    data = {
        "keywords": [k.strip() for k in kws],
        "lang": lang.lower(),
        "country": country.lower(),
        "lat": str(lat).strip(),
        "lon": str(lon).strip(),
        "zoom": _int(body, "zoom", 14, 1, 21, "zoom"),
        "radius": _int(body, "radius", 10000, 0, 10 ** 9, "radius"),
        "depth": _int(body, "depth", 1, 1, 1000, "depth"),
        "max_time": _int(body, "max_time", 600, 1, 86400, "max time"),
        "fast_mode": _bool(body, "fast_mode"),
        "email": _bool(body, "email"),
        "verify_emails": _bool(body, "verify_emails"),
        "socials": _bool(body, "socials"),
        "browser_sites": _bool(body, "browser_sites"),
        "search_in_bound": _bool(body, "search_in_bound"),
        "details": _bool(body, "details"),
        "reviews_max": _int(body, "reviews_max", 0, 0, REVIEWS_MAX, "reviews_max"),
        "proxies": _proxies(body.get("proxies")),
    }
    if data["browser_sites"]:
        from website_browser import check_available
        check_available()
    return name.strip(), data


def mask(proxy):
    try:
        u = urllib.parse.urlsplit(proxy)
    except ValueError:
        return "***"
    if not (u.username or u.password):
        return proxy
    user, host = u.netloc.rpartition("@")[0], u.netloc.rpartition("@")[2]
    shown = user.partition(":")[0] + ":***" if u.password else "***"
    return urllib.parse.urlunsplit(u._replace(netloc=f"{shown}@{host}"))


def fields(d):
    return (
        COLUMNS
        + EXTRA
        + (SOCIALS if (d.get("socials") or d.get("details")) else [])
        + (["email_host"] if d.get("verify_emails") else [])
        + (["website_fetch_status"] if d.get("browser_sites") else [])
    )


def to_row(place, keyword):
    row = dict.fromkeys(COLUMNS + EXTRA + SOCIALS, "")
    for k, v in place.items():
        if k in row:
            row[k] = str(v).replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
    row["input_id"] = keyword
    if not row["plus_code"] and row["latitude"] and row["longitude"]:
        row["plus_code"] = details.plus_code(row["latitude"], row["longitude"])
    return row


def place_key(p):
    return p.get("place_id") or p.get("crowd_id") or p.get("data_id") or p.get("link") or p.get("title")


FORMULA = re.compile(r"'*(?:[=@\t\r]|[+-](?![\d\s().-]*(?:(?i:ext\.?|x)\s*\d+)?$))")


def csv_safe(v):
    s = "" if v is None else str(v)
    return "'" + s if FORMULA.match(s) else s


def guard_csv(data):
    buf = io.StringIO()
    w = csv.writer(buf)
    for row in csv.reader(io.StringIO(data.decode("utf-8", "replace"), newline="")):
        w.writerow([csv_safe(v) for v in row])
    return buf.getvalue().encode("utf-8")


# ── Email & Social helpers (for Web UI jobs; CLI scrape.py also runs deep crawl) ──
_LOCAL = r"[A-Za-z0-9._%+-]"
EMAIL_RE = re.compile(rf"(?<!{_LOCAL}){_LOCAL}+@[A-Za-z0-9.-]+\.[A-Za-z]{{2,}}")
MAILTO_RE = re.compile(r"mailto:([^\"'>\s?]+)", re.I)
_JUNK_EXT = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".avif", ".css", ".js")
_JUNK_DOMAIN = (
    "example", "sentry", "wixpress", "wix.com", "godaddy", "squarespace", "wordpress",
    "domain.com", "email.com", "yourdomain", "mysite.com", "schema.org", "w3.org", "sentry.io",
    "linktr.ee", "linkin.bio", "beacons.ai", "officite", "gov", "mil",
    "hubspot", "mailchimp", "constantcontact", "sendgrid", "yext", "birdeye", "podium", "zocdoc",
)
_JUNK_LOCAL = {
    "name", "email", "user", "you", "someone", "example", "username",
    "youremail", "yourname", "firstname", "lastname", "sample",
    "noreply", "no-reply", "donotreply", "do-not-reply", "mailer-daemon", "postmaster",
    "abuse", "phishing", "spoof", "spam", "fraud", "dmca", "hostmaster",
}
_TOKEN = re.compile(r"[0-9a-f]{16,}")


def junk_domain(dom, junk=_JUNK_DOMAIN):
    labels = dom.split(".")
    return any(dom == j or dom.endswith("." + j) if "." in j else j in labels for j in junk)


def real_email(e):
    local, _, dom = e.rpartition("@")
    if not EMAIL_RE.fullmatch(e) or e.endswith(_JUNK_EXT) or _TOKEN.fullmatch(local):
        return False
    return local not in _JUNK_LOCAL and not junk_domain(dom)


def to_csv(rows, cols=None, header=True):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols or COLUMNS + EXTRA, extrasaction="ignore")
    if header:
        w.writeheader()
    w.writerows(rows)
    return buf.getvalue().encode("utf-8", "replace")


def leads_csv(data):
    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8", "replace"), newline="")))
    cols = LEAD + [c for c in SOCIALS + ["email_host"] if rows and c in rows[0]]
    for r in rows:
        r["emails"] = ", ".join(e for e in (r.get("emails") or "").split(", ") if real_email(e))
    return to_csv([{c: csv_safe(r.get(c)) for c in cols} for r in rows], cols)


# ── Store ──
class Store:
    def __init__(self, folder):
        os.makedirs(folder, exist_ok=True)
        self.folder = folder
        self.lock = threading.RLock()
        self.db = sqlite3.connect(os.path.join(folder, "jobs.db"), check_same_thread=False)
        with self.lock, self.db:
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, name TEXT NOT NULL, "
                "date TEXT NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL, "
                "error TEXT NOT NULL DEFAULT '', progress TEXT NOT NULL DEFAULT '{}')"
            )

    SELECT = "SELECT id, name, date, status, data, error, progress FROM jobs"

    @staticmethod
    def _job(r):
        return {
            "ID": r[0], "Name": r[1], "Date": r[2], "Status": r[3],
            "Data": json.loads(r[4]), "Error": r[5], "Progress": json.loads(r[6] or "{}"),
        }

    @staticmethod
    def public(j):
        d = dict(j["Data"], proxies=[mask(p) for p in j["Data"].get("proxies", [])])
        return {k: j[k] for k in ("ID", "Name", "Date", "Status", "Error", "Progress")} | {"Data": d}

    def csv_path(self, jid):
        return os.path.join(self.folder, f"{jid}.csv")

    def create(self, name, data):
        jid = str(uuid.uuid4())
        prog = {"keywords_done": 0, "keywords_total": len(data["keywords"]), "places": 0, "percent": 0, "stage": "queued"}
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO jobs (id, name, date, status, data, error, progress) VALUES (?, ?, ?, 'pending', ?, '', ?)",
                (jid, name, utc_now(), json.dumps(data), json.dumps(prog)),
            )
            with open(self.csv_path(jid), "wb") as f:
                f.write(to_csv([], fields(data), header=True))
        return jid

    def get(self, jid):
        with self.lock:
            row = self.db.execute(f"{self.SELECT} WHERE id = ?", (jid,)).fetchone()
        return self._job(row) if row else None

    def list(self):
        with self.lock:
            rows = self.db.execute(f"{self.SELECT} ORDER BY date DESC, rowid DESC").fetchall()
        return [self._job(r) for r in rows]

    def update(self, jid, **kw):
        cols = []
        vals = []
        for k, v in kw.items():
            cols.append(f"{k} = ?")
            vals.append(json.dumps(v) if isinstance(v, (dict, list)) else v)
        vals.append(jid)
        with self.lock, self.db:
            self.db.execute(f"UPDATE jobs SET {', '.join(cols)} WHERE id = ?", vals)

    def append_rows(self, jid, rows, cols):
        if not rows:
            return
        with self.lock:
            with open(self.csv_path(jid), "ab") as f:
                f.write(to_csv(rows, cols, header=False))

    def replace_rows(self, jid, rows, cols):
        with self.lock:
            tmp = self.csv_path(jid) + ".tmp"
            with open(tmp, "wb") as f:
                f.write(to_csv(rows, cols, header=True))
            os.replace(tmp, self.csv_path(jid))

    def read_csv(self, jid):
        with self.lock:
            try:
                with open(self.csv_path(jid), "rb") as f:
                    return f.read()
            except OSError:
                return b""

    def read_rows(self, jid):
        raw = self.read_csv(jid).decode("utf-8", "replace")
        return list(csv.DictReader(io.StringIO(raw, newline="")))

    def delete(self, jid):
        with self.lock, self.db:
            cur = self.db.execute("DELETE FROM jobs WHERE id = ?", (jid,))
            try:
                os.remove(self.csv_path(jid))
            except OSError:
                pass
        return cur.rowcount > 0

    def next_pending(self):
        with self.lock:
            row = self.db.execute(f"{self.SELECT} WHERE status = 'pending' ORDER BY date ASC, rowid ASC LIMIT 1").fetchone()
        return self._job(row) if row else None

    def requeue_working(self):
        with self.lock, self.db:
            self.db.execute("UPDATE jobs SET status = 'pending' WHERE status = 'working'")


# ── Worker ──
class Worker:
    def __init__(self, store, log=print, headless=True):
        self.store = store
        self.log = log
        self.headless = headless
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._active_lock = threading.Lock()
        self._active_id = None
        self._active_stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self):
        self.store.requeue_working()
        self._thread.start()

    def wake(self):
        self._wake.set()

    def stop_job(self, jid):
        with self._active_lock:
            if self._active_id == jid:
                self._active_stop.set()

    def shutdown(self):
        self._stop.set()
        self._active_stop.set()
        self._wake.set()
        self._thread.join(timeout=10)

    def _loop(self):
        while not self._stop.is_set():
            job = self.store.next_pending()
            if not job:
                self._wake.wait(timeout=1.0)
                self._wake.clear()
                continue
            self._run(job)

    def _run(self, job):
        jid = job["ID"]
        d = job["Data"]
        cols = fields(d)
        kws = d["keywords"]
        max_time = d["max_time"]
        started = time.time()

        with self._active_lock:
            self._active_id = jid
            self._active_stop.clear()

        self.store.update(jid, status="working", error="", progress={
            "keywords_done": 0, "keywords_total": len(kws), "places": 0, "percent": 0, "stage": "search",
        })

        seen_keys = set()
        existing = self.store.read_rows(jid)
        for r in existing:
            k = place_key(r)
            if k:
                seen_keys.add(k)
        total_places = len(existing)
        done_kws = {r.get("input_id") for r in existing if r.get("input_id")}

        try:
            with browser.Browser(headless=self.headless, direct=not bool(d.get("proxies"))) as b:
                page = Page(b.cdp)
                for idx, kw in enumerate(kws):
                    if self._active_stop.is_set() or self._stop.is_set():
                        break
                    if time.time() - started >= max_time:
                        self.store.update(jid, status="ok", error=f"Stopped at keyword {idx + 1}/{len(kws)}: ran out of time")
                        return
                    if kw in done_kws and idx < len(kws) - 1:
                        continue

                    rem = max(10, int(max_time - (time.time() - started)))
                    places, reason, _ = neshan.collect(
                        page, kw, lat=d["lat"], lon=d["lon"], zoom=d["zoom"],
                        depth=d["depth"], max_seconds=rem,
                        search_in_bound=d.get("search_in_bound", False),
                        log=self.log, stop=lambda: self._active_stop.is_set() or self._stop.is_set(),
                    )
                    if reason == "blocked":
                        self.store.update(
                            jid,
                            status="failed",
                            error="unusual-traffic page: خطای 403/429 نشان — دسترسی با IP غیرایرانی (VPN/TUN) یا IP محدودشده مسدود است. لطفاً VPN را خاموش کنید.",
                        )
                        return

                    new_rows = []
                    for p in places:
                        k = place_key(p)
                        if k and k not in seen_keys:
                            seen_keys.add(k)
                            new_rows.append(to_row(p, kw))
                    if new_rows:
                        self.store.append_rows(jid, new_rows, cols)
                        total_places += len(new_rows)

                    pct = round(100 * (idx + 1) / len(kws))
                    self.store.update(jid, progress={
                        "keywords_done": idx + 1, "keywords_total": len(kws),
                        "places": total_places, "percent": pct, "stage": "search",
                    })

                # Optional details/reviews pass
                if (d.get("reviews_max", 0) > 0 or d.get("details")) and not self._active_stop.is_set():
                    all_rows = self.store.read_rows(jid)
                    rev_max = d.get("reviews_max", 0)
                    for i, r in enumerate(all_rows):
                        if self._active_stop.is_set() or self._stop.is_set():
                            break
                        if time.time() - started >= max_time:
                            self.store.update(jid, error=f"reviews read for {i} of {len(all_rows)} places: ran out of time")
                            break
                        cid = r.get("crowd_id") or r.get("place_id")
                        if not cid:
                            continue
                        extra = neshan.fetch_place_details(page, cid, r.get("latitude"), r.get("longitude"), d["zoom"], rev_max)
                        if extra == "blocked":
                            break
                        if isinstance(extra, dict):
                            for ek, ev in extra.items():
                                if ek in r and ev:
                                    r[ek] = ev
                        self.store.update(jid, progress={
                            "keywords_done": len(kws), "keywords_total": len(kws),
                            "places": len(all_rows), "percent": round(100 * (i + 1) / max(1, len(all_rows))),
                            "stage": f"reading details/reviews {i + 1} of {len(all_rows)}",
                        })
                    self.store.replace_rows(jid, all_rows, cols)

            if self._active_stop.is_set():
                return
            self.store.update(jid, status="ok", progress={
                "keywords_done": len(kws), "keywords_total": len(kws),
                "places": total_places, "percent": 100, "stage": "done",
            })
        except Exception as e:
            self.log(f"job {jid} failed: {e}")
            self.store.update(jid, status="failed", error=str(e)[:400])
        finally:
            with self._active_lock:
                self._active_id = None
