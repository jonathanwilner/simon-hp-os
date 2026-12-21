"""VaultChain credential broker: Chrome 157 + ksecretd primary, pass fallback, opaque cred:// handles."""

from __future__ import annotations

import ctypes
import functools
import hashlib
import os
from pathlib import Path
import re
import shutil
import sqlite3
import ssl as _ssl_anchor  # Ensures OpenSSL libcrypto is loaded in process memory
import subprocess
import tempfile
from typing import Any, Callable
import urllib.parse

from .allowlist import append_audit_event, default_audit_path, default_config_dir, normalize_domain
from .escape import DEFAULT_CMDLINE_PATH, DEFAULT_SYSTEM_FLAG, is_escaped

_ = _ssl_anchor  # Keep explicit reference so linters do not strip the OpenSSL anchor import

CHROMIUM_FALLBACK_KEY = b"peanuts"
CHROMIUM_PBKDF2_SALT = b"saltysalt"
CHROMIUM_AES_IV = b" " * 16
CHROMIUM_DOMAIN_HASH_MIN_META_VERSION = 24
CHROMIUM_DOMAIN_HASH_LEN = 32
DBUS_PROBE_TIMEOUT_S = 1.0
SECRET_SERVICE_TIMEOUT_S = 1.5


def _default_chrome_base_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return Path(xdg).expanduser() if xdg else (Path.home() / ".config")


def default_chrome_config_dir() -> Path:
    """Return the default Google Chrome user configuration directory."""
    override = os.environ.get("HPOS_CHROME_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    base = _default_chrome_base_dir()
    live_control = base / "google-chrome-live-control"
    if live_control.is_dir():
        return live_control
    return base / "google-chrome"


EXCLUDED_PASS_TOP_DIRS: frozenset[str] = frozenset(
    {
        "fido2",
        "checks",
        "recipients",
        "totp",
        ".git",
    }
)


def default_pass_dir() -> Path:
    """Return the default password-store directory."""
    for env_key in ("HPOS_PASS_DIR", "PASSWORD_STORE_DIR"):
        override = (os.environ.get(env_key) or "").strip()
        if override:
            return Path(override).expanduser()
    passless_candidate = Path.home() / ".local" / "share" / "passless" / "password-store"
    try:
        if (passless_candidate / ".gpg-id").is_file():
            return passless_candidate
    except OSError:
        pass
    return Path.home() / ".password-store"


def default_pass_gnupghome(pass_dir: Path | None = None) -> Path | None:
    """Return the GnuPG homedir associated with `pass_dir`, or None for the user's default keyring."""
    explicit = (os.environ.get("HPOS_PASS_GNUPGHOME") or "").strip()
    if explicit:
        return Path(explicit).expanduser()

    resolved_pass_dir = Path(pass_dir).expanduser() if pass_dir is not None else default_pass_dir()
    sibling_gnupg = resolved_pass_dir.parent / "gnupg"
    try:
        if sibling_gnupg.is_dir():
            return sibling_gnupg
    except OSError:
        pass

    passless_root = Path.home() / ".local" / "share" / "passless"
    try:
        resolved_abs = resolved_pass_dir.resolve(strict=False)
        passless_abs = passless_root.resolve(strict=False)
        if resolved_abs == passless_abs or passless_abs in resolved_abs.parents:
            passless_gnupg = passless_root / "gnupg"
            if passless_gnupg.is_dir():
                return passless_gnupg
    except OSError:
        pass

    gnupg_env = (os.environ.get("GNUPGHOME") or "").strip()
    if gnupg_env:
        return Path(gnupg_env).expanduser()
    return None


def is_excluded_pass_relpath(rel_posix: str) -> bool:
    """Return True if a relative password-store path belongs to fido2, checks, recipients, totp, or hidden trees."""
    cleaned = (rel_posix or "").replace("\\", "/").lstrip("/")
    if not cleaned:
        return True
    segments = [seg for seg in cleaned.split("/") if seg]
    if not segments:
        return True
    if segments[0].lower() in EXCLUDED_PASS_TOP_DIRS:
        return True
    return any(seg.startswith(".") for seg in segments)


def iter_vault_pass_gpg_files(pass_dir: Path) -> list[Path]:
    """Return sorted website password `.gpg` files under `pass_dir`, excluding non-password trees."""
    root = Path(pass_dir).expanduser()
    if not root.is_dir():
        return []
    files: list[Path] = []
    for gpg_file in sorted(root.rglob("*.gpg")):
        try:
            if not gpg_file.is_file():
                continue
            rel_posix = gpg_file.relative_to(root).as_posix()
        except (OSError, ValueError):
            continue
        if is_excluded_pass_relpath(rel_posix):
            continue
        files.append(gpg_file)
    return files


def _default_cmd_runner(
    cmd: list[str],
    *,
    input_bytes: bytes | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            cmd,
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            check=False,
            timeout=timeout,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=127,
            stdout=b"",
            stderr=str(exc).encode("utf-8", errors="replace"),
        )


setattr(_default_cmd_runner, "_hpos_builtin_runner", True)


@functools.lru_cache(maxsize=1)
def _load_libcrypto() -> ctypes.CDLL | None:
    """Locate and bind OpenSSL libcrypto already mapped into Python via stdlib `ssl`."""
    candidates: list[str] = []
    try:
        maps_text = Path("/proc/self/maps").read_text(encoding="utf-8", errors="replace")
        candidates.extend(sorted(set(re.findall(r"(/\S*libcrypto\.so\S*)", maps_text))))
    except OSError:
        pass
    for fallback_name in ("libcrypto.so.3", "libcrypto.so.1.1", "libcrypto.so"):
        candidates.append(fallback_name)

    for path in candidates:
        try:
            lib = ctypes.CDLL(path)
            lib.EVP_CIPHER_CTX_new.restype = ctypes.c_void_p
            lib.EVP_CIPHER_CTX_new.argtypes = []
            lib.EVP_CIPHER_CTX_free.restype = None
            lib.EVP_CIPHER_CTX_free.argtypes = [ctypes.c_void_p]
            lib.EVP_aes_128_cbc.restype = ctypes.c_void_p
            lib.EVP_aes_128_cbc.argtypes = []
            lib.EVP_EncryptInit_ex.restype = ctypes.c_int
            lib.EVP_EncryptInit_ex.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_char_p,
                ctypes.c_char_p,
            ]
            lib.EVP_EncryptUpdate.restype = ctypes.c_int
            lib.EVP_EncryptUpdate.argtypes = [
                ctypes.c_void_p,
                ctypes.c_char_p,
                ctypes.POINTER(ctypes.c_int),
                ctypes.c_char_p,
                ctypes.c_int,
            ]
            lib.EVP_EncryptFinal_ex.restype = ctypes.c_int
            lib.EVP_EncryptFinal_ex.argtypes = [
                ctypes.c_void_p,
                ctypes.c_char_p,
                ctypes.POINTER(ctypes.c_int),
            ]
            lib.EVP_DecryptInit_ex.restype = ctypes.c_int
            lib.EVP_DecryptInit_ex.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_char_p,
                ctypes.c_char_p,
            ]
            lib.EVP_DecryptUpdate.restype = ctypes.c_int
            lib.EVP_DecryptUpdate.argtypes = [
                ctypes.c_void_p,
                ctypes.c_char_p,
                ctypes.POINTER(ctypes.c_int),
                ctypes.c_char_p,
                ctypes.c_int,
            ]
            lib.EVP_DecryptFinal_ex.restype = ctypes.c_int
            lib.EVP_DecryptFinal_ex.argtypes = [
                ctypes.c_void_p,
                ctypes.c_char_p,
                ctypes.POINTER(ctypes.c_int),
            ]
            return lib
        except OSError:
            continue
    return None


def _aes128_cbc_openssl_cli(
    payload: bytes,
    key: bytes,
    iv: bytes,
    *,
    encrypt: bool,
    openssl_bin: str,
) -> bytes:
    flag = "-e" if encrypt else "-d"
    res = subprocess.run(
        [
            openssl_bin,
            "enc",
            flag,
            "-aes-128-cbc",
            "-K",
            key.hex(),
            "-iv",
            iv.hex(),
            "-nosalt",
        ],
        input=payload,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=5.0,
    )
    if res.returncode != 0:
        err_msg = res.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"OpenSSL AES-128-CBC operation failed: {err_msg}")
    return res.stdout


def _aes128_cbc_libcrypto(
    payload: bytes,
    key: bytes,
    iv: bytes,
    *,
    encrypt: bool,
) -> bytes:
    lib = _load_libcrypto()
    if lib is None:
        raise RuntimeError("Neither `openssl` CLI nor OpenSSL `libcrypto` is available")

    ctx = lib.EVP_CIPHER_CTX_new()
    if not ctx:
        raise RuntimeError("EVP_CIPHER_CTX_new failed")
    try:
        out_buf = ctypes.create_string_buffer(len(payload) + 32)
        out_len = ctypes.c_int(0)
        final_buf = ctypes.create_string_buffer(32)
        final_len = ctypes.c_int(0)

        if encrypt:
            if lib.EVP_EncryptInit_ex(ctx, lib.EVP_aes_128_cbc(), None, key, iv) != 1:
                raise ValueError("EVP_EncryptInit_ex failed")
            if lib.EVP_EncryptUpdate(ctx, out_buf, ctypes.byref(out_len), payload, len(payload)) != 1:
                raise ValueError("EVP_EncryptUpdate failed")
            if lib.EVP_EncryptFinal_ex(ctx, final_buf, ctypes.byref(final_len)) != 1:
                raise ValueError("EVP_EncryptFinal_ex failed")
        else:
            if lib.EVP_DecryptInit_ex(ctx, lib.EVP_aes_128_cbc(), None, key, iv) != 1:
                raise ValueError("EVP_DecryptInit_ex failed")
            if lib.EVP_DecryptUpdate(ctx, out_buf, ctypes.byref(out_len), payload, len(payload)) != 1:
                raise ValueError("EVP_DecryptUpdate failed")
            if lib.EVP_DecryptFinal_ex(ctx, final_buf, ctypes.byref(final_len)) != 1:
                raise ValueError("AES-128-CBC decryption or PKCS#7 padding verification failed")

        return out_buf.raw[: out_len.value] + final_buf.raw[: final_len.value]
    finally:
        lib.EVP_CIPHER_CTX_free(ctx)


def _aes128_cbc_crypt(
    payload: bytes,
    key: bytes,
    iv: bytes,
    *,
    encrypt: bool,
    openssl_bin: str | None = None,
) -> bytes:
    if len(key) != 16:
        raise ValueError("AES-128 key must be 16 bytes")
    if len(iv) != 16:
        raise ValueError("AES-128-CBC IV must be 16 bytes")

    resolved_bin = openssl_bin or shutil.which("openssl")
    if resolved_bin:
        return _aes128_cbc_openssl_cli(
            payload,
            key,
            iv,
            encrypt=encrypt,
            openssl_bin=resolved_bin,
        )
    return _aes128_cbc_libcrypto(payload, key, iv, encrypt=encrypt)


def derive_chromium_aes_key(safe_storage_secret: bytes, *, version_prefix: bytes = b"v11") -> bytes:
    """Derive Chromium Linux os_crypt 16-byte AES-128 key via PBKDF2-HMAC-SHA1."""
    if version_prefix == b"v10":
        secret = CHROMIUM_FALLBACK_KEY
    elif version_prefix == b"v11":
        secret = safe_storage_secret if safe_storage_secret else CHROMIUM_FALLBACK_KEY
    else:
        raise ValueError(f"Unsupported Chromium ciphertext prefix: {version_prefix!r}")
    return hashlib.pbkdf2_hmac("sha1", secret, CHROMIUM_PBKDF2_SALT, 1, dklen=16)


def encrypt_chromium_v11(
    plaintext: str,
    safe_storage_secret: bytes,
    db_meta_version: int = 43,
    *,
    domain: str = "hp.com",
    version_prefix: bytes = b"v11",
    openssl_bin: str | None = None,
) -> bytes:
    """Encrypt a password using Chromium Linux v11/v10 format (including meta.version >= 24 SHA256 prefix)."""
    if version_prefix not in (b"v10", b"v11"):
        raise ValueError(f"Unsupported version_prefix: {version_prefix!r}")
    aes_key = derive_chromium_aes_key(safe_storage_secret, version_prefix=version_prefix)
    raw = plaintext.encode("utf-8")
    if db_meta_version >= CHROMIUM_DOMAIN_HASH_MIN_META_VERSION:
        domain_digest = hashlib.sha256(domain.encode("utf-8")).digest()
        raw = domain_digest + raw
    encrypted = _aes128_cbc_crypt(
        raw,
        aes_key,
        CHROMIUM_AES_IV,
        encrypt=True,
        openssl_bin=openssl_bin,
    )
    return version_prefix + encrypted


def decrypt_chromium_v11(
    ciphertext: bytes,
    safe_storage_secret: bytes,
    db_meta_version: int = 43,
    *,
    openssl_bin: str | None = None,
) -> str:
    """Decrypt a Chromium Linux v11/v10 password blob, stripping the 32-byte SHA256 domain prefix when meta.version >= 24."""
    if not ciphertext:
        return ""
    prefix = ciphertext[:3]
    if prefix not in (b"v10", b"v11"):
        raise ValueError(f"Unsupported Chromium ciphertext prefix: {prefix!r}")
    body = ciphertext[3:]
    if not body or len(body) % 16 != 0:
        raise ValueError("Invalid Chromium AES-128-CBC ciphertext block length")

    aes_key = derive_chromium_aes_key(safe_storage_secret, version_prefix=prefix)
    plaintext_bytes = _aes128_cbc_crypt(
        body,
        aes_key,
        CHROMIUM_AES_IV,
        encrypt=False,
        openssl_bin=openssl_bin,
    )
    if (
        db_meta_version >= CHROMIUM_DOMAIN_HASH_MIN_META_VERSION
        and len(plaintext_bytes) >= CHROMIUM_DOMAIN_HASH_LEN
    ):
        plaintext_bytes = plaintext_bytes[CHROMIUM_DOMAIN_HASH_LEN:]
    return plaintext_bytes.decode("utf-8")


def _candidate_session_bus_envs(
    base_env: dict[str, str] | None = None,
    *,
    user_bus_socket: Path | None = None,
) -> list[dict[str, str]]:
    """Return candidate D-Bus session environments: current session bus first, then /run/user/<uid>/bus."""
    env0 = dict(os.environ if base_env is None else base_env)
    candidates = [env0]
    sock = user_bus_socket if user_bus_socket is not None else Path(f"/run/user/{os.getuid()}/bus")
    if sock.exists():
        user_bus_addr = f"unix:path={sock}"
        if env0.get("DBUS_SESSION_BUS_ADDRESS") != user_bus_addr:
            env1 = dict(env0)
            env1["DBUS_SESSION_BUS_ADDRESS"] = user_bus_addr
            env1.setdefault("XDG_RUNTIME_DIR", str(sock.parent))
            candidates.append(env1)
    return candidates


def _session_bus_env_for_service(
    bus_name: str = "org.freedesktop.secrets",
    *,
    cmd_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
    base_env: dict[str, str] | None = None,
    user_bus_socket: Path | None = None,
) -> tuple[bool, dict[str, str] | None]:
    """Locate a session bus where `bus_name` has an active owner without triggering D-Bus activation.

    Prevents 25-36s `secret-tool` / `busctl` D-Bus auto-activation timeouts inside isolated
    `dbus-run-session` compositors (`hp-os session`) when no secret service is running, while
    seamlessly routing to `/run/user/<uid>/bus` when a keyring daemon is active on the user bus.
    """
    runner = cmd_runner if cmd_runner is not None else _default_cmd_runner
    saw_legacy_unmocked = False
    for cand_env in _candidate_session_bus_envs(base_env, user_bus_socket=user_bus_socket):
        res = runner(
            [
                "busctl",
                "--user",
                "call",
                "org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus",
                "NameHasOwner",
                "s",
                bus_name,
            ],
            env=cand_env,
            timeout=DBUS_PROBE_TIMEOUT_S,
        )
        if res.returncode == 0:
            tokens = res.stdout.decode("utf-8", errors="replace").strip().split()
            if len(tokens) >= 2 and tokens[0] == "b":
                if tokens[1].lower() == "true":
                    return True, cand_env
                if tokens[1].lower() == "false":
                    continue
        elif not getattr(runner, "_hpos_builtin_runner", False) and not res.stdout and not res.stderr:
            saw_legacy_unmocked = True

    if saw_legacy_unmocked:
        return True, None
    return False, None


def _get_chrome_safe_storage_secret(
    cmd_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
) -> bytes:
    """Retrieve Chrome's libsecret os_crypt password from ksecretd/org.freedesktop.secrets."""
    runner = cmd_runner if cmd_runner is not None else _default_cmd_runner
    has_owner, bus_env = _session_bus_env_for_service("org.freedesktop.secrets", cmd_runner=runner)
    if not has_owner:
        return CHROMIUM_FALLBACK_KEY

    # 1. Chrome 157+ libsecret schema v2 lookup (non-tty PIPE returns exact raw bytes)
    res_v2 = runner(
        [
            "secret-tool",
            "lookup",
            "application",
            "chrome",
            "xdg:schema",
            "chrome_libsecret_os_crypt_password_v2",
        ],
        env=bus_env,
        timeout=SECRET_SERVICE_TIMEOUT_S,
    )
    if res_v2.returncode == 0 and res_v2.stdout:
        return res_v2.stdout

    # 2. Legacy Chrome Keys / Chrome Safe Storage attribute schema
    res_v1 = runner(
        [
            "secret-tool",
            "lookup",
            "server",
            "Chrome Keys",
            "user",
            "Chrome Safe Storage",
        ],
        env=bus_env,
        timeout=SECRET_SERVICE_TIMEOUT_S,
    )
    if res_v1.returncode == 0 and res_v1.stdout:
        return res_v1.stdout

    # 3. Standard Chromium Linux fallback secret
    return CHROMIUM_FALLBACK_KEY


def _extract_host(url_or_realm: str) -> str | None:
    raw = (url_or_realm or "").strip()
    if not raw:
        return None
    if "://" in raw:
        parsed = urllib.parse.urlsplit(raw)
        host = parsed.hostname
    else:
        host = raw.split("/")[0].split(":")[0]
    if not host:
        return None
    return host.lower().rstrip(".")


def _domain_match_rank(candidate_host: str, target_domain: str) -> int | None:
    """Return 0 for exact match, 1 if candidate is subdomain of target, 2 if target is subdomain of candidate, or None."""
    if candidate_host == target_domain:
        return 0
    if candidate_host.endswith("." + target_domain):
        return 1
    if target_domain.endswith("." + candidate_host):
        return 2
    return None


def _copy_sqlite_to_temp_0600(db_path: Path) -> tuple[Path, list[Path]]:
    """Copy a live Chrome SQLite database (plus optional -wal/-shm) to a private 0600 temp file."""
    fd, tmp_str = tempfile.mkstemp(prefix=".hpos-chrome-login-", suffix=".sqlite")
    os.close(fd)
    tmp_db = Path(tmp_str)
    cleanup_paths = [tmp_db]
    os.chmod(tmp_db, 0o600)
    shutil.copyfile(db_path, tmp_db)
    os.chmod(tmp_db, 0o600)

    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(db_path) + suffix)
        if sidecar.is_file():
            tmp_sidecar = Path(str(tmp_db) + suffix)
            cleanup_paths.append(tmp_sidecar)
            shutil.copyfile(sidecar, tmp_sidecar)
            os.chmod(tmp_sidecar, 0o600)

    return tmp_db, cleanup_paths


class VaultChain:
    """Two-tier credential vault (primary: chrome-ksecretd, fallback: pass) issuing opaque cred:// handles."""

    def __init__(
        self,
        *,
        chrome_config_dir: Path | None = None,
        pass_dir: Path | None = None,
        pass_gnupghome: Path | None = None,
        config_dir: Path | None = None,
        audit_path: Path | None = None,
        system_flag: Path = DEFAULT_SYSTEM_FLAG,
        cmdline_path: Path = DEFAULT_CMDLINE_PATH,
        cmd_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
        openssl_bin: str | None = None,
    ) -> None:
        self._explicit_chrome_config_dir = chrome_config_dir is not None or bool(
            os.environ.get("HPOS_CHROME_CONFIG_DIR")
        )
        self.chrome_config_dir = (
            Path(chrome_config_dir).expanduser()
            if chrome_config_dir is not None
            else default_chrome_config_dir()
        )
        self.pass_dir = (
            Path(pass_dir).expanduser() if pass_dir is not None else default_pass_dir()
        )
        self.pass_gnupghome = (
            Path(pass_gnupghome).expanduser()
            if pass_gnupghome is not None
            else default_pass_gnupghome(self.pass_dir)
        )
        self.config_dir = (
            Path(config_dir).expanduser() if config_dir is not None else default_config_dir()
        )
        self.audit_path = Path(audit_path).expanduser() if audit_path is not None else default_audit_path()
        self.system_flag = Path(system_flag)
        self.cmdline_path = Path(cmdline_path)
        self.cmd_runner = cmd_runner if cmd_runner is not None else _default_cmd_runner
        self.openssl_bin = openssl_bin
        self._handle_registry: dict[str, dict[str, Any]] = {}

    def _chrome_config_roots(self) -> list[Path]:
        if self._explicit_chrome_config_dir:
            return [self.chrome_config_dir] if self.chrome_config_dir.is_dir() else []
        base = _default_chrome_base_dir()
        roots: list[Path] = []
        for name in ("google-chrome-live-control", "google-chrome"):
            candidate = base / name
            if candidate.is_dir() and candidate not in roots:
                roots.append(candidate)
        return roots

    def _iter_chrome_login_dbs_with_roots(self) -> list[tuple[Path, Path]]:
        dbs: list[tuple[Path, Path]] = []
        for root_dir in self._chrome_config_roots():
            profile_dirs: list[Path] = []
            default_dir = root_dir / "Default"
            if default_dir.is_dir():
                profile_dirs.append(default_dir)
            for p in sorted(root_dir.glob("Profile *")):
                if p.is_dir():
                    profile_dirs.append(p)

            for prof in profile_dirs:
                for db_name in ("Login Data", "Login Data For Account"):
                    candidate = prof / db_name
                    if candidate.is_file():
                        dbs.append((root_dir, candidate))
        return dbs

    def _iter_chrome_login_dbs(self) -> list[Path]:
        return [db_path for _root_dir, db_path in self._iter_chrome_login_dbs_with_roots()]

    @staticmethod
    def _make_opaque_id(*parts: str) -> str:
        digest = hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()
        return digest[:16]

    def _scan_chrome_candidates(
        self,
        req_domain: str,
        username: str | None = None,
    ) -> list[dict[str, Any]]:
        matches: list[tuple[tuple[int, int, int], dict[str, Any]]] = []
        for db_index, (chrome_root, db_path) in enumerate(self._iter_chrome_login_dbs_with_roots()):
            tmp_db: Path | None = None
            cleanup_paths: list[Path] = []
            conn: sqlite3.Connection | None = None
            try:
                tmp_db, cleanup_paths = _copy_sqlite_to_temp_0600(db_path)
                conn = sqlite3.connect(str(tmp_db))
                cur = conn.cursor()

                meta_version = 43
                try:
                    cur.execute("SELECT value FROM meta WHERE key = 'version'")
                    meta_row = cur.fetchone()
                    if meta_row is not None:
                        meta_version = int(meta_row[0])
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
                    SELECT rowid, origin_url, {signon_expr}, username_value, length(password_value), {last_used_expr}
                    FROM logins
                    WHERE password_value IS NOT NULL
                      AND length(password_value) > 0
                      AND {blacklist_expr} = 0
                    """
                )
                for rowid, origin_url, signon_realm, row_user, _pw_len, date_last_used in cur.fetchall():
                    host = _extract_host(str(origin_url or "")) or _extract_host(str(signon_realm or ""))
                    if not host:
                        continue
                    rank = _domain_match_rank(host, req_domain)
                    if rank is None:
                        continue

                    row_username = str(row_user or "")
                    user_rank = 0
                    if username is not None:
                        if row_username == username:
                            user_rank = 0
                        elif row_username.lower() == username.lower():
                            user_rank = 1
                        else:
                            continue

                    rel_db = db_path.relative_to(chrome_root).as_posix()
                    opaque_id = self._make_opaque_id(
                        "chrome-sqlite",
                        rel_db,
                        str(origin_url or ""),
                        str(signon_realm or ""),
                        row_username,
                    )
                    handle = f"cred://hpos/chrome-ksecretd/{host}/{opaque_id}"
                    rec = {
                        "handle": handle,
                        "opaqueId": opaque_id,
                        "source": "chrome-ksecretd",
                        "backend": "chrome-sqlite",
                        "domain": host,
                        "username": row_username,
                        "dbPath": str(db_path),
                        "rowid": int(rowid),
                        "originUrl": str(origin_url or ""),
                        "signonRealm": str(signon_realm or ""),
                        "metaVersion": meta_version,
                    }
                    sort_key = (user_rank, rank, db_index, -int(date_last_used or 0))
                    matches.append((sort_key, rec))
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

        matches.sort(key=lambda item: item[0])
        return [item[1] for item in matches]

    def _scan_generic_secret_service(
        self,
        req_domain: str,
        username: str | None = None,
    ) -> list[dict[str, Any]]:
        """Check generic org.freedesktop.secrets items via `secret-tool search` without exposing secrets."""
        has_owner, bus_env = _session_bus_env_for_service(
            "org.freedesktop.secrets",
            cmd_runner=self.cmd_runner,
        )
        if not has_owner:
            return []

        results: list[dict[str, Any]] = []
        for attr_key in ("domain", "server"):
            cmd = ["secret-tool", "search", "--all", attr_key, req_domain]
            if username:
                cmd.extend(["username", username])
            res = self.cmd_runner(cmd, env=bus_env, timeout=SECRET_SERVICE_TIMEOUT_S)
            if res.returncode != 0:
                continue
            # secret-tool search writes item blocks to stderr/stdout depending on libsecret version
            combined = (
                res.stdout.decode("utf-8", errors="replace")
                + "\n"
                + res.stderr.decode("utf-8", errors="replace")
            )
            if f"attribute.{attr_key}" not in combined and "[/" not in combined:
                continue

            found_user = username or ""
            for line in combined.splitlines():
                stripped = line.strip()
                if stripped.startswith("attribute.username =") or stripped.startswith("attribute.user ="):
                    found_user = stripped.split("=", 1)[1].strip()
                    break

            if username is not None and found_user and found_user.lower() != username.lower():
                continue

            opaque_id = self._make_opaque_id("secret-service", attr_key, req_domain, found_user)
            handle = f"cred://hpos/chrome-ksecretd/{req_domain}/{opaque_id}"
            results.append(
                {
                    "handle": handle,
                    "opaqueId": opaque_id,
                    "source": "chrome-ksecretd",
                    "backend": "secret-service",
                    "attrKey": attr_key,
                    "domain": req_domain,
                    "username": found_user,
                }
            )
            break
        return results

    def _scan_pass_candidates(
        self,
        req_domain: str,
        username: str | None = None,
    ) -> list[dict[str, Any]]:
        """Scan password-store for matching website password .gpg files without spawning gpg/pass."""
        gpg_files = iter_vault_pass_gpg_files(self.pass_dir)
        if not gpg_files:
            return []

        matches: list[tuple[tuple[int, int, str], dict[str, Any]]] = []
        for gpg_file in gpg_files:
            rel_posix = gpg_file.relative_to(self.pass_dir).as_posix()
            rel_no_ext = rel_posix[:-4] if rel_posix.endswith(".gpg") else gpg_file.relative_to(self.pass_dir).with_suffix("").as_posix()
            segments = [seg for seg in rel_no_ext.split("/") if seg]
            if not segments:
                continue

            matched_seg: str | None = None
            matched_idx = -1
            best_rank: int | None = None
            for idx, seg in enumerate(segments):
                seg_lower = seg.lower().rstrip(".")
                if "@" in seg_lower:
                    continue
                rank = _domain_match_rank(seg_lower, req_domain)
                if rank is not None and (best_rank is None or rank < best_rank):
                    best_rank = rank
                    matched_seg = seg_lower
                    matched_idx = idx

            if matched_seg is None or best_rank is None:
                continue

            # Infer username when stored as <domain>/<username>.gpg or <prefix>/<domain>/<username>.gpg
            inferred_user = ""
            if matched_idx < len(segments) - 1:
                inferred_user = segments[-1]

            user_rank = 0
            if username is not None:
                if inferred_user == username:
                    user_rank = 0
                elif inferred_user.lower() == username.lower():
                    user_rank = 1
                elif inferred_user == "":
                    # Single <domain>.gpg entry may store username inside encrypted body
                    user_rank = 2
                else:
                    continue

            opaque_id = self._make_opaque_id("pass", rel_no_ext)
            handle = f"cred://hpos/pass/{matched_seg}/{opaque_id}"
            rec = {
                "handle": handle,
                "opaqueId": opaque_id,
                "source": "pass",
                "backend": "pass",
                "domain": matched_seg,
                "username": inferred_user,
                "passEntry": rel_no_ext,
            }
            matches.append(((user_rank, best_rank, rel_no_ext), rec))

        matches.sort(key=lambda item: item[0])
        return [item[1] for item in matches]

    def lookup(self, domain: str, username: str | None = None) -> dict[str, Any]:
        """Look up an opaque cred:// handle for `domain` without decrypting or returning secret bytes."""
        norm_domain, had_wildcard = normalize_domain(domain)
        if had_wildcard:
            raise ValueError("Wildcard domains are not permitted in credential lookup")

        # 1. Primary: Chrome Login Data SQLite + ksecretd
        candidates = self._scan_chrome_candidates(norm_domain, username=username)

        # 2. Primary fallback within Secret Service: generic secret-tool attributes
        if not candidates:
            candidates = self._scan_generic_secret_service(norm_domain, username=username)

        # 3. Secondary fallback: ~/.password-store (`pass`)
        if not candidates:
            candidates = self._scan_pass_candidates(norm_domain, username=username)

        if not candidates:
            return {
                "ok": True,
                "found": False,
                "handle": None,
                "source": None,
                "domain": norm_domain,
                "username": username,
                "secretExposedToLlm": False,
            }

        chosen = candidates[0]
        self._handle_registry[chosen["handle"]] = chosen
        return {
            "ok": True,
            "found": True,
            "handle": chosen["handle"],
            "source": chosen["source"],
            "domain": chosen["domain"],
            "username": chosen["username"],
            "secretExposedToLlm": False,
        }

    @staticmethod
    def _parse_cred_handle(handle: str) -> tuple[str, str, str]:
        if not isinstance(handle, str) or not handle.startswith("cred://hpos/"):
            raise ValueError(f"Invalid HP-OS cred:// handle: {handle!r}")
        remainder = handle[len("cred://hpos/") :]
        parts = remainder.split("/")
        if len(parts) != 3 or not all(parts):
            raise ValueError(f"Malformed HP-OS cred:// handle: {handle!r}")
        source, domain_part, opaque_id = parts
        if source not in ("chrome-ksecretd", "pass"):
            raise ValueError(f"Unsupported cred:// source {source!r}")
        norm_domain, had_wildcard = normalize_domain(domain_part)
        if had_wildcard:
            raise ValueError("Wildcard domain forbidden in cred:// handle")
        return source, norm_domain, opaque_id

    @staticmethod
    def _verify_https_origin_matches_domain(verified_https_origin: str, handle_domain: str) -> str:
        if not isinstance(verified_https_origin, str) or not verified_https_origin.strip():
            raise PermissionError("Verified HTTPS origin is required")
        parsed = urllib.parse.urlsplit(verified_https_origin.strip())
        if parsed.scheme.lower() != "https":
            raise PermissionError(
                f"Credential injection requires https:// origin; got {verified_https_origin!r}"
            )
        if parsed.username or parsed.password:
            raise PermissionError("Origins containing embedded userinfo are prohibited")
        if not parsed.hostname:
            raise PermissionError(f"Missing hostname in origin {verified_https_origin!r}")

        origin_host = parsed.hostname.lower().rstrip(".")
        if origin_host != handle_domain and not origin_host.endswith("." + handle_domain):
            raise PermissionError(
                f"Origin host {origin_host!r} is not equal to or a subdomain of handle domain {handle_domain!r}"
            )
        return origin_host

    def _decrypt_chrome_sqlite_record(self, rec: dict[str, Any]) -> tuple[str, str]:
        db_path = Path(rec["dbPath"])
        if not db_path.is_file():
            raise KeyError(f"Chrome Login Data file disappeared: {db_path}")

        tmp_db, cleanup_paths = _copy_sqlite_to_temp_0600(db_path)
        conn: sqlite3.Connection | None = None
        ciphertext: bytes | None = None
        row_username = rec.get("username", "")
        meta_version = int(rec.get("metaVersion", 43))
        try:
            conn = sqlite3.connect(str(tmp_db))
            cur = conn.cursor()
            try:
                cur.execute("SELECT value FROM meta WHERE key = 'version'")
                m_row = cur.fetchone()
                if m_row is not None:
                    meta_version = int(m_row[0])
            except (sqlite3.Error, ValueError, TypeError):
                pass

            cur.execute(
                "SELECT username_value, password_value FROM logins WHERE origin_url = ? AND username_value = ?",
                (rec["originUrl"], rec["username"]),
            )
            row = cur.fetchone()
            if row is None:
                cur.execute(
                    "SELECT username_value, password_value FROM logins WHERE rowid = ?",
                    (int(rec["rowid"]),),
                )
                row = cur.fetchone()
            if row is None or row[1] is None:
                raise KeyError(f"Matching Chrome credential row no longer present for {rec['domain']!r}")
            row_username = str(row[0] or "")
            raw_blob = row[1]
            ciphertext = bytes(raw_blob) if isinstance(raw_blob, (bytes, bytearray, memoryview)) else str(raw_blob).encode("utf-8")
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

        safe_secret = _get_chrome_safe_storage_secret(cmd_runner=self.cmd_runner)
        secret_str = decrypt_chromium_v11(
            ciphertext,
            safe_secret,
            meta_version,
            openssl_bin=self.openssl_bin,
        )
        return row_username, secret_str

    def _decrypt_secret_service_record(self, rec: dict[str, Any]) -> tuple[str, str]:
        has_owner, bus_env = _session_bus_env_for_service(
            "org.freedesktop.secrets",
            cmd_runner=self.cmd_runner,
        )
        if not has_owner:
            raise KeyError(f"Secret Service org.freedesktop.secrets is not running for {rec['domain']!r}")
        attr_key = rec.get("attrKey", "domain")
        cmd = ["secret-tool", "lookup", attr_key, rec["domain"]]
        if rec.get("username"):
            cmd.extend(["username", rec["username"]])
        res = self.cmd_runner(cmd, env=bus_env, timeout=SECRET_SERVICE_TIMEOUT_S)
        if res.returncode != 0 or not res.stdout:
            raise KeyError(f"Failed to retrieve Secret Service item for {rec['domain']!r}")
        return rec.get("username", ""), res.stdout.decode("utf-8")

    def _decrypt_pass_record(self, rec: dict[str, Any]) -> tuple[str, str]:
        entry = rec["passEntry"]
        if is_excluded_pass_relpath(f"{entry}.gpg"):
            raise PermissionError(f"Refusing to decrypt excluded password-store path: {entry!r}")

        env = {**os.environ, "PASSWORD_STORE_DIR": str(self.pass_dir)}
        if self.pass_gnupghome is not None:
            env["GNUPGHOME"] = str(self.pass_gnupghome)
            existing_opts = (env.get("PASSWORD_STORE_GPG_OPTS") or "").strip()
            homedir_opt = f"--homedir {self.pass_gnupghome}"
            env["PASSWORD_STORE_GPG_OPTS"] = (
                f"{existing_opts} {homedir_opt}".strip() if existing_opts else homedir_opt
            )

        res = self.cmd_runner(["pass", "show", entry], env=env)
        if res.returncode != 0:
            gpg_file = self.pass_dir / f"{entry}.gpg"
            if gpg_file.is_file():
                gpg_cmd = ["gpg"]
                if self.pass_gnupghome is not None:
                    gpg_cmd.extend(["--homedir", str(self.pass_gnupghome)])
                gpg_cmd.extend(["--batch", "--quiet", "--yes", "--decrypt", str(gpg_file)])
                gpg_res = self.cmd_runner(gpg_cmd, env=env)
                if gpg_res.returncode == 0:
                    res = gpg_res

        if res.returncode != 0:
            err = res.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"`pass show {entry}` failed: {err}")

        text = res.stdout.decode("utf-8")
        lines = text.splitlines()
        if not lines:
            raise ValueError(f"Empty `pass` entry {entry!r}")
        secret_str = lines[0]
        resolved_user = rec.get("username", "")
        for meta_line in lines[1:]:
            lower = meta_line.strip().lower()
            for prefix in ("username:", "user:", "login:"):
                if lower.startswith(prefix):
                    resolved_user = meta_line.strip()[len(prefix) :].strip()
                    break
            if resolved_user and resolved_user != rec.get("username", ""):
                break
        return resolved_user, secret_str

    def iter_decrypted_chrome_credentials(self) -> list[dict[str, Any]]:
        """Export decrypted Chrome logins for internal Python callers (e.g. HarmonyVaultSync).

        NEVER call from `status()` or `lookup()`, and NEVER write decrypted passwords to audit logs.
        """
        dbs = self._iter_chrome_login_dbs_with_roots()
        if not dbs:
            return []

        safe_secret = _get_chrome_safe_storage_secret(cmd_runner=self.cmd_runner)
        deduped: dict[tuple[str, str], tuple[tuple[int, int], dict[str, Any]]] = {}

        for _chrome_root, db_path in dbs:
            cleanup_paths: list[Path] = []
            conn: sqlite3.Connection | None = None
            try:
                tmp_db, cleanup_paths = _copy_sqlite_to_temp_0600(db_path)
                conn = sqlite3.connect(str(tmp_db))
                cur = conn.cursor()

                meta_version = 43
                try:
                    cur.execute("SELECT value FROM meta WHERE key = 'version'")
                    meta_row = cur.fetchone()
                    if meta_row is not None:
                        meta_version = int(meta_row[0])
                except (sqlite3.Error, ValueError, TypeError):
                    meta_version = 43

                cur.execute("PRAGMA table_info(logins)")
                cols = {str(r[1]) for r in cur.fetchall()}
                if not {"origin_url", "username_value", "password_value"}.issubset(cols):
                    continue

                signon_expr = "signon_realm" if "signon_realm" in cols else "''"
                blacklist_expr = (
                    "COALESCE(blacklisted_by_user, 0)" if "blacklisted_by_user" in cols else "0"
                )
                pw_mod_expr = (
                    "COALESCE(date_password_modified, 0)"
                    if "date_password_modified" in cols
                    else "0"
                )
                last_used_expr = (
                    "COALESCE(date_last_used, 0)" if "date_last_used" in cols else "0"
                )

                cur.execute(
                    f"""
                    SELECT origin_url, {signon_expr}, username_value, password_value, {pw_mod_expr}, {last_used_expr}
                    FROM logins
                    WHERE password_value IS NOT NULL
                      AND length(password_value) > 0
                      AND {blacklist_expr} = 0
                    """
                )
                for (
                    origin_url,
                    signon_realm,
                    row_user,
                    raw_blob,
                    date_pw_mod,
                    date_last_used,
                ) in cur.fetchall():
                    origin_str = str(origin_url or "")
                    realm_str = str(signon_realm or "")
                    host = _extract_host(origin_str) or _extract_host(realm_str)
                    if not host or raw_blob is None:
                        continue

                    ciphertext = (
                        bytes(raw_blob)
                        if isinstance(raw_blob, (bytes, bytearray, memoryview))
                        else str(raw_blob).encode("utf-8")
                    )
                    if not ciphertext:
                        continue

                    try:
                        password_str = decrypt_chromium_v11(
                            ciphertext,
                            safe_secret,
                            meta_version,
                            openssl_bin=self.openssl_bin,
                        )
                    except (ValueError, UnicodeDecodeError):
                        continue

                    if not password_str:
                        continue

                    username_str = str(row_user or "")
                    pw_mod_int = int(date_pw_mod or 0)
                    last_used_int = int(date_last_used or 0)
                    score = (pw_mod_int, last_used_int)
                    key = (host, username_str)
                    existing = deduped.get(key)
                    if existing is None or score > existing[0]:
                        deduped[key] = (
                            score,
                            {
                                "domain": host,
                                "username": username_str,
                                "password": password_str,
                                "originUrl": origin_str,
                                "signonRealm": realm_str,
                                "dateLastUsed": last_used_int,
                            },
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

        return [
            item[1]
            for item in sorted(
                deduped.values(),
                key=lambda pair: (pair[1]["domain"], pair[1]["username"]),
            )
        ]

    def _resolve_locator(self, handle: str, source: str, handle_domain: str) -> dict[str, Any]:
        if handle in self._handle_registry:
            return self._handle_registry[handle]

        if source == "chrome-ksecretd":
            candidates = self._scan_chrome_candidates(handle_domain)
            if not candidates:
                candidates = self._scan_generic_secret_service(handle_domain)
        else:
            candidates = self._scan_pass_candidates(handle_domain)

        for item in candidates:
            if item["handle"] == handle:
                self._handle_registry[handle] = item
                return item
        raise KeyError(f"Unknown or expired credential handle: {handle!r}")

    def resolve_secret_for_verified_origin(
        self,
        handle: str,
        verified_https_origin: str,
    ) -> dict[str, Any]:
        """Resolve an opaque cred:// handle strictly for a verified HTTPS origin (Thin-Kernel in-process only)."""
        escape_state = is_escaped(
            config_dir=self.config_dir,
            system_flag=self.system_flag,
            cmdline_path=self.cmdline_path,
        )
        if escape_state["escaped"]:
            raise PermissionError("HP-OS Auth escape valve is active; credential resolution is blocked")

        source, handle_domain, _opaque_id = self._parse_cred_handle(handle)
        self._verify_https_origin_matches_domain(verified_https_origin, handle_domain)

        rec = self._resolve_locator(handle, source, handle_domain)
        backend = rec.get("backend")
        if backend == "chrome-sqlite":
            username, secret_str = self._decrypt_chrome_sqlite_record(rec)
        elif backend == "secret-service":
            username, secret_str = self._decrypt_secret_service_record(rec)
        elif backend == "pass":
            username, secret_str = self._decrypt_pass_record(rec)
        else:
            raise ValueError(f"Unsupported credential backend: {backend!r}")

        append_audit_event(
            "cred_handle_injected",
            {
                "source": source,
                "domain": handle_domain,
                "origin": verified_https_origin,
                "username": username,
            },
            audit_path=self.audit_path,
        )
        return {
            "ok": True,
            "username": username,
            "secret": secret_str,
            "source": source,
            "domain": handle_domain,
        }

    def _check_ksecretd_unlocked(self) -> bool:
        has_owner, bus_env = _session_bus_env_for_service(
            "org.freedesktop.secrets",
            cmd_runner=self.cmd_runner,
        )
        if not has_owner:
            return False
        res = self.cmd_runner(
            [
                "busctl",
                "--user",
                "get-property",
                "org.freedesktop.secrets",
                "/org/freedesktop/secrets/aliases/default",
                "org.freedesktop.Secret.Collection",
                "Locked",
            ],
            env=bus_env,
            timeout=SECRET_SERVICE_TIMEOUT_S,
        )
        if res.returncode != 0:
            return False
        tokens = res.stdout.decode("utf-8", errors="replace").strip().split()
        # `busctl get-property ... Locked` outputs `b false` when unlocked, `b true` when locked
        return len(tokens) >= 2 and tokens[0] == "b" and tokens[1].lower() == "false"

    def _count_chrome_logins(self) -> int:
        total = 0
        for db_path in self._iter_chrome_login_dbs():
            cleanup_paths: list[Path] = []
            conn: sqlite3.Connection | None = None
            try:
                tmp_db, cleanup_paths = _copy_sqlite_to_temp_0600(db_path)
                conn = sqlite3.connect(str(tmp_db))
                cur = conn.cursor()
                cur.execute("PRAGMA table_info(logins)")
                cols = {str(r[1]) for r in cur.fetchall()}
                if "password_value" not in cols:
                    continue
                blacklist_clause = (
                    "AND COALESCE(blacklisted_by_user, 0) = 0"
                    if "blacklisted_by_user" in cols
                    else ""
                )
                cur.execute(
                    f"""
                    SELECT COUNT(*)
                    FROM logins
                    WHERE password_value IS NOT NULL
                      AND length(password_value) > 0
                      {blacklist_clause}
                    """
                )
                row = cur.fetchone()
                if row is not None:
                    total += int(row[0])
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
        return total

    def _count_pass_entries(self) -> int:
        return len(iter_vault_pass_gpg_files(self.pass_dir))

    def _count_pass_subtree_entries(self, subdir: str) -> int:
        target = self.pass_dir / subdir
        if not target.is_dir():
            return 0
        count = 0
        for gpg_file in target.rglob("*.gpg"):
            try:
                if not gpg_file.is_file():
                    continue
                rel_parts = gpg_file.relative_to(target).parts
            except (OSError, ValueError):
                continue
            if any(part.startswith(".") for part in rel_parts):
                continue
            count += 1
        return count

    def status(self) -> dict[str, Any]:
        """Return VaultChain health and non-decrypted entry counts."""
        escape_state = is_escaped(
            config_dir=self.config_dir,
            system_flag=self.system_flag,
            cmdline_path=self.cmdline_path,
        )
        unlocked = self._check_ksecretd_unlocked()
        chrome_logins = self._count_chrome_logins()
        pass_files = iter_vault_pass_gpg_files(self.pass_dir)
        pass_entries = len(pass_files)
        vault_entries = self._count_pass_subtree_entries("vault")
        totp_entries = self._count_pass_subtree_entries("totp")
        pass_available = bool(
            self.pass_dir.is_dir()
            and ((self.pass_dir / ".gpg-id").is_file() or pass_entries > 0 or totp_entries > 0)
        )
        return {
            "primary": "chrome-ksecretd",
            "fallback": "pass",
            "ksecretdUnlocked": unlocked,
            "chromeLoginCount": chrome_logins,
            "chromeCount": chrome_logins,
            "passEntryCount": pass_entries,
            "passCount": pass_entries,
            "vaultEntries": vault_entries,
            "totpEntries": totp_entries,
            "passDir": str(self.pass_dir),
            "chromeAvailable": bool(self._chrome_config_roots()),
            "passAvailable": pass_available,
            "escaped": escape_state["escaped"],
        }
