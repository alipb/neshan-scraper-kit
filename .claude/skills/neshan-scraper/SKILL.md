---
name: neshan-scraper
description: Neshan Maps (neshan.org/maps) scraper for Iranian local business lead generation. Runs locally with Python stdlib + headless Chrome (or as an MCP server via mcp_server.py), returning 8 lead fields, 6 social profiles, weekly opening hours, reviews, emails (with DNS MX verification), and ad/tech signals.
---

# Neshan Scraper Skill

Turn a business type and an Iranian city into an outreach-ready CSV/JSON using `scripts/scrape.py` or the MCP server `mcp_server.py`.

## Quick Workflow
1. Check engine: `python scripts/engine.py status` (if not running, `python scripts/engine.py start`).
2. Run scrape: `python scripts/scrape.py "<business>" --city "<city>" --depth 5`
   - Use `--grid 3` or `--deep-scan` to bypass Neshan's ~31-item per-search cap.
   - Use `--details` for weekly `open_hours` and direct Instagram links.
   - Use `--reviews 5` for user reviews and `reviews_per_rating`.
   - Use `--verify-emails` for DNS MX verification (`email_host`).
   - Use `--tech` for ad pixels, CMS, and `intent_score`.
3. Filter/inspect counts without loading raw rows: `python scripts/leads.py results-<id>.csv --no-website --min-rating 4.5 --sort reviews`
