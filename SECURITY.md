# Security Policy

## Local-First Security Design
- The local HTTP engine binds exclusively to `127.0.0.1` and validates `Host` and `Origin` headers to prevent DNS rebinding and cross-site request forgery.
- Optional API authentication is supported via `SCRAPER_API_KEY` in `.env`.
- Website enrichment (`scripts/scrape.py`) validates resolved IP addresses and blocks private/loopback/link-local targets (SSRF protection).
- CSV exports escape spreadsheet formula prefixes (`=`, `+`, `-`, `@`) to prevent CSV formula injection.

## Reporting a Vulnerability
If you discover a security issue, please open a private security advisory or contact the maintainer rather than disclosing it publicly.
