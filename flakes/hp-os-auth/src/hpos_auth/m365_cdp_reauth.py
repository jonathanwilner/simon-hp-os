#!/usr/bin/env python3
"""Option 1 + Option 5: Guarded CDP + Wayland key-entry M365 -> HP PingOne -> passless recovery.

Pure Python stdlib (zero external pip dependencies).
Runs safely alongside `teams-cli session-warm`:
  - If `teams-cli session-warm` already returns 0, exits 0 without opening any tab.
  - If `teams-cli session-warm` returns 1 (`AADSTS50058`), enforces the HP-OS Escape Valve
    and a 2-attempts/hour circuit breaker, opens one background tab to Microsoft 365 login,
    enters only the email hint (never passwords), selects the PingOne Passkey / Security key
    button, optionally sends Enter via `ydotool`/`wtype` (`--allow-ydotool`) for a native
    Chrome WebAuthn chooser sheet, closes its temporary tab plus stale `wsignoutcleanup1.0`
    tabs, and re-runs `teams-cli session-warm --force` to verify recovery.
"""

from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request


DEFAULT_CDP_PORT = 9222
DEFAULT_EMAIL = "jonathan.wilner@hp.com"
DEFAULT_MAX_ATTEMPTS = 2
DEFAULT_WINDOW_SECS = 3600
DEFAULT_STATE_FILE = Path.home() / ".local/state/m365-reauth/cdp-reauth-state.json"
DEFAULT_PROFILE_DIR = Path.home() / ".config/google-chrome-live-control"
DEFAULT_SYSTEM_FLAG = Path("/var/lib/hpos-auth/DISABLED")
DEFAULT_USER_FLAG = Path.home() / ".config/hpos-auth/DISABLED"
DEFAULT_CMDLINE_PATH = Path("/proc/cmdline")
LOGIN_START_URL = "https://outlook.cloud.microsoft/mail/"

ALLOWED_AUTH_HOSTS = frozenset(
    {
        "login.microsoftonline.com",
        "login.external.hp.com",
        "authenticator.pingone.com",
    }
)
SUCCESS_APP_HOSTS = frozenset(
    {
        "outlook.cloud.microsoft",
        "outlook.office.com",
        "teams.cloud.microsoft",
        "teams.microsoft.com",
    }
)
SIGNOUT_MARKERS = ("wsignoutcleanup1.0", "oauth2/v2.0/logout", "wa=wsignout1.0")


def _utc_iso(ts: float | None = None) -> str:
    return (
        datetime.fromtimestamp(ts if ts is not None else time.time(), tz=timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def escape_valve_reason(
    *,
    system_flag: Path = DEFAULT_SYSTEM_FLAG,
    user_flag: Path = DEFAULT_USER_FLAG,
    cmdline_path: Path = DEFAULT_CMDLINE_PATH,
) -> str | None:
    if system_flag.exists():
        return f"system_flag:{system_flag}"
    if user_flag.exists():
        return f"user_flag:{user_flag}"
    try:
        tokens = cmdline_path.read_text(encoding="utf-8", errors="ignore").split()
        if "hpos.auth=off" in tokens:
            return "kernel_cmdline:hpos.auth=off"
    except OSError:
        pass
    return None


def load_state(state_file: Path) -> dict[str, Any]:
    if not state_file.is_file():
        return {"attempts": [], "lastStatus": "never", "lastMessage": "", "lastRunAt": None}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("attempts", [])
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {
        "attempts": [],
        "lastStatus": "corrupt_reset",
        "lastMessage": "",
        "lastRunAt": None,
    }


def save_state(state_file: Path, state: dict[str, Any]) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = state_file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, state_file)


def recent_attempts(state: dict[str, Any], *, now: float, window_secs: int) -> list[float]:
    cutoff = now - window_secs
    out: list[float] = []
    for item in state.get("attempts", []):
        try:
            ts = float(item)
        except (TypeError, ValueError):
            continue
        if ts >= cutoff:
            out.append(ts)
    return sorted(out)


def is_signout_url(url: str) -> bool:
    low = (url or "").lower()
    return any(marker in low for marker in SIGNOUT_MARKERS)


def is_allowed_auth_url(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return host in ALLOWED_AUTH_HOSTS


def is_success_url(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return host in SUCCESS_APP_HOSTS and not is_signout_url(url)


def build_dom_action_js(email: str) -> str:
    """Return safe JS that fills ONLY email (never passwords) and clicks Next / Passkey."""
    email_json = json.dumps(email)
    return f"""(() => {{
  const host = (location.hostname || '').toLowerCase();
  const href = (location.href || '').toLowerCase();
  if (href.includes('wsignoutcleanup') || href.includes('oauth2/v2.0/logout') || href.includes('wa=wsignout1.0')) {{
    return {{ state: 'logout_detected', host }};
  }}
  const allowed = ['login.microsoftonline.com', 'login.external.hp.com', 'authenticator.pingone.com'];
  if (!allowed.includes(host)) {{
    return {{ state: 'other_host', host }};
  }}
  const hasVisiblePw = Array.from(document.querySelectorAll('input[type="password"]')).some(el => {{
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }});
  const clickMatching = (patterns) => {{
    const nodes = Array.from(document.querySelectorAll('button, input[type="submit"], input[type="button"], a[role="button"], [role="button"]'));
    for (const el of nodes) {{
      const r = el.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0 || el.disabled) continue;
      const text = ((el.innerText || el.value || el.getAttribute('aria-label') || '') + '').trim().toLowerCase();
      if (!text) continue;
      if (patterns.some(p => p.test(text))) {{
        el.click();
        return text.slice(0, 80);
      }}
    }}
    return null;
  }};
  // On PingOne or federated HP login, prefer Passkey / Security key before anything else.
  if (host === 'authenticator.pingone.com' || host === 'login.external.hp.com') {{
    const clicked = clickMatching([/passkey/, /security\\s*key/, /hardware\\s*key/, /fido/, /webauthn/, /usb\\s*key/]);
    if (clicked) return {{ state: 'clicked_passkey', host, label: clicked }};
    if (hasVisiblePw) return {{ state: 'password_prompt_stopped', host }};
    return {{ state: 'waiting_pingone', host }};
  }}
  // On Microsoft Entra, never touch password fields; only fill email hint and click Next.
  const emailInput = document.querySelector('input[type="email"], input[name="loginfmt"]');
  if (emailInput) {{
    const r = emailInput.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) {{
      if (!emailInput.value || emailInput.value.trim().toLowerCase() !== {email_json}.toLowerCase()) {{
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
        if (setter) setter.call(emailInput, {email_json}); else emailInput.value = {email_json};
        emailInput.dispatchEvent(new Event('input', {{ bubbles: true }}));
        emailInput.dispatchEvent(new Event('change', {{ bubbles: true }}));
      }}
      const nextClicked = clickMatching([/^next$/, /^sign in$/, /^continue$/]);
      return {{ state: nextClicked ? 'filled_email_and_next' : 'filled_email', host }};
    }}
  }}
  const stayClicked = clickMatching([/^yes$/]);
  if (stayClicked && (document.body.innerText || '').toLowerCase().includes('stay signed in')) {{
    return {{ state: 'clicked_stay_signed_in', host }};
  }}
  if (hasVisiblePw) return {{ state: 'password_prompt_stopped', host }};
  return {{ state: 'waiting_entra', host }};
}})()"""


def send_wayland_enter(*, runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> dict[str, Any]:
    """Option 5 fallback: confirm a native Chrome WebAuthn chooser using wtype or ydotool."""
    if shutil.which("wtype"):
        res = runner(["wtype", "-k", "Return"], capture_output=True, text=True, timeout=5, check=False)
        return {"tool": "wtype", "ok": res.returncode == 0, "rc": res.returncode}
    if shutil.which("ydotool"):
        # Linux evdev keycode 28 = KEY_ENTER (press + release).
        res = runner(["ydotool", "key", "28:1", "28:0"], capture_output=True, text=True, timeout=5, check=False)
        return {"tool": "ydotool", "ok": res.returncode == 0, "rc": res.returncode}
    return {"tool": None, "ok": False, "error": "neither wtype nor ydotool found"}


class MinimalWebSocketClient:
    """Minimal RFC 6455 client for local Chrome DevTools Protocol (127.0.0.1)."""

    def __init__(self, ws_url: str, timeout: float = 10.0) -> None:
        parsed = urllib.parse.urlparse(ws_url)
        if parsed.scheme != "ws" or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError(f"Refusing non-loopback CDP WebSocket URL: {ws_url}")
        host = parsed.hostname
        port = parsed.port or 80
        path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("CDP WebSocket handshake closed")
            buf += chunk
        header = buf.split(b"\r\n\r\n", 1)[0].decode("latin1")
        self._leftover = buf.split(b"\r\n\r\n", 1)[1]
        expected = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if "101" not in header.splitlines()[0] or expected not in header:
            raise ConnectionError(f"CDP WebSocket handshake rejected: {header.splitlines()[0]}")
        self._next_id = 1

    def _read_exact(self, n: int) -> bytes:
        data = self._leftover
        self._leftover = b""
        while len(data) < n:
            chunk = self.sock.recv(max(4096, n - len(data)))
            if not chunk:
                raise ConnectionError("CDP WebSocket closed unexpectedly")
            data += chunk
        if len(data) > n:
            self._leftover = data[n:]
            data = data[:n]
        return data

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        header = bytearray([0x80 | (opcode & 0x0F)])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _recv_message(self) -> str:
        fragments: list[bytes] = []
        while True:
            b0, b1 = self._read_exact(2)
            fin = (b0 & 0x80) != 0
            opcode = b0 & 0x0F
            length = b1 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if (b1 & 0x80) else None
            payload = self._read_exact(length) if length else b""
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise ConnectionError("CDP WebSocket closed by Chrome")
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            fragments.append(payload)
            if fin:
                return b"".join(fragments).decode("utf-8", errors="replace")

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        msg_id = self._next_id
        self._next_id += 1
        body = {"id": msg_id, "method": method}
        if params:
            body["params"] = params
        self._send_frame(0x1, json.dumps(body).encode("utf-8"))
        while True:
            raw = self._recv_message()
            msg = json.loads(raw)
            if msg.get("id") == msg_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} error: {msg['error']}")
                return msg.get("result", {})

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


@dataclass
class CdpEndpoints:
    port: int = DEFAULT_CDP_PORT
    cdp_url: str | None = None

    @classmethod
    def from_url_or_port(cls, *, cdp_url: str | None, port: int = DEFAULT_CDP_PORT) -> "CdpEndpoints":
        if not cdp_url:
            return cls(port=port)
        parsed = urllib.parse.urlparse(cdp_url)
        if parsed.scheme not in ("http", "https") or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError(f"Refusing non-loopback CDP URL: {cdp_url}")
        resolved_port = parsed.port or port
        return cls(port=resolved_port, cdp_url=cdp_url.rstrip("/"))

    @property
    def base_url(self) -> str:
        if self.cdp_url:
            return self.cdp_url.rstrip("/")
        return f"http://127.0.0.1:{self.port}"

    def list_tabs(self) -> list[dict[str, Any]]:
        with urllib.request.urlopen(f"{self.base_url}/json/list", timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def open_tab(self, url: str) -> dict[str, Any]:
        encoded = urllib.parse.quote(url, safe="")
        req = urllib.request.Request(f"{self.base_url}/json/new?{encoded}", method="PUT")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def close_tab(self, tab_id: str) -> bool:
        req = urllib.request.Request(f"{self.base_url}/json/close/{urllib.parse.quote(tab_id)}", method="PUT")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                resp.read()
                return True
        except Exception:
            return False

    def eval_js(self, ws_url: str, expression: str) -> Any:
        ws = MinimalWebSocketClient(ws_url, timeout=8.0)
        try:
            res = ws.call(
                "Runtime.evaluate",
                {"expression": expression, "returnByValue": True, "awaitPromise": False},
            )
            return res.get("result", {}).get("value")
        finally:
            ws.close()

    def get_url(self, ws_url: str) -> str:
        val = self.eval_js(ws_url, "location.href")
        return str(val or "")


def close_stale_signout_tabs(cdp: CdpEndpoints) -> list[str]:
    closed: list[str] = []
    for tab in cdp.list_tabs():
        if tab.get("type") == "page" and is_signout_url(tab.get("url", "")):
            tab_id = str(tab.get("id", ""))
            if tab_id and cdp.close_tab(tab_id):
                closed.append(tab_id)
    return closed


def run_session_warm(
    profile_dir: Path,
    *,
    timeout_secs: int = 30,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[int, str]:
    cmd = [
        "teams-cli",
        "session-warm",
        "--force",
        "--profile-dir",
        str(profile_dir),
        "--timeout-secs",
        str(timeout_secs),
    ]
    res = runner(cmd, capture_output=True, text=True, timeout=timeout_secs + 15, check=False)
    output = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
    return res.returncode, output


def run_recovery(
    *,
    cdp: CdpEndpoints,
    email: str,
    profile_dir: Path,
    state_file: Path,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    window_secs: int = DEFAULT_WINDOW_SECS,
    allow_ydotool: bool = False,
    chooser_wait_secs: float = 5.0,
    step_timeout_secs: float = 45.0,
    system_flag: Path = DEFAULT_SYSTEM_FLAG,
    user_flag: Path = DEFAULT_USER_FLAG,
    cmdline_path: Path = DEFAULT_CMDLINE_PATH,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.time,
    dry_run: bool = False,
) -> tuple[int, dict[str, Any]]:
    now = clock_fn()
    esc = escape_valve_reason(system_flag=system_flag, user_flag=user_flag, cmdline_path=cmdline_path)
    if esc:
        return 2, {"ok": False, "action": "skipped_escape_valve", "reason": esc}

    state = load_state(state_file)
    recent = recent_attempts(state, now=now, window_secs=window_secs)
    stale_tabs = [
        t.get("id") for t in cdp.list_tabs() if t.get("type") == "page" and is_signout_url(t.get("url", ""))
    ]

    if dry_run:
        return 0, {
            "ok": True,
            "action": "dry_run",
            "email": email,
            "cdpPort": cdp.port,
            "allowYdotool": allow_ydotool,
            "attemptsInWindow": len(recent),
            "maxAttempts": max_attempts,
            "staleSignoutTabs": stale_tabs,
        }

    # Check current browser session first; exit immediately if already healthy.
    warm_rc, warm_out = run_session_warm(profile_dir, runner=runner)
    if warm_rc == 0:
        closed = close_stale_signout_tabs(cdp)
        state["attempts"] = recent
        state["lastStatus"] = "already_ok"
        state["lastMessage"] = warm_out[:300]
        state["lastRunAt"] = _utc_iso(now)
        save_state(state_file, state)
        return 0, {
            "ok": True,
            "action": "already_ok",
            "staleSignoutTabsClosed": closed,
            "sessionWarmOutput": warm_out[:300],
        }

    if len(recent) >= max_attempts:
        state["attempts"] = recent
        state["lastStatus"] = "cooldown"
        state["lastMessage"] = f"circuit breaker active: {len(recent)}/{max_attempts} attempts in {window_secs}s"
        state["lastRunAt"] = _utc_iso(now)
        save_state(state_file, state)
        return 2, {
            "ok": False,
            "action": "cooldown",
            "attemptsInWindow": len(recent),
            "maxAttempts": max_attempts,
        }

    # Record attempt before driving Chrome so crashes never bypass the circuit breaker.
    recent.append(now)
    state["attempts"] = recent
    state["lastRunAt"] = _utc_iso(now)
    save_state(state_file, state)

    tab_id = ""
    steps: list[dict[str, Any]] = []
    chooser_triggered = False
    passkey_clicked_at: float | None = None
    dom_js = build_dom_action_js(email)
    try:
        opened = cdp.open_tab(LOGIN_START_URL)
        tab_id = str(opened.get("id", ""))
        ws_url = str(opened.get("webSocketDebuggerUrl", ""))
        deadline = clock_fn() + step_timeout_secs
        while clock_fn() < deadline:
            cur_url = cdp.get_url(ws_url) if ws_url else ""
            if is_success_url(cur_url):
                steps.append({"state": "reached_app", "url": cur_url[:120]})
                break
            if is_allowed_auth_url(cur_url):
                res = cdp.eval_js(ws_url, dom_js)
                if isinstance(res, dict):
                    steps.append(res)
                    st = res.get("state")
                    if st == "password_prompt_stopped":
                        state["lastStatus"] = "password_prompt_stopped"
                        state["lastMessage"] = f"Stopped safely at password prompt on {res.get('host')}"
                        save_state(state_file, state)
                        return 1, {"ok": False, "action": "password_prompt_stopped", "steps": steps}
                    if st == "logout_detected":
                        state["lastStatus"] = "logout_detected"
                        state["lastMessage"] = "Detected sign-out URL; stopped safely"
                        save_state(state_file, state)
                        return 1, {"ok": False, "action": "logout_detected", "steps": steps}
                    if st == "clicked_passkey" and passkey_clicked_at is None:
                        passkey_clicked_at = clock_fn()
            if (
                allow_ydotool
                and passkey_clicked_at is not None
                and not chooser_triggered
                and (clock_fn() - passkey_clicked_at) >= chooser_wait_secs
            ):
                key_res = send_wayland_enter(runner=runner)
                steps.append({"state": "wayland_enter_fallback", **key_res})
                chooser_triggered = True
            sleep_fn(1.5)
    finally:
        if tab_id:
            cdp.close_tab(tab_id)

    closed = close_stale_signout_tabs(cdp)
    verify_rc, verify_out = run_session_warm(profile_dir, runner=runner)
    ok = verify_rc == 0
    state["lastStatus"] = "recovered" if ok else "login_required"
    state["lastMessage"] = verify_out[:300]
    state["lastRunAt"] = _utc_iso(clock_fn())
    save_state(state_file, state)
    return (0 if ok else 1), {
        "ok": ok,
        "action": "recovered" if ok else "login_required",
        "steps": steps,
        "staleSignoutTabsClosed": closed,
        "sessionWarmOutput": verify_out[:300],
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Option 1 + 5: Guarded CDP + Wayland M365 -> PingOne -> passless recovery.")
    mode = p.add_mutually_exclusive_group(required=False)
    mode.add_argument("--status", action="store_true", help="Show Escape Valve, circuit breaker, and stale tab status.")
    mode.add_argument("--dry-run", action="store_true", help="Check guards and CDP tabs without making changes.")
    mode.add_argument("--close-stale-signout-only", action="store_true", help="Close stale wsignoutcleanup1.0 tabs only.")
    mode.add_argument("--run", action="store_true", help="Check session-warm and recover if login_required (default mode).")
    p.add_argument("--port", type=int, default=DEFAULT_CDP_PORT)
    p.add_argument("--cdp-url", default=None, help="Local Chrome DevTools HTTP endpoint URL (e.g. http://127.0.0.1:9222).")
    p.add_argument("--email", default=DEFAULT_EMAIL)
    p.add_argument("--profile-dir", type=Path, default=DEFAULT_PROFILE_DIR)
    p.add_argument("--state-file", type=Path, default=DEFAULT_STATE_FILE)
    p.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    p.add_argument("--window-secs", type=int, default=DEFAULT_WINDOW_SECS)
    p.add_argument("--allow-ydotool", action="store_true", help="Enable Option 5 Wayland Enter fallback for native WebAuthn chooser.")
    p.add_argument("--chooser-wait-secs", type=float, default=5.0)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cdp = CdpEndpoints.from_url_or_port(cdp_url=args.cdp_url, port=args.port)
    try:
        if args.status:
            now = time.time()
            st = load_state(args.state_file)
            recent = recent_attempts(st, now=now, window_secs=args.window_secs)
            tabs = cdp.list_tabs()
            stale = [t.get("id") for t in tabs if t.get("type") == "page" and is_signout_url(t.get("url", ""))]
            print(
                json.dumps(
                    {
                        "escapeValve": escape_valve_reason(),
                        "attemptsInWindow": len(recent),
                        "maxAttempts": args.max_attempts,
                        "lastStatus": st.get("lastStatus"),
                        "lastRunAt": st.get("lastRunAt"),
                        "lastMessage": st.get("lastMessage"),
                        "staleSignoutTabs": stale,
                    },
                    indent=2,
                )
            )
            return 0
        if args.close_stale_signout_only:
            closed = close_stale_signout_tabs(cdp)
            print(json.dumps({"ok": True, "staleSignoutTabsClosed": closed}, indent=2))
            return 0
        rc, payload = run_recovery(
            cdp=cdp,
            email=args.email,
            profile_dir=args.profile_dir,
            state_file=args.state_file,
            max_attempts=args.max_attempts,
            window_secs=args.window_secs,
            allow_ydotool=args.allow_ydotool,
            chooser_wait_secs=args.chooser_wait_secs,
            dry_run=args.dry_run,
        )
        print(json.dumps(payload, indent=2))
        return rc
    except (urllib.error.URLError, ConnectionError, TimeoutError, FileNotFoundError) as exc:
        print(json.dumps({"ok": False, "action": "endpoint_unavailable", "error": str(exc)}, indent=2))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
