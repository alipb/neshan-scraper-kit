"""Neshan Maps collector: drives a Chrome tab on neshan.org/maps, decodes Neshan's PWA API
responses, and collects places, details, and reviews. Standard library only.
"""
import base64
import json
import math
import re
import time
import urllib.parse

import details
from cdp import CDPError

NESHAN_HOME = "https://neshan.org/maps"
SATURATED_COUNT = 28  # Neshan caps each search around 30-31 items


def decode_neshan(s):
    """Decode Neshan PWA-API's obfuscated response:
    28-char random prefix + rotated base64 + '@' + split_index + random suffix.
    """
    if not s or not isinstance(s, str):
        return None
    s = s.strip()
    if s.startswith("{") or s.startswith("["):
        try:
            return json.loads(s)
        except ValueError:
            return None
    idx = s.rfind("@")
    if idx == -1 or len(s) < 30:
        return None
    sub = s[28:idx]
    tail = s[idx + 1:]
    digits = ""
    for ch in tail:
        if ch.isdigit():
            if int(digits + ch) <= len(sub):
                digits += ch
            else:
                break
        else:
            break
    candidates = []
    if digits:
        candidates.append(int(digits))
    if "=" in sub:
        candidates.append(sub.rfind("=") + 1)
    for p in candidates:
        if 0 <= p <= len(sub):
            reordered = sub[p:] + sub[:p]
            pad = (-len(reordered)) % 4
            try:
                raw = base64.b64decode(reordered + "=" * pad).decode("utf-8")
                return json.loads(raw)
            except Exception:
                pass
    return None


def _viewport_boundary(lat, lon, zoom):
    """Compute a realistic [south_west, south_east, north_east, north_west] boundary for lat/lon/zoom."""
    lat = float(lat)
    lon = float(lon)
    # Approximate degrees covered by a ~1200x800 map viewport at given zoom
    span_lon = 360.0 / (2 ** max(1, min(20, zoom))) * 1.4
    span_lat = span_lon * math.cos(math.radians(lat)) * 0.7
    s, n = lat - span_lat / 2, lat + span_lat / 2
    w, e = lon - span_lon / 2, lon + span_lon / 2
    return {
        "south_west": {"x": w, "y": s},
        "south_east": {"x": e, "y": s},
        "north_east": {"x": e, "y": n},
        "north_west": {"x": w, "y": n},
    }


def _sub_centers(lat, lon, depth, zoom):
    """When depth > 1 on a single search, generate pan offsets around (lat, lon) so Neshan's
    ~31-item per-request cap can be scaled by depth (roughly 1 batch per depth step)."""
    lat, lon = float(lat), float(lon)
    if depth <= 1:
        return [(lat, lon, zoom)]
    # Grid side: depth 2 -> 2x1 (2), depth 3 -> 2x2 (4), depth 5 -> 3x2 (6), depth 9 -> 3x3 (9), etc.
    cols = max(1, math.ceil(math.sqrt(depth)))
    rows = max(1, math.ceil(depth / cols))
    step_lon = 360.0 / (2 ** max(1, min(20, zoom))) * 0.65
    step_lat = step_lon * math.cos(math.radians(lat)) * 0.65
    pts = []
    for r in range(rows):
        for c in range(cols):
            if len(pts) >= depth:
                break
            dy = (r - (rows - 1) / 2.0) * step_lat
            dx = (c - (cols - 1) / 2.0) * step_lon
            pts.append((lat + dy, lon + dx, zoom))
    return pts


def ensure_session(page, lat="35.6892", lon="51.3890", zoom=14):
    """Navigate to neshan.org/maps if not already on it, so cookies & origin are ready for fetch."""
    cur = page.url() or ""
    if not cur.startswith("https://neshan.org/maps"):
        page.navigate(f"https://neshan.org/maps/@{lat},{lon},{zoom}z")
        page.wait_for("document.readyState === 'complete'", timeout=20)
        time.sleep(2.5)


def _fetch_api(page, path):
    """Execute a same-origin fetch() inside the Neshan tab and decode the response."""
    js = f"""(async () => {{
        const r = await fetch({json.dumps(path)});
        return {{status: r.status, text: await r.text()}};
    }})()"""
    res = page.eval(js)
    if not isinstance(res, dict):
        return 0, None
    status = res.get("status", 0)
    text = res.get("text", "")
    if status in (403, 429) or "captcha" in text.lower() or "دسترسی ندارید" in text:
        return status, "BLOCKED"
    return status, decode_neshan(text)


def collect(page, query, lat="35.6892", lon="51.3890", zoom=14, depth=1, max_seconds=180,
            search_in_bound=False, log=print, stop=lambda: False, on_batch=None):
    """Collect places from Neshan Maps for `query` around `(lat, lon)`.
    Returns (places, stop_reason, stats).
    """
    ensure_session(page, lat, lon, zoom)
    uuid = page.eval("localStorage.getItem('uuid') || 'web_00000000-0000-0000-0000-000000000001'")
    if not isinstance(uuid, str) or not uuid:
        uuid = "web_00000000-0000-0000-0000-000000000001"

    centers = _sub_centers(lat, lon, depth, zoom)
    seen = {}
    started = time.time()
    reason = "depth"
    batches = 0

    for idx, (clat, clon, czoom) in enumerate(centers, 1):
        if stop():
            reason = "stopped"
            break
        if time.time() - started >= max_seconds:
            reason = "timeout"
            break

        payload = {
            "uuid": uuid,
            "term": query,
            "zoom": czoom,
            "limit": 30,
            "filters": {},
            "night": False,
            "location": None,
            "center": {"x": float(clon), "y": float(clat)},
            "boundary": _viewport_boundary(clat, clon, czoom),
        }
        b64 = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
        qs = urllib.parse.urlencode({"body": b64, "search-in-bound": "true" if search_in_bound else "false"})
        status, data = _fetch_api(page, f"/maps/pwa-api/neshan-search?{qs}")

        if data == "BLOCKED" or status in (403, 429):
            reason = "blocked"
            break
        if status >= 400 or not isinstance(data, dict):
            log(f"  batch {idx}/{len(centers)}: HTTP {status}")
            continue

        batches += 1
        new_rows = []
        for item in data.get("items") or []:
            row = details.parse_search_item(item)
            if not row:
                continue
            key = row.get("place_id") or row.get("data_id") or row.get("title")
            if key not in seen:
                seen[key] = row
                new_rows.append(row)

        if new_rows and on_batch:
            on_batch(new_rows, batches)
        log(f"  batch {idx}/{len(centers)}: {len(seen)} places")
        if idx < len(centers):
            time.sleep(0.4)

    return list(seen.values()), reason, {"batches": batches}


def fetch_place_details(page, crowd_id, lat, lon, zoom=15, reviews_max=0):
    """Fetch info/v2 (weekly hours, description, extra contact) and optionally reviews for a place."""
    if not crowd_id:
        return {}
    out = {}
    qs = urllib.parse.urlencode({"lat": lat or "35.6892", "lng": lon or "51.3890", "zoom": zoom, "userLat": "null", "userLng": "null"})
    status, info = _fetch_api(page, f"/maps/pwa-api/info/v2/{crowd_id}?{qs}")
    if info == "BLOCKED" or status == 429:
        return "blocked"
    if isinstance(info, dict):
        out.update(details.parse_info_v2(info))

    if reviews_max > 0:
        r_status, rev = _fetch_api(page, f"/maps/pwa-api/info-photos-reviews/v2/{crowd_id}/poi-review/all?size={reviews_max}&page=0")
        if rev == "BLOCKED" or r_status == 429:
            return "blocked"
        if isinstance(rev, list):
            out.update(details.parse_reviews(rev, limit=reviews_max))

    return out
