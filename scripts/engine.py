#!/usr/bin/env python3
"""Run the Neshan Scraper Kit engine on this machine, without Docker.

    python scripts/engine.py start
    python scripts/engine.py status
    python scripts/engine.py restart
    python scripts/engine.py stop
    python scripts/engine.py jobs
    python scripts/engine.py delete <id>
"""
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT, "engine"))
import browser  # noqa: E402

HOME = browser.HOME
SERVE = os.path.join(KIT, "engine", "serve.py")
STATE = os.path.join(HOME, "state.json")
LOCK = os.path.join(HOME, "start.lock")
LOG = os.path.join(HOME, "engine.log")
MARK = "neshan-kit/"
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))
PY = "py" if os.name == "nt" else "python3"


def public_port():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import scrape
    u = urllib.parse.urlparse(scrape.BASE)
    return u.port or (443 if u.scheme == "https" else 80)


def probe(port, timeout=2):
    try:
        with _NO_PROXY.open(f"http://127.0.0.1:{port}/api/v1/jobs", timeout=timeout) as r:
            return "ours" if (r.headers.get("X-Engine") or "").startswith(MARK) else "other"
    except urllib.error.HTTPError as e:
        e.close()
        return "ours" if (e.headers.get("X-Engine") or "").startswith(MARK) else "other"
    except Exception:
        return None


def port_free(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        return False
    except OSError:
        pass
    with socket.socket() as s:
        if os.name != "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def read_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write_state(st):
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f)
    os.replace(tmp, STATE)


def command_line(pid):
    try:
        if os.name == "nt":
            ps = [
                "powershell", "-NoProfile", "-Command",
                f"[Console]::OutputEncoding=[Text.Encoding]::UTF8; (Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine",
            ]
            out = subprocess.run(ps, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
            return None if out.returncode else out.stdout
        if os.path.exists(f"/proc/{int(pid)}/cmdline"):
            with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
                return f.read().replace(b"\0", b" ").decode("utf-8", "replace")
        return subprocess.run(["ps", "-p", str(int(pid)), "-o", "command="], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return None


def kill(pid):
    cmd = command_line(pid)
    if cmd is None:
        return False
    if os.path.normcase(SERVE) not in os.path.normcase(cmd):
        return True
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        return True
    try:
        os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return True
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except (ProcessLookupError, PermissionError):
            return True
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    return True


def tail(path, lines=15):
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - 8000))
            return "\n".join(f.read().decode("utf-8", "replace").splitlines()[-lines:])
    except OSError:
        return ""


def start(download=True):
    port = public_port()
    browser.make_home()
    seen = probe(port)
    if seen == "ours":
        print(f"✓ The engine is already running: http://localhost:{port}")
        return
    if seen == "other":
        sys.exit(f"✗ Port {port} is in use by another program. Set SCRAPER_PORT in .env to another port.")
    if read_state():
        stop(quiet=True)
    if not port_free(port):
        sys.exit(f"✗ Port {port} is busy.")

    chrome_path = browser.find_chrome()
    if not chrome_path:
        if not download:
            sys.exit(f"✗ No Chrome found. Run: {PY} scripts/engine.py start")
        chrome_path = browser.download()

    env = dict(os.environ, CHROME=chrome_path, SCRAPER_PORT=str(port))
    with open(LOG, "ab") as out:
        kw = {"stdout": out, "stderr": out, "stdin": subprocess.DEVNULL, "cwd": HOME, "env": env}
        if os.name == "nt":
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kw["start_new_session"] = True
        proc = subprocess.Popen([sys.executable, SERVE, "--port", str(port)], **kw)

    write_state({"pid": proc.pid, "port": port, "chrome": chrome_path, "log": LOG})
    deadline = time.time() + 30
    while time.time() < deadline:
        if probe(port) == "ours":
            print(f"✓ Engine running: http://localhost:{port}  (web UI and API)")
            print(f"  Browser: {chrome_path}")
            print(f"  Stop it with: {PY} scripts/engine.py stop")
            return
        if proc.poll() is not None:
            stop(quiet=True)
            sys.exit(f"✗ The engine exited at once (code {proc.returncode}). Log:\n{tail(LOG)}")
        time.sleep(0.5)
    stop(quiet=True)
    sys.exit(f"✗ The engine did not answer within 30 seconds. Log:\n{tail(LOG)}")


def stop(quiet=False):
    st = read_state()
    if not st:
        if not quiet:
            print("The engine is not running.")
        return
    kill(st.get("pid"))
    try:
        os.remove(STATE)
    except OSError:
        pass
    if not quiet:
        print("✓ Engine stopped.")


def status():
    port = public_port()
    if probe(port) == "ours":
        chrome_path = browser.find_chrome() or "(not found)"
        print(f"✓ Running on http://localhost:{port}")
        print(f"  Browser: {chrome_path}")
    else:
        print(f"✗ Not running on http://localhost:{port}")
        sys.exit(1)


def jobs_cmd():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import scrape
    _, body = scrape.req("GET", "/api/v1/jobs")
    items = json.loads(body) or []
    if not items:
        print("No jobs.")
        return
    for j in items:
        p = j.get("Progress") or {}
        print(f"{j['ID'][:8]}  {j['Status']:<8}  {p.get('places', 0):>4} places  {j['Date']}  {j['Name']}")


def delete_cmd(jid):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import scrape
    _, body = scrape.req("GET", "/api/v1/jobs")
    items = json.loads(body) or []
    match = next((j["ID"] for j in items if j["ID"].startswith(jid)), jid)
    scrape.req("DELETE", f"/api/v1/jobs/{match}")
    print(f"✓ Deleted {match}")


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "start":
        start()
    elif cmd == "stop":
        stop()
    elif cmd == "restart":
        stop(quiet=True)
        start(download=False)
    elif cmd == "status":
        status()
    elif cmd == "jobs":
        jobs_cmd()
    elif cmd == "delete" and len(sys.argv) > 2:
        delete_cmd(sys.argv[2])
    else:
        print("Usage: engine.py {start|stop|restart|status|jobs|delete <id>}")
        sys.exit(1)


if __name__ == "__main__":
    main()
