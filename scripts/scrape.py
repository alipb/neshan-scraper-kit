#!/usr/bin/env python3
"""Neshan Maps scraper CLI for lead generation: turns a keyword and a place into an outreach-ready CSV.

Uses only the Python standard library (no pip installs) and drives the kit's local engine.

Single keyword:
    python scripts/scrape.py "کافه" 35.6892 51.3890 --depth 5

Auto-geocode (no coordinates needed):
    python scripts/scrape.py "کافه" --city "تهران" --depth 5

Batch (one job, many keywords):
    python scripts/scrape.py --keywords-file examples/queries.example.txt --city "مشهد"

Whole city past Neshan's ~31 results per search (N x N map tiles, deduped on place_id):
    python scripts/scrape.py "دندانپزشکی" --city "تهران" --grid 3
"""
import argparse
import csv
import functools
import html as _html
import http.client
import io
import ipaddress
import json
import math
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

csv.field_size_limit(2 ** 31 - 1)

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

ENV_KEYS = ("SCRAPER_BASE_URL", "SCRAPER_PORT", "SCRAPER_API_KEY")


def _env_value(v):
    v = v.strip()
    if v[:1] in ('"', "'") and v[0] in v[1:]:
        return v[1:v.index(v[0], 1)]
    return v.split(" #", 1)[0].strip()


def load_env_file():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, ".env")
    found = {}
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line.startswith("export "):
                    line = line[7:]
                k, sep, v = line.partition("=")
                if sep and k.strip() in ENV_KEYS:
                    found[k.strip()] = _env_value(v)
    except OSError:
        return
    for k, v in found.items():
        os.environ.setdefault(k, v)


load_env_file()
BASE = (os.environ.get("SCRAPER_BASE_URL") or f"http://localhost:{os.environ.get('SCRAPER_PORT') or '8080'}").rstrip("/")
KEY = os.environ.get("SCRAPER_API_KEY", "")
LEAD = ["title", "phone", "emails", "website", "category", "address", "review_rating", "review_count"]
UA = "neshan-scraper-kit/1.0"
SITE_WORKERS = 16
POLL_EVERY = 1
POLL_GRACE = 120
POLL_CEILING = 7200
PY = "py" if os.name == "nt" else "python3"
SATURATED = 28  # Neshan caps each search around 30-31 items

_API = (
    urllib.request.build_opener(urllib.request.ProxyHandler({}))
    if urllib.parse.urlparse(BASE).hostname in ("localhost", "127.0.0.1", "::1")
    else urllib.request.build_opener()
)


def req(method, path, body=None):
    headers = {"Content-Type": "application/json", "User-Agent": UA}
    if KEY:
        headers["X-API-Key"] = KEY
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    with _API.open(r, timeout=60) as resp:
        return resp.status, resp.read()


def _preset_city(place):
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "engine", "presets", "iran-cities.json")
    try:
        with open(p, encoding="utf-8") as f:
            cities = json.load(f)
    except (OSError, ValueError):
        return None
    q = place.strip().lower()
    for c in cities:
        label = c.get("label", "").lower()
        short = label.split("،")[0].strip()
        en = c.get("en", "").lower()
        if q in (label, short, en) or (len(q) >= 3 and (q in label or q == en)):
            return c
    return None


def geocode(place, with_bbox=False):
    preset = _preset_city(place)
    if preset:
        ll = (str(preset["lat"]), str(preset["lon"]))
        return ll + (preset.get("bbox"),) if with_bbox else ll
    q = urllib.parse.urlencode({"format": "json", "limit": 1, "q": place})
    url = f"https://nominatim.openstreetmap.org/search?{q}"
    r = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            hits = json.loads(resp.read())
        time.sleep(1)
        if hits:
            ll = (str(hits[0]["lat"]), str(hits[0]["lon"]))
            return ll + (hits[0].get("boundingbox"),) if with_bbox else ll
    except Exception as e:
        print(f"  (geocoding failed: {e})", file=sys.stderr)
    return None


def grid_cells(bbox, n):
    s, nn, w, e = (float(x) for x in bbox)
    dlat, dlon = (nn - s) / n, (e - w) / n
    m_per_deg = 6371000 * math.pi / 180
    cells = []
    for i in range(n):
        for j in range(n):
            lat, lon = s + (i + 0.5) * dlat, w + (j + 0.5) * dlon
            cos = math.cos(math.radians(lat))
            width = max(1.0, dlon * m_per_deg * cos)
            diag = math.hypot(dlat * m_per_deg, width)
            zoom = round(math.log2(156543.03 * cos * 1000 / width))
            cells.append({
                "lat": f"{lat:.6f}",
                "lon": f"{lon:.6f}",
                "radius": max(1000, math.ceil(1.15 * diag / 2)),
                "zoom": min(17, max(11, zoom)),
                "_bbox": [s + i * dlat, s + (i + 1) * dlat, w + j * dlon, w + (j + 1) * dlon],
            })
    return cells


def engine_cell(cell):
    return {k: v for k, v in cell.items() if not k.startswith("_")}


def in_bbox(row, bbox, margin=0.10):
    try:
        lat, lon = float(row.get("latitude")), float(row.get("longitude"))
    except (TypeError, ValueError):
        return True
    s, n, w, e = (float(x) for x in bbox)
    my, mx = (n - s) * margin, (e - w) * margin
    return s - my <= lat <= n + my and w - mx <= lon <= e + mx


def _keys(r, weak=False):
    ks = [f"{k}:{r[k]}" for k in ("place_id", "crowd_id", "data_id", "link") if r.get(k)]
    t = r.get("title")
    if t:
        ks.append(f"ta:{t}|{r.get('address', '')}")
        if weak:
            ks += [f"t{c[0]}:{t}|{r[c]}" for c in ("phone", "website") if r.get(c)]
    return ks


def dedupe(rows, exclude=()):
    seen, out = {}, []

    def add(r, weak):
        for k in _keys(r, weak):
            seen.setdefault(k, set()).add(r.get("place_id", ""))

    def known(r, k):
        ids, pid = seen.get(k), r.get("place_id", "")
        return ids is not None and (not k.startswith("t") or not pid or "" in ids or pid in ids)

    for r in exclude:
        add(r, True)
    for r in rows:
        if not any(known(r, k) for k in _keys(r, weak=True)):
            add(r, False)
            out.append(r)
    return out


FORMULA = re.compile(r"'*(?:[=@\t\r]|[+-](?![\d\s().-]*(?:(?i:ext\.?|x)\s*\d+)?$))")


def csv_safe(v):
    s = "" if v is None else str(v)
    return "'" + s if FORMULA.match(s) else s


def unguard(rows):
    for r in rows:
        for k, v in r.items():
            if isinstance(v, str) and len(v) > 1 and v[0] == "'" and FORMULA.match(v[1:]):
                r[k] = v[1:]
    return rows


def load_rows(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = json.load(f) if path.lower().endswith(".json") else unguard(list(csv.DictReader(f)))
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError(f"{path} is not a results file")
    return rows


class JobFailed(RuntimeError):
    pass


class Partial(RuntimeError):
    def __init__(self, message, job_id=None, rows=()):
        super().__init__(message)
        self.job_id, self.rows = job_id, list(rows)


class Blocked(Partial):
    pass


CURRENT_JOB = None
SALVAGE = {"rows": [], "job": None}
WARNINGS = []


def poll_attempts(max_time):
    budget = min(POLL_CEILING, max(1, int(max_time or 0)) + POLL_GRACE)
    return max(1, budget // POLL_EVERY)


def run_job(body):
    global CURRENT_JOB
    _, resp = req("POST", "/api/v1/jobs", body)
    jid = json.loads(resp)["id"]
    CURRENT_JOB = jid
    last = ""
    for _ in range(poll_attempts(body.get("max_time", 600))):
        _, raw = req("GET", f"/api/v1/jobs/{jid}")
        job = json.loads(raw)
        st = job.get("Status")
        p = job.get("Progress") or {}
        line = f"  {st}: {p.get('places', 0)} places ({p.get('stage', '')})"
        if line != last:
            print(line, flush=True)
            last = line
        if st in ("ok", "failed"):
            _, csv_bytes = req("GET", f"/api/v1/jobs/{jid}/download")
            rows = unguard(list(csv.DictReader(io.StringIO(csv_bytes.decode("utf-8", "replace"), newline=""))))
            CURRENT_JOB = None
            err = job.get("Error") or ""
            if st == "failed":
                if "unusual-traffic" in err:
                    raise Blocked(f"✗ {err}", jid, rows)
                if rows:
                    raise Partial(f"⚠ {err}", jid, rows)
                raise JobFailed(f"✗ {err or 'job failed'}")
            if err:
                WARNINGS.append(err)
            return jid, rows
        time.sleep(POLL_EVERY)
    CURRENT_JOB = None
    raise RuntimeError(f"✗ Job {jid} timed out while polling")


def collect_keywords(a):
    kws = []
    if a.keyword:
        kws.append(a.keyword)
    if a.also:
        kws.extend(a.also)
    if a.keywords_file:
        with open(a.keywords_file, encoding="utf-8-sig") as f:
            kws.extend(line.strip() for line in f if line.strip() and not line.strip().startswith("#"))
    return list(dict.fromkeys(k.strip() for k in kws if k.strip()))


# ── SSRF-safe public HTTP fetcher ──
def _is_public_ip(addr):
    try:
        ip = ipaddress.ip_address(addr.split("%")[0])
        return ip.is_global
    except ValueError:
        return False


def _is_public_host(host):
    if not host:
        return False
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    return bool(infos) and all(_is_public_ip(i[4][0]) for i in infos)


def _ascii_url(url):
    p = urllib.parse.urlsplit(url)
    host = p.hostname.encode("idna").decode("ascii") if p.hostname else ""
    netloc = f"{host}:{p.port}" if p.port else host
    path = urllib.parse.quote(urllib.parse.unquote(p.path), safe="/:@-._~!$&'()*+,;=")
    return urllib.parse.urlunsplit((p.scheme, netloc, path, p.query, ""))


class _PublicRedirectsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req_obj, fp, code, msg, headers, newurl):
        if urllib.parse.urlparse(newurl).scheme not in ("http", "https"):
            return None
        if not _is_public_host(urllib.parse.urlparse(newurl).hostname or ""):
            return None
        return super().redirect_request(req_obj, fp, code, msg, headers, newurl)


def _direct_if_socks():
    proxies = urllib.request.getproxies()
    if any("socks" in str(v).lower() for v in proxies.values()):
        return urllib.request.ProxyHandler({})
    return None


_SOCKS_BYPASS = _direct_if_socks()
_OPENER = urllib.request.build_opener(*([_SOCKS_BYPASS] if _SOCKS_BYPASS else []), _PublicRedirectsOnly)


def _fetch_html(url, timeout=10):
    if not url:
        return ""
    if not url.startswith(("http://", "https://")):
        url = "http://" + url
    try:
        if not _is_public_host(urllib.parse.urlparse(url).hostname or ""):
            return ""
        r = urllib.request.Request(_ascii_url(url), headers={"User-Agent": "Mozilla/5.0 (compatible; " + UA + ")", "Accept": "text/html"})
        with _OPENER.open(r, timeout=timeout) as resp:
            return resp.read(400_000).decode("utf-8", "replace")
    except Exception:
        return ""


@functools.lru_cache(maxsize=256)
def _fetch_cached(url):
    html_text = _fetch_html(url, timeout=8)
    if html_text:
        return html_text
    try:
        p = urllib.parse.urlsplit(url if "://" in url else "http://" + url)
        host, port = p.hostname or "", f":{p.port}" if p.port else ""
    except ValueError:
        return ""
    if not host or p.scheme not in ("http", "https"):
        return ""
    tail = p.path + ("?" + p.query if p.query else "")
    other = host[4:] if host.startswith("www.") else "www." + host
    scheme2 = "https" if p.scheme == "http" else "http"
    for variant in (f"{scheme2}://{host}{port}{tail}", f"{p.scheme}://{other}{port}{tail}", f"{scheme2}://{other}{port}{tail}"):
        html_text = _fetch_html(variant, timeout=8)
        if html_text:
            return html_text
    return ""


# ── Socials, Emails, Tech, MX Verification ──
SOCIAL_RE = {
    "instagram": re.compile(r"https?://(?:www\.)?(?:instagram\.com|instagr\.am)/([A-Za-z0-9._]+)/?", re.I),
    "facebook": re.compile(r"https?://(?:www\.)?(?:facebook\.com|fb\.com|fb\.me)/([A-Za-z0-9.]+)/?", re.I),
    "linkedin": re.compile(r"https?://(?:[a-z]{2,3}\.)?(?:linkedin\.com)/(?:company|in|school)/([A-Za-z0-9._%-]+)/?", re.I),
    "tiktok": re.compile(r"https?://(?:www\.)?tiktok\.com/@([A-Za-z0-9._]+)/?", re.I),
    "youtube": re.compile(r"https?://(?:www\.)?youtube\.com/(?:@|channel/|c/|user/)([A-Za-z0-9._-]+)/?", re.I),
    "x": re.compile(r"https?://(?:www\.)?(?:x\.com|twitter\.com)/([A-Za-z0-9_]+)/?", re.I),
}
SOCIAL_FIELDS = list(SOCIAL_RE)
_SKIP_HANDLE = {"p", "reel", "reels", "explore", "stories", "share", "sharer", "intent", "home", "watch", "embed", "v", "c", "channel", "user"}
_SOCIAL_HOSTS = ("facebook.com", "fb.com", "fb.me", "instagram.com", "instagr.am", "linkedin.com", "lnkd.in", "x.com", "twitter.com", "tiktok.com", "youtube.com")


def _host(url):
    if not url.startswith(("http://", "https://")):
        url = "http://" + url
    try:
        h = (urllib.parse.urlparse(url).hostname or "").lower()
    except ValueError:
        return ""
    return h[4:] if h.startswith("www.") else h


def is_social(url):
    h = _host(url or "")
    return any(h == s or h.endswith("." + s) for s in _SOCIAL_HOSTS)


def _find_socials(html_text):
    out = {k: "" for k in SOCIAL_FIELDS}
    for plat, rx in SOCIAL_RE.items():
        for m in rx.finditer(html_text or ""):
            h = m.group(1).lower()
            if h in _SKIP_HANDLE:
                continue
            if plat == "facebook" and (h.isdigit() or len(h) < 3):
                continue
            out[plat] = m.group(0).rstrip('"\'/').replace("\\", "")
            break
    return out


_CATEGORY_STOP = {"store", "shop", "service", "services", "company", "center", "centre", "agency", "office", "business", "and", "the", "for", "with"}
_TAG_RE = re.compile(r"<(script|style)\b[^>]{0,1000}>.{0,200000}?</\1>|<[^>]{0,2000}>", re.I | re.S)
_NOT_THEIRS = set()
_PAGE_SOCIALS = {}


def owns_site(html_text, row):
    page = (html_text or "")[:400_000]
    text = " ".join(_html.unescape(_TAG_RE.sub(" ", page)).split()).lower()
    if len(text) < 200:
        return True
    digits = re.sub(r"\D", "", row.get("phone") or "")
    stems = {w[:4] for w in re.findall(r"[^\W\d_]{4,}", (row.get("category") or "").lower()) if w not in _CATEGORY_STOP}
    if len(digits) < 7 and not stems:
        return True
    return (len(digits) >= 7 and digits[-7:] in re.sub(r"\D", "", page)) or any(s in text for s in stems)


_LOCAL = r"[A-Za-z0-9._%+-]"
EMAIL_RE = re.compile(rf"(?<!{_LOCAL}){_LOCAL}+@[A-Za-z0-9.-]+\.[A-Za-z]{{2,}}")
MAILTO_RE = re.compile(r"mailto:([^\"'>\s?]+)", re.I)
HREF_RE = re.compile(r"<a\s[^>]{0,1000}?href\s*=\s*[\"']([^\"']{1,2000})[\"'][^>]{0,1000}>(.{0,5000}?)</a>", re.I | re.S)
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
_ESCAPE_PREFIX = re.compile(r"^(?:u00(?:3c|3e|22|27|26))+")
_TRACKING_PARAMS = ("utm_", "gclid", "fbclid", "msclkid", "mc_cid", "mc_eid")


def clean_website(url):
    if not url:
        return ""
    try:
        p = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    q = urllib.parse.parse_qsl(p.query, keep_blank_values=True)
    kept = [(k, v) for k, v in q if not k.lower().startswith(_TRACKING_PARAMS)]
    frag = p.fragment if p.fragment.startswith(("/", "!")) else ""
    if len(kept) == len(q) and frag == p.fragment:
        return url
    query = p.query if len(kept) == len(q) else urllib.parse.urlencode(kept)
    return urllib.parse.urlunsplit(p._replace(query=query, fragment=frag))


def junk_domain(dom, junk=_JUNK_DOMAIN):
    labels = dom.split(".")
    return any(dom == j or dom.endswith("." + j) if "." in j else j in labels for j in junk)


def is_real_email(e):
    local, _, dom = e.rpartition("@")
    if not EMAIL_RE.fullmatch(e) or e.endswith(_JUNK_EXT) or _TOKEN.fullmatch(local):
        return False
    return local not in _JUNK_LOCAL and not junk_domain(dom)


_AT = r"(?:\[\s*at\s*\]|\(\s*at\s*\)|\{\s*at\s*\})"
_DOT = r"(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\{\s*dot\s*\}|\s+dot\s+)"
_TLD = r"(?:com|net|org|co|io|biz|info|ir|us|uk|ca|au|de|fr|es|it|nl|eu|edu|gov|me|app|dev|shop|online|store|xyz|ai)"
_DEOBF_RE = re.compile(rf"(?<!{_LOCAL})({_LOCAL}+)\s*{_AT}\s*([A-Za-z0-9.\-]+?)\s*{_DOT}\s*({_TLD})\b", re.I)
_CFEMAIL_RE = re.compile(r'data-cfemail="([0-9a-fA-F]+)"|/cdn-cgi/l/email-protection#([0-9a-fA-F]+)')


def _cf_decode(hexstr):
    try:
        key = int(hexstr[:2], 16)
        return bytes(int(hexstr[i:i + 2], 16) ^ key for i in range(2, len(hexstr) - 1, 2)).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return ""


def _on_site(e, site):
    return bool(site) and (e.endswith("@" + site) or e.endswith("." + site))


def extract_emails(html_text, site_host):
    site = _host(site_host or "")
    text = _html.unescape(html_text or "")[:400_000]
    found = []
    deobf = [f"{m[0]}@{m[1]}.{m[2]}" for m in _DEOBF_RE.findall(text)]
    deobf += [_cf_decode(a or b) for a, b in _CFEMAIL_RE.findall(text)]
    for e in MAILTO_RE.findall(text) + EMAIL_RE.findall(text) + deobf:
        e = _ESCAPE_PREFIX.sub("", urllib.parse.unquote(e).strip().lower())
        if not is_real_email(e) or e in found:
            continue
        found.append(e)
    return sorted(found, key=lambda e: not _on_site(e, site))[:3]


_CONTACT_RANK = (
    re.compile(r"contact|تماس|ارتباط", re.I),
    re.compile(r"about|درباره|team|staff", re.I),
    re.compile(r"support|location|پشتیبانی", re.I),
)


def contact_links(html_text, base_url):
    if not base_url.startswith(("http://", "https://")):
        base_url = "http://" + base_url
    host, out, seen, found = _host(base_url), [], set(), []
    if not host:
        return out
    for href, text in HREF_RE.findall(html_text or ""):
        rank = next((i for i, rx in enumerate(_CONTACT_RANK) if rx.search(href + " " + text)), None)
        if rank is None:
            continue
        try:
            url = urllib.parse.urldefrag(urllib.parse.urljoin(base_url, href.strip()))[0]
        except ValueError:
            continue
        if url.startswith(("http://", "https://")) and _host(url) == host:
            found.append((rank, url))
    fallbacks = [urllib.parse.urljoin(base_url, p) for p in ("/contact", "/contact-us", "/about", "/about-us", "/تماس-با-ما", "/درباره-ما")]
    for url in [u for _, u in sorted(found, key=lambda f: f[0])] + fallbacks:
        key = re.sub(r"^https?://(?:www\.)?", "", url).rstrip("/").lower()
        if len(out) < 3 and key not in seen:
            seen.add(key)
            out.append(url)
    return out


def _own(found, site):
    return bool(found) and _on_site(found[0], _host(site))


def _add_emails(found, html_text, site):
    return sorted(dict.fromkeys(found + extract_emails(html_text, site)), key=lambda e: not _on_site(e, _host(site)))[:3]


def _each_site(todo, work, label, workers=None):
    done, failed = 0, 0

    def safe(r):
        try:
            work(r)
        except Exception:
            return 1
        return 0

    with ThreadPoolExecutor(max_workers=workers or SITE_WORKERS) as ex:
        for f in ex.map(safe, todo):
            done, failed = done + 1, failed + f
            print(f"\r  {label}: {done}/{len(todo)} checked", end="", flush=True)
    print(f"  ({failed} skipped after an error)" if failed else "")


_BROWSER_BUDGET = None
_BROWSER_LOCK = threading.Lock()


def _web():
    engine_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "engine")
    if engine_dir not in sys.path:
        sys.path.insert(0, engine_dir)
    import website_browser
    return website_browser


@functools.lru_cache(maxsize=128)
def _render_site(url):
    global _BROWSER_BUDGET
    with _BROWSER_LOCK:
        if _BROWSER_BUDGET is None:
            _BROWSER_BUDGET = _web().Budget()
        budget = _BROWSER_BUDGET
    return budget.fetch(url, _is_public_ip)


def _set_fetch_status(r, status):
    r["website_fetch_status"] = _web().merge_status(r.get("website_fetch_status"), status)


def enrich_emails(results, deep=True, workers=None, browser_sites=False):
    def work(r):
        site = r["website"]
        home = _fetch_cached(site)
        if browser_sites:
            r.setdefault("website_fetch_status", "http" if home else "error")
        if not owns_site(home, r):
            _NOT_THEIRS.add(site)
            r["emails"] = ""
            return
        found = extract_emails(home, site)
        if deep and home and not _own(found, site):
            links = contact_links(home, site)
            with ThreadPoolExecutor(max_workers=len(links) or 1) as ex:
                pages = list(ex.map(lambda u: _fetch_html(u, timeout=8), links))
            for u, html_text in zip(links, pages):
                if html_text:
                    _PAGE_SOCIALS[u] = _find_socials(html_text)
            for html_text in pages:
                if _own(found, site):
                    break
                found = _add_emails(found, html_text, site)
        r["emails"] = ", ".join(found)

    todo = [r for r in results if r.get("website") and not r.get("emails") and not is_social(r["website"])]
    _each_site(todo, work, "emails", workers)
    if browser_sites:
        def retry(r):
            site = r["website"]
            rendered = _render_site(site)
            _set_fetch_status(r, rendered["status"])
            home = rendered["html"]
            if not owns_site(home, r):
                return
            found = extract_emails(home, site)
            if deep and home:
                for url in contact_links(home, site):
                    if _own(found, site):
                        break
                    contact = _render_site(url)
                    if contact["status"] == "budget_exhausted":
                        _set_fetch_status(r, "budget_exhausted")
                        break
                    found = _add_emails(found, contact["html"], site)
            r["emails"] = ", ".join(found)

        _each_site([r for r in todo if not r.get("emails") and r["website"] not in _NOT_THEIRS], retry, "browser emails", workers=2)


def enrich_sites(results, find, fields_list, label, workers=None, browser_sites=False, deep=False):
    for r in results:
        for k in fields_list:
            r.setdefault(k, "")

    def work(r):
        page = _fetch_cached(r["website"])
        if browser_sites:
            r.setdefault("website_fetch_status", "http" if page else "error")
        if not owns_site(page, r):
            _NOT_THEIRS.add(r["website"])
            page = ""
        found = find(page)
        if deep and page and not any(found.values()):
            for u in contact_links(page, r["website"]):
                more = _PAGE_SOCIALS[u] if find is _find_socials and u in _PAGE_SOCIALS else find(_fetch_html(u, timeout=8))
                if any(more.values()):
                    found = more
                    break
        r.update({k: v for k, v in found.items() if v})

    for r in results:
        if find is _find_socials and r.get("website") and is_social(r["website"]):
            r.update({k: v for k, v in _find_socials(r["website"]).items() if v})
    todo = [r for r in results if r.get("website") and not is_social(r["website"])]
    _each_site(todo, work, label, workers)
    if browser_sites:
        def retry(r):
            rendered = _render_site(r["website"])
            _set_fetch_status(r, rendered["status"])
            if owns_site(rendered["html"], r):
                r.update({k: v for k, v in find(rendered["html"]).items() if v})

        _each_site([r for r in todo if not any(r.get(k) for k in fields_list) and r["website"] not in _NOT_THEIRS], retry, "browser " + label, workers=2)


TECH_RE = {
    "fb_pixel": re.compile(r"connect\.facebook\.net/[^\"']{0,300}fbevents\.js|fbq\(", re.I),
    "google_ads_tag": re.compile(r"googleadservices\.com|AW-\d{6,}|googleads\.g\.doubleclick\.net", re.I),
    "analytics": re.compile(r"googletagmanager\.com/gtag|gtag\(|UA-\d{4,}|G-[A-Z0-9]{6,}", re.I),
    "bing_ads": re.compile(r"bat\.bing\.com|window\.uetq", re.I),
    "linkedin_insight": re.compile(r"snap\.licdn\.com|_linkedin_partner_id", re.I),
    "tiktok_pixel": re.compile(r"analytics\.tiktok\.com|ttq\.load\(", re.I),
}
CMS_RE = [
    ("wordpress", re.compile(r"/wp-content/|/wp-includes/", re.I)),
    ("shopify", re.compile(r"cdn\.shopify\.com|shopify\.theme", re.I)),
    ("wix", re.compile(r"static\.wixstatic\.com|_wixcss|wix\.com", re.I)),
    ("squarespace", re.compile(r"static1\.squarespace|squarespace\.com", re.I)),
    ("webflow", re.compile(r"webflow\.com", re.I)),
]
VIEWPORT_RE = re.compile(r"<meta[^>]{1,500}name=[\"']viewport[\"']", re.I)
TECH_FIELDS = list(TECH_RE) + ["cms", "mobile_friendly"]


def _find_tech(html_text):
    if not html_text:
        return {k: "" for k in TECH_FIELDS}
    yn = lambda hit: "yes" if hit else "no"
    out = {k: yn(rx.search(html_text)) for k, rx in TECH_RE.items()}
    out["cms"] = next((name for name, rx in CMS_RE if rx.search(html_text)), "")
    out["mobile_friendly"] = yn(VIEWPORT_RE.search(html_text))
    return out


def _num(v, kind=float):
    try:
        return kind(str(v).replace(",", ""))
    except ValueError:
        return 0


def intent_score(r):
    s = 35 * (r.get("fb_pixel") == "yes") + 25 * (r.get("google_ads_tag") == "yes")
    s += 10 * (r.get("analytics") == "yes")
    reviews = _num(r.get("review_count"), int)
    s += 15 if reviews >= 50 else 8 if reviews >= 10 else 0
    s += 10 * (_num(r.get("review_rating")) >= 4.0)
    s += 5 * bool(r.get("emails"))
    return s


def _doh_mx(domain):
    url = "https://dns.google/resolve?" + urllib.parse.urlencode({"name": domain, "type": "MX"})
    with _OPENER.open(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=8) as r:
        return json.load(r)


@functools.lru_cache(maxsize=1024)
def mx_host(domain):
    try:
        d = _doh_mx(domain)
    except Exception:
        return ""
    if d.get("Status") == 3:
        return "nxdomain"
    mx = " ".join(a.get("data", "") for a in d.get("Answer") or [] if a.get("type") == 15).lower()
    if not mx:
        return "none" if d.get("Status") == 0 else ""
    if "google.com" in mx or "googlemail.com" in mx:
        return "google_workspace"
    return "microsoft_365" if "outlook.com" in mx else "other"


def verify_emails(rows):
    def work(r):
        kept = [(e, mx_host(e.rpartition("@")[2])) for e in r["emails"].split(", ") if e]
        kept = [(e, h) for e, h in kept if h != "nxdomain"]
        r["emails"] = ", ".join(e for e, _ in kept)
        r["email_host"] = kept[0][1] if kept else ""

    _each_site([r for r in rows if r.get("emails")], work, "email domains", workers=8)


def keep_row(r, a):
    return not (
        (a.min_rating and _num(r.get("review_rating")) < a.min_rating)
        or (a.min_reviews and _num(r.get("review_count"), int) < a.min_reviews)
        or (a.no_website and r.get("website"))
        or (a.has_phone and not r.get("phone"))
    )


def scrape_place(a, body, city, keywords):
    lat, lon, bbox, cells = a.lat, a.lon, None, None
    if a.grid:
        print(f"▶ Geocoding \"{city}\"…")
        geo = geocode(city, with_bbox=True)
        if not geo or not geo[2]:
            print("✗ Could not resolve a bounding box. Try a clearer --city.")
            return None, [], 0, 0
        lat, lon, bbox = geo
        cells = grid_cells(bbox, a.grid)
        print(f"  → bbox S{bbox[0]} N{bbox[1]} W{bbox[2]} E{bbox[3]}, {len(cells)} tiles")
    elif city or not (lat and lon):
        place = city or keywords[0]
        print(f"▶ Geocoding \"{place}\"…")
        coords = geocode(place)
        if not coords:
            print("✗ Could not resolve coordinates. Pass lat/lon or a clearer --city.")
            return None, [], 0, 0
        lat, lon = coords
        print(f"  → {lat}, {lon}")

    body = dict(body, lat=str(lat), lon=str(lon), name=(f"{keywords[0]} @ {city}" if city else keywords[0])[:80])
    for k in keywords:
        print(f"    • {k}")
    if not cells:
        print(f"▶ Creating job: {len(keywords)} keyword(s) @ {lat},{lon} depth={a.depth}")
        try:
            job_id, rows = run_job(body)
        except Blocked:
            raise
        except Partial as e:
            print(str(e))
            return e.job_id, e.rows, 1, 1
        except RuntimeError as e:
            print(str(e))
            return None, [], 0, 0
        return job_id, rows, 0, 0

    print(f"▶ Grid {a.grid}x{a.grid}: {len(cells)} jobs, {len(keywords)} keyword(s) depth={a.depth}"
          + (" (! deep scan: saturated tiles split into 4 sub-tiles)" if a.deep_scan else ""))
    job_id, rows, skipped, i = None, [], 0, 0
    while i < len(cells):
        i, cell = i + 1, cells[i]
        print(f"▶ Cell {i}/{len(cells)} @ {cell['lat']},{cell['lon']} zoom={cell['zoom']}"
              + (" (sub-tile)" if cell.get("_sub") else ""))
        try:
            jid, cell_rows = run_job(dict(body, search_in_bound=True, **engine_cell(cell)))
        except Blocked as e:
            e.job_id = job_id or e.job_id
            e.rows = [r for r in dedupe(rows + e.rows) if in_bbox(r, bbox)]
            raise
        except Partial as e:
            skipped += 1
            job_id, rows = job_id or e.job_id, dedupe(rows + e.rows)
            SALVAGE["rows"], SALVAGE["job"] = dedupe(SALVAGE["rows"] + rows), SALVAGE["job"] or job_id
            continue
        except Exception as e:
            print(f"\n  ⚠ cell {i}/{len(cells)} skipped: {str(e).strip()}")
            skipped += 1
            continue
        job_id = job_id or jid
        rows = dedupe(rows + cell_rows)
        SALVAGE["rows"], SALVAGE["job"] = dedupe(SALVAGE["rows"] + rows), SALVAGE["job"] or job_id
        print(f"  cell {i}/{len(cells)}: {len(cell_rows)} rows, {len(rows)} unique so far")
        if a.deep_scan and not cell.get("_sub") and len(cell_rows) >= SATURATED * len(keywords):
            subs = [dict(c, _sub=True) for c in grid_cells(cell["_bbox"], 2)]
            cells.extend(subs)
            print(f"  ! cell {i} is at Neshan's cap: {len(subs)} sub-tiles added, {len(cells)} cells now")

    kept = [r for r in rows if in_bbox(r, bbox)]
    print(f"  dropped {len(rows) - len(kept)} rows outside the city box")
    return job_id, kept, skipped, len(cells)


def main():
    global _BROWSER_BUDGET
    ap = argparse.ArgumentParser(description="Scrape Neshan Maps business listings.")
    ap.add_argument("keyword", nargs="?", help='e.g. "کافه" or "دندانپزشکی"')
    ap.add_argument("lat", nargs="?", help="latitude (optional if --city given)")
    ap.add_argument("lon", nargs="?", help="longitude (optional if --city given)")
    ap.add_argument("--keyword", dest="also", action="append", help="extra keyword (repeatable)")
    ap.add_argument("--keywords-file", help="file with one keyword per line (batch)")
    ap.add_argument("--city", action="append", help="city/place to auto-geocode; repeatable")
    ap.add_argument("--proxy", action="append", metavar="URL", help="proxy URL (repeatable)")
    ap.add_argument("--depth", type=int, default=5, help="search batches per keyword (default: 5)")
    ap.add_argument("--lang", default="fa", metavar="XX")
    ap.add_argument("--country", default="ir", metavar="XX")
    ap.add_argument("--no-email", dest="email", action="store_false", default=True)
    ap.add_argument("--no-deep-emails", dest="deep_emails", action="store_false")
    ap.add_argument("--grid", type=int, metavar="N", help="split --city into N x N tiles (1-10)")
    ap.add_argument("--deep-scan", action="store_true", help="run grid and split saturated tiles into 4 sub-tiles")
    ap.add_argument("--max-time", type=int, default=600)
    ap.add_argument("--details", action="store_true", help="fetch weekly open_hours & descriptions per place")
    ap.add_argument("--reviews", type=int, default=0, metavar="N", help="fetch 1-5 reviews per place")
    ap.add_argument("--out", default=None, help="output .csv or .json path")
    ap.add_argument("--json", action="store_true", help="write JSON instead of CSV")
    ap.add_argument("--full", action="store_true", help="keep ALL raw columns")
    ap.add_argument("--fields", help="comma-separated columns to keep")
    ap.add_argument("--no-socials", dest="socials", action="store_false", default=True)
    ap.add_argument("--browser-sites", action="store_true")
    ap.add_argument("--tech", action="store_true")
    ap.add_argument("--verify-emails", action="store_true")

    f = ap.add_argument_group("filters")
    f.add_argument("--min-rating", type=float, metavar="X")
    f.add_argument("--min-reviews", type=int, metavar="N")
    f.add_argument("--no-website", action="store_true")
    f.add_argument("--has-phone", action="store_true")
    f.add_argument("--has-email", action="store_true")
    f.add_argument("--exclude", action="append", metavar="FILE")
    f.add_argument("--limit", type=int, metavar="N")
    a = ap.parse_args()

    if a.browser_sites:
        _web().check_available()
        _render_site.cache_clear()
        _BROWSER_BUDGET = None

    keywords = collect_keywords(a)
    if not keywords:
        sys.exit("✗ No keywords. Pass a keyword, --keyword, or --keywords-file.")
    if a.deep_scan:
        if not a.city:
            sys.exit("✗ --deep-scan needs --city.")
        a.grid = a.grid or 3
    if a.grid is not None:
        if not a.city:
            sys.exit("✗ --grid needs --city.")
        if not 1 <= a.grid <= 10:
            sys.exit("✗ --grid must be between 1 and 10.")

    cities = a.city or [None]
    excluded = [r for p in a.exclude or [] for r in load_rows(p)]

    # Health check
    err = None
    for i in range(15):
        try:
            req("GET", "/api/v1/jobs")
            err = None
            break
        except Exception as e:
            err = e
            time.sleep(1)
    if err is not None:
        sys.exit(f"✗ Scraper engine not reachable at {BASE}. Start it with '{PY} scripts/engine.py start'. ({err})")

    body = {
        "keywords": keywords, "lang": a.lang, "country": a.country, "zoom": 14,
        "depth": a.depth, "email": False, "max_time": a.max_time,
        "details": a.details or a.reviews > 0,
    }
    if a.reviews:
        body["reviews_max"] = a.reviews
    if a.proxy:
        body["proxies"] = a.proxy

    job_id, rows, skipped, ncells, failed_places, blocked = None, [], 0, 0, 0, False
    for city in cities:
        try:
            jid, place_rows, s, n = scrape_place(a, body, city, keywords)
        except Blocked as e:
            print(str(e))
            job_id, rows, blocked = job_id or e.job_id, dedupe(rows + e.rows), True
            break
        job_id, skipped, ncells = job_id or jid, skipped + s, ncells + n
        failed_places += jid is None
        rows = dedupe(rows + place_rows)
        SALVAGE["rows"], SALVAGE["job"] = rows, job_id

    if job_id is None:
        sys.exit("✗ No job finished.")

    for r in rows:
        r["website"] = clean_website(r.get("website", ""))

    before = len(rows)
    rows = [r for r in dedupe(rows, exclude=excluded) if keep_row(r, a)]
    if len(rows) != before:
        print(f"  filters and --exclude kept {len(rows)} of {before} rows")
    if a.limit and not a.has_email:
        rows = rows[:a.limit]

    if a.full:
        fields_out = list(rows[0].keys()) if rows else LEAD
    elif a.fields:
        fields_out = [c.strip() for c in a.fields.split(",") if c.strip()]
    else:
        fields_out = LEAD
    if a.reviews and not a.full:
        fields_out = fields_out + [c for c in ("reviews_per_rating", "user_reviews") if c not in fields_out]

    print(f"✓ Done — {len(rows)} businesses.")

    if a.email and "emails" in fields_out and not a.no_website:
        print(f"▶ Emails: checking each business website ({SITE_WORKERS} at a time)…")
        enrich_emails(rows, deep=a.deep_emails, browser_sites=a.browser_sites)
        total, n = sum(1 for r in rows if r.get("emails")), len(rows)
        print(f"  emails found for {total}/{n} businesses ({round(100 * total / n) if n else 0}%)")
        if a.verify_emails:
            print("▶ Checking each email domain's MX record over DNS (dns.google)…")
            verify_emails(rows)
            fields_out = fields_out + ["email_host"]

    if a.has_email:
        rows = [r for r in rows if r.get("emails")][:a.limit or None]

    if a.socials:
        print("▶ Finding socials (Instagram / Facebook / LinkedIn / TikTok / YouTube / X)…")
        enrich_sites(rows, _find_socials, SOCIAL_FIELDS, "socials", browser_sites=a.browser_sites, deep=a.deep_emails)
        fields_out = fields_out + SOCIAL_FIELDS

    if a.browser_sites:
        fields_out = fields_out + ["website_fetch_status"]
        if _BROWSER_BUDGET is not None:
            _BROWSER_BUDGET.close()

    if a.tech:
        print("▶ Checking ad pixels, analytics and site platform…")
        enrich_sites(rows, _find_tech, TECH_FIELDS, "tech")
        for r in rows:
            r["intent_score"] = intent_score(r)
        rows.sort(key=lambda r: r["intent_score"], reverse=True)
        fields_out = fields_out + TECH_FIELDS + ["intent_score"]

    results = [{k: r.get(k, "") for k in fields_out} for r in rows]
    as_json = a.json or (a.out and a.out.lower().endswith(".json"))
    out = a.out or f"results-{job_id[:8]}.{'json' if as_json else 'csv'}"

    if as_json:
        with open(out, "w", encoding="utf-8") as f_out:
            json.dump(results, f_out, indent=2, ensure_ascii=False)
    else:
        with open(out, "w", newline="", encoding="utf-8-sig") as f_out:
            w = csv.DictWriter(f_out, fieldnames=fields_out)
            w.writeheader()
            w.writerows([{k: csv_safe(v) for k, v in r.items()} for r in results])

    print(f"  saved → {os.path.abspath(out)}")
    if blocked or skipped or failed_places:
        sys.exit(1)


if __name__ == "__main__":
    main()
