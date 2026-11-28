# Neshan Scraper Kit (اسکرپر نقشه نشان)

<p align="center">
  <img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-0b1220?style=flat-square">
  <img alt="100% Local" src="https://img.shields.io/badge/runs-100%25%20local-059669?style=flat-square">
  <img alt="No API Keys" src="https://img.shields.io/badge/API%20keys-none-334155?style=flat-square">
  <img alt="Zero Pip Dependencies" src="https://img.shields.io/badge/dependencies-Python%20stdlib-3776ab?style=flat-square">
  <img alt="MCP Ready" src="https://img.shields.io/badge/MCP-ready-1976d2?style=flat-square">
  <img alt="Windows | macOS | Linux" src="https://img.shields.io/badge/Windows%20%7C%20macOS%20%7C%20Linux-supported-475569?style=flat-square">
</p>

**A free, open-source, 100% local Neshan Maps (`neshan.org/maps`) scraper for local lead generation**, modeled after [Google Maps Scraper Kit](https://github.com/Mahanaicoach/google-maps-scraper-kit).

No Neshan API key, no SaaS credits, and **zero `pip install` dependencies** for core scraping (Python 3.9+ standard library + local Chrome/Edge/Brave). Includes a **Persian/RTL Web UI**, **REST API**, **Python CLI**, **MCP Server**, and **Agent Skill**.

> **Full Persian Documentation:** [GUIDE_FA.md](GUIDE_FA.md)

---

## Architecture

```mermaid
flowchart LR
    CLI["scripts/scrape.py<br/>CLI & Enrichment"] -->|REST API| Engine["engine/serve.py<br/>HTTP API & Web UI (:8080)"]
    MCP["mcp_server.py<br/>MCP Server (stdio)"] -->|Subprocess| CLI
    Web["Browser Web UI"] -->|HTTP| Engine
    Engine --> Jobs["engine/jobs.py<br/>SQLite Queue & CSV/JSON"]
    Jobs --> Neshan["engine/neshan.py<br/>CDP Headless Chrome"]
    Neshan --> Details["engine/details.py<br/>Parser & Normalizer"]
```

---

## Features

| Feature | Details |
|---|---|
| **8 Lead Fields + 6 Socials** | `title`, `phone`, `emails`, `website`, `category`, `address`, `review_rating`, `review_count` + `instagram`, `facebook`, `linkedin`, `tiktok`, `youtube`, `x`. |
| **Bypass ~31-Result Cap** | `--depth N` (auto-panning), `--grid N` (`N×N` city tiles), and `--deep-scan` (auto-splits saturated tiles into 4 sub-tiles, deduplicated on `place_id`). |
| **Rich Place Details** | `--details` extracts weekly `open_hours` and direct Instagram links; `--reviews N` (1–5) extracts `user_reviews` (no reviewer names) and `reviews_per_rating`. |
| **Email & Tech Enrichment** | Crawls business homepages + English/Persian contact & about pages, decodes Cloudflare `data-cfemail` and `[at]/[dot]`, checks DNS MX (`--verify-emails`), and detects ad pixels/CMS (`--tech` + `intent_score`). |
| **Built-in Iran Cities** | 36 major Iranian cities with coordinates & bounding boxes in `engine/presets/iran-cities.json` (+ OpenStreetMap Nominatim fallback). |
| **Web UI & REST API** | RTL Persian dashboard at `http://localhost:8080` with live progress bars, `Leads CSV`, `Full CSV`, and `JSON` downloads. |
| **MCP Server & Skill** | Pure-stdlib `mcp_server.py` (JSON-RPC 2.0 over `stdio`) + `.claude/skills/neshan-scraper/SKILL.md`. |
| **Security & Safety** | `127.0.0.1`-only binding, `Host`/`Origin` guards, optional `X-API-Key`, SSRF private-IP blocking, and CSV formula-injection escaping (`csv_safe`). |

---

## Quick Start

Requires **Python 3.9+** and **Google Chrome** (or Chromium, Edge, Brave).

```bash
# 1. Start the local engine (Web UI + REST API on http://localhost:8080)
python scripts/engine.py start

# 2. Scrape cafes in Tehran (depth 5, with weekly hours & direct Instagram)
python scripts/scrape.py "کافه" --city "تهران" --depth 5 --details

# 3. Whole-city grid scan + deep scan to bypass Neshan's ~31-item cap
python scripts/scrape.py "دندانپزشکی" --city "مشهد" --grid 3 --deep-scan --details

# 4. Filter & sort saved results without re-scraping
python scripts/leads.py results-<id>.csv --no-website --min-rating 4.5 --sort reviews --open

# 5. Stop the engine
python scripts/engine.py stop
```

---

## MCP Server Setup (`mcp_server.py`)

Add this to **Claude Desktop**, **Cursor**, or **Antigravity**:

```json
{
  "mcpServers": {
    "neshan-scraper": {
      "command": "python",
      "args": ["C:/path/to/neshan-scraper/mcp_server.py"]
    }
  }
}
```

Exposed MCP tools: `neshan_engine_status`, `neshan_scrape`, `neshan_filter_leads`, `neshan_list_jobs`, `neshan_delete_job`.

---

## Project Structure

```text
├── engine/
│   ├── browser.py          # Chrome/Chromium/Edge/Brave finder & launcher
│   ├── cdp.py              # Pure-stdlib Chrome DevTools Protocol client
│   ├── details.py          # Neshan search, info/v2 & review JSON parsers
│   ├── jobs.py             # SQLite job queue, CSV/JSON store & worker
│   ├── neshan.py           # Neshan PWA API decoder & collector
│   ├── serve.py            # Local HTTP REST API & RTL Web UI
│   ├── website_browser.py  # Optional Playwright renderer (--browser-sites)
│   └── presets/            # Iranian cities & Persian business types
├── scripts/
│   ├── engine.py           # Start/stop/status/jobs CLI
│   ├── scrape.py           # Main scraper CLI & enrichment pipeline
│   └── leads.py            # Post-scrape filter, count & sort utility
├── tests/
│   └── test_neshan_kit.py  # Unit test suite
├── mcp_server.py           # Pure-stdlib MCP Server (stdio)
├── GUIDE_FA.md             # Complete Persian documentation
├── CONTRIBUTING.md
├── SECURITY.md
└── LICENSE                 # AGPL-3.0
```

---

## Author & Attribution

- **Prepared & Maintained by:** [Ali Pourbafrani (علی پوربافرانی)](https://profile.google/@alipb) in collaboration with **Antigravity**.
- **Attribution:** `engine/browser.py`, `engine/cdp.py`, and `engine/website_browser.py` are adapted from [Mahanaicoach/google-maps-scraper-kit](https://github.com/Mahanaicoach/google-maps-scraper-kit) (AGPL-3.0).

## Responsible Use
This tool is provided for educational and research purposes. Users are responsible for complying with Neshan's Terms of Service and applicable local laws.
