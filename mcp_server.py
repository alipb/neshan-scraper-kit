#!/usr/bin/env python3
"""Neshan Scraper Kit MCP Server (Model Context Protocol, JSON-RPC 2.0 over stdio).

Standard library only (no pip installs required).
Configure in Claude Desktop, Cursor, or Antigravity:
{
  "mcpServers": {
    "neshan-scraper": {
      "command": "python",
      "args": ["C:/path/to/neshan-scraper/mcp_server.py"]
    }
  }
}
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(ROOT, "scripts")
ENGINE_PY = os.path.join(SCRIPTS, "engine.py")
SCRAPE_PY = os.path.join(SCRIPTS, "scrape.py")
LEADS_PY = os.path.join(SCRIPTS, "leads.py")

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "neshan-scraper-kit", "version": "1.0.0"}

TOOLS = [
    {
        "name": "neshan_engine_status",
        "description": "Check, start, or stop the local Neshan Scraper Kit engine (http://localhost:8080).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["status", "start", "stop", "restart"],
                    "default": "status",
                    "description": "Action to perform on the local engine.",
                }
            },
        },
    },
    {
        "name": "neshan_scrape",
        "description": (
            "Scrape business leads from Neshan Maps (neshan.org/maps). Automatically starts the local engine "
            "if needed, collects places (with optional --grid or --deep-scan to bypass Neshan's ~31-item cap), "
            "enriches emails/socials/tech/reviews, and saves a CSV or JSON file."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "Business type or search query (e.g. 'کافه', 'دندانپزشکی')."},
                "city": {"type": "string", "description": "City name in Iran (e.g. 'تهران', 'مشهد', 'اصفهان')."},
                "lat": {"type": "string", "description": "Optional latitude if city is not provided."},
                "lon": {"type": "string", "description": "Optional longitude if city is not provided."},
                "depth": {"type": "integer", "default": 5, "description": "Search batches per keyword (default 5)."},
                "grid": {"type": "integer", "description": "Split city into N x N tiles (1-10) to bypass ~31 cap."},
                "deep_scan": {"type": "boolean", "default": False, "description": "Split saturated grid tiles into 4 sub-tiles."},
                "details": {"type": "boolean", "default": False, "description": "Fetch weekly opening hours & direct Instagram links."},
                "reviews": {"type": "integer", "default": 0, "description": "Fetch 0-5 user reviews and rating histogram."},
                "no_email": {"type": "boolean", "default": False, "description": "Skip website email crawl."},
                "verify_emails": {"type": "boolean", "default": False, "description": "Verify email domains via DNS MX."},
                "no_socials": {"type": "boolean", "default": False, "description": "Skip social profile extraction."},
                "tech": {"type": "boolean", "default": False, "description": "Detect ad pixels, analytics, CMS & intent_score."},
                "min_rating": {"type": "number", "description": "Minimum rating filter (e.g. 4.0)."},
                "no_website": {"type": "boolean", "default": False, "description": "Keep only businesses without a website."},
                "has_phone": {"type": "boolean", "default": False, "description": "Keep only businesses with a phone number."},
                "limit": {"type": "integer", "description": "Maximum number of rows to keep."},
                "full": {"type": "boolean", "default": False, "description": "Keep all raw columns instead of 8 lead fields."},
                "out": {"type": "string", "description": "Output .csv or .json file path inside workspace."},
            },
            "required": ["keyword"],
        },
    },
    {
        "name": "neshan_filter_leads",
        "description": "Count, filter, and sort an existing Neshan results CSV or JSON file without re-scraping.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file": {"type": "string", "description": "Path to existing .csv or .json results file."},
                "min_rating": {"type": "number"},
                "min_reviews": {"type": "integer"},
                "no_website": {"type": "boolean", "default": False},
                "has_phone": {"type": "boolean", "default": False},
                "has_email": {"type": "boolean", "default": False},
                "sort": {"type": "string", "enum": ["rating", "reviews"]},
                "limit": {"type": "integer"},
                "out": {"type": "string"},
            },
            "required": ["file"],
        },
    },
    {
        "name": "neshan_list_jobs",
        "description": "List all scrape jobs stored in the local Neshan Scraper Kit engine.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "neshan_delete_job",
        "description": "Delete a job and its stored CSV from the local Neshan Scraper Kit engine.",
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string", "description": "Full or 8-char prefix of the job ID."}},
            "required": ["job_id"],
        },
    },
]


def _run_py(script_path, args, timeout=900):
    proc = subprocess.run(
        [sys.executable, script_path] + args,
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    return proc.returncode, out.strip()


def _ensure_engine():
    rc, _ = _run_py(ENGINE_PY, ["status"], timeout=15)
    if rc != 0:
        rc2, out2 = _run_py(ENGINE_PY, ["start"], timeout=45)
        if rc2 != 0:
            raise RuntimeError(f"Failed to start engine:\n{out2}")


def call_tool(name, args):
    args = args or {}
    if name == "neshan_engine_status":
        action = args.get("action", "status")
        if action not in ("status", "start", "stop", "restart"):
            raise ValueError(f"Invalid action: {action}")
        rc, out = _run_py(ENGINE_PY, [action], timeout=45)
        return out or f"Exit code {rc}", rc != 0 and action != "status"

    if name == "neshan_list_jobs":
        _ensure_engine()
        rc, out = _run_py(ENGINE_PY, ["jobs"], timeout=30)
        return out, rc != 0

    if name == "neshan_delete_job":
        _ensure_engine()
        rc, out = _run_py(ENGINE_PY, ["delete", str(args["job_id"])], timeout=30)
        return out, rc != 0

    if name == "neshan_filter_leads":
        cmd = [str(args["file"])]
        for k, flag in (
            ("min_rating", "--min-rating"),
            ("min_reviews", "--min-reviews"),
            ("sort", "--sort"),
            ("limit", "--limit"),
            ("out", "--out"),
        ):
            if args.get(k) is not None:
                cmd += [flag, str(args[k])]
        for k, flag in (("no_website", "--no-website"), ("has_phone", "--has-phone"), ("has_email", "--has-email")):
            if args.get(k):
                cmd.append(flag)
        rc, out = _run_py(LEADS_PY, cmd, timeout=60)
        return out, rc != 0

    if name == "neshan_scrape":
        _ensure_engine()
        cmd = [str(args["keyword"])]
        if args.get("lat") and args.get("lon"):
            cmd += [str(args["lat"]), str(args["lon"])]
        if args.get("city"):
            cmd += ["--city", str(args["city"])]
        for k, flag in (
            ("depth", "--depth"),
            ("grid", "--grid"),
            ("reviews", "--reviews"),
            ("min_rating", "--min-rating"),
            ("limit", "--limit"),
            ("out", "--out"),
        ):
            if args.get(k) is not None and args.get(k) != 0:
                cmd += [flag, str(args[k])]
        for k, flag in (
            ("deep_scan", "--deep-scan"),
            ("details", "--details"),
            ("no_email", "--no-email"),
            ("verify_emails", "--verify-emails"),
            ("no_socials", "--no-socials"),
            ("tech", "--tech"),
            ("no_website", "--no-website"),
            ("has_phone", "--has-phone"),
            ("full", "--full"),
        ):
            if args.get(k):
                cmd.append(flag)
        rc, out = _run_py(SCRAPE_PY, cmd, timeout=900)
        return out, rc != 0

    raise ValueError(f"Unknown tool: {name}")


def _reply(msg_id, result=None, error=None):
    resp = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        resp["error"] = error
    else:
        resp["result"] = result
    sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        method = req.get("method")
        msg_id = req.get("id")
        params = req.get("params") or {}

        if method == "notifications/initialized" or msg_id is None:
            continue
        if method == "initialize":
            _reply(msg_id, {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            })
        elif method == "ping":
            _reply(msg_id, {})
        elif method == "tools/list":
            _reply(msg_id, {"tools": TOOLS})
        elif method == "tools/call":
            tname = params.get("name")
            targs = params.get("arguments") or {}
            try:
                text, is_err = call_tool(tname, targs)
                _reply(msg_id, {"content": [{"type": "text", "text": text}], "isError": is_err})
            except Exception as e:
                _reply(msg_id, {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True})
        else:
            _reply(msg_id, error={"code": -32601, "message": f"Method not found: {method}"})


if __name__ == "__main__":
    main()
