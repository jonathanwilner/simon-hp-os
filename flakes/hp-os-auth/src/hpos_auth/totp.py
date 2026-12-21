"""Pure-Python RFC 6238 / RFC 4226 TOTP engine and GPG-backed TotpManager for HP-OS Auth."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import time
from typing import Any, Callable
import urllib.parse

from .allowlist import append_audit_event, default_audit_path, normalize_domain
from .vault import (
    _default_cmd_runner,
    _domain_match_rank,
    default_pass_dir,
    default_pass_gnupghome,
)

SUPPORTED_TOTP_ALGORITHMS: dict[str, Callable[..., Any]] = {
    "SHA1": hashlib.sha1,
    "SHA256": hashlib.sha256,
    "SHA512": hashlib.sha512,
}
MIN_TOTP_DIGITS = 6
MAX_TOTP_DIGITS = 8
MIN_TOTP_PERIOD = 15
MAX_TOTP_PERIOD = 120

_SAFE_ACCOUNT_RE = re.compile(r"[^A-Za-z0-9._@+-]+")
_VAULT_DEDICATED_TOTP_NAMES = frozenset({"totp", "otp", "mfa", "2fa"})


def _wipe_bytearray(buf: bytearray | None) -> None:
    if buf is None:
        return
    for idx in range(len(buf)):
        buf[idx] = 0


def _sanitize_account_stem(account: str) -> str:
    cleaned = _SAFE_ACCOUNT_RE.sub("_", (account or "").strip()).strip("._")
    if not cleaned or cleaned in (".", ".."):
        return "default"
    return cleaned[:128]


def _atomic_write_bytes_0600(target: Path, payload: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _validate_totp_params(
    *,
    algorithm: str,
    digits: int,
    period: int,
) -> tuple[str, int, int]:
    alg = (algorithm or "").strip().upper()
    if alg not in SUPPORTED_TOTP_ALGORITHMS:
        raise ValueError(
            f"Unsupported TOTP algorithm {algorithm!r}; expected one of SHA1, SHA256, SHA512"
        )
    try:
        digits_int = int(digits)
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid TOTP digits parameter") from exc
    if not (MIN_TOTP_DIGITS <= digits_int <= MAX_TOTP_DIGITS):
        raise ValueError(
            f"TOTP digits must be between {MIN_TOTP_DIGITS} and {MAX_TOTP_DIGITS}; got {digits_int}"
        )
    try:
        period_int = int(period)
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid TOTP period parameter") from exc
    if not (MIN_TOTP_PERIOD <= period_int <= MAX_TOTP_PERIOD):
        raise ValueError(
            f"TOTP period must be between {MIN_TOTP_PERIOD} and {MAX_TOTP_PERIOD} seconds; got {period_int}"
        )
    return alg, digits_int, period_int


def normalize_base32_secret(raw: str) -> bytes:
    """Normalize and decode a Base32 TOTP secret (stripping spaces/hyphens and padding to 8-char blocks)."""
    if not isinstance(raw, str):
        raise ValueError("TOTP Base32 secret must be a string")
    stripped = re.sub(r"[\s\-]+", "", raw).upper().rstrip("=")
    if not stripped:
        raise ValueError("TOTP Base32 secret cannot be empty")
    rem = len(stripped) % 8
    padded = stripped + ("=" * ((8 - rem) % 8))
    try:
        decoded = base64.b32decode(padded, casefold=False)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Invalid Base32 characters or block length in TOTP secret") from exc
    if not decoded:
        raise ValueError("Decoded TOTP secret cannot be empty")
    return decoded


def parse_otpauth_uri(
    uri_or_secret: str,
    *,
    default_domain: str = "",
    default_account: str = "",
    default_issuer: str = "",
) -> dict[str, Any]:
    """Parse either an `otpauth://totp/...` URI or a raw Base32 secret string."""
    if not isinstance(uri_or_secret, str) or not uri_or_secret.strip():
        raise ValueError("TOTP secret or otpauth:// URI cannot be empty")

    raw = uri_or_secret.strip()
    norm_default_domain = ""
    if default_domain and default_domain.strip():
        norm_default_domain, had_wildcard = normalize_domain(default_domain)
        if had_wildcard:
            raise ValueError("Wildcard domain is not permitted in TOTP entry")

    if "://" in raw or raw.lower().startswith("otpauth:"):
        parsed = urllib.parse.urlsplit(raw)
        if parsed.scheme.lower() != "otpauth":
            raise ValueError(f"Unsupported OTP URI scheme: {parsed.scheme!r}")
        otp_type = parsed.netloc.lower()
        if otp_type == "hotp":
            raise ValueError("HOTP (otpauth://hotp) is not supported; expected otpauth://totp")
        if otp_type != "totp":
            raise ValueError(f"Unsupported otpauth type {otp_type!r}; expected 'totp'")

        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)
        secret_vals = qs.get("secret")
        if not secret_vals or not secret_vals[0].strip():
            raise ValueError("Missing required 'secret' query parameter in otpauth://totp URI")

        secret_bytes = normalize_base32_secret(secret_vals[0])
        secret_b32 = base64.b32encode(secret_bytes).decode("ascii").rstrip("=")

        query_issuer = (qs.get("issuer", [""])[0] or "").strip()
        label = urllib.parse.unquote(parsed.path.lstrip("/")).strip()
        if ":" in label:
            label_issuer, label_account = label.split(":", 1)
            label_issuer = label_issuer.strip()
            label_account = label_account.strip()
        elif query_issuer and label == query_issuer:
            label_issuer = label
            label_account = ""
        else:
            label_issuer = ""
            label_account = label

        issuer = (query_issuer or label_issuer or default_issuer or norm_default_domain).strip()
        account = (label_account or default_account).strip()

        raw_alg = (qs.get("algorithm", ["SHA1"])[0] or "SHA1").strip()
        raw_digits = (qs.get("digits", ["6"])[0] or "6").strip()
        raw_period = (qs.get("period", ["30"])[0] or "30").strip()
        try:
            digits_val = int(raw_digits)
        except ValueError as exc:
            raise ValueError("Invalid non-integer 'digits' in otpauth URI") from exc
        try:
            period_val = int(raw_period)
        except ValueError as exc:
            raise ValueError("Invalid non-integer 'period' in otpauth URI") from exc

        alg, digits_int, period_int = _validate_totp_params(
            algorithm=raw_alg,
            digits=digits_val,
            period=period_val,
        )

        domain_val = norm_default_domain
        if not domain_val and issuer and "." in issuer:
            try:
                cand_dom, had_wc = normalize_domain(issuer)
                if not had_wc:
                    domain_val = cand_dom
            except ValueError:
                pass
        if not domain_val and "@" in account:
            try:
                cand_dom, had_wc = normalize_domain(account.rsplit("@", 1)[1])
                if not had_wc:
                    domain_val = cand_dom
            except ValueError:
                pass

        return {
            "type": "totp",
            "secret": secret_b32,
            "secretBytes": secret_bytes,
            "issuer": issuer,
            "account": account,
            "domain": domain_val,
            "algorithm": alg,
            "digits": digits_int,
            "period": period_int,
        }

    secret_bytes = normalize_base32_secret(raw)
    secret_b32 = base64.b32encode(secret_bytes).decode("ascii").rstrip("=")
    issuer = (default_issuer or norm_default_domain).strip()
    account = default_account.strip()
    return {
        "type": "totp",
        "secret": secret_b32,
        "secretBytes": secret_bytes,
        "issuer": issuer,
        "account": account,
        "domain": norm_default_domain,
        "algorithm": "SHA1",
        "digits": 6,
        "period": 30,
    }


def build_otpauth_uri(
    *,
    secret_b32: str,
    domain: str,
    account: str = "",
    issuer: str = "",
    algorithm: str = "SHA1",
    digits: int = 6,
    period: int = 30,
) -> str:
    """Build a canonical `otpauth://totp/...` URI after validating domain, secret, and RFC 6238 parameters."""
    norm_domain, had_wildcard = normalize_domain(domain)
    if had_wildcard:
        raise ValueError("Wildcard domain is not permitted in TOTP entry")

    secret_bytes = normalize_base32_secret(secret_b32)
    clean_secret = base64.b32encode(secret_bytes).decode("ascii").rstrip("=")
    alg, digits_int, period_int = _validate_totp_params(
        algorithm=algorithm,
        digits=digits,
        period=period,
    )

    eff_issuer = (issuer or norm_domain).strip()
    eff_account = (account or "").strip()
    if eff_account:
        encoded_label = (
            f"{urllib.parse.quote(eff_issuer, safe='@._+-')}"
            f":{urllib.parse.quote(eff_account, safe='@._+-')}"
        )
    else:
        encoded_label = urllib.parse.quote(eff_issuer, safe="@._+-")

    query = urllib.parse.urlencode(
        [
            ("secret", clean_secret),
            ("issuer", eff_issuer),
            ("algorithm", alg),
            ("digits", str(digits_int)),
            ("period", str(period_int)),
        ]
    )
    return f"otpauth://totp/{encoded_label}?{query}"


def _compute_totp_from_key_bytes(
    secret_bytes: bytes | bytearray,
    *,
    for_time: float | int | None = None,
    digits: int = 6,
    period: int = 30,
    algorithm: str = "SHA1",
) -> dict[str, Any]:
    alg, digits_int, period_int = _validate_totp_params(
        algorithm=algorithm,
        digits=digits,
        period=period,
    )
    ts = time.time() if for_time is None else float(for_time)
    if ts < 0:
        raise ValueError("Timestamp for TOTP computation cannot be negative")

    ts_int = int(ts)
    counter = ts_int // period_int
    remaining_seconds = period_int - (ts_int % period_int)
    counter_bytes = struct.pack(">Q", counter)

    key_buf = bytearray(secret_bytes)
    mac_buf: bytearray | None = None
    try:
        digest_mod = SUPPORTED_TOTP_ALGORITHMS[alg]
        mac_buf = bytearray(hmac.new(key_buf, counter_bytes, digest_mod).digest())
        offset = mac_buf[-1] & 0x0F
        binary_code = (
            ((mac_buf[offset] & 0x7F) << 24)
            | ((mac_buf[offset + 1] & 0xFF) << 16)
            | ((mac_buf[offset + 2] & 0xFF) << 8)
            | (mac_buf[offset + 3] & 0xFF)
        )
        otp_int = binary_code % (10 ** digits_int)
        totp_code = str(otp_int).zfill(digits_int)
        return {
            "totpCode": totp_code,
            "digits": digits_int,
            "period": period_int,
            "remainingSeconds": remaining_seconds,
            "counter": counter,
        }
    finally:
        _wipe_bytearray(key_buf)
        _wipe_bytearray(mac_buf)


def compute_totp(
    secret_or_uri: str,
    *,
    for_time: float | int | None = None,
    digits: int = 6,
    period: int = 30,
    algorithm: str = "SHA1",
) -> dict[str, Any]:
    """Compute an RFC 6238 TOTP code from a Base32 secret or `otpauth://totp/...` URI."""
    if not isinstance(secret_or_uri, str) or not secret_or_uri.strip():
        raise ValueError("TOTP secret or otpauth:// URI cannot be empty")

    raw = secret_or_uri.strip()
    if "://" in raw or raw.lower().startswith("otpauth:"):
        parsed_url = urllib.parse.urlsplit(raw)
        qs = urllib.parse.parse_qs(parsed_url.query, keep_blank_values=False)
        parsed = parse_otpauth_uri(raw)
        eff_alg = parsed["algorithm"] if "algorithm" in qs else algorithm
        eff_digits = parsed["digits"] if "digits" in qs else digits
        eff_period = parsed["period"] if "period" in qs else period
        return _compute_totp_from_key_bytes(
            parsed["secretBytes"],
            for_time=for_time,
            digits=eff_digits,
            period=eff_period,
            algorithm=eff_alg,
        )

    secret_bytes = normalize_base32_secret(raw)
    return _compute_totp_from_key_bytes(
        secret_bytes,
        for_time=for_time,
        digits=digits,
        period=period,
        algorithm=algorithm,
    )


class TotpManager:
    """GPG-encrypted TOTP seed manager issuing opaque `otp://hpos/pass/...` handles and 6-8 digit codes."""

    def __init__(
        self,
        *,
        pass_dir: Path | None = None,
        gnupghome: Path | None = None,
        audit_path: Path | None = None,
        cmd_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
    ) -> None:
        self.pass_dir = Path(pass_dir).expanduser() if pass_dir is not None else default_pass_dir()
        self.gnupghome = (
            Path(gnupghome).expanduser()
            if gnupghome is not None
            else default_pass_gnupghome(self.pass_dir)
        )
        self.audit_path = (
            Path(audit_path).expanduser() if audit_path is not None else default_audit_path()
        )
        self.cmd_runner = cmd_runner if cmd_runner is not None else _default_cmd_runner

    @staticmethod
    def _make_otp_handle(domain: str, entry_path: str) -> str:
        digest = hashlib.sha256(f"totp-pass\0{entry_path}".encode("utf-8")).hexdigest()[:16]
        return f"otp://hpos/pass/{domain}/{digest}"

    def _resolve_gpg_id_file(self) -> Path | None:
        for candidate in (self.pass_dir / "totp" / ".gpg-id", self.pass_dir / ".gpg-id"):
            try:
                if candidate.is_file():
                    return candidate
            except OSError:
                continue
        return None

    def _read_gpg_recipients(self) -> list[str]:
        gpg_id_file = self._resolve_gpg_id_file()
        if gpg_id_file is None:
            raise FileNotFoundError(
                f"No .gpg-id file found in {self.pass_dir / 'totp'} or {self.pass_dir}"
            )
        recipients: list[str] = []
        for raw_line in gpg_id_file.read_text(encoding="utf-8").splitlines():
            cleaned = raw_line.split("#", 1)[0].strip()
            if cleaned:
                recipients.append(cleaned)
        if not recipients:
            raise ValueError(f"Empty recipient list in {gpg_id_file}")
        return recipients

    def _gpg_base_cmd(self) -> list[str]:
        cmd = ["gpg"]
        if self.gnupghome is not None:
            cmd.extend(["--homedir", str(self.gnupghome)])
        return cmd

    def _gpg_env(self) -> dict[str, str]:
        env = dict(os.environ)
        if self.gnupghome is not None:
            env["GNUPGHOME"] = str(self.gnupghome)
        return env

    @staticmethod
    def _extract_domain_and_account(rel_under_tree: str) -> tuple[str, str] | None:
        segments = [seg for seg in rel_under_tree.split("/") if seg]
        if not segments or any(seg.startswith(".") for seg in segments):
            return None

        for idx, seg in enumerate(segments):
            if "@" in seg:
                continue
            try:
                norm_dom, had_wc = normalize_domain(seg)
            except ValueError:
                continue
            if had_wc:
                continue
            account = "/".join(segments[idx + 1 :]) if idx < len(segments) - 1 else "default"
            return norm_dom, account
        return None

    @staticmethod
    def _is_dedicated_vault_totp_stem(stem: str) -> bool:
        lower = stem.lower()
        return (
            lower in _VAULT_DEDICATED_TOTP_NAMES
            or lower.endswith(".totp")
            or lower.endswith(".otp")
            or lower.endswith("-totp")
            or lower.endswith("_totp")
        )

    def _scan_filesystem_entries(self, *, include_all_vault: bool = False) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        seen_domain_accounts: set[tuple[str, str]] = set()

        totp_root = self.pass_dir / "totp"
        if totp_root.is_dir():
            for gpg_file in sorted(totp_root.rglob("*.gpg")):
                try:
                    if not gpg_file.is_file():
                        continue
                    rel_posix = gpg_file.relative_to(totp_root).as_posix()
                except (OSError, ValueError):
                    continue
                rel_no_ext = rel_posix[:-4] if rel_posix.endswith(".gpg") else rel_posix
                parsed = self._extract_domain_and_account(rel_no_ext)
                if parsed is None:
                    continue
                norm_dom, account = parsed
                entry_path = f"totp/{rel_no_ext}"
                seen_domain_accounts.add((norm_dom, account.lower()))
                entries.append(
                    {
                        "domain": norm_dom,
                        "account": account,
                        "entryPath": entry_path,
                        "source": "totp",
                        "handle": self._make_otp_handle(norm_dom, entry_path),
                        "secretBytes": 0,
                    }
                )

        vault_root = self.pass_dir / "vault"
        if vault_root.is_dir():
            for gpg_file in sorted(vault_root.rglob("*.gpg")):
                try:
                    if not gpg_file.is_file():
                        continue
                    rel_posix = gpg_file.relative_to(vault_root).as_posix()
                except (OSError, ValueError):
                    continue
                rel_no_ext = rel_posix[:-4] if rel_posix.endswith(".gpg") else rel_posix
                parsed = self._extract_domain_and_account(rel_no_ext)
                if parsed is None:
                    continue
                norm_dom, account = parsed
                if not include_all_vault and not self._is_dedicated_vault_totp_stem(account):
                    continue
                if (norm_dom, account.lower()) in seen_domain_accounts:
                    continue
                entry_path = f"vault/{rel_no_ext}"
                entries.append(
                    {
                        "domain": norm_dom,
                        "account": account,
                        "entryPath": entry_path,
                        "source": "vault",
                        "handle": self._make_otp_handle(norm_dom, entry_path),
                        "secretBytes": 0,
                    }
                )

        entries.sort(key=lambda item: (0 if item["source"] == "totp" else 1, item["domain"], item["account"], item["entryPath"]))
        return entries

    @staticmethod
    def _account_match_rank(candidate_account: str, requested_account: str | None) -> int | None:
        if requested_account is None or not requested_account.strip():
            return 0 if candidate_account == "default" else 1
        want = requested_account.strip()
        if candidate_account == want:
            return 0
        if candidate_account.lower() == want.lower():
            return 1
        want_safe = _sanitize_account_stem(want).lower()
        if candidate_account.lower() == want_safe:
            return 2
        want_local = want.split("@", 1)[0].lower()
        cand_local = candidate_account.split("@", 1)[0].lower()
        if want_local and cand_local == want_local:
            return 3
        return None

    def _rank_candidates(
        self,
        norm_domain: str,
        account: str | None = None,
        *,
        include_all_vault: bool = True,
    ) -> list[dict[str, Any]]:
        scored: list[tuple[tuple[int, int, int, str], dict[str, Any]]] = []
        for entry in self._scan_filesystem_entries(include_all_vault=include_all_vault):
            dom_rank = _domain_match_rank(entry["domain"], norm_domain)
            if dom_rank is None:
                continue
            source_rank = 0 if entry["source"] == "totp" else 1
            acct_rank = self._account_match_rank(entry["account"], account)
            if acct_rank is None:
                if entry["source"] == "vault" and entry["account"] == "default":
                    acct_rank = 4
                else:
                    continue
            scored.append(((source_rank, dom_rank, acct_rank, entry["entryPath"]), entry))
        scored.sort(key=lambda pair: pair[0])
        return [pair[1] for pair in scored]

    def status(self) -> dict[str, Any]:
        """Return non-decrypted TOTP inventory status via fast filesystem scan (0 gpg calls)."""
        entries = self._scan_filesystem_entries(include_all_vault=False)
        domains = sorted({item["domain"] for item in entries})
        available = bool(
            self.pass_dir.is_dir() and (self._resolve_gpg_id_file() is not None or len(entries) > 0)
        )
        return {
            "ok": True,
            "available": available,
            "passDir": str(self.pass_dir),
            "entryCount": len(entries),
            "domains": domains,
            "secretBytes": 0,
        }

    def list_entries(self) -> list[dict[str, Any]]:
        """List discovered TOTP entries and opaque `otp://` handles without decrypting seeds."""
        return self._scan_filesystem_entries(include_all_vault=False)

    def lookup_handle(self, domain: str, account: str | None = None) -> dict[str, Any]:
        """Look up an opaque `otp://hpos/pass/...` handle without decrypting any TOTP seed."""
        norm_domain, had_wildcard = normalize_domain(domain)
        if had_wildcard:
            raise ValueError("Wildcard domains are not permitted in TOTP handle lookup")

        candidates = self._rank_candidates(norm_domain, account=account, include_all_vault=True)
        if not candidates:
            append_audit_event(
                "totp_handle_looked_up",
                {
                    "domain": norm_domain,
                    "account": account or "",
                    "found": False,
                },
                audit_path=self.audit_path,
            )
            return {
                "ok": True,
                "found": False,
                "domain": norm_domain,
                "account": account or "",
                "handle": None,
                "entryPath": None,
                "secretBytes": 0,
                "secretExposedToLlm": False,
            }

        chosen = candidates[0]
        append_audit_event(
            "totp_handle_looked_up",
            {
                "domain": chosen["domain"],
                "requestedDomain": norm_domain,
                "account": chosen["account"],
                "source": chosen["source"],
                "entryPath": chosen["entryPath"],
                "found": True,
            },
            audit_path=self.audit_path,
        )
        return {
            "ok": True,
            "found": True,
            "domain": chosen["domain"],
            "account": chosen["account"],
            "source": chosen["source"],
            "handle": chosen["handle"],
            "entryPath": chosen["entryPath"],
            "secretBytes": 0,
            "secretExposedToLlm": False,
        }

    def add_entry(
        self,
        domain: str,
        secret_or_uri: str,
        *,
        account: str = "",
        issuer: str = "",
        algorithm: str = "SHA1",
        digits: int = 6,
        period: int = 30,
    ) -> dict[str, Any]:
        """Validate and GPG-encrypt an `otpauth://totp/...` entry into `totp/<domain>/<account>.gpg` (0600)."""
        norm_domain, had_wildcard = normalize_domain(domain)
        if had_wildcard:
            raise ValueError("Wildcard domains are not permitted in TOTP enrollment")

        if not isinstance(secret_or_uri, str) or not secret_or_uri.strip():
            raise ValueError("TOTP secret or otpauth:// URI cannot be empty")

        raw = secret_or_uri.strip()
        is_uri = "://" in raw or raw.lower().startswith("otpauth:")
        parsed = parse_otpauth_uri(
            raw,
            default_domain=norm_domain,
            default_account=account,
            default_issuer=issuer,
        )

        if is_uri:
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(raw).query, keep_blank_values=False)
            eff_account = (account.strip() or parsed["account"]).strip()
            eff_issuer = (issuer.strip() or parsed["issuer"] or norm_domain).strip()
            eff_alg = parsed["algorithm"] if "algorithm" in qs else algorithm
            eff_digits = parsed["digits"] if "digits" in qs else digits
            eff_period = parsed["period"] if "period" in qs else period
        else:
            eff_account = account.strip()
            eff_issuer = (issuer.strip() or norm_domain).strip()
            eff_alg = algorithm
            eff_digits = digits
            eff_period = period

        eff_alg, eff_digits_int, eff_period_int = _validate_totp_params(
            algorithm=eff_alg,
            digits=eff_digits,
            period=eff_period,
        )

        uri_str = build_otpauth_uri(
            secret_b32=parsed["secret"],
            domain=norm_domain,
            account=eff_account,
            issuer=eff_issuer,
            algorithm=eff_alg,
            digits=eff_digits_int,
            period=eff_period_int,
        )

        recipients = self._read_gpg_recipients()
        safe_stem = _sanitize_account_stem(eff_account)
        account_label = eff_account if eff_account else "default"
        target_gpg = self.pass_dir / "totp" / norm_domain / f"{safe_stem}.gpg"
        entry_path = f"totp/{norm_domain}/{safe_stem}"

        gpg_cmd = self._gpg_base_cmd() + [
            "--batch",
            "--yes",
            "--trust-model",
            "always",
            "--no-throw-keyids",
            "--rfc4880",
            "--encrypt",
        ]
        for fpr in recipients:
            gpg_cmd.extend(["--recipient", fpr])

        plain_buf = bytearray((uri_str + "\n").encode("utf-8"))
        try:
            res = self.cmd_runner(
                gpg_cmd,
                input_bytes=bytes(plain_buf),
                env=self._gpg_env(),
            )
        finally:
            _wipe_bytearray(plain_buf)

        if res.returncode != 0 or not res.stdout:
            err = res.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"GPG encryption failed for {entry_path}: {err}")

        _atomic_write_bytes_0600(target_gpg, res.stdout)
        handle = self._make_otp_handle(norm_domain, entry_path)
        append_audit_event(
            "totp_entry_enrolled",
            {
                "domain": norm_domain,
                "account": account_label,
                "issuer": eff_issuer,
                "algorithm": eff_alg,
                "digits": eff_digits_int,
                "period": eff_period_int,
                "entryPath": entry_path,
            },
            audit_path=self.audit_path,
        )
        return {
            "ok": True,
            "domain": norm_domain,
            "account": account_label,
            "issuer": eff_issuer,
            "algorithm": eff_alg,
            "digits": eff_digits_int,
            "period": eff_period_int,
            "entryPath": entry_path,
            "source": "totp",
            "handle": handle,
            "secretBytes": 0,
        }

    def remove_entry(self, domain: str, account: str | None = None) -> dict[str, Any]:
        """Delete matching `totp/<domain>/...gpg` file(s), clean empty directories, and log audit event."""
        norm_domain, had_wildcard = normalize_domain(domain)
        if had_wildcard:
            raise ValueError("Wildcard domains are not permitted in TOTP removal")

        domain_dir = self.pass_dir / "totp" / norm_domain
        removed_entries: list[str] = []
        if domain_dir.is_dir():
            want = (account or "").strip()
            want_safe = _sanitize_account_stem(want).lower() if want else ""
            for gpg_file in sorted(domain_dir.glob("*.gpg")):
                if not gpg_file.is_file():
                    continue
                stem = gpg_file.name[:-4]
                if want:
                    if (
                        stem != want
                        and stem.lower() != want.lower()
                        and stem.lower() != want_safe
                    ):
                        continue
                entry_rel = f"totp/{norm_domain}/{stem}"
                gpg_file.unlink()
                removed_entries.append(entry_rel)

            try:
                if not any(domain_dir.iterdir()):
                    domain_dir.rmdir()
            except OSError:
                pass

        append_audit_event(
            "totp_entry_removed",
            {
                "domain": norm_domain,
                "account": account or "",
                "removed": bool(removed_entries),
                "removedEntries": removed_entries,
            },
            audit_path=self.audit_path,
        )
        return {
            "ok": True,
            "removed": bool(removed_entries),
            "domain": norm_domain,
            "removedEntries": removed_entries,
        }

    def generate_code(
        self,
        domain: str,
        account: str | None = None,
        *,
        for_time: float | int | None = None,
    ) -> dict[str, Any]:
        """Decrypt matching `totp/...gpg` (or fallback `vault/...gpg`) and return only the time-bound TOTP code."""
        norm_domain, had_wildcard = normalize_domain(domain)
        if had_wildcard:
            raise ValueError("Wildcard domains are not permitted in TOTP code generation")

        candidates = self._rank_candidates(norm_domain, account=account, include_all_vault=True)
        for cand in candidates:
            gpg_path = self.pass_dir / f"{cand['entryPath']}.gpg"
            if not gpg_path.is_file():
                continue

            gpg_cmd = self._gpg_base_cmd() + [
                "--batch",
                "--quiet",
                "--yes",
                "--decrypt",
                str(gpg_path),
            ]
            res = self.cmd_runner(gpg_cmd, env=self._gpg_env())
            plain_buf = bytearray(res.stdout)
            key_buf: bytearray | None = None
            try:
                if res.returncode != 0:
                    if cand["source"] == "totp":
                        err = res.stderr.decode("utf-8", errors="replace").strip()
                        raise RuntimeError(f"GPG decryption failed for {cand['entryPath']}: {err}")
                    continue

                text = plain_buf.decode("utf-8", errors="replace")
                otp_line: str | None = None
                for raw_line in text.splitlines():
                    stripped = raw_line.strip()
                    if not stripped:
                        continue
                    if stripped.lower().startswith("otpauth://"):
                        otp_line = stripped
                        break
                    if cand["source"] == "totp" and otp_line is None and not stripped.startswith("#"):
                        otp_line = stripped

                if otp_line is None:
                    continue

                parsed = parse_otpauth_uri(
                    otp_line,
                    default_domain=cand["domain"],
                    default_account="" if cand["account"] == "default" else cand["account"],
                    default_issuer=cand["domain"],
                )
                key_buf = bytearray(parsed["secretBytes"])
                code_info = _compute_totp_from_key_bytes(
                    key_buf,
                    for_time=for_time,
                    digits=parsed["digits"],
                    period=parsed["period"],
                    algorithm=parsed["algorithm"],
                )

                resolved_account = parsed["account"] or cand["account"] or "default"
                resolved_issuer = parsed["issuer"] or cand["domain"]
                append_audit_event(
                    "totp_code_generated",
                    {
                        "domain": cand["domain"],
                        "requestedDomain": norm_domain,
                        "account": resolved_account,
                        "issuer": resolved_issuer,
                        "source": cand["source"],
                        "digits": code_info["digits"],
                        "period": code_info["period"],
                        "entryPath": cand["entryPath"],
                    },
                    audit_path=self.audit_path,
                )
                return {
                    "ok": True,
                    "found": True,
                    "domain": cand["domain"],
                    "account": resolved_account,
                    "issuer": resolved_issuer,
                    "totpCode": code_info["totpCode"],
                    "digits": code_info["digits"],
                    "period": code_info["period"],
                    "remainingSeconds": code_info["remainingSeconds"],
                    "handle": cand["handle"],
                    "source": cand["source"],
                    "secretBytes": 0,
                }
            finally:
                _wipe_bytearray(plain_buf)
                _wipe_bytearray(key_buf)

        return {
            "ok": True,
            "found": False,
            "domain": norm_domain,
            "account": account or "",
            "issuer": None,
            "totpCode": None,
            "digits": None,
            "period": None,
            "remainingSeconds": None,
            "handle": None,
            "source": None,
            "secretBytes": 0,
        }


__all__ = [
    "MAX_TOTP_DIGITS",
    "MAX_TOTP_PERIOD",
    "MIN_TOTP_DIGITS",
    "MIN_TOTP_PERIOD",
    "SUPPORTED_TOTP_ALGORITHMS",
    "TotpManager",
    "build_otpauth_uri",
    "compute_totp",
    "normalize_base32_secret",
    "parse_otpauth_uri",
]
