"""Place fields from Neshan Maps' own result data.

Neshan's search API (`/maps/pwa-api/neshan-search`) returns up to ~31 places per search,
including title, address, category, phone, website, rating, review count, coordinates,
images, open/closed status, and crowdId.
Additional details (weekly opening hours, description) come from `/maps/pwa-api/info/v2/<crowdId>`,
and reviews come from `/maps/pwa-api/info-photos-reviews/v2/<crowdId>/poi-review/all`.
Standard library only.
"""
import json
import math
import re

_TAG_RE = re.compile(r"<[^>]+>")
_DIGITS_TRANS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)")

OLC = "23456789CFGHJMPQRVWX"
IMAGES_MAX = 20


def normalize_digits(text):
    """Convert Persian/Arabic digits to ASCII digits."""
    return (text or "").translate(_DIGITS_TRANS)


def clean_html(text):
    """Strip inline HTML tags (e.g. <font color=...>بسته است</font>) and collapse spaces."""
    if not isinstance(text, str):
        return ""
    return " ".join(_TAG_RE.sub(" ", text).split()).strip()


def parse_vote_count(vote_str):
    """Extract integer review count from Neshan vote strings like '15 رای' or '(428)'."""
    if isinstance(vote_str, int):
        return str(vote_str)
    s = normalize_digits(str(vote_str or ""))
    m = _NUM_RE.search(s.replace(",", ""))
    return m.group(1) if m else ""


def plus_code(lat, lon):
    """Compute 10-digit global Open Location Code (Plus Code) from lat/lon."""
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return ""
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return ""
    y = min(math.floor(round((min(max(lat, -90.0), 90.0) + 90) * 8000, 6)), 180 * 8000 - 1)
    x = math.floor(round(((lon + 180) % 360) * 8000, 6)) % (360 * 8000)
    code = ""
    for _ in range(5):
        code = OLC[y % 20] + OLC[x % 20] + code
        y, x = y // 20, x // 20
    return code[:8] + "+" + code[8:]


def _parse_action_meta(action):
    raw = action.get("metaData")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            return json.loads(raw)
        except ValueError:
            return {}
    return {}


def parse_search_item(item):
    """Convert one item from Neshan's `neshan-search` JSON into our normalized place dict."""
    if not isinstance(item, dict):
        return {}
    title = (item.get("title") or item.get("name") or "").strip()
    if not title:
        return {}

    crowd_id = (item.get("crowdId") or item.get("hashedId") or item.get("hashId") or "").strip()
    data_id = (item.get("id") or "").strip()
    loc = item.get("location") or {}
    lon = loc.get("x") if loc.get("x") is not None else item.get("longitude")
    lat = loc.get("y") if loc.get("y") is not None else item.get("latitude")

    phone = ""
    website = ""
    for act in item.get("actions") or []:
        if not isinstance(act, dict):
            continue
        atype = act.get("type", "")
        meta = _parse_action_meta(act)
        if atype == "CALL" and not phone:
            phone = normalize_digits(str(meta.get("phone") or "")).strip()
        elif atype == "BROWSER" and not website:
            website = str(meta.get("uri") or meta.get("url") or "").strip()

    rate_obj = item.get("rateStars") or {}
    rating = rate_obj.get("rate")
    if rating is None and isinstance(item.get("rate"), dict):
        rating = item["rate"].get("value")
    review_count = parse_vote_count(rate_obj.get("vote") or rate_obj.get("votes") or item.get("vote"))

    img_urls = (item.get("images") or {}).get("urls") or []
    if not img_urls and item.get("photoThumbnailUrl"):
        img_urls = [item["photoThumbnailUrl"]]
    images_json = ""
    if img_urls:
        images_json = json.dumps(
            [{"title": "", "image": u} for u in img_urls[:IMAGES_MAX] if isinstance(u, str) and u.startswith("http")],
            ensure_ascii=False,
        )

    status_desc = clean_html((item.get("status") or {}).get("description") or "")
    cat_persian = (item.get("typeTitle") or "").strip()
    cat_slug = (item.get("type") or "").strip()
    cats = " | ".join(x for x in (cat_persian, cat_slug) if x)

    link = f"https://neshan.org/maps/places/{crowd_id}" if crowd_id else ""

    out = {
        "title": title,
        "category": cat_persian or cat_slug,
        "categories": cats,
        "address": (item.get("subtitle") or "").strip(),
        "website": website,
        "phone": phone,
        "review_rating": str(rating) if rating not in (None, "") else "",
        "review_count": review_count,
        "latitude": str(lat) if lat not in (None, "") else "",
        "longitude": str(lon) if lon not in (None, "") else "",
        "place_id": crowd_id,
        "data_id": data_id or crowd_id,
        "crowd_id": crowd_id,
        "link": link,
        "status": status_desc,
        "thumbnail": img_urls[0] if img_urls else "",
        "images": images_json,
        "timezone": "Asia/Tehran",
        "verified": "yes" if item.get("claimInfo") else "no",
    }
    if lat not in (None, "") and lon not in (None, ""):
        out["plus_code"] = plus_code(lat, lon)
    return {k: v for k, v in out.items() if v != ""}


def parse_info_v2(data):
    """Extract extra fields (weekly open_hours, description, phone/website fallback, address) from info/v2."""
    if not isinstance(data, dict):
        return {}
    out = {}
    brief = data.get("briefContent") or {}
    if brief.get("address"):
        out["address"] = clean_html(brief["address"])
    if brief.get("descriptiveWorkHour"):
        status = clean_html(brief["descriptiveWorkHour"])
        exact = clean_html(brief.get("exactWorkHour") or "")
        out["status"] = f"{status} ({exact})" if exact else status

    for act in brief.get("actions") or []:
        if isinstance(act, dict):
            a = act.get("action") or ""
            if a.startswith("tel://") and not out.get("phone"):
                out["phone"] = normalize_digits(a[6:]).strip()

    # Walk expandedContent tabs/containers to find working hours, website, phone, description
    hours_map = {}
    desc_parts = []
    expanded = data.get("expandedContent") or {}
    for tab in expanded.get("tabs") or []:
        if not isinstance(tab, dict):
            continue
        for cont in tab.get("containers") or []:
            if not isinstance(cont, dict):
                continue
            ctype = (cont.get("type") or "").lower()
            items = cont.get("items") or []
            for it in items:
                if not isinstance(it, dict):
                    continue
                if it.get("type") == "work_hour" and isinstance(it.get("days"), list):
                    for d in it["days"]:
                        if isinstance(d, dict):
                            day = clean_html(d.get("displayName") or "").replace("(امروز)", "").strip()
                            val = clean_html(d.get("workHour") or "")
                            if day and val:
                                hours_map[day] = [val]
                act_str = str(it.get("action") or it.get("uri") or it.get("url") or "")
                if act_str.startswith(("http://", "https://")) and "neshan.org" not in act_str:
                    low = act_str.lower()
                    if "instagram.com" in low or "instagr.am" in low:
                        out.setdefault("instagram", act_str)
                    elif "t.me/" in low or "telegram." in low:
                        pass
                    elif not out.get("website"):
                        out["website"] = act_str
                elif act_str.startswith("tel://") and not out.get("phone"):
                    out["phone"] = normalize_digits(act_str[6:]).strip()
                if it.get("type") in ("description", "about", "bio") and it.get("text"):
                    desc_parts.append(clean_html(it["text"]))
            if cont.get("description") and isinstance(cont["description"], str):
                desc_parts.append(clean_html(cont["description"]))

    if hours_map:
        out["open_hours"] = json.dumps(hours_map, ensure_ascii=False)
    if desc_parts:
        out["descriptions"] = " | ".join(dict.fromkeys(p for p in desc_parts if p))
    return out


def parse_reviews(items, limit=5):
    """Extract up to `limit` reviews (without reviewer names/photos) and star histogram."""
    if not isinstance(items, list):
        return {}
    hist = {str(i): 0 for i in range(1, 6)}
    reviews = []
    for r in items:
        if not isinstance(r, dict):
            continue
        rate = r.get("rate")
        if isinstance(rate, int) and 1 <= rate <= 5:
            hist[str(rate)] += 1
        if len(reviews) < limit:
            reviews.append({
                "Rating": rate,
                "When": (r.get("date") or "").strip(),
                "Description": (r.get("comment") or "").strip(),
            })
    out = {}
    if any(hist.values()):
        out["reviews_per_rating"] = json.dumps(hist)
    if reviews:
        out["user_reviews"] = json.dumps(reviews, ensure_ascii=False)
    return out
