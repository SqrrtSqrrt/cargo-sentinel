"""The live demo in one command, for pitching without touching a terminal.

    make demo                 # macOS / Linux
    py scripts\\demo.py        # Windows

What it does, so the presenter doesn't have to:
    1. creates .venv and installs everything on the first run
    2. frees ports 8000 and 8080 if an old CargoSentinel run is still on them
    3. starts the API and the dashboard, always on mocked Telstra APIs and the
       offline AI playbook, whatever .env says (no network, no keys, same run
       every time)
    4. checks the API answers, warns if the map tiles can't load (no internet)
    5. opens the dashboard in the browser, empty, in presentation mode: a caption
       tells each moment of the story and the map flies to the truck
    6. waits: Enter starts the trucks, Enter again replays from zero, q quits
    7. stops everything on exit, Ctrl+C included

Only the standard library is used before the venv exists.

Options:
    --pace 2.0     seconds per simulated minute (default 2)
    --hold 8.0     extra seconds after each alert or escalation, to read its caption
                   (the first moment comes ~14 s after Enter, the run takes 2 minutes)
    --ai           let Claude run the investigations if ANTHROPIC_API_KEY is in .env
                   (needs internet; the offline playbook is the default)
    --no-browser   don't open the browser
"""

from __future__ import annotations

import argparse
import atexit
import json
import os
import platform
import re
import shutil
import signal
import subprocess  # noqa: S404  (we start our own servers)
import sys
import tempfile
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = platform.system() == "Windows"
VENV_PY = ROOT / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")
API_PORT, DASH_PORT = 8000, 8080
API = f"http://127.0.0.1:{API_PORT}"
DASHBOARD = f"http://localhost:{DASH_PORT}"
DEMO_TICKS = 40  # the story is over by tick ~31; 40 leaves time to point at it
DEMO_EVENTS = 6  # outage, watch, spoofing, jamming and two escalations: one hold each
LOG_DIR = Path(tempfile.gettempdir()) / "cargosentinel-demo"

# Whatever .env says, the demo runs offline on the mocks, unsigned, with no webhooks.
# Real environment variables win over .env (load_dotenv(override=False)).
DEMO_ENV = {
    "APP_ENV": "development",
    "TELSTRA_MODE": "mock",
    "REPORT_SIGNING_SECRET": "",
    "DISPATCH_WEBHOOK_URL": "",
    "ESCALATION_WEBHOOK_URL": "",
    "ESCALATE_AFTER_MIN": "5",
    "CORS_ORIGINS": "*",
    "LOG_LEVEL": "WARNING",
}

children: list[subprocess.Popen] = []


# --- Output ---------------------------------------------------------------------------

GREEN, YELLOW, RED, BOLD, RESET = (
    ("\033[32m", "\033[33m", "\033[31m", "\033[1m", "\033[0m")
    if sys.stdout.isatty() and not WINDOWS
    else ("", "", "", "", "")
)


def ok(msg: str) -> None:
    print(f"  {GREEN}OK{RESET}  {msg}")


def warn(msg: str) -> None:
    print(f"  {YELLOW}!!{RESET}  {msg}")


def fail(msg: str, hint: str = "") -> None:
    print(f"\n  {RED}{BOLD}PROBLEM:{RESET} {msg}")
    if hint:
        print(f"  {hint}")
    print(f"\n  {BOLD}Plan B: play the demo video and talk over it.{RESET}\n")
    sys.exit(1)


# --- 1. venv --------------------------------------------------------------------------


def ensure_venv() -> None:
    """Re-run this script inside .venv, creating it on the first run."""
    if Path(sys.prefix).resolve() == (ROOT / ".venv").resolve():
        return
    if not VENV_PY.exists():
        print("First run: creating .venv and installing dependencies (1-2 minutes)...")
        subprocess.run([sys.executable, "-m", "venv", str(ROOT / ".venv")], check=True)  # noqa: S603
        pip = [str(VENV_PY), "-m", "pip", "install", "-q"]
        subprocess.run([*pip, "-U", "pip"], check=True)  # noqa: S603
        res = subprocess.run([*pip, "-r", str(ROOT / "requirements-dev.txt")])  # noqa: S603
        if res.returncode != 0:
            fail("installing the dependencies failed.", "Check the internet connection, retry.")
    env_file = ROOT / ".env"
    if not env_file.exists():
        shutil.copy(ROOT / ".env.example", env_file)
    child = subprocess.Popen([str(VENV_PY), str(Path(__file__).resolve()), *sys.argv[1:]])  # noqa: S603
    while True:  # Ctrl+C reaches the child too: let it stop its servers, don't kill it
        try:
            sys.exit(child.wait())
        except KeyboardInterrupt:
            continue


# --- 2. ports -------------------------------------------------------------------------


def get(url: str, timeout: float = 2.0) -> tuple[int, str]:
    """(status, body) for a GET, (0, "") when nothing answers."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as res:  # noqa: S310 (fixed URLs)
            return res.status, res.read(200_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except (OSError, ValueError):
        return 0, ""


def post(url: str, timeout: float = 5.0) -> int:
    req = urllib.request.Request(url, data=b"", method="POST")  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:  # noqa: S310
            return res.status
    except urllib.error.HTTPError as e:
        return e.code
    except OSError:
        return 0


def port_busy(port: int) -> bool:
    import socket

    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as s:
                s.settimeout(0.5)
                if s.connect_ex((host, port)) == 0:
                    return True
        except OSError:
            continue
    return False


def listeners(port: int) -> list[tuple[int, str]]:
    """(pid, process name) of whatever listens on `port`."""
    pids: set[int] = set()
    try:
        if WINDOWS:
            out = subprocess.run(  # noqa: S603
                ["netstat", "-ano", "-p", "TCP"],  # noqa: S607
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 5 and parts[3] == "LISTENING" and parts[1].endswith(f":{port}"):
                    pids.add(int(parts[4]))
        else:
            out = subprocess.run(  # noqa: S603
                ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],  # noqa: S607
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout
            pids = {int(p) for p in out.split() if p.isdigit()}
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    return [(pid, process_name(pid)) for pid in sorted(pids) if pid > 0]


def process_name(pid: int) -> str:
    try:
        if WINDOWS:
            out = subprocess.run(  # noqa: S603
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],  # noqa: S607
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout
            m = re.match(r'"([^"]+)"', out.strip())
            return m.group(1) if m else "?"
        out = subprocess.run(  # noqa: S603
            ["ps", "-p", str(pid), "-o", "command="],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
        return out.strip()[:120] or "?"
    except (OSError, subprocess.SubprocessError):
        return "?"


def kill(pid: int) -> None:
    try:
        if WINDOWS:
            subprocess.run(  # noqa: S603
                ["taskkill", "/PID", str(pid), "/T", "/F"],  # noqa: S607
                capture_output=True,
                timeout=10,
            )
        else:
            os.kill(pid, signal.SIGTERM)
    except (OSError, subprocess.SubprocessError):
        pass


def is_ours(port: int) -> bool:
    """Does an old CargoSentinel API or dashboard answer on this port?"""
    if port == API_PORT:
        status, body = get(f"http://127.0.0.1:{port}/")
        return status == 200 and '"telstra_mode"' in body
    status, body = get(f"http://127.0.0.1:{port}/")
    return status == 200 and "CargoSentinel" in body


def free_port(port: int, label: str) -> None:
    if not port_busy(port):
        ok(f"port {port} free ({label})")
        return
    procs = listeners(port)
    ours = is_ours(port)
    python_only = procs and all("python" in name.lower() for _, name in procs)
    if ours and python_only:
        for pid, _ in procs:
            kill(pid)
    else:
        names = ", ".join(f"{name} (PID {pid})" for pid, name in procs) or "an unknown program"
        if procs and any("docker" in name.lower() for _, name in procs):
            fail(f"port {port} is used by Docker.", "Run `make docker-down`, then retry.")
        warn(f"port {port} ({label}) is used by {names}.")
        answer = input("      Stop it? [Enter = yes, n = no] ").strip().lower()
        if answer.startswith("n") or not procs:
            fail(f"port {port} is still in use.", "Close that program, then retry.")
        for pid, _ in procs:
            kill(pid)
    for _ in range(20):
        if not port_busy(port):
            ok(f"port {port} freed ({label}, an old run was still there)")
            return
        time.sleep(0.25)
    fail(f"port {port} is still in use.", "Restart the computer, or close that program.")


# --- 3-4. servers ---------------------------------------------------------------------


def start(name: str, args: list[str], cwd: Path, env: dict[str, str]) -> subprocess.Popen:
    LOG_DIR.mkdir(exist_ok=True)
    log = (LOG_DIR / f"{name}.log").open("w")
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if WINDOWS else 0  # type: ignore[attr-defined]
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, *args],
        cwd=cwd,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        creationflags=flags,
        start_new_session=not WINDOWS,
    )
    children.append(proc)
    return proc


def stop_all() -> None:
    for proc in children:
        if proc.poll() is None:
            proc.terminate()
    for proc in children:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    children.clear()


def wait_up(proc: subprocess.Popen, name: str, url: str, check) -> str:
    for _ in range(60):
        if proc.poll() is not None:
            tail = (LOG_DIR / f"{name}.log").read_text(errors="replace")[-1500:]
            fail(f"the {name} stopped while starting. Its last lines:\n\n{tail}")
        status, body = get(url)
        if status == 200 and check(body):
            return body
        time.sleep(0.5)
    fail(f"the {name} did not answer within 30 seconds.", f"Log: {LOG_DIR / (name + '.log')}")
    return ""


def internet_ok() -> bool:
    """Can the browser reach the map tile server? Any HTTP answer means yes."""
    import httpx  # in the venv by now; it brings its own certificates

    try:
        httpx.head(
            "https://tile.openstreetmap.org/",
            timeout=4,
            headers={"User-Agent": "CargoSentinel-demo"},
        )
        return True
    except httpx.HTTPError:
        return False


def keep_awake() -> None:
    """macOS: no screen sleep while the demo runs."""
    if platform.system() == "Darwin" and shutil.which("caffeinate"):
        children.append(
            subprocess.Popen(  # noqa: S603
                ["caffeinate", "-dis", "-w", str(os.getpid())],  # noqa: S607
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        )


# --- 6. the run -----------------------------------------------------------------------


INTRO_TICKS = 10  # nothing happens before tick 12: get there quickly


def run_trucks(pace: float, hold: float) -> None:
    secs = round(INTRO_TICKS + (DEMO_TICKS - INTRO_TICKS) * pace + DEMO_EVENTS * hold)
    print(f"\n  {BOLD}Trucks on the road{RESET} (about {secs} s). Watch the dashboard.\n")
    sim = [
        sys.executable,
        "-u",  # alerts print as they happen
        str(ROOT / "simulator" / "simulate.py"),
        "--backend",
        API,
        "--interval",
        str(pace),
        "--ticks",
        str(DEMO_TICKS),
        "--hold",
        str(hold),
        "--intro-ticks",
        str(INTRO_TICKS),
        "--intro-interval",
        "1",
    ]
    try:
        res = subprocess.run(sim, cwd=ROOT)  # noqa: S603
    except KeyboardInterrupt:
        print("\n  Trucks stopped.")
        return
    if res.returncode != 0:
        warn("the simulator stopped with an error. The dashboard keeps what it has.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--pace", type=float, default=2.0, help="seconds per simulated minute")
    parser.add_argument("--hold", type=float, default=8.0, help="extra seconds after each event")
    parser.add_argument("--ai", action="store_true", help="Claude investigations (needs internet)")
    parser.add_argument("--no-browser", action="store_true", help="don't open the browser")
    args = parser.parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # messages in order, even through a pipe

    ensure_venv()
    print(f"\n{BOLD}CargoSentinel live demo{RESET}\n")

    free_port(API_PORT, "API")
    free_port(DASH_PORT, "dashboard")

    env = {**os.environ, **DEMO_ENV, "INVESTIGATOR_ENGINE": "auto" if args.ai else "playbook"}
    if not args.ai:
        env["ANTHROPIC_API_KEY"] = ""
    atexit.register(stop_all)
    if not WINDOWS:  # terminal closed or killed: still stop the servers
        for sig in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, lambda *_: sys.exit(0))
    api = start(
        "api",
        ["-m", "uvicorn", "app.main:app", "--port", str(API_PORT), "--log-level", "warning"],
        ROOT / "backend",
        env,
    )
    dash = start(
        "dashboard",
        ["-m", "http.server", str(DASH_PORT), "--directory", str(ROOT / "dashboard")],
        ROOT,
        env,
    )
    body = wait_up(api, "api", f"{API}/", lambda b: '"telstra_mode"' in b)
    if json.loads(body).get("telstra_mode") != "mock":
        fail("the API did not start on the mocks.", "Remove TELSTRA_MODE from the shell, retry.")
    ok("API running, Telstra APIs mocked")
    wait_up(dash, "dashboard", f"http://127.0.0.1:{DASH_PORT}/", lambda b: "CargoSentinel" in b)
    ok(f"dashboard running on {DASHBOARD}")
    ok(
        "AI investigator: "
        + ("Claude if ANTHROPIC_API_KEY is in .env, else offline" if args.ai else "offline")
    )
    if internet_ok():
        ok("internet OK, the detailed map will load")
    else:
        warn("no internet: the built-in offline map is shown instead of the detailed one.")
        warn("Everything else works. Use the phone's hotspot if you want the detailed map.")
    keep_awake()

    if post(f"{API}/reset") != 200:
        fail("the API did not reset.")
    if not args.no_browser:
        # ?present: story captions and camera; ?v: never a cached old page
        webbrowser.open(f"{DASHBOARD}/?present&v={int(time.time())}")
    print(
        f"\n  Dashboard open and empty. Put it full screen, zoom 125%.\n"
        f"  {BOLD}Enter{RESET} = start the trucks    {BOLD}q{RESET} + Enter = quit\n"
    )
    while True:
        try:
            choice = input("  > ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            break
        if choice.startswith("q"):
            break
        if api.poll() is not None or dash.poll() is not None:
            fail("a server stopped.", f"Logs in {LOG_DIR}. Run the command again.")
        run_trucks(args.pace, args.hold)
        print(
            f"\n  {GREEN}Done.{RESET} Everything stays on the dashboard: open the alerts, the AI"
            f" investigation.\n  {BOLD}Enter{RESET} = replay from zero    "
            f"{BOLD}q{RESET} + Enter = quit\n"
        )
    print("  Stopping the API and the dashboard.")
    stop_all()
    print("  Bye.\n")


if __name__ == "__main__":
    main()
