#!/usr/bin/env python3
"""Neshan Scraper Kit engine: HTTP API and Web UI on this machine only.

    python engine/serve.py               # port from SCRAPER_PORT (environment, then .env), default 8080
    python engine/serve.py --port 8190

Standard library only.
"""
import argparse
import csv
import hmac
import html
import io
import json
import os
import re
import secrets
import signal
import socket
import socketserver
import sys
import threading
import unicodedata
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import browser  # noqa: E402
import jobs  # noqa: E402

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

VERSION = "1.0.0"
MARK = f"neshan-kit/{VERSION}"
PRESETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "presets")
ENV_KEYS = ("SCRAPER_PORT", "SCRAPER_API_KEY", "SCRAPER_HEADLESS")
MAX_BODY = 1 << 20
LOCAL = r"(localhost|127\.0\.0\.1|\[::1\])"
HOST_OK = re.compile(rf"^{LOCAL}(:\d{{1,5}})?$", re.I)
ORIGIN_OK = re.compile(rf"^https?://{LOCAL}(:\d{{1,5}})?$", re.I)
JOB_PATH = re.compile(r"^/api/v1/jobs/([0-9a-f-]{36})(/download)?$")
_log_lock = threading.Lock()
_REPLIED = object()


def load_json_preset(filename, default):
    try:
        with open(os.path.join(PRESETS, filename), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


TYPES = load_json_preset("business-types.json", [])
CITIES = load_json_preset("iran-cities.json", [])
TYPES_JS = json.dumps(TYPES, ensure_ascii=False).replace("</", "<\\/")


def find_cities(q, limit=20):
    q = (q or "").strip().lower()
    if not q:
        return CITIES[:limit]
    out = [c for c in CITIES if q in c.get("label", "").lower() or q in c.get("en", "").lower()]
    return out[:limit]


def file_name(job, jid):
    s = unicodedata.normalize("NFKD", (job or {}).get("Name") or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return (re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:60] or "results") + "-" + jid[:8]


def log(msg):
    with _log_lock:
        try:
            print(f"{jobs.utc_now()} {msg}", file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass


def env_value(v):
    v = v.strip()
    if v[:1] in ('"', "'") and v[0] in v[1:]:
        return v[1:v.index(v[0], 1)]
    return v.split(" #", 1)[0].strip()


def read_env():
    found = {}
    try:
        with open(os.path.join(browser.KIT, ".env"), encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                k, sep, v = line.strip().removeprefix("export ").partition("=")
                if sep and k.strip() in ENV_KEYS:
                    found[k.strip()] = env_value(v)
    except OSError:
        pass
    return {k: os.environ.get(k, found.get(k, "")) for k in ENV_KEYS}


OPENAPI = {
    "openapi": "3.0.3",
    "info": {
        "title": "Neshan Scraper Kit Engine",
        "version": VERSION,
        "description": "Local Neshan Maps scraper API. Create a job, poll Status until ok or failed, download CSV or JSON.",
    },
    "paths": {
        "/api/v1/jobs": {"get": {"summary": "List jobs"}, "post": {"summary": "Create a job"}},
        "/api/v1/jobs/{id}": {"get": {"summary": "Get job status"}, "delete": {"summary": "Delete job"}},
        "/api/v1/jobs/{id}/download": {"get": {"summary": "Download CSV (?format=leads or ?format=json)"}},
        "/api/v1/cities": {"get": {"summary": "Search preset Iranian cities (?q=...)"}},
    },
}


PAGE = """<!doctype html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Neshan Scraper Kit | اسکرپر نقشه نشان</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns=%27http://www.w3.org/2000/svg%27 viewBox=%270 0 24 24%27%3E%3Cpath fill=%27%231976d2%27 d=%27M12 2a7 7 0 0 0-7 7c0 5.2 7 13 7 13s7-7.8 7-13a7 7 0 0 0-7-7zm0 9.5a2.5 2.5 0 1 1 0-5 2.5 2.5 0 0 1 0 5z%27/%3E%3C/svg%3E">
<style nonce="{nonce}">
:root {{ color-scheme: light dark; --paper: #f5f3ee; --sheet: #fffdf8; --ink: #17191c; --soft: #5b5f66; --rule: #dcd8ce;
  --go: #0b7a5b; --go-ink: #fff; --bad: #b42318; --alt: #1976d2;
  --sans: Vazirmatn, Tahoma, ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  --mono: ui-monospace, "SF Mono", Menlo, Consolas, monospace; }}
@media (prefers-color-scheme: dark) {{ :root {{ --paper: #111312; --sheet: #181b19; --ink: #ebe8e1; --soft: #a3a69f;
  --rule: #2c312d; --go: #46c49a; --go-ink: #0b1410; --bad: #ff8a7a; --alt: #60a5fa; }} }}
* {{ box-sizing: border-box; }}
body {{ margin: 0; background: var(--paper); color: var(--ink); font: 15px/1.6 var(--sans); }}
main {{ max-width: 880px; margin: 0 auto; padding: 0 20px 64px; }}
a {{ color: inherit; text-underline-offset: 3px; }} a:hover {{ color: var(--go); }}
.top {{ display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 8px 16px;
  padding: 24px 0 14px; border-bottom: 2px solid var(--ink); margin-bottom: 20px; }}
h1 {{ margin: 0; font-size: 1.45rem; font-weight: 700; }}
.top nav {{ display: flex; gap: 16px; font-size: .9rem; color: var(--soft); }}
.card {{ background: var(--sheet); border: 1px solid var(--rule); border-radius: 12px; padding: 18px; margin-bottom: 20px; }}
.ww {{ display: grid; gap: 14px; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); }}
label {{ display: block; font-size: .87rem; color: var(--soft); margin-bottom: 4px; }}
input, select, textarea {{ width: 100%; padding: 9px 11px; border: 1px solid var(--rule); border-radius: 8px; background: var(--paper); color: var(--ink); font: inherit; }}
details {{ border: 1px solid var(--rule); border-radius: 10px; padding: 10px 14px; margin-top: 12px; background: var(--paper); }}
summary {{ cursor: pointer; font-weight: 600; font-size: .92rem; color: var(--ink); }}
.det-grid {{ display: grid; gap: 12px; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); margin-top: 12px; }}
.checks {{ display: flex; flex-wrap: wrap; gap: 14px; margin-top: 12px; }}
.checks label {{ display: inline-flex; align-items: center; gap: 6px; margin: 0; color: var(--ink); cursor: pointer; }}
.checks input {{ width: auto; }}
button {{ background: var(--go); color: var(--go-ink); border: 0; border-radius: 8px; padding: 10px 20px; font: inherit; font-weight: 600; cursor: pointer; }}
button:hover {{ filter: brightness(1.08); }}
.btn-sm {{ background: transparent; color: var(--ink); border: 1px solid var(--rule); padding: 5px 10px; border-radius: 8px; font-size: .83rem; text-decoration: none; display: inline-block; }}
.btn-sm:hover {{ border-color: var(--go); color: var(--go); }}
.btn-bad {{ color: var(--bad); }}
.row {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-top: 14px; }}
.job {{ border-top: 1px solid var(--rule); padding: 14px 0; }}
.job:first-child {{ border-top: 0; padding-top: 4px; }}
.job-head {{ display: flex; justify-content: space-between; flex-wrap: wrap; gap: 10px; align-items: center; }}
.sub-title {{ font-weight: 400; }}
.jobs-title {{ margin: 0 0 10px; font-size: 1.1rem; }}
.job-name {{ margin-right: 6px; }}
.job-actions {{ margin: 0; }}
.meta {{ font-size: .84rem; color: var(--soft); }}
.bar {{ height: 6px; background: var(--rule); border-radius: 99px; overflow: hidden; margin-top: 8px; }}
.bar > i {{ display: block; height: 100%; background: var(--go); transition: width .3s; }}
.badge {{ display: inline-block; padding: 2px 8px; border-radius: 99px; font-size: .78rem; font-weight: 600; background: var(--rule); }}
.badge.ok {{ background: #0b7a5b22; color: var(--go); }}
.badge.failed {{ background: #b4231822; color: var(--bad); }}
.badge.working {{ background: #1976d222; color: var(--alt); }}
.foot {{ margin-top: 28px; padding-top: 14px; border-top: 1px solid var(--rule); text-align: center; font-size: .85rem; color: var(--soft); }}
</style></head><body>
<main>
<div class="top">
  <h1>اسکرپر نقشه نشان <span class="meta sub-title">(Neshan Scraper Kit)</span></h1>
  <nav><a href="/api/docs">مستندات API</a><a href="/api/openapi.json">OpenAPI</a></nav>
</div>

<div class="card">
  <form id="f">
    <div class="ww">
      <div><label>چه کسب‌وکاری؟ (کلمه کلیدی)</label><input id="kw" list="types" required placeholder="مثلاً: کافه، دندانپزشکی، رستوران"></div>
      <div><label>کجا؟ (نام شهر ایران)</label><input id="city" list="cities" placeholder="تهران، ایران"></div>
    </div>
    <datalist id="types"></datalist>
    <datalist id="cities"></datalist>

    <div class="checks">
      <label><input type="checkbox" id="details" checked> دریافت ساعات کاری هفتگی و لینک اینستاگرام (Details)</label>
      <label><input type="checkbox" id="rev"> دریافت نظرات کاربران (تا ۵ نظر)</label>
    </div>

    <details>
      <summary>تنظیمات مکان و عمق جستجو</summary>
      <div class="det-grid">
        <div><label>عمق جستجو (Depth)</label><input id="depth" type="number" min="1" max="50" value="3"></div>
        <div><label>بزرگنمایی نقشه (Zoom 1-21)</label><input id="zoom" type="number" min="1" max="21" value="14"></div>
        <div><label>عرض جغرافیایی دستی (Lat)</label><input id="lat" placeholder="اختیاری"></div>
        <div><label>طول جغرافیایی دستی (Lon)</label><input id="lon" placeholder="اختیاری"></div>
      </div>
    </details>

    <details>
      <summary>گزینه‌های پیشرفته و پروکسی</summary>
      <div class="det-grid">
        <div><label>حداکثر زمان (ثانیه)</label><input id="max_time" type="number" min="30" max="3600" value="300"></div>
        <div><label>پروکسی‌ها (هر خط یک آدرس)</label><textarea id="proxies" rows="2" placeholder="http://user:pass@host:port"></textarea></div>
      </div>
    </details>

    <div class="row">
      <button type="submit">شروع استخراج</button>
      <span id="msg" class="meta"></span>
    </div>
  </form>
</div>

<div class="card">
  <h2 class="jobs-title">کارهای ثبت‌شده (Jobs)</h2>
  <div id="jobs" class="meta">در حال بارگذاری...</div>
</div>
<footer class="foot">تهیه و تنظیم و راه‌اندازی با <a href="https://profile.google/@alipb" target="_blank" rel="noopener noreferrer">علی پوربافرانی</a> با همکاری آنتی گرویتی</footer>
</main>
<script nonce="{nonce}">
const TYPES = {types};
const CITIES = {cities};
const dt = document.getElementById('types');
TYPES.forEach(t => {{ const o = document.createElement('option'); o.value = t; dt.appendChild(o); }});
const dc = document.getElementById('cities');
CITIES.forEach(c => {{ const o = document.createElement('option'); o.value = c.label; dc.appendChild(o); }});

async function refresh() {{
  const r = await fetch('/api/v1/jobs');
  const list = await r.json() || [];
  const box = document.getElementById('jobs');
  if (!list.length) {{ box.textContent = 'هنوز کاری ثبت نشده است.'; return; }}
  box.innerHTML = '';
  for (const j of list) {{
    const div = document.createElement('div');
    div.className = 'job';
    const p = j.Progress || {{}};
    const pct = j.Status === 'ok' ? 100 : (p.percent || 0);
    const dtStr = j.Date ? new Date(j.Date).toLocaleString('fa-IR') : '';
    const st = `${{p.places || 0}} مکان · ${{p.stage || j.Status}}`;
    div.innerHTML = `<div class="job-head">
        <div>
          <span class="badge ${{j.Status}}">${{j.Status}}</span>
          <b class="job-name">${{j.Name}}</b>
          <div class="meta">${{st}} · ${{dtStr}}</div>
          ${{j.Error ? `<div class="meta btn-bad">${{j.Error}}</div>` : ''}}
        </div>
        <div class="row job-actions">
          <a class="btn-sm" href="/api/v1/jobs/${{j.ID}}/download?format=leads">Leads CSV</a>
          <a class="btn-sm" href="/api/v1/jobs/${{j.ID}}/download">Full CSV</a>
          <a class="btn-sm" href="/api/v1/jobs/${{j.ID}}/download?format=json">JSON</a>
          <button class="btn-sm btn-bad" data-del="${{j.ID}}">حذف</button>
        </div>
      </div>
      ${{j.Status === 'working' ? `<div class="bar"><i></i></div>` : ''}}`;
    const barFill = div.querySelector('.bar > i');
    if (barFill) barFill.style.width = `${{pct}}%`;
    box.appendChild(div);
  }}
  box.querySelectorAll('[data-del]').forEach(b => b.onclick = async () => {{
    await fetch('/api/v1/jobs/' + b.dataset.del, {{method: 'DELETE'}});
    refresh();
  }});
}}

document.getElementById('f').onsubmit = async (e) => {{
  e.preventDefault();
  const kw = document.getElementById('kw').value.trim();
  const cval = document.getElementById('city').value.trim();
  const city = CITIES.find(c => c.label === cval || c.en.toLowerCase() === cval.toLowerCase() || c.label.startsWith(cval)) || CITIES[0];
  const lat = document.getElementById('lat').value.trim() || (city ? city.lat : '35.6892');
  const lon = document.getElementById('lon').value.trim() || (city ? city.lon : '51.3890');
  const proxies = document.getElementById('proxies').value.split(/\\r?\\n/).map(s => s.trim()).filter(Boolean);
  const body = {{
    name: kw + (cval ? ' @ ' + cval : (city ? ' @ ' + city.label : '')),
    keywords: [kw],
    lang: 'fa',
    country: 'ir',
    lat, lon,
    zoom: parseInt(document.getElementById('zoom').value || '14', 10),
    depth: parseInt(document.getElementById('depth').value || '3', 10),
    max_time: parseInt(document.getElementById('max_time').value || '300', 10),
    details: document.getElementById('details').checked,
    reviews_max: document.getElementById('rev').checked ? 5 : 0,
    proxies
  }};
  const r = await fetch('/api/v1/jobs', {{method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify(body)}});
  const res = await r.json();
  document.getElementById('msg').textContent = r.ok ? 'ثبت شد و در صف اجراست!' : (res.message || 'خطا');
  refresh();
}};
refresh();
setInterval(refresh, 3000);
</script></body></html>"""


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, store, worker, api_key="", open_host=False):
        self.store = store
        self.worker = worker
        self.api_key = api_key
        self.open_host = open_host
        super().__init__(addr, Handler)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Engine", MARK)
        self.send_header("X-Content-Type-Options", "nosniff")
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _guard(self):
        host = self.headers.get("Host", "")
        if not self.server.open_host and not HOST_OK.match(host):
            self._send(421, json.dumps({"code": 421, "message": "invalid Host"}))
            return False
        origin = self.headers.get("Origin")
        if origin and not ORIGIN_OK.match(origin):
            self._send(403, json.dumps({"code": 403, "message": "forbidden Origin"}))
            return False
        if self.server.api_key:
            given = self.headers.get("X-API-Key", "")
            if not hmac.compare_digest(given, self.server.api_key):
                self._send(401, json.dumps({"code": 401, "message": "unauthorized"}))
                return False
        return True

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send(400, json.dumps({"code": 400, "message": "invalid Content-Length"}))
            return _REPLIED
        if n <= 0 or n > MAX_BODY:
            self._send(400, json.dumps({"code": 400, "message": "invalid body size"}))
            return _REPLIED
        raw = self.rfile.read(n)
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            self._send(400, json.dumps({"code": 400, "message": "invalid JSON"}))
            return _REPLIED

    def do_GET(self):
        if not self._guard():
            return
        u = urllib.parse.urlsplit(self.path)
        path = u.path
        qs = urllib.parse.parse_qs(u.query)

        if path == "/":
            nonce = secrets.token_urlsafe(16)
            cities_js = json.dumps(CITIES, ensure_ascii=False).replace("</", "<\\/")
            html_out = PAGE.format(nonce=nonce, types=TYPES_JS, cities=cities_js)
            self._send(200, html_out, "text/html; charset=utf-8", {
                "Content-Security-Policy": f"default-src 'none'; img-src 'self' data:; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; connect-src 'self'",
            })
            return
        if path == "/api/openapi.json":
            self._send(200, json.dumps(OPENAPI, indent=2))
            return
        if path == "/api/docs":
            self._send(200, f"<h1>{html.escape(OPENAPI['info']['title'])}</h1><pre>{html.escape(json.dumps(OPENAPI, indent=2))}</pre>", "text/html; charset=utf-8")
            return
        if path == "/api/v1/cities":
            q = (qs.get("q") or [""])[0]
            self._send(200, json.dumps(find_cities(q), ensure_ascii=False))
            return
        if path == "/api/v1/jobs":
            out = [self.server.store.public(j) for j in self.server.store.list()]
            self._send(200, json.dumps(out if out else None, ensure_ascii=False))
            return

        m = JOB_PATH.match(path)
        if not m:
            self._send(404, json.dumps({"code": 404, "message": "not found"}))
            return
        jid, dl = m.group(1), m.group(2)
        job = self.server.store.get(jid)
        if not job:
            self._send(404, json.dumps({"code": 404, "message": "job not found"}))
            return
        if not dl:
            self._send(200, json.dumps(self.server.store.public(job), ensure_ascii=False))
            return

        raw = self.server.store.read_csv(jid)
        fmt = (qs.get("format") or [""])[0].lower()
        name = file_name(job, jid)
        if fmt == "json":
            rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8", "replace"), newline="")))
            self._send(200, json.dumps(rows, indent=2, ensure_ascii=False), "application/json; charset=utf-8", {
                "Content-Disposition": f'attachment; filename="{name}.json"',
            })
        elif fmt == "leads":
            self._send(200, jobs.leads_csv(raw), "text/csv; charset=utf-8", {
                "Content-Disposition": f'attachment; filename="{name}-leads.csv"',
            })
        else:
            self._send(200, jobs.guard_csv(raw), "text/csv; charset=utf-8", {
                "Content-Disposition": f'attachment; filename="{name}.csv"',
            })

    def do_POST(self):
        if not self._guard():
            return
        if urllib.parse.urlsplit(self.path).path != "/api/v1/jobs":
            self._send(404, json.dumps({"code": 404, "message": "not found"}))
            return
        body = self._body()
        if body is _REPLIED:
            return
        try:
            name, data = jobs.validate(body)
        except ValueError as e:
            self._send(422, json.dumps({"code": 422, "message": str(e)}))
            return
        jid = self.server.store.create(name, data)
        self.server.worker.wake()
        self._send(201, json.dumps({"id": jid}))

    def do_DELETE(self):
        if not self._guard():
            return
        m = JOB_PATH.match(urllib.parse.urlsplit(self.path).path)
        if not m or m.group(2):
            self._send(404, json.dumps({"code": 404, "message": "not found"}))
            return
        jid = m.group(1)
        self.server.worker.stop_job(jid)
        if not self.server.store.delete(jid):
            self._send(404, json.dumps({"code": 404, "message": "job not found"}))
            return
        self._send(200, json.dumps({"deleted": jid}))


def main():
    env = read_env()
    ap = argparse.ArgumentParser(description="Neshan Scraper Kit Engine")
    ap.add_argument("--port", type=int, default=int(env["SCRAPER_PORT"] or "8080"))
    ap.add_argument("--host", default="127.0.0.1")
    a = ap.parse_args()

    browser.make_home()
    browser.sweep_profiles()
    store = jobs.Store(os.path.join(browser.HOME, "data"))
    headless = env["SCRAPER_HEADLESS"] != "0"
    worker = jobs.Worker(store, log=log, headless=headless)
    worker.start()

    srv = Server((a.host, a.port), store, worker, api_key=env["SCRAPER_API_KEY"], open_host=a.host not in ("127.0.0.1", "localhost", "::1"))

    def stop_handler(*_):
        worker.shutdown()
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, stop_handler)
    signal.signal(signal.SIGTERM, stop_handler)
    if os.name == "nt" and hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, stop_handler)

    log(f"Neshan Scraper Kit engine {VERSION} listening on http://{a.host}:{a.port}")
    try:
        srv.serve_forever()
    finally:
        worker.shutdown()
        srv.server_close()


if __name__ == "__main__":
    main()
