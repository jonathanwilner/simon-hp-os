"""Chrome-to-Passless (`com.thewilners.passless` HarmonyOS 7 API 26 + fleet `pass`) OpenPGP vault sync."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import sqlite3
import subprocess
import tempfile
from typing import Any, Callable

from .allowlist import (
    _atomic_write_json_0600,
    append_audit_event,
    default_audit_path,
    default_config_dir,
    default_state_dir,
)
from .escape import DEFAULT_CMDLINE_PATH, DEFAULT_SYSTEM_FLAG, is_escaped
from .passless_status import default_passless_data_dir
from .tpm_wallet import _atomic_write_bytes_0600
from .vault import (
    VaultChain,
    _copy_sqlite_to_temp_0600,
    _default_cmd_runner,
    _extract_host,
    _get_chrome_safe_storage_secret,
    decrypt_chromium_v11,
)

HARMONY_TARGET = "com.thewilners.passless (jonathanwilner/passless-store)"
HARMONY_COMPANION_APP = "com.thewilners.passless (HarmonyOS 7 API 26)"
HUAWEI_CLOUD_WEB_API_NOTE: dict[str, Any] = {
    "available": False,
    "note": (
        "Huawei Mobile Cloud (cloud.huawei.com) exposes no third-party Password Vault API; "
        "Chrome logins sync end-to-end encrypted via passless-store to Passless HarmonyOS Companion."
    ),
}

MANIFEST_FILENAME = "harmony-vault-sync-manifest.json"
HMAC_KEY_FILENAME = "harmony-sync-hmac.key"
HMAC_KEY_LEN = 32
MAX_VAULT_RELPATH_LEN = 179
MAX_GPG_WORKERS = 6

_FINGERPRINT_RE = re.compile(r"^(?:[0-9A-Fa-f]{40}|[0-9A-Fa-f]{64})$")
_PHONE_NAME_HINTS: tuple[str, ...] = (
    "harmony",
    "phone",
    "mate",
    "pura",
    "pocket",
    "mobile",
    "handset",
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _atomic_write_bytes_mode(target: Path, data: bytes, mode: int) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def resolve_harmony_pass_dir(
    explicit_dir: Path | None = None,
    *,
    passless_data_dir: Path | None = None,
) -> Path:
    """Resolve `pass_dir` preferring `~/.local/share/passless/password-store`, then `PASSWORD_STORE_DIR`."""
    if explicit_dir is not None:
        return Path(explicit_dir).expanduser()
    env_override = os.environ.get("HPOS_HARMONY_PASS_DIR", "").strip()
    if env_override:
        return Path(env_override).expanduser()
    data_dir = Path(passless_data_dir).expanduser() if passless_data_dir is not None else default_passless_data_dir()
    passless_store = data_dir / "password-store"
    if passless_store.is_dir():
        return passless_store
    pw_store_env = os.environ.get("PASSWORD_STORE_DIR", "").strip()
    if pw_store_env:
        return Path(pw_store_env).expanduser()
    return Path.home() / ".password-store"


def resolve_harmony_gnupghome(
    explicit_gnupghome: Path | None = None,
    *,
    passless_data_dir: Path | None = None,
) -> Path | None:
    """Resolve `gnupghome` preferring `~/.local/share/passless/gnupg` if present."""
    if explicit_gnupghome is not None:
        return Path(explicit_gnupghome).expanduser()
    env_gpg = os.environ.get("HPOS_HARMONY_GNUPGHOME", "").strip() or os.environ.get("GNUPGHOME", "").strip()
    if env_gpg:
        return Path(env_gpg).expanduser()
    data_dir = Path(passless_data_dir).expanduser() if passless_data_dir is not None else default_passless_data_dir()
    passless_gpg = data_dir / "gnupg"
    if passless_gpg.is_dir():
        return passless_gpg
    return None


def read_gpg_id_fingerprints(pass_dir: Path) -> list[str]:
    """Read `.gpg-id` and validate every non-comment line is a full 40- or 64-hex primary fingerprint."""
    gpg_id_path = Path(pass_dir) / ".gpg-id"
    if not gpg_id_path.is_file():
        raise FileNotFoundError(f"Passless store .gpg-id policy not found: {gpg_id_path}")

    fingerprints: list[str] = []
    seen: set[str] = set()
    for raw_line in gpg_id_path.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not _FINGERPRINT_RE.fullmatch(stripped):
            raise ValueError(
                "Passless .gpg-id entries must be full 40- or 64-hex primary fingerprints "
                f"(com.thewilners.passless compatibility); got {stripped!r}"
            )
        upper = stripped.upper()
        if upper not in seen:
            seen.add(upper)
            fingerprints.append(upper)

    if not fingerprints:
        raise ValueError(f"Passless .gpg-id contains no recipient fingerprints: {gpg_id_path}")
    return fingerprints


def sanitize_recipient_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (name or "").strip()).strip("-.")
    if not cleaned or ".." in cleaned:
        raise ValueError("Invalid recipient name")
    return cleaned[:64]


def sanitize_vault_entry_relpath(domain: str, username: str) -> str:
    """Build a GitHubStore-safe `vault/<safe_domain>/<safe_username>.gpg` relative POSIX path (< 180 chars)."""
    host = _extract_host(domain) or (domain or "").strip().lower()
    safe_domain = re.sub(r"[\x00-\x1f\x7f/\\\s]+", "_", host).strip("._")
    while ".." in safe_domain:
        safe_domain = safe_domain.replace("..", "_")
    safe_domain = safe_domain.strip("._")
    if not safe_domain:
        raise ValueError("Credential domain cannot be empty")
    if len(safe_domain) > 72:
        dom_hash = hashlib.sha256(host.encode("utf-8")).hexdigest()[:8]
        safe_domain = f"{safe_domain[:63]}-{dom_hash}"

    raw_user = username or ""
    cleaned_user = re.sub(r"[\x00-\x1f\x7f/\\\s]+", "_", raw_user.strip())
    while ".." in cleaned_user:
        cleaned_user = cleaned_user.replace("..", "_")
    cleaned_user = cleaned_user.strip(".")
    if not cleaned_user or cleaned_user in (".", ".."):
        safe_user = "default"
    else:
        safe_user = cleaned_user

    # Disambiguate if character replacement altered distinct unsafe chars or length exceeds 180 chars.
    rel_candidate = f"vault/{safe_domain}/{safe_user}.gpg"
    needs_hash = len(rel_candidate) > MAX_VAULT_RELPATH_LEN or (
        raw_user.strip() != "" and safe_user != raw_user.strip()
    )
    if needs_hash:
        user_hash = hashlib.sha256(raw_user.encode("utf-8")).hexdigest()[:8]
        # `vault/` (6) + `/` (1) + `-` (1) + 8-hex (8) + `.gpg` (4) = 20 fixed chars
        budget = max(8, MAX_VAULT_RELPATH_LEN - len(safe_domain) - 20)
        prefix = safe_user[:budget].rstrip("._-") or "user"
        safe_user = f"{prefix}-{user_hash}"
        rel_candidate = f"vault/{safe_domain}/{safe_user}.gpg"

    return rel_candidate


def inspect_armored_public_key(
    armored_public_key: str,
    *,
    gpg_bin: str = "gpg",
    gnupghome: Path | None = None,
    cmd_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
) -> list[str]:
    """Verify public-key-only PGP armor (`show-only`), rejecting `sec`/`ssb` private key packets."""
    if not isinstance(armored_public_key, str) or "-----BEGIN PGP PUBLIC KEY BLOCK-----" not in armored_public_key:
        raise ValueError("Armored OpenPGP public key block (-----BEGIN PGP PUBLIC KEY BLOCK-----) is required")
    if (
        "-----BEGIN PGP PRIVATE KEY BLOCK-----" in armored_public_key
        or "-----BEGIN PGP SECRET KEY BLOCK-----" in armored_public_key
    ):
        raise ValueError("Private OpenPGP key armor is strictly rejected; enroll public keys only")

    runner = cmd_runner if cmd_runner is not None else _default_cmd_runner
    cmd: list[str] = [gpg_bin]
    if gnupghome is not None:
        gnupghome.mkdir(parents=True, exist_ok=True, mode=0o700)
        cmd.extend(["--homedir", str(gnupghome)])
    cmd.extend(
        [
            "--batch",
            "--no-auto-key-retrieve",
            "--with-colons",
            "--import-options",
            "show-only",
            "--import",
        ]
    )
    res = runner(cmd, input_bytes=armored_public_key.encode("utf-8"), timeout=15.0)
    out_text = res.stdout.decode("utf-8", errors="replace")
    for line in out_text.splitlines():
        fields = line.split(":")
        if fields and fields[0] in ("sec", "ssb"):
            raise ValueError("Rejected PGP key containing private key packets (sec/ssb)")

    if res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"gpg public key inspection failed: {err or res.returncode}")

    fingerprints: list[str] = []
    awaiting_primary_fpr = False
    for line in out_text.splitlines():
        fields = line.split(":")
        rec_type = fields[0] if fields else ""
        if rec_type == "pub":
            awaiting_primary_fpr = True
        elif rec_type in ("sub", "uid", "uat"):
            if rec_type == "sub":
                awaiting_primary_fpr = False
        elif rec_type == "fpr" and awaiting_primary_fpr and len(fields) > 9:
            fpr = fields[9].strip().upper()
            if not _FINGERPRINT_RE.fullmatch(fpr):
                raise ValueError(f"Extracted invalid primary fingerprint: {fpr!r}")
            if fpr not in fingerprints:
                fingerprints.append(fpr)
            awaiting_primary_fpr = False

    if not fingerprints:
        raise ValueError("No valid 40- or 64-hex primary OpenPGP fingerprint found in public key")
    return fingerprints


class HarmonyVaultSync:
    """End-to-end OpenPGP Chrome-to-Passless vault synchronizer for Linux fleet `pass` & HarmonyOS 7."""

    def __init__(
        self,
        *,
        pass_dir: Path | None = None,
        gnupghome: Path | None = None,
        passless_data_dir: Path | None = None,
        chrome_config_dir: Path | None = None,
        state_dir: Path | None = None,
        config_dir: Path | None = None,
        audit_path: Path | None = None,
        manifest_path: Path | None = None,
        hmac_key_path: Path | None = None,
        vault_chain: Any | None = None,
        gpg_bin: str = "gpg",
        max_workers: int = MAX_GPG_WORKERS,
        system_flag: Path = DEFAULT_SYSTEM_FLAG,
        cmdline_path: Path = DEFAULT_CMDLINE_PATH,
        cmd_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
    ) -> None:
        self.passless_data_dir = (
            Path(passless_data_dir).expanduser()
            if passless_data_dir is not None
            else default_passless_data_dir()
        )
        self.pass_dir = resolve_harmony_pass_dir(pass_dir, passless_data_dir=self.passless_data_dir)
        self.gnupghome = resolve_harmony_gnupghome(gnupghome, passless_data_dir=self.passless_data_dir)
        self.chrome_config_dir = Path(chrome_config_dir).expanduser() if chrome_config_dir is not None else None
        self.state_dir = Path(state_dir).expanduser() if state_dir is not None else default_state_dir()
        self.config_dir = Path(config_dir).expanduser() if config_dir is not None else default_config_dir()
        self.audit_path = Path(audit_path).expanduser() if audit_path is not None else default_audit_path()
        self.manifest_path = (
            Path(manifest_path).expanduser()
            if manifest_path is not None
            else (self.state_dir / MANIFEST_FILENAME)
        )
        self.hmac_key_path = (
            Path(hmac_key_path).expanduser()
            if hmac_key_path is not None
            else (self.state_dir / HMAC_KEY_FILENAME)
        )
        self.vault_chain = vault_chain
        self.gpg_bin = gpg_bin
        self.max_workers = max(1, int(max_workers))
        self.system_flag = Path(system_flag)
        self.cmdline_path = Path(cmdline_path)
        self.cmd_runner = cmd_runner if cmd_runner is not None else _default_cmd_runner

    def _check_escape(self) -> None:
        escape_state = is_escaped(
            config_dir=self.config_dir,
            system_flag=self.system_flag,
            cmdline_path=self.cmdline_path,
        )
        if escape_state["escaped"]:
            raise PermissionError("HP-OS Auth escape valve is active; HarmonyOS vault sync is refused.")

    def _ensure_hmac_key(self) -> bytes:
        if self.hmac_key_path.is_file():
            existing = self.hmac_key_path.read_bytes()
            if len(existing) == HMAC_KEY_LEN:
                return existing
        key = secrets.token_bytes(HMAC_KEY_LEN)
        _atomic_write_bytes_0600(self.hmac_key_path, key)
        return key

    def _load_manifest(self) -> dict[str, Any]:
        if not self.manifest_path.is_file():
            return {
                "version": 1,
                "lastSyncAt": None,
                "lastWrittenCount": 0,
                "harmonyRecipients": [],
                "entries": {},
            }
        try:
            parsed = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                entries = parsed.get("entries")
                harmony_recs = parsed.get("harmonyRecipients")
                return {
                    "version": int(parsed.get("version", 1)),
                    "lastSyncAt": parsed.get("lastSyncAt"),
                    "lastWrittenCount": int(parsed.get("lastWrittenCount", 0) or 0),
                    "harmonyRecipients": list(harmony_recs) if isinstance(harmony_recs, list) else [],
                    "entries": dict(entries) if isinstance(entries, dict) else {},
                }
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            pass
        return {
            "version": 1,
            "lastSyncAt": None,
            "lastWrittenCount": 0,
            "harmonyRecipients": [],
            "entries": {},
        }

    def _save_manifest(self, manifest: dict[str, Any]) -> None:
        _atomic_write_json_0600(self.manifest_path, manifest)

    @staticmethod
    def _compute_entry_hmac(
        hmac_key: bytes,
        *,
        domain: str,
        username: str,
        password: str,
        origin_url: str,
        recipients_csv: str,
    ) -> str:
        buf = bytearray(
            f"{domain}\0{username}\0{password}\0{origin_url}\0{recipients_csv}".encode("utf-8")
        )
        try:
            return hmac.new(hmac_key, buf, hashlib.sha256).hexdigest()
        finally:
            for idx in range(len(buf)):
                buf[idx] = 0

    def _gpg_base_cmd(self) -> list[str]:
        cmd: list[str] = [self.gpg_bin]
        if self.gnupghome is not None:
            self.gnupghome.mkdir(parents=True, exist_ok=True, mode=0o700)
            cmd.extend(["--homedir", str(self.gnupghome)])
        cmd.extend(["--batch", "--no-auto-key-retrieve"])
        return cmd

    def _import_store_recipient_keys(self) -> int:
        """Import `recipients/*.asc` public-only keys once before parallel encryption."""
        recipients_dir = self.pass_dir / "recipients"
        if not recipients_dir.is_dir():
            return 0
        imported = 0
        for asc_file in sorted(recipients_dir.glob("*.asc")):
            if not asc_file.is_file():
                continue
            armored = asc_file.read_text(encoding="utf-8")
            inspect_armored_public_key(
                armored,
                gpg_bin=self.gpg_bin,
                gnupghome=self.gnupghome,
                cmd_runner=self.cmd_runner,
            )
            res = self.cmd_runner(
                [*self._gpg_base_cmd(), "--import", str(asc_file)],
                timeout=15.0,
            )
            if res.returncode != 0:
                err = res.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"Failed to import Passless recipient key {asc_file.name}: {err}")
            imported += 1
        return imported

    def _encrypt_gpg_bytes(self, plaintext: bytes | bytearray, fingerprints: list[str]) -> bytes:
        cmd: list[str] = [
            *self._gpg_base_cmd(),
            "--yes",
            "--trust-model",
            "always",
            "--no-throw-keyids",
            "--rfc4880",
        ]
        for fpr in fingerprints:
            cmd.extend(["--recipient", fpr])
        cmd.append("--encrypt")

        res = self.cmd_runner(cmd, input_bytes=bytes(plaintext), timeout=20.0)
        if res.returncode != 0 or not res.stdout:
            err = res.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"gpg encryption failed: {err or res.returncode}")
        return res.stdout

    def _decrypt_gpg_bytes_optional(self, gpg_file: Path) -> bytearray | None:
        if not gpg_file.is_file():
            return None
        cmd = [*self._gpg_base_cmd(), "--yes", "--quiet", "--decrypt", str(gpg_file)]
        res = self.cmd_runner(cmd, timeout=15.0)
        if res.returncode != 0:
            return None
        return bytearray(res.stdout)

    def _decrypt_gpg_bytes_strict(self, gpg_file: Path) -> bytearray:
        cmd = [*self._gpg_base_cmd(), "--yes", "--quiet", "--decrypt", str(gpg_file)]
        res = self.cmd_runner(cmd, timeout=15.0)
        if res.returncode != 0:
            err = res.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"gpg decryption failed for {gpg_file.name}: {err or res.returncode}")
        return bytearray(res.stdout)

    def _extract_preserved_otpauth_lines(self, gpg_file: Path) -> list[str]:
        decrypted = self._decrypt_gpg_bytes_optional(gpg_file)
        if decrypted is None:
            return []
        try:
            text = decrypted.decode("utf-8", errors="replace")
            otp_lines: list[str] = []
            for raw_line in text.splitlines():
                stripped = raw_line.strip()
                if stripped.lower().startswith("otpauth://") and stripped not in otp_lines:
                    otp_lines.append(stripped)
            return otp_lines
        finally:
            for idx in range(len(decrypted)):
                decrypted[idx] = 0

    def _iter_chrome_credentials(self, vc: Any) -> list[dict[str, Any]]:
        """Read decrypted Chrome credentials via `vc.iter_decrypted_chrome_credentials()` or direct SQLite v11."""
        if vc is None:
            vc = VaultChain(
                chrome_config_dir=self.chrome_config_dir,
                pass_dir=self.pass_dir,
                config_dir=self.config_dir,
                audit_path=self.audit_path,
                system_flag=self.system_flag,
                cmdline_path=self.cmdline_path,
                cmd_runner=self.cmd_runner,
            )
        if hasattr(vc, "iter_decrypted_chrome_credentials") and callable(vc.iter_decrypted_chrome_credentials):
            out: list[dict[str, Any]] = []
            for item in vc.iter_decrypted_chrome_credentials():
                if not isinstance(item, dict):
                    continue
                pw = item.get("password") if "password" in item else item.get("secret", "")
                out.append(
                    {
                        "domain": str(item.get("domain") or ""),
                        "username": str(item.get("username") or ""),
                        "password": str(pw or ""),
                        "originUrl": str(item.get("originUrl") or item.get("origin_url") or ""),
                        "dateLastUsed": int(item.get("dateLastUsed") or item.get("date_last_used") or 0),
                    }
                )
            return out

        effective_vc = (
            vc
            if isinstance(vc, VaultChain)
            else VaultChain(
                chrome_config_dir=self.chrome_config_dir,
                pass_dir=self.pass_dir,
                config_dir=self.config_dir,
                audit_path=self.audit_path,
                system_flag=self.system_flag,
                cmdline_path=self.cmdline_path,
                cmd_runner=self.cmd_runner,
            )
        )
        safe_secret = _get_chrome_safe_storage_secret(cmd_runner=effective_vc.cmd_runner)
        records: list[dict[str, Any]] = []

        for _chrome_root, db_path in effective_vc._iter_chrome_login_dbs_with_roots():
            cleanup_paths: list[Path] = []
            conn: sqlite3.Connection | None = None
            try:
                tmp_db, cleanup_paths = _copy_sqlite_to_temp_0600(db_path)
                conn = sqlite3.connect(str(tmp_db))
                cur = conn.cursor()

                meta_version = 43
                try:
                    cur.execute("SELECT value FROM meta WHERE key = 'version'")
                    m_row = cur.fetchone()
                    if m_row is not None:
                        meta_version = int(m_row[0])
                except (sqlite3.Error, ValueError, TypeError):
                    meta_version = 43

                cur.execute("PRAGMA table_info(logins)")
                cols = {str(r[1]) for r in cur.fetchall()}
                if not {"origin_url", "username_value", "password_value"}.issubset(cols):
                    continue

                signon_expr = "signon_realm" if "signon_realm" in cols else "''"
                blacklist_expr = "COALESCE(blacklisted_by_user, 0)" if "blacklisted_by_user" in cols else "0"
                last_used_expr = "COALESCE(date_last_used, 0)" if "date_last_used" in cols else "0"

                cur.execute(
                    f"""
                    SELECT origin_url, {signon_expr}, username_value, password_value, {last_used_expr}
                    FROM logins
                    WHERE password_value IS NOT NULL
                      AND length(password_value) > 0
                      AND {blacklist_expr} = 0
                    """
                )
                for origin_url, signon_realm, row_user, raw_blob, date_last_used in cur.fetchall():
                    host = _extract_host(str(origin_url or "")) or _extract_host(str(signon_realm or ""))
                    if not host:
                        continue
                    blob = (
                        bytes(raw_blob)
                        if isinstance(raw_blob, (bytes, bytearray, memoryview))
                        else str(raw_blob).encode("utf-8")
                    )
                    try:
                        pw_str = decrypt_chromium_v11(
                            blob,
                            safe_secret,
                            meta_version,
                            openssl_bin=effective_vc.openssl_bin,
                        )
                    except Exception:
                        pw_str = ""
                    records.append(
                        {
                            "domain": host,
                            "username": str(row_user or ""),
                            "password": pw_str,
                            "originUrl": str(origin_url or signon_realm or ""),
                            "dateLastUsed": int(date_last_used or 0),
                        }
                    )
            except (sqlite3.Error, OSError):
                continue
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except sqlite3.Error:
                        pass
                for p in cleanup_paths:
                    try:
                        p.unlink(missing_ok=True)
                    except OSError:
                        pass
        return records

    def _build_git_env(self) -> dict[str, str]:
        env = dict(os.environ)
        candidate_dirs = [self.passless_data_dir, self.pass_dir.parent]
        for base in candidate_dirs:
            sync_key = base / "store-sync"
            if sync_key.is_file():
                ssh_cmd = [
                    "ssh",
                    "-i",
                    str(sync_key),
                    "-o",
                    "ControlMaster=no",
                    "-o",
                    "ControlPath=none",
                    "-o",
                    "IdentitiesOnly=yes",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "ConnectTimeout=5",
                ]
                known_hosts = base / "known_hosts"
                if known_hosts.is_file():
                    ssh_cmd.extend(
                        [
                            "-o",
                            "StrictHostKeyChecking=yes",
                            "-o",
                            f"UserKnownHostsFile={known_hosts}",
                        ]
                    )
                env["GIT_SSH_COMMAND"] = " ".join(shlex.quote(part) for part in ssh_cmd)
                break
        return env

    def _git_sync_store(self, commit_message: str) -> dict[str, bool]:
        if not (self.pass_dir / ".git").exists():
            return {"committed": False, "pushed": False}

        stage_targets = [
            rel
            for rel in ("vault", "totp", ".gpg-id", "recipients")
            if (self.pass_dir / rel).exists()
        ]
        if not stage_targets:
            return {"committed": False, "pushed": False}

        env = self._build_git_env()
        res_add = self.cmd_runner(
            ["git", "-C", str(self.pass_dir), "add", "--", *stage_targets],
            env=env,
            timeout=15.0,
        )
        if res_add.returncode != 0:
            err = res_add.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"git add in passless-store failed: {err}")

        res_diff = self.cmd_runner(
            ["git", "-C", str(self.pass_dir), "diff", "--cached", "--quiet"],
            env=env,
            timeout=10.0,
        )
        if res_diff.returncode == 0:
            return {"committed": False, "pushed": False}
        if res_diff.returncode != 1:
            err = res_diff.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"git diff --cached failed: {err}")

        res_commit = self.cmd_runner(
            [
                "git",
                "-C",
                str(self.pass_dir),
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-m",
                commit_message,
            ],
            env=env,
            timeout=15.0,
        )
        if res_commit.returncode != 0:
            err = res_commit.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"git commit in passless-store failed: {err}")

        res_remote = self.cmd_runner(
            ["git", "-C", str(self.pass_dir), "remote", "get-url", "origin"],
            env=env,
            timeout=5.0,
        )
        if res_remote.returncode != 0:
            return {"committed": True, "pushed": False}

        res_pull = self.cmd_runner(
            ["git", "-C", str(self.pass_dir), "pull", "--rebase", "origin", "main"],
            env=env,
            timeout=30.0,
        )
        if res_pull.returncode != 0:
            err = res_pull.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"git pull --rebase origin main failed: {err}")

        res_push = self.cmd_runner(
            ["git", "-C", str(self.pass_dir), "push", "origin", "main"],
            env=env,
            timeout=30.0,
        )
        if res_push.returncode != 0:
            err = res_push.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"git push origin main failed: {err}")

        return {"committed": True, "pushed": True}

    def enroll_harmony_recipient(
        self,
        name: str,
        armored_public_key: str,
        *,
        reencrypt_existing: bool = True,
        git_push: bool = False,
    ) -> dict[str, Any]:
        """Enroll a HarmonyOS Passless companion public key into `recipients/` & `.gpg-id` and re-encrypt."""
        self._check_escape()
        safe_name = sanitize_recipient_name(name)
        extracted_fprs = inspect_armored_public_key(
            armored_public_key,
            gpg_bin=self.gpg_bin,
            gnupghome=self.gnupghome,
            cmd_runner=self.cmd_runner,
        )
        primary_fpr = extracted_fprs[0]

        recipients_dir = self.pass_dir / "recipients"
        recipients_dir.mkdir(parents=True, exist_ok=True)
        recipient_file = recipients_dir / f"{safe_name}.asc"
        normalized_armor = armored_public_key.strip() + "\n"
        _atomic_write_bytes_mode(recipient_file, normalized_armor.encode("utf-8"), 0o644)

        # Import all recipient public keys (including the new phone key) into gnupghome.
        self._import_store_recipient_keys()

        gpg_id_path = self.pass_dir / ".gpg-id"
        existing_lines: list[str] = []
        existing_fprs: set[str] = set()
        if gpg_id_path.is_file():
            existing_fprs = set(read_gpg_id_fingerprints(self.pass_dir))
            existing_lines = gpg_id_path.read_text(encoding="utf-8").splitlines()

        already_present = all(fpr in existing_fprs for fpr in extracted_fprs)
        for fpr in extracted_fprs:
            if fpr not in existing_fprs:
                existing_lines.append(fpr)
                existing_fprs.add(fpr)

        gpg_id_payload = ("\n".join(line for line in existing_lines if line is not None).rstrip("\n") + "\n").encode(
            "utf-8"
        )
        _atomic_write_bytes_mode(gpg_id_path, gpg_id_payload, 0o644)

        all_fingerprints = read_gpg_id_fingerprints(self.pass_dir)
        recipients_csv = ",".join(sorted(all_fingerprints))

        manifest = self._load_manifest()
        harmony_recs: list[str] = list(manifest.get("harmonyRecipients", []))
        if safe_name not in harmony_recs:
            harmony_recs.append(safe_name)
        manifest["harmonyRecipients"] = harmony_recs

        reencrypted_count = 0
        if reencrypt_existing:
            hmac_key = self._ensure_hmac_key()
            manifest_entries: dict[str, Any] = dict(manifest.get("entries", {}))
            targets: list[Path] = []
            for sub in ("vault", "totp"):
                sub_dir = self.pass_dir / sub
                if sub_dir.is_dir():
                    targets.extend(sorted(p for p in sub_dir.rglob("*.gpg") if p.is_file()))

            for gpg_path in targets:
                plain_buf = self._decrypt_gpg_bytes_strict(gpg_path)
                try:
                    new_cipher = self._encrypt_gpg_bytes(plain_buf, all_fingerprints)
                    _atomic_write_bytes_0600(gpg_path, new_cipher)
                    reencrypted_count += 1

                    rel_posix = gpg_path.relative_to(self.pass_dir).as_posix()
                    new_sha = hashlib.sha256(new_cipher).hexdigest()
                    if rel_posix in manifest_entries:
                        # Recompute manifest HMAC against updated recipients_csv so repeat sync stays O(1).
                        text_lines = plain_buf.decode("utf-8", errors="replace").splitlines()
                        if text_lines:
                            pw_line = text_lines[0]
                            u_val = ""
                            url_val = ""
                            for meta_line in text_lines[1:]:
                                s_line = meta_line.strip()
                                if s_line.lower().startswith("username:") and not u_val:
                                    u_val = s_line.split(":", 1)[1].strip()
                                elif s_line.lower().startswith("url:") and not url_val:
                                    url_val = s_line.split(":", 1)[1].strip()
                            parts = rel_posix.split("/")
                            dom_val = parts[1] if len(parts) >= 3 else ""
                            manifest_entries[rel_posix] = {
                                "hmac": self._compute_entry_hmac(
                                    hmac_key,
                                    domain=dom_val,
                                    username=u_val,
                                    password=pw_line,
                                    origin_url=url_val,
                                    recipients_csv=recipients_csv,
                                ),
                                "gpgSha256": new_sha,
                                "updatedAt": _utc_now_iso(),
                            }
                            pw_line = ""
                finally:
                    for idx in range(len(plain_buf)):
                        plain_buf[idx] = 0

            manifest["entries"] = manifest_entries

        self._save_manifest(manifest)

        git_res = {"committed": False, "pushed": False}
        if git_push:
            git_res = self._git_sync_store(f"Enroll HarmonyOS Passless recipient {safe_name}")

        append_audit_event(
            "harmony_recipient_enrolled",
            {
                "name": safe_name,
                "recipientFile": f"recipients/{safe_name}.asc",
                "fingerprint": primary_fpr,
                "alreadyPresent": already_present,
                "recipientCount": len(all_fingerprints),
                "reencryptedCount": reencrypted_count,
                "gitCommitted": git_res["committed"],
                "gitPushed": git_res["pushed"],
            },
            audit_path=self.audit_path,
        )
        return {
            "ok": True,
            "name": safe_name,
            "recipientFile": f"recipients/{safe_name}.asc",
            "fingerprint": primary_fpr,
            "alreadyPresent": already_present,
            "recipientCount": len(all_fingerprints),
            "reencryptedCount": reencrypted_count,
            "gitCommitted": git_res["committed"],
            "gitPushed": git_res["pushed"],
            "secretBytes": 0,
        }

    def sync_chrome_to_pass(
        self,
        *,
        vault_chain: Any | None = None,
        limit: int | None = None,
        git_push: bool = False,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Incrementally sync Chrome `Login Data` credentials into OpenPGP `passless-store/vault/`."""
        self._check_escape()
        fingerprints = read_gpg_id_fingerprints(self.pass_dir)
        if not dry_run:
            self._import_store_recipient_keys()

        recipients_csv = ",".join(sorted(fingerprints))
        hmac_key = self._ensure_hmac_key()
        manifest = self._load_manifest()
        manifest_entries: dict[str, Any] = dict(manifest.get("entries", {}))

        raw_creds = self._iter_chrome_credentials(vault_chain if vault_chain is not None else self.vault_chain)
        if limit is not None and limit >= 0:
            raw_creds = raw_creds[: int(limit)]
        total_chrome = len(raw_creds)

        # Deduplicate target vault paths keeping the most recently used row so worker threads never collide.
        deduped: dict[str, tuple[int, int, dict[str, Any]]] = {}
        skipped_count = 0
        for idx, rec in enumerate(raw_creds):
            domain = str(rec.get("domain") or "").strip().lower()
            username = str(rec.get("username") or "")
            password = str(rec.get("password") or "")
            origin_url = str(rec.get("originUrl") or "").strip()
            last_used = int(rec.get("dateLastUsed") or 0)
            rec["password"] = ""

            if not domain or not password or any(ch in password for ch in ("\x00", "\n", "\r")):
                skipped_count += 1
                continue
            try:
                rel_posix = sanitize_vault_entry_relpath(domain, username)
            except ValueError:
                skipped_count += 1
                continue

            candidate_item = {
                "relPosix": rel_posix,
                "domain": rel_posix.split("/")[1],
                "username": username.replace("\r", " ").replace("\n", " ").strip(),
                "password": password,
                "originUrl": origin_url.replace("\r", "").replace("\n", ""),
            }
            existing = deduped.get(rel_posix)
            if existing is None or (last_used, -idx) > (existing[0], existing[1]):
                if existing is not None:
                    existing[2]["password"] = ""
                    skipped_count += 1
                deduped[rel_posix] = (last_used, -idx, candidate_item)
            else:
                candidate_item["password"] = ""
                skipped_count += 1

        unchanged_count = 0
        pending_work: list[tuple[dict[str, Any], str]] = []
        try:
            for rel_posix in sorted(deduped):
                _lu, _ord, item = deduped[rel_posix]
                entry_hmac = self._compute_entry_hmac(
                    hmac_key,
                    domain=item["domain"],
                    username=item["username"],
                    password=item["password"],
                    origin_url=item["originUrl"],
                    recipients_csv=recipients_csv,
                )
                target_gpg = self.pass_dir / rel_posix
                prev_meta = manifest_entries.get(rel_posix)
                if (
                    isinstance(prev_meta, dict)
                    and prev_meta.get("hmac") == entry_hmac
                    and target_gpg.is_file()
                ):
                    disk_sha = hashlib.sha256(target_gpg.read_bytes()).hexdigest()
                    if prev_meta.get("gpgSha256") == disk_sha:
                        unchanged_count += 1
                        item["password"] = ""
                        continue

                pending_work.append((item, entry_hmac))

            if dry_run:
                would_write = len(pending_work)
                for item, _eh in pending_work:
                    item["password"] = ""
                return {
                    "ok": True,
                    "dryRun": True,
                    "passDir": str(self.pass_dir),
                    "totalChromeCredentials": total_chrome,
                    "writtenCount": 0,
                    "wouldWriteCount": would_write,
                    "unchangedCount": unchanged_count,
                    "skippedCount": skipped_count,
                    "recipientCount": len(fingerprints),
                    "gitCommitted": False,
                    "gitPushed": False,
                    "harmonyTarget": HARMONY_TARGET,
                    "secretBytes": 0,
                }

            def _encrypt_one(job: tuple[dict[str, Any], str]) -> tuple[str, str, str]:
                entry_item, e_hmac = job
                rel = entry_item["relPosix"]
                target_file = self.pass_dir / rel
                preserved_otp = (
                    self._extract_preserved_otpauth_lines(target_file)
                    if target_file.is_file()
                    else []
                )

                lines = [entry_item["password"]]
                entry_item["password"] = ""
                if entry_item["username"]:
                    lines.append(f"username: {entry_item['username']}")
                if entry_item["originUrl"]:
                    lines.append(f"url: {entry_item['originUrl']}")
                for otp_uri in preserved_otp:
                    lines.append(otp_uri)

                plain_buf = bytearray(("\n".join(lines) + "\n").encode("utf-8"))
                lines.clear()
                try:
                    cipher = self._encrypt_gpg_bytes(plain_buf, fingerprints)
                finally:
                    for b_idx in range(len(plain_buf)):
                        plain_buf[b_idx] = 0

                _atomic_write_bytes_0600(target_file, cipher)
                return rel, e_hmac, hashlib.sha256(cipher).hexdigest()

            written_count = 0
            if pending_work:
                worker_count = min(self.max_workers, len(pending_work))
                if worker_count == 1:
                    results = [_encrypt_one(pending_work[0])]
                else:
                    with ThreadPoolExecutor(max_workers=worker_count) as pool:
                        results = list(pool.map(_encrypt_one, pending_work))

                now_iso = _utc_now_iso()
                for rel, e_hmac, gpg_sha in results:
                    manifest_entries[rel] = {
                        "hmac": e_hmac,
                        "gpgSha256": gpg_sha,
                        "updatedAt": now_iso,
                    }
                    written_count += 1
        finally:
            for _lu, _ord, item in deduped.values():
                item["password"] = ""

        sync_ts = _utc_now_iso()
        manifest["entries"] = manifest_entries
        manifest["lastSyncAt"] = sync_ts
        manifest["lastWrittenCount"] = written_count
        self._save_manifest(manifest)

        git_res = {"committed": False, "pushed": False}
        if git_push and written_count > 0:
            git_res = self._git_sync_store(
                f"Sync {written_count} Chrome vault credential(s) for Passless fleet & HarmonyOS"
            )

        append_audit_event(
            "harmony_vault_synced",
            {
                "passDir": str(self.pass_dir),
                "totalChromeCredentials": total_chrome,
                "writtenCount": written_count,
                "unchangedCount": unchanged_count,
                "skippedCount": skipped_count,
                "recipientCount": len(fingerprints),
                "gitCommitted": git_res["committed"],
                "gitPushed": git_res["pushed"],
            },
            audit_path=self.audit_path,
        )
        return {
            "ok": True,
            "passDir": str(self.pass_dir),
            "totalChromeCredentials": total_chrome,
            "writtenCount": written_count,
            "unchangedCount": unchanged_count,
            "skippedCount": skipped_count,
            "recipientCount": len(fingerprints),
            "gitCommitted": git_res["committed"],
            "gitPushed": git_res["pushed"],
            "harmonyTarget": HARMONY_TARGET,
            "secretBytes": 0,
        }

    def status(self) -> dict[str, Any]:
        """Fast non-decrypting inspection of `passless-store` and HarmonyOS 7 companion enrollment."""
        gpg_id_path = self.pass_dir / ".gpg-id"
        store_initialized = gpg_id_path.is_file()

        fingerprints: list[str] = []
        if store_initialized:
            try:
                fingerprints = read_gpg_id_fingerprints(self.pass_dir)
            except (OSError, ValueError):
                fingerprints = []

        recipients: list[dict[str, str]] = []
        recipients_dir = self.pass_dir / "recipients"
        if recipients_dir.is_dir():
            for asc_file in sorted(recipients_dir.glob("*.asc")):
                if asc_file.is_file():
                    recipients.append(
                        {
                            "name": asc_file.stem,
                            "file": f"recipients/{asc_file.name}",
                        }
                    )

        manifest = self._load_manifest()
        enrolled_names = {str(x).lower() for x in manifest.get("harmonyRecipients", [])}
        harmony_phone_enrolled = False
        for rec in recipients:
            lower_name = rec["name"].lower()
            if lower_name in enrolled_names or any(hint in lower_name for hint in _PHONE_NAME_HINTS):
                harmony_phone_enrolled = True
                break

        def _count_gpg(sub: str) -> int:
            d = self.pass_dir / sub
            if not d.is_dir():
                return 0
            return sum(1 for p in d.rglob("*.gpg") if p.is_file())

        git_repo = (self.pass_dir / ".git").exists()
        git_remote: str | None = None
        git_dirty = False
        if git_repo:
            res_rem = self.cmd_runner(
                ["git", "-C", str(self.pass_dir), "remote", "get-url", "origin"],
                timeout=3.0,
            )
            if res_rem.returncode == 0:
                rem_text = res_rem.stdout.decode("utf-8", errors="replace").strip()
                git_remote = rem_text or None

            res_st = self.cmd_runner(
                ["git", "-C", str(self.pass_dir), "status", "--porcelain"],
                timeout=3.0,
            )
            if res_st.returncode == 0:
                git_dirty = bool(res_st.stdout.strip())

        return {
            "ok": True,
            "passDir": str(self.pass_dir),
            "storeInitialized": store_initialized,
            "gitRepo": git_repo,
            "gitRemote": git_remote,
            "gitDirty": git_dirty,
            "recipients": recipients,
            "fingerprintCount": len(fingerprints),
            "harmonyPhoneEnrolled": harmony_phone_enrolled,
            "vaultEntryCount": _count_gpg("vault"),
            "totpEntryCount": _count_gpg("totp"),
            "fido2EntryCount": _count_gpg("fido2"),
            "lastSyncAt": manifest.get("lastSyncAt"),
            "lastWrittenCount": int(manifest.get("lastWrittenCount", 0) or 0),
            "harmonyCompanionApp": HARMONY_COMPANION_APP,
            "huaweiCloudWebApi": dict(HUAWEI_CLOUD_WEB_API_NOTE),
            "secretBytes": 0,
        }


__all__ = [
    "HARMONY_COMPANION_APP",
    "HARMONY_TARGET",
    "HUAWEI_CLOUD_WEB_API_NOTE",
    "HarmonyVaultSync",
    "inspect_armored_public_key",
    "read_gpg_id_fingerprints",
    "resolve_harmony_gnupghome",
    "resolve_harmony_pass_dir",
    "sanitize_recipient_name",
    "sanitize_vault_entry_relpath",
]
