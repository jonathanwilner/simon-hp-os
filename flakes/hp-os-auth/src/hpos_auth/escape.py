"""Triple Escape Valve controller for HP-OS Auth.

Checks user-level DISABLED flag, system-level /var/lib/hpos-auth/DISABLED flag,
and standalone kernel command-line token `hpos.auth=off`.
"""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import tempfile
from typing import Any, Callable

from .allowlist import append_audit_event, default_config_dir


DEFAULT_SYSTEM_FLAG = Path("/var/lib/hpos-auth/DISABLED")
DEFAULT_CMDLINE_PATH = Path("/proc/cmdline")

ESCAPE_STOP_USER_UNITS: tuple[str, ...] = (
    "passless.service",
    "hpos-tpm-wallet-unlock.service",
    "agent-auth-broker.service",
)
ESCAPE_START_USER_UNITS: tuple[str, ...] = (
    "passless.service",
    "hpos-tpm-wallet-unlock.service",
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _default_systemctl_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            timeout=10,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return subprocess.CompletedProcess(args=cmd, returncode=127, stdout="", stderr=str(exc))


def _write_flag_0600(flag_path: Path) -> None:
    flag_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{flag_path.name}.",
        suffix=".tmp",
        dir=str(flag_path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        payload = f"DISABLED_AT={_utc_now_iso()}\n".encode("utf-8")
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, flag_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def is_escaped(
    *,
    config_dir: Path | None = None,
    system_flag: Path = DEFAULT_SYSTEM_FLAG,
    cmdline_path: Path = DEFAULT_CMDLINE_PATH,
) -> dict[str, Any]:
    """Evaluate all three escape valve signals (user flag, system flag, kernel cmdline)."""
    cfg_dir = Path(config_dir) if config_dir is not None else default_config_dir()
    user_flag_path = cfg_dir / "DISABLED"
    sys_flag_path = Path(system_flag)
    cmd_path = Path(cmdline_path)

    reasons: list[str] = []
    user_present = user_flag_path.exists()
    if user_present:
        reasons.append(f"user_flag:{user_flag_path}")

    sys_present = sys_flag_path.exists()
    if sys_present:
        reasons.append(f"system_flag:{sys_flag_path}")

    kernel_off = False
    try:
        if cmd_path.exists():
            tokens = cmd_path.read_text(encoding="utf-8", errors="replace").split()
            if "hpos.auth=off" in tokens:
                kernel_off = True
                reasons.append("kernel_cmdline:hpos.auth=off")
    except OSError:
        kernel_off = False

    return {
        "escaped": bool(reasons),
        "reasons": reasons,
        "userFlag": str(user_flag_path),
        "userFlagPresent": user_present,
        "systemFlag": str(sys_flag_path),
        "systemFlagPresent": sys_present,
        "kernelCmdlineOff": kernel_off,
    }


def set_escape_state(
    disabled: bool,
    *,
    stop_services: bool = True,
    config_dir: Path | None = None,
    systemctl_runner: Callable[[list[str]], Any] | None = None,
    system_flag: Path = DEFAULT_SYSTEM_FLAG,
    cmdline_path: Path = DEFAULT_CMDLINE_PATH,
    audit_path: Path | None = None,
) -> dict[str, Any]:
    """Activate (disabled=True) or clear (disabled=False) the HP-OS Auth escape valve."""
    cfg_dir = Path(config_dir) if config_dir is not None else default_config_dir()
    user_flag_path = cfg_dir / "DISABLED"
    sys_flag_path = Path(system_flag)
    runner = systemctl_runner if systemctl_runner is not None else _default_systemctl_runner

    systemctl_calls: list[dict[str, Any]] = []
    system_flag_updated = False

    if disabled:
        _write_flag_0600(user_flag_path)
        try:
            _write_flag_0600(sys_flag_path)
            system_flag_updated = True
        except (PermissionError, OSError):
            system_flag_updated = False

        if stop_services:
            stop_cmd = ["systemctl", "--user", "stop", *ESCAPE_STOP_USER_UNITS]
            res = runner(stop_cmd)
            systemctl_calls.append(
                {
                    "cmd": stop_cmd,
                    "returncode": getattr(res, "returncode", 0),
                }
            )

        status = is_escaped(
            config_dir=cfg_dir,
            system_flag=sys_flag_path,
            cmdline_path=cmdline_path,
        )
        append_audit_event(
            "escape_valve_activated",
            {
                "userFlag": str(user_flag_path),
                "systemFlagUpdated": system_flag_updated,
                "servicesStopped": bool(stop_services),
                "reasons": status["reasons"],
            },
            audit_path=audit_path,
        )
        return {
            "ok": True,
            "action": "disable",
            "systemFlagUpdated": system_flag_updated,
            "systemctlCalls": systemctl_calls,
            **status,
        }

    # disabled=False -> re-enable HP-OS Auth
    try:
        user_flag_path.unlink(missing_ok=True)
    except OSError:
        pass

    try:
        if sys_flag_path.exists():
            sys_flag_path.unlink(missing_ok=True)
            system_flag_updated = True
    except (PermissionError, OSError):
        system_flag_updated = False

    if stop_services:
        reset_cmd = ["systemctl", "--user", "reset-failed"]
        res_reset = runner(reset_cmd)
        systemctl_calls.append(
            {
                "cmd": reset_cmd,
                "returncode": getattr(res_reset, "returncode", 0),
            }
        )
        start_cmd = ["systemctl", "--user", "start", *ESCAPE_START_USER_UNITS]
        res_start = runner(start_cmd)
        systemctl_calls.append(
            {
                "cmd": start_cmd,
                "returncode": getattr(res_start, "returncode", 0),
            }
        )

    status = is_escaped(
        config_dir=cfg_dir,
        system_flag=sys_flag_path,
        cmdline_path=cmdline_path,
    )
    append_audit_event(
        "escape_valve_cleared",
        {
            "userFlag": str(user_flag_path),
            "systemFlagUpdated": system_flag_updated,
            "servicesStarted": bool(stop_services),
            "escaped": status["escaped"],
            "reasons": status["reasons"],
        },
        audit_path=audit_path,
    )
    return {
        "ok": True,
        "action": "enable",
        "systemFlagUpdated": system_flag_updated,
        "systemctlCalls": systemctl_calls,
        **status,
    }
