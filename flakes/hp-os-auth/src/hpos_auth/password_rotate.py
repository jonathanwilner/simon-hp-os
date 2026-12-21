"""Transactional OS + KDE Wallet + TPM 2.0 + agenix/userborn password sync rotation engine."""

from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
from typing import Any, Callable

from .allowlist import append_audit_event
from .escape import is_escaped
from .tpm_wallet import (
    KDEWALLET_HASH_LEN,
    TPM_HIERARCHY,
    TpmWalletManager,
    _atomic_write_bytes_0600,
    _default_cmd_runner,
    derive_kdewallet_hash,
)

DEFAULT_HOST_PUBKEY_PATH = Path("/etc/ssh/ssh_host_ed25519_key.pub")
MIN_PASSWORD_LEN = 8
KWALLET_GUI_HINT = (
    "If kdewallet.kwl internal cipher password also needs updating, "
    "run kwalletmanager or secret-tool; TPM pamOpen hash and agenix secrets are now synced."
)
OSS_ROTATION_STACK: list[str] = [
    "userborn",
    "agenix (age)",
    "mkpasswd (yescrypt/sha-512)",
    "tpm2-tools (ESYS_TR_RH_OWNER)",
    "ksecretd / KWallet",
]

_VALID_RECIPIENT_PREFIXES: tuple[str, ...] = (
    "ssh-ed25519 ",
    "ssh-rsa ",
    "ecdsa-sha2-",
    "sk-ssh-",
    "sk-ecdsa-",
    "age1",
)
_STR_BINDING_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_'-]*)\s*=\s*\"([^\"]+)\"\s*;")
_LIST_BINDING_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_'-]*)\s*=\s*((?:\[[^\]]*\]|[A-Za-z_][A-Za-z0-9_'-]*)(?:\s*\+\+\s*(?:\[[^\]]*\]|[A-Za-z_][A-Za-z0-9_'-]*))*)\s*;"
)
_TOKEN_RE = re.compile(r"\"([^\"]+)\"|([A-Za-z_][A-Za-z0-9_'-]*)")


def _normalize_host(host: str | None = None) -> str:
    raw = (host or os.environ.get("HPOS_HOST") or socket.gethostname() or "armstrong").strip().lower()
    short = raw.split(".")[0].strip() or "armstrong"
    if any(ch in short for ch in ("/", "\\", "\x00", "\n", "\r")) or ".." in short:
        raise ValueError("Invalid host identifier")
    return short


def _validate_identifier(value: str, label: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned or any(ch in cleaned for ch in ("/", "\\", "\x00", "\n", "\r", " ")) or ".." in cleaned:
        raise ValueError(f"Invalid {label} identifier")
    return cleaned


def _is_valid_age_recipient(candidate: str) -> bool:
    stripped = candidate.strip()
    if not stripped or stripped.startswith("-"):
        return False
    if any(ch in stripped for ch in ("\x00", "\n", "\r")):
        return False
    return stripped.startswith(_VALID_RECIPIENT_PREFIXES)


def _strip_nix_comments(source: str) -> str:
    """Strip `# ...` Nix line comments without altering `#` inside double-quoted strings."""
    out_lines: list[str] = []
    for line in source.splitlines():
        in_quotes = False
        escaped = False
        buf: list[str] = []
        for ch in line:
            if escaped:
                buf.append(ch)
                escaped = False
                continue
            if ch == "\\" and in_quotes:
                buf.append(ch)
                escaped = True
                continue
            if ch == '"':
                in_quotes = not in_quotes
                buf.append(ch)
                continue
            if ch == "#" and not in_quotes:
                break
            buf.append(ch)
        out_lines.append("".join(buf))
    return "\n".join(out_lines)


def _dedupe_recipients(items: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in items:
        cleaned = item.strip()
        if _is_valid_age_recipient(cleaned) and cleaned not in seen:
            seen.add(cleaned)
            ordered.append(cleaned)
    return ordered


def _resolve_nix_recipient_expr(
    expr: str,
    str_vars: dict[str, str],
    list_vars: dict[str, list[str]],
) -> list[str]:
    resolved: list[str] = []
    for match in _TOKEN_RE.finditer(expr):
        literal, ident = match.group(1), match.group(2)
        if literal is not None:
            if _is_valid_age_recipient(literal):
                resolved.append(literal.strip())
        elif ident is not None:
            if ident in str_vars:
                resolved.append(str_vars[ident])
            elif ident in list_vars:
                resolved.extend(list_vars[ident])
    return _dedupe_recipients(resolved)


def discover_nix_repo_dir(
    explicit_dir: Path | None = None,
    host: str | None = None,
) -> Path | None:
    """Resolve the active NixOS repository checkout directory for agenix secret rotation."""
    if explicit_dir is not None:
        candidate = Path(explicit_dir).expanduser()
        return candidate if candidate.is_dir() else None

    env_override = os.environ.get("HPOS_NIX_REPO_DIR", "").strip()
    if env_override:
        env_path = Path(env_override).expanduser()
        if env_path.is_dir():
            return env_path

    norm_host = _normalize_host(host)
    if norm_host in ("slazenger", "krickstein"):
        intc_dir = Path("/home/jonathan/src/nixos-intc")
        if intc_dir.is_dir():
            return intc_dir

    amd_dir = Path("/home/jonathan/src/nixos-amd")
    if amd_dir.is_dir():
        return amd_dir
    return None


def parse_secrets_nix_recipients(
    secrets_nix_path: Path,
    rel_secret_path: str,
    *,
    host_pubkey_path: Path = DEFAULT_HOST_PUBKEY_PATH,
) -> list[str]:
    """Parse `secrets.nix` bindings in pure Python and return public keys for `rel_secret_path`.

    Falls back to `host_pubkey_path` (`/etc/ssh/ssh_host_ed25519_key.pub`) plus any `jonathan`
    admin `ssh-ed25519` / `age1` key binding found in `secrets.nix` when `rel_secret_path`
    is not yet declared in `secrets.nix`.
    """
    normalized_rel = rel_secret_path.strip().lstrip("./")
    str_vars: dict[str, str] = {}
    list_vars: dict[str, list[str]] = {}

    nix_path = Path(secrets_nix_path).expanduser()
    if nix_path.is_file():
        cleaned = _strip_nix_comments(nix_path.read_text(encoding="utf-8", errors="replace"))
        let_body = cleaned
        in_body = cleaned
        # Split top-level `let ... in { ... }` if present.
        let_match = re.search(r"\blet\b(.*?)\bin\b\s*(\{.*\})", cleaned, flags=re.DOTALL)
        if let_match:
            let_body = let_match.group(1)
            in_body = let_match.group(2)

        for var_name, raw_val in _STR_BINDING_RE.findall(let_body):
            if _is_valid_age_recipient(raw_val):
                str_vars[var_name] = raw_val.strip()

        # Resolve list bindings (two passes handle chained `all = users ++ hosts;` bindings).
        raw_list_bindings = _LIST_BINDING_RE.findall(let_body)
        for _ in range(2):
            for var_name, list_expr in raw_list_bindings:
                list_vars[var_name] = _resolve_nix_recipient_expr(list_expr, str_vars, list_vars)

        escaped_rel = re.escape(normalized_rel)
        direct_pat = re.compile(
            rf"\"{escaped_rel}\"\s*\.\s*publicKeys\s*=\s*([^;]+);",
            flags=re.DOTALL,
        )
        attr_pat = re.compile(
            rf"\"{escaped_rel}\"\s*=\s*\{{[^}}]*?\bpublicKeys\s*=\s*([^;]+);",
            flags=re.DOTALL,
        )
        entry_match = direct_pat.search(in_body) or attr_pat.search(in_body)
        if entry_match:
            matched = _resolve_nix_recipient_expr(entry_match.group(1), str_vars, list_vars)
            if matched:
                return matched

    # Fallback: host SSH ed25519 public key + any `jonathan` admin public key binding in secrets.nix.
    fallback: list[str] = []
    hp_path = Path(host_pubkey_path)
    try:
        if hp_path.is_file() and os.access(hp_path, os.R_OK):
            for line in hp_path.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#") and _is_valid_age_recipient(stripped):
                    fallback.append(stripped)
                    break
    except OSError:
        pass

    if "jonathan" in str_vars:
        fallback.append(str_vars["jonathan"])
    for var_name, key_val in sorted(str_vars.items()):
        if var_name.lower().startswith("jonathan") and key_val.startswith(("ssh-ed25519 ", "age1")):
            fallback.append(key_val)

    return _dedupe_recipients(fallback)


def generate_linux_password_hash(
    password: str,
    *,
    cmd_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
) -> str:
    """Hash `password` strictly over stdin via `mkpasswd` (yescrypt -> sha-512) or `openssl passwd -6`."""
    if not isinstance(password, str) or not password:
        raise ValueError("Password must be a non-empty string")
    if any(ch in password for ch in ("\x00", "\n", "\r")):
        raise ValueError("Password must not contain NUL or newline characters")

    runner = cmd_runner if cmd_runner is not None else _default_cmd_runner
    pw_bytes = bytearray(password.encode("utf-8"))
    try:
        candidates: list[list[str]] = [
            ["mkpasswd", "-m", "yescrypt", "-s"],
            ["mkpasswd", "-m", "sha-512", "-s"],
            ["openssl", "passwd", "-6", "-stdin"],
        ]
        for cmd in candidates:
            res = runner(cmd, input_bytes=bytes(pw_bytes))
            if res.returncode != 0:
                continue
            hashed = res.stdout.decode("utf-8", errors="replace").strip()
            if hashed.startswith(("$y$", "$6$")) and "\n" not in hashed and " " not in hashed:
                return hashed
        raise RuntimeError("Failed to generate yescrypt ($y$) or SHA-512 ($6$) Linux password hash")
    finally:
        for idx in range(len(pw_bytes)):
            pw_bytes[idx] = 0


def encrypt_age_file_atomic(
    plaintext_bytes: bytes,
    recipients: list[str],
    target_path: Path,
    *,
    age_bin: str = "age",
    cmd_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
) -> dict[str, Any]:
    """Encrypt `plaintext_bytes` over stdin to `recipients` and atomically write `target_path` (0600)."""
    if not isinstance(plaintext_bytes, (bytes, bytearray)):
        raise ValueError("plaintext_bytes must be bytes")
    clean_recipients = _dedupe_recipients(recipients)
    if not clean_recipients:
        raise ValueError("At least one valid age/SSH recipient public key is required")

    runner = cmd_runner if cmd_runner is not None else _default_cmd_runner
    cmd: list[str] = [age_bin]
    for recipient in clean_recipients:
        cmd.extend(["-r", recipient])

    res = runner(cmd, input_bytes=bytes(plaintext_bytes))
    if res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"age encryption failed for {target_path.name}: {err or res.returncode}")

    ciphertext = res.stdout
    if not ciphertext or not (
        ciphertext.startswith(b"age-encryption.org/v1")
        or ciphertext.startswith(b"-----BEGIN AGE ENCRYPTED FILE-----")
    ):
        raise RuntimeError(f"age encryption produced invalid or missing v1 header for {target_path.name}")

    dest = Path(target_path).expanduser()
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{dest.name}.",
        suffix=".tmp",
        dir=str(dest.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(ciphertext)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, dest)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return {
        "path": str(dest),
        "recipientCount": len(clean_recipients),
        "sha256": hashlib.sha256(ciphertext).hexdigest(),
    }


def _restore_optional_file(path: Path, prior_bytes: bytes | None) -> None:
    if prior_bytes is None:
        path.unlink(missing_ok=True)
    else:
        _atomic_write_bytes_0600(path, prior_bytes)


class PasswordSyncRotator:
    """Transactional OS (`userborn` + `agenix`) and KDE Wallet (`TPM 2.0 ESYS_TR_RH_OWNER`) rotator."""

    def __init__(
        self,
        *,
        tpm_manager: TpmWalletManager | None = None,
        nix_repo_dir: Path | None = None,
        host: str | None = None,
        user: str = "jonathan",
        audit_path: Path | None = None,
        cmd_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
        host_pubkey_path: Path = DEFAULT_HOST_PUBKEY_PATH,
    ) -> None:
        self.host = _normalize_host(host)
        self.user = _validate_identifier(user, "user")
        if cmd_runner is not None:
            self.cmd_runner = cmd_runner
        elif tpm_manager is not None:
            self.cmd_runner = tpm_manager.cmd_runner
        else:
            self.cmd_runner = _default_cmd_runner

        self.tpm_manager = (
            tpm_manager
            if tpm_manager is not None
            else TpmWalletManager(cmd_runner=self.cmd_runner, audit_path=audit_path)
        )
        self.audit_path = (
            Path(audit_path).expanduser() if audit_path is not None else self.tpm_manager.audit_path
        )
        self.nix_repo_dir = discover_nix_repo_dir(nix_repo_dir, host=self.host)
        self.host_pubkey_path = Path(host_pubkey_path)

    @property
    def os_hash_rel_path(self) -> str:
        return f"secrets/{self.user}-password-hash.age"

    @property
    def wallet_secret_rel_path(self) -> str:
        return f"secrets/{self.host}-kwallet-password.age"

    def activation_command_for_host(self, host: str | None = None) -> str:
        """Return the guarded `nom-tmux` NixOS / Home Manager activation command for `host`."""
        h = _normalize_host(host if host is not None else self.host)
        if h == "armstrong":
            return "nom-tmux deploy-armstrong -- sudo armstrong-deploy-root switch"
        if h == "edberg":
            return "nom-tmux deploy-edberg -- sudo nixos-rebuild switch --flake /home/jonathan/src/nixos-amd/hosts/edberg#edberg"
        if h == "goran":
            return "nom-tmux deploy-goran -- home-manager switch --flake /home/jonathan/src/nixos-amd/goran#jonathan"
        return f"nom-tmux deploy-{h} -- sudo nixos-rebuild switch"

    def status(self) -> dict[str, Any]:
        """Return non-secret readiness status for synchronized OS + KDE Wallet password rotation."""
        repo = self.nix_repo_dir
        secrets_nix = (repo / "secrets.nix") if repo is not None else None
        secrets_nix_present = bool(secrets_nix is not None and secrets_nix.is_file())

        os_hash_path = (repo / self.os_hash_rel_path) if repo is not None else Path(self.os_hash_rel_path)
        wallet_path = (
            (repo / self.wallet_secret_rel_path)
            if repo is not None
            else Path(self.wallet_secret_rel_path)
        )

        if secrets_nix is not None:
            os_recipients = parse_secrets_nix_recipients(
                secrets_nix,
                self.os_hash_rel_path,
                host_pubkey_path=self.host_pubkey_path,
            )
            wallet_recipients = parse_secrets_nix_recipients(
                secrets_nix,
                self.wallet_secret_rel_path,
                host_pubkey_path=self.host_pubkey_path,
            )
        else:
            os_recipients = []
            wallet_recipients = []

        return {
            "ok": True,
            "host": self.host,
            "user": self.user,
            "tpmEnrolled": self.tpm_manager.is_enrolled(),
            "saltPresent": self.tpm_manager.salt_path.is_file(),
            "nixRepoDir": str(repo) if repo is not None else None,
            "secretsNixPresent": secrets_nix_present,
            "osHashSecretPath": str(os_hash_path),
            "walletSecretPath": str(wallet_path),
            "osHashSecretExists": bool(repo is not None and os_hash_path.is_file()),
            "walletSecretExists": bool(repo is not None and wallet_path.is_file()),
            "osHashRecipientsCount": len(os_recipients),
            "walletRecipientsCount": len(wallet_recipients),
            "tools": {
                "age": shutil.which("age") is not None,
                "mkpasswd": shutil.which("mkpasswd") is not None,
                "openssl": shutil.which("openssl") is not None,
                "tpm2": shutil.which("tpm2_createprimary") is not None,
            },
            "activationCommand": self.activation_command_for_host(self.host),
            "ossStack": list(OSS_ROTATION_STACK),
            "secretBytes": 0,
        }

    def rotate(
        self,
        current_password: str,
        new_password: str,
        *,
        confirm_password: str | None = None,
        update_tpm: bool = True,
        update_agenix: bool = True,
        verify_current: bool = True,
    ) -> dict[str, Any]:
        """Transactionally rotate TPM 2.0 KDE Wallet seal and agenix OS/wallet secrets with rollback."""
        escape_state = is_escaped(
            config_dir=self.tpm_manager.config_dir,
            system_flag=self.tpm_manager.system_flag,
            cmdline_path=self.tpm_manager.cmdline_path,
        )
        if escape_state["escaped"]:
            raise PermissionError("HP-OS Auth escape valve is active; password rotation is refused.")

        if not isinstance(new_password, str):
            raise ValueError("New password must be a string.")
        if any(ch in new_password for ch in ("\x00", "\n", "\r")):
            raise ValueError("New password must not contain NUL or newline characters.")
        if len(new_password) < MIN_PASSWORD_LEN:
            raise ValueError(f"New password must be at least {MIN_PASSWORD_LEN} characters.")

        if confirm_password is not None:
            if not isinstance(confirm_password, str) or not hmac.compare_digest(
                new_password.encode("utf-8"),
                confirm_password.encode("utf-8"),
            ):
                raise ValueError("New password and confirmation password do not match.")

        # Step 1: Verify current password against enrolled TPM 2.0 KDE Wallet seal before mutating anything.
        steps: list[dict[str, Any]] = []
        if verify_current and self.tpm_manager.is_enrolled() and self.tpm_manager.salt_path.is_file():
            if not isinstance(current_password, str) or not current_password:
                raise ValueError("Current password is required to rotate an enrolled TPM 2.0 KDE Wallet seal.")
            salt_old = self.tpm_manager.salt_path.read_bytes()
            expected_old = derive_kdewallet_hash(current_password, salt_old)
            actual_old = self.tpm_manager.backend.unseal(self.tpm_manager.state_dir)
            if len(actual_old) != KDEWALLET_HASH_LEN or not hmac.compare_digest(expected_old, actual_old):
                append_audit_event(
                    "password_wallet_sync_rejected",
                    {
                        "host": self.host,
                        "user": self.user,
                        "reason": "current_password_mismatch",
                    },
                    audit_path=self.audit_path,
                )
                raise ValueError("Current password does not match enrolled TPM 2.0 KDE Wallet seal.")
            steps.append({"step": "verify_current_tpm_seal", "ok": True})

        # Snapshot pre-rotation state in memory for full transactional rollback.
        prior_pub = self.tpm_manager.pub_path.read_bytes() if self.tpm_manager.pub_path.is_file() else None
        prior_priv = self.tpm_manager.priv_path.read_bytes() if self.tpm_manager.priv_path.is_file() else None
        prior_meta = self.tpm_manager.meta_path.read_bytes() if self.tpm_manager.meta_path.is_file() else None
        prior_salt = self.tpm_manager.salt_path.read_bytes() if self.tpm_manager.salt_path.is_file() else None

        repo = self.nix_repo_dir
        os_age_path = (repo / self.os_hash_rel_path) if repo is not None else None
        wallet_age_path = (repo / self.wallet_secret_rel_path) if repo is not None else None
        prior_os_age = os_age_path.read_bytes() if (os_age_path is not None and os_age_path.is_file()) else None
        prior_wallet_age = (
            wallet_age_path.read_bytes()
            if (wallet_age_path is not None and wallet_age_path.is_file())
            else None
        )

        tpm_verified = False
        agenix_files_updated: list[dict[str, Any]] = []

        try:
            # Step 2: Guarded TPM 2.0 Owner-Hierarchy re-seal + immediate 56/56-byte unseal verification.
            if update_tpm:
                self.tpm_manager.seal_wallet(new_password, bind_pcr7=False)
                salt_new = self.tpm_manager.salt_path.read_bytes()
                expected_new = derive_kdewallet_hash(new_password, salt_new)
                unsealed_new = self.tpm_manager.backend.unseal(self.tpm_manager.state_dir)
                if len(unsealed_new) != KDEWALLET_HASH_LEN or not hmac.compare_digest(
                    unsealed_new,
                    expected_new,
                ):
                    raise RuntimeError(
                        "TPM 2.0 hardware unseal verification failed: 56-byte PBKDF2 hash mismatch."
                    )
                unlock_result = self.tpm_manager.unlock_wallet()
                tpm_verified = True
                steps.append(
                    {
                        "step": "tpm_reseal_and_verify",
                        "ok": True,
                        "hierarchy": TPM_HIERARCHY,
                        "bindPcr7": False,
                        "verifiedBytes": KDEWALLET_HASH_LEN,
                        "walletUnlocked": bool(unlock_result.get("unlocked", False)),
                    }
                )

            # Step 3: Idiomatic Nix agenix + userborn secret re-encryption.
            if update_agenix and repo is not None and os_age_path is not None and wallet_age_path is not None:
                secrets_nix = repo / "secrets.nix"
                os_recipients = parse_secrets_nix_recipients(
                    secrets_nix,
                    self.os_hash_rel_path,
                    host_pubkey_path=self.host_pubkey_path,
                )
                if not os_recipients:
                    raise RuntimeError(f"No age recipients resolved for {self.os_hash_rel_path}")

                wallet_recipients = parse_secrets_nix_recipients(
                    secrets_nix,
                    self.wallet_secret_rel_path,
                    host_pubkey_path=self.host_pubkey_path,
                )
                if not wallet_recipients:
                    raise RuntimeError(f"No age recipients resolved for {self.wallet_secret_rel_path}")

                shadow_hash = generate_linux_password_hash(new_password, cmd_runner=self.cmd_runner)
                hash_buf = bytearray((shadow_hash + "\n").encode("utf-8"))
                del shadow_hash
                try:
                    os_meta = encrypt_age_file_atomic(
                        bytes(hash_buf),
                        os_recipients,
                        os_age_path,
                        cmd_runner=self.cmd_runner,
                    )
                finally:
                    for idx in range(len(hash_buf)):
                        hash_buf[idx] = 0
                agenix_files_updated.append(os_meta)

                pw_buf = bytearray(new_password.encode("utf-8"))
                try:
                    wallet_meta = encrypt_age_file_atomic(
                        bytes(pw_buf),
                        wallet_recipients,
                        wallet_age_path,
                        cmd_runner=self.cmd_runner,
                    )
                finally:
                    for idx in range(len(pw_buf)):
                        pw_buf[idx] = 0
                agenix_files_updated.append(wallet_meta)

                steps.append(
                    {
                        "step": "agenix_secrets_reencrypted",
                        "ok": True,
                        "filesUpdated": len(agenix_files_updated),
                    }
                )
        except Exception as exc:
            # Transactional rollback: restore prior TPM seal blobs and prior .age files cleanly.
            if update_tpm:
                _restore_optional_file(self.tpm_manager.pub_path, prior_pub)
                _restore_optional_file(self.tpm_manager.priv_path, prior_priv)
                _restore_optional_file(self.tpm_manager.meta_path, prior_meta)
                _restore_optional_file(self.tpm_manager.salt_path, prior_salt)
            if update_agenix and os_age_path is not None and wallet_age_path is not None:
                _restore_optional_file(os_age_path, prior_os_age)
                _restore_optional_file(wallet_age_path, prior_wallet_age)
            append_audit_event(
                "password_wallet_sync_rolled_back",
                {
                    "host": self.host,
                    "user": self.user,
                    "hadPriorTpmSeal": bool(prior_pub is not None and prior_priv is not None),
                    "errorType": type(exc).__name__,
                },
                audit_path=self.audit_path,
            )
            raise

        # Step 4: Scrubbed audit record and sanitized return summary (0 secret bytes).
        agenix_updated = bool(update_agenix and len(agenix_files_updated) > 0)
        append_audit_event(
            "password_wallet_sync_rotated",
            {
                "host": self.host,
                "user": self.user,
                "tpmUpdated": bool(update_tpm),
                "agenixUpdated": agenix_updated,
                "unsealVerified": bool(tpm_verified),
                "bindPcr7": False,
                "agenixFileCount": len(agenix_files_updated),
            },
            audit_path=self.audit_path,
        )
        return {
            "ok": True,
            "host": self.host,
            "user": self.user,
            "steps": steps,
            "tpmUpdated": bool(update_tpm),
            "tpmVerified": bool(tpm_verified),
            "agenixUpdated": agenix_updated,
            "agenixFilesUpdated": agenix_files_updated,
            "activationCommand": self.activation_command_for_host(self.host),
            "kwalletGuiHint": KWALLET_GUI_HINT,
            "secretBytes": 0,
        }


__all__ = [
    "KWALLET_GUI_HINT",
    "OSS_ROTATION_STACK",
    "PasswordSyncRotator",
    "discover_nix_repo_dir",
    "encrypt_age_file_atomic",
    "generate_linux_password_hash",
    "parse_secrets_nix_recipients",
]
