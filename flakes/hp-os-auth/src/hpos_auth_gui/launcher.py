#!/usr/bin/env python3
"""Desktop launcher for `hp-os-auth-center` (HP-OS · GMT-OS Passkeys & Vault Control Center).

Reuses an active user control-plane server via `~/.local/state/hpos-auth/gui.json`
when healthy, or starts `HposAuthGuiServer` in-process on `127.0.0.1` and opens
a borderless Wayland app surface (`--app=http://127.0.0.1:<port>/?token=<tok>`).
Supports `--serve-only` for headless verification and screenshot capture.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

_GUI_PKG_DIR = Path(__file__).resolve().parent
_SRC_ROOT = _GUI_PKG_DIR.parent
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from hpos_auth_gui.server import (  # noqa: E402
    CSRF_HEADER_NAME,
    create_server,
)

CHROMIUM_CANDIDATES: tuple[str, ...] = (
    "google-chrome-stable",
    "google-chrome",
    "chromium",
    "chromium-browser",
    "brave",
)


def default_gui_state_file() -> Path:
    """Return `~/.local/state/hpos-auth/gui.json` (honoring HPOS_AUTH_STATE_DIR / XDG_STATE_HOME)."""
    explicit = os.environ.get("HPOS_AUTH_GUI_STATE_FILE", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    state_override = os.environ.get("HPOS_AUTH_STATE_DIR", "").strip()
    if state_override:
        return Path(state_override).expanduser() / "gui.json"
    xdg_state = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(xdg_state).expanduser() if xdg_state else (Path.home() / ".local" / "state")
    return base / "hpos-auth" / "gui.json"


def _write_gui_state_0600(state_file: Path, payload: dict[str, Any]) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{state_file.name}.",
        suffix=".tmp",
        dir=str(state_file.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, state_file)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _remove_owned_gui_state(state_file: Path, expected_pid: int) -> None:
    if not state_file.is_file():
        return
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("pid") == expected_pid:
            state_file.unlink(missing_ok=True)
    except (OSError, json.JSONDecodeError):
        pass


def probe_active_instance(state_file: Path, timeout: float = 0.8) -> dict[str, Any] | None:
    """Return active server metadata from `gui.json` if alive and token-verified."""
    if not state_file.is_file():
        return None
    try:
        info = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(info, dict):
        return None

    host = str(info.get("host") or "127.0.0.1")
    port = info.get("port")
    token = str(info.get("token") or "")
    if not isinstance(port, int) or port <= 0 or not token:
        return None

    host_fmt = f"[{host}]" if ":" in host else host
    base_url = f"http://{host_fmt}:{port}"
    app_url = f"{base_url}/?token={urllib.parse.quote(token, safe='')}"

    try:
        req_index = urllib.request.Request(app_url, method="GET")
        with urllib.request.urlopen(req_index, timeout=timeout) as resp:
            if resp.status != 200:
                return None

        req_state = urllib.request.Request(
            f"{base_url}/api/state",
            headers={CSRF_HEADER_NAME: token},
            method="GET",
        )
        with urllib.request.urlopen(req_state, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            payload = json.loads(resp.read().decode("utf-8"))
            if not isinstance(payload, dict) or not payload.get("ok"):
                return None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
        return None

    return {
        "listening": app_url,
        "baseUrl": base_url,
        "host": host,
        "port": port,
        "token": token,
        "pid": info.get("pid"),
        "reused": True,
    }


def resolve_browser_command(app_url: str) -> list[str] | None:
    """Build borderless Chromium `--app=<url>` command, falling back to `xdg-open`."""
    override = os.environ.get("HPOS_AUTH_BROWSER", "").strip()
    candidates: list[str] = [override] if override else []
    candidates.extend(CHROMIUM_CANDIDATES)

    for candidate in candidates:
        if not candidate:
            continue
        binary = candidate if os.path.isabs(candidate) and os.access(candidate, os.X_OK) else shutil.which(candidate)
        if binary:
            cmd = [
                binary,
                f"--app={app_url}",
                "--new-window",
                "--window-size=1440,900",
            ]
            if os.environ.get("WAYLAND_DISPLAY"):
                cmd.append("--ozone-platform-hint=auto")
            return cmd

    xdg_open = shutil.which("xdg-open")
    if xdg_open:
        return [xdg_open, app_url]
    return None


def open_app_window(app_url: str) -> dict[str, Any]:
    """Spawn the desktop app window detached from the server terminal."""
    cmd = resolve_browser_command(app_url)
    if cmd is None:
        return {"launched": False, "reason": "no_browser_found", "url": app_url}
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return {"launched": True, "command": cmd[0], "pid": proc.pid, "url": app_url}
    except OSError as exc:
        return {"launched": False, "reason": str(exc), "url": app_url}


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hp-os-auth-center",
        description="Launch the HP-OS · GMT-OS Passkeys & Vault Control Center desktop surface.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Loopback bind host (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Optional TCP port (default: 0 ephemeral, or reuse active user instance).",
    )
    parser.add_argument(
        "--allow-lan",
        action="store_true",
        help="Explicitly allow binding to a non-loopback address.",
    )
    parser.add_argument(
        "--serve-only",
        action="store_true",
        help="Run HTTP server without launching a browser window and print JSON listening info.",
    )
    parser.add_argument(
        "--no-reuse",
        action="store_true",
        help="Always start a fresh in-process server instead of reusing gui.json.",
    )
    parser.add_argument(
        "--state-file",
        default=None,
        help="Override path to gui.json lock/port metadata file.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Log HTTP access lines to stderr.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    state_file = Path(args.state_file).expanduser() if args.state_file else default_gui_state_file()

    can_reuse = (not args.no_reuse) and (args.port is None) and (not args.serve_only)
    if can_reuse:
        existing = probe_active_instance(state_file)
        if existing is not None:
            open_app_window(existing["listening"])
            return 0

    bind_port = 0 if args.port is None else int(args.port)
    try:
        srv = create_server(
            host=args.host,
            port=bind_port,
            allow_lan=args.allow_lan,
            quiet=not args.verbose,
        )
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2

    my_pid = os.getpid()
    info: dict[str, Any] = {
        "listening": srv.app_url,
        "baseUrl": srv.base_url,
        "host": srv.bind_host,
        "port": srv.bind_port,
        "token": srv.csrf_token,
        "pid": my_pid,
    }
    _write_gui_state_0600(state_file, info)

    stop_once = threading.Event()

    def _request_shutdown(_signum: int, _frame: Any) -> None:
        if not stop_once.is_set():
            stop_once.set()
            threading.Thread(target=srv.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _request_shutdown)
        except (ValueError, OSError):
            pass

    if args.serve_only:
        print(json.dumps(info), flush=True)
    else:
        launch_meta = open_app_window(srv.app_url)
        if args.verbose:
            print(json.dumps({**info, "window": launch_meta}), file=sys.stderr, flush=True)

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        _remove_owned_gui_state(state_file, my_pid)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
