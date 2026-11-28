# Contributing to Neshan Scraper Kit

Thank you for your interest in contributing!

## Development Setup
1. Clone the repository and ensure **Python 3.9+** and **Google Chrome / Chromium / Edge** are installed.
2. No `pip install` is required for core development — keep `engine/` and `scripts/` standard-library-only unless adding optional features.
3. Run unit tests before submitting any pull request:
   ```bash
   python tests/test_neshan_kit.py
   ```

## Guidelines
- Keep functions small, well-documented, and free of third-party dependencies in the core engine.
- Never commit `.engine/`, `.env`, or scraped output files (`.csv`, `.json`, `.xlsx`).
- Follow responsible scraping practices and respect rate limits.
