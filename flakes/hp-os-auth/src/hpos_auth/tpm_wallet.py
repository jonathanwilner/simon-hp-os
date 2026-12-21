"""TPM 2.0 Owner Hierarchy (ESYS_TR_RH_OWNER, Zero-PCR-7) KDE Wallet sealer and D-Bus auto-unlocker."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import time
from typing import Any, Callable, Protocol

from .allowlist import (
    append_audit_event,
    default_audit_path,
    default_config_dir,
    default_state_dir,
)
from .escape import DEFAULT_CMDLINE_PATH, DEFAULT_SYSTEM_FLAG, is_escaped
from .vault import SECRET_SERVICE_TIMEOUT_S, _candidate_session_bus_envs, _session_bus_env_for_service


KDEWALLET_SALT_LEN = 56
KDEWALLET_HASH_LEN = 56
KDEWALLET_PBKDF2_ITERS = 50_000
TPM_HIERARCHY = "ESYS_TR_RH_OWNER"
DEFAULT_TPM_DEVICE = "/dev/tpmrm0"

SEAL_PUB_FILENAME = "kdewallet.tpm2.pub"
SEAL_PRIV_FILENAME = "kdewallet.tpm2.priv"
SEAL_META_FILENAME = "kdewallet.tpm2.meta.json"
GNOME_SEAL_PUB_FILENAME = "gnome-keyring.tpm2.pub"
GNOME_SEAL_PRIV_FILENAME = "gnome-keyring.tpm2.priv"
MAX_GNOME_SECRET_LEN = 128


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _forbid_pcr7(bind_pcr7: bool) -> None:
    if bind_pcr7:
        raise ValueError(
            "PCR 7 binding is prohibited in HP-OS Auth; seal strictly under TPM 2.0 "
            "ESYS_TR_RH_OWNER (-C o) with zero PCR policy so kernel/firmware updates never brick unlock."
        )


def default_kwallet_salt_path() -> Path:
    """Return the KDE Wallet PAM salt path (~/.local/share/kwalletd/kdewallet.salt)."""
    override = os.environ.get("HPOS_KWALLET_SALT_PATH")
    if override:
        return Path(override).expanduser()
    xdg_data = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data).expanduser() if xdg_data else (Path.home() / ".local" / "share")
    return base / "kwalletd" / "kdewallet.salt"


def _atomic_write_bytes_0600(target: Path, data: bytes) -> None:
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
            handle.write(data)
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


def ensure_kdewallet_salt(salt_path: Path | None = None) -> bytes:
    """Read the 56-byte KDE Wallet salt file, creating 56 random bytes (0600) if absent."""
    target = Path(salt_path).expanduser() if salt_path is not None else default_kwallet_salt_path()
    if target.is_file():
        existing = target.read_bytes()
        if len(existing) == KDEWALLET_SALT_LEN:
            return existing
    fresh_salt = secrets.token_bytes(KDEWALLET_SALT_LEN)
    _atomic_write_bytes_0600(target, fresh_salt)
    return fresh_salt


def derive_kdewallet_hash(password: str, salt: bytes) -> bytes:
    """Derive the exact 56-byte PBKDF2-HMAC-SHA512 hash expected by pam_kwallet / org.kde.KWallet.pamOpen."""
    if not isinstance(password, str):
        raise ValueError("Wallet password must be a string")
    if not isinstance(salt, (bytes, bytearray)) or len(salt) != KDEWALLET_SALT_LEN:
        raise ValueError(f"KDE Wallet salt must be {KDEWALLET_SALT_LEN} bytes; got {len(salt) if isinstance(salt, (bytes, bytearray)) else type(salt)}")
    return hashlib.pbkdf2_hmac(
        "sha512",
        password.encode("utf-8"),
        bytes(salt),
        KDEWALLET_PBKDF2_ITERS,
        dklen=KDEWALLET_HASH_LEN,
    )


def _default_cmd_runner(
    cmd: list[str],
    *,
    input_bytes: bytes | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 15.0,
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


def _write_seal_metadata(state_dir: Path, tpm_device: str, sealed_len: int) -> dict[str, Any]:
    meta = {
        "version": 1,
        "hierarchy": TPM_HIERARCHY,
        "bindPcr7": False,
        "tpmDevice": tpm_device,
        "sealedBytes": sealed_len,
        "createdAt": _utc_now_iso(),
    }
    meta_bytes = (json.dumps(meta, indent=2, sort_keys=False) + "\n").encode("utf-8")
    _atomic_write_bytes_0600(state_dir / SEAL_META_FILENAME, meta_bytes)
    return meta


class TpmBackend(Protocol):
    """Protocol for TPM 2.0 Owner-Hierarchy 56-byte blob sealing and unsealing."""

    tpm_device: str

    def seal(self, data_56b: bytes, state_dir: Path, *, bind_pcr7: bool = False) -> dict[str, Any]:
        ...

    def unseal(self, state_dir: Path) -> bytes:
        ...


class Tpm2ToolsBackend:
    """Hardware `/dev/tpmrm0` backend using `tpm2-tools` under Owner Hierarchy (`-C o`, zero PCRs)."""

    def __init__(
        self,
        tpm_device: str = DEFAULT_TPM_DEVICE,
        cmd_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
    ) -> None:
        self.tpm_device = str(tpm_device)
        self.cmd_runner = cmd_runner if cmd_runner is not None else _default_cmd_runner

    def _tcti_env(self) -> dict[str, str]:
        return {**os.environ, "TPM2TOOLS_TCTI": f"device:{self.tpm_device}"}

    def seal(
        self,
        data_56b: bytes,
        state_dir: Path,
        *,
        bind_pcr7: bool = False,
    ) -> dict[str, Any]:
        _forbid_pcr7(bind_pcr7)
        if not isinstance(data_56b, (bytes, bytearray)) or len(data_56b) != KDEWALLET_HASH_LEN:
            raise ValueError(f"Expected {KDEWALLET_HASH_LEN} bytes to seal; got {len(data_56b)}")

        target_dir = Path(state_dir)
        target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        env = self._tcti_env()

        tmp_dir = Path(tempfile.mkdtemp(prefix=".hpos-tpm2-seal-"))
        os.chmod(tmp_dir, 0o700)
        primary_created = False
        try:
            primary_ctx = tmp_dir / "primary.ctx"
            seal_pub = tmp_dir / "seal.pub"
            seal_priv = tmp_dir / "seal.priv"

            res_primary = self.cmd_runner(
                [
                    "tpm2_createprimary",
                    "-C",
                    "o",
                    "-g",
                    "sha256",
                    "-G",
                    "ecc",
                    "-c",
                    str(primary_ctx),
                ],
                env=env,
            )
            if res_primary.returncode != 0:
                err = res_primary.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"tpm2_createprimary failed: {err}")
            primary_created = True

            # Pass 56-byte hash strictly over stdin (`-i -`), never CLI args or world-readable files.
            res_create = self.cmd_runner(
                [
                    "tpm2_create",
                    "-C",
                    str(primary_ctx),
                    "-g",
                    "sha256",
                    "-u",
                    str(seal_pub),
                    "-r",
                    str(seal_priv),
                    "-i",
                    "-",
                ],
                input_bytes=bytes(data_56b),
                env=env,
            )
            if res_create.returncode != 0:
                err = res_create.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"tpm2_create failed: {err}")

            pub_bytes = seal_pub.read_bytes()
            priv_bytes = seal_priv.read_bytes()

            # Stage atomically inside target_dir (0600) so cross-filesystem /tmp -> /home never hits EXDEV.
            _atomic_write_bytes_0600(target_dir / SEAL_PUB_FILENAME, pub_bytes)
            _atomic_write_bytes_0600(target_dir / SEAL_PRIV_FILENAME, priv_bytes)
            return _write_seal_metadata(target_dir, self.tpm_device, len(data_56b))
        finally:
            if primary_created:
                self.cmd_runner(["tpm2_flushcontext", "-t"], env=env)
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def unseal(self, state_dir: Path) -> bytes:
        target_dir = Path(state_dir)
        pub_path = target_dir / SEAL_PUB_FILENAME
        priv_path = target_dir / SEAL_PRIV_FILENAME
        if not (pub_path.is_file() and priv_path.is_file()):
            raise FileNotFoundError("TPM wallet seal artifacts are not present")

        env = self._tcti_env()
        tmp_dir = Path(tempfile.mkdtemp(prefix=".hpos-tpm2-unseal-"))
        os.chmod(tmp_dir, 0o700)
        primary_created = False
        try:
            primary_ctx = tmp_dir / "primary.ctx"
            item_ctx = tmp_dir / "item.ctx"

            res_primary = self.cmd_runner(
                [
                    "tpm2_createprimary",
                    "-C",
                    "o",
                    "-g",
                    "sha256",
                    "-G",
                    "ecc",
                    "-c",
                    str(primary_ctx),
                ],
                env=env,
            )
            if res_primary.returncode != 0:
                err = res_primary.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"tpm2_createprimary failed: {err}")
            primary_created = True

            res_load = self.cmd_runner(
                [
                    "tpm2_load",
                    "-C",
                    str(primary_ctx),
                    "-u",
                    str(pub_path),
                    "-r",
                    str(priv_path),
                    "-c",
                    str(item_ctx),
                ],
                env=env,
            )
            if res_load.returncode != 0:
                err = res_load.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"tpm2_load failed: {err}")

            res_unseal = self.cmd_runner(
                [
                    "tpm2_unseal",
                    "-c",
                    str(item_ctx),
                ],
                env=env,
            )
            if res_unseal.returncode != 0:
                err = res_unseal.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"tpm2_unseal failed: {err}")

            unsealed = res_unseal.stdout
            if len(unsealed) != KDEWALLET_HASH_LEN:
                raise RuntimeError(
                    f"Unexpected unsealed KDE Wallet hash length: {len(unsealed)} (expected {KDEWALLET_HASH_LEN})"
                )
            return unsealed
        finally:
            if primary_created:
                self.cmd_runner(["tpm2_flushcontext", "-t"], env=env)
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def seal_secret(
        self,
        secret_bytes: bytes,
        state_dir: Path,
        *,
        pub_filename: str = GNOME_SEAL_PUB_FILENAME,
        priv_filename: str = GNOME_SEAL_PRIV_FILENAME,
        bind_pcr7: bool = False,
    ) -> None:
        _forbid_pcr7(bind_pcr7)
        if not isinstance(secret_bytes, (bytes, bytearray)) or not (1 <= len(secret_bytes) <= MAX_GNOME_SECRET_LEN):
            raise ValueError(f"Expected 1..{MAX_GNOME_SECRET_LEN} bytes to seal; got {len(secret_bytes)}")

        target_dir = Path(state_dir)
        target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        env = self._tcti_env()

        tmp_dir = Path(tempfile.mkdtemp(prefix=".hpos-tpm2-gseal-"))
        os.chmod(tmp_dir, 0o700)
        primary_created = False
        try:
            primary_ctx = tmp_dir / "primary.ctx"
            seal_pub = tmp_dir / "seal.pub"
            seal_priv = tmp_dir / "seal.priv"

            res_primary = self.cmd_runner(
                ["tpm2_createprimary", "-C", "o", "-g", "sha256", "-G", "ecc", "-c", str(primary_ctx)],
                env=env,
            )
            if res_primary.returncode != 0:
                err = res_primary.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"tpm2_createprimary failed: {err}")
            primary_created = True

            res_create = self.cmd_runner(
                ["tpm2_create", "-C", str(primary_ctx), "-g", "sha256", "-u", str(seal_pub), "-r", str(seal_priv), "-i", "-"],
                input_bytes=bytes(secret_bytes),
                env=env,
            )
            if res_create.returncode != 0:
                err = res_create.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"tpm2_create failed: {err}")

            _atomic_write_bytes_0600(target_dir / pub_filename, seal_pub.read_bytes())
            _atomic_write_bytes_0600(target_dir / priv_filename, seal_priv.read_bytes())
        finally:
            if primary_created:
                self.cmd_runner(["tpm2_flushcontext", "-t"], env=env)
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def unseal_secret(
        self,
        state_dir: Path,
        *,
        pub_filename: str = GNOME_SEAL_PUB_FILENAME,
        priv_filename: str = GNOME_SEAL_PRIV_FILENAME,
    ) -> bytes:
        target_dir = Path(state_dir)
        pub_path = target_dir / pub_filename
        priv_path = target_dir / priv_filename
        if not (pub_path.is_file() and priv_path.is_file()):
            raise FileNotFoundError("TPM gnome-keyring seal artifacts are not present")

        env = self._tcti_env()
        tmp_dir = Path(tempfile.mkdtemp(prefix=".hpos-tpm2-gunseal-"))
        os.chmod(tmp_dir, 0o700)
        primary_created = False
        try:
            primary_ctx = tmp_dir / "primary.ctx"
            item_ctx = tmp_dir / "item.ctx"

            res_primary = self.cmd_runner(
                ["tpm2_createprimary", "-C", "o", "-g", "sha256", "-G", "ecc", "-c", str(primary_ctx)],
                env=env,
            )
            if res_primary.returncode != 0:
                err = res_primary.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"tpm2_createprimary failed: {err}")
            primary_created = True

            res_load = self.cmd_runner(
                ["tpm2_load", "-C", str(primary_ctx), "-u", str(pub_path), "-r", str(priv_path), "-c", str(item_ctx)],
                env=env,
            )
            if res_load.returncode != 0:
                err = res_load.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"tpm2_load failed: {err}")

            res_unseal = self.cmd_runner(["tpm2_unseal", "-c", str(item_ctx)], env=env)
            if res_unseal.returncode != 0:
                err = res_unseal.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"tpm2_unseal failed: {err}")

            unsealed = res_unseal.stdout
            if not (1 <= len(unsealed) <= MAX_GNOME_SECRET_LEN):
                raise RuntimeError(f"Unexpected unsealed secret length: {len(unsealed)}")
            return unsealed
        finally:
            if primary_created:
                self.cmd_runner(["tpm2_flushcontext", "-t"], env=env)
            shutil.rmtree(tmp_dir, ignore_errors=True)


class InMemoryMockTpmBackend:
    """Deterministic unit-test TPM 2.0 Owner-Hierarchy backend persisting 0600 pub/priv blobs."""

    def __init__(
        self,
        owner_seed: bytes | None = None,
        tpm_device: str = "mock:/dev/tpmrm0",
    ) -> None:
        self.tpm_device = tpm_device
        self._owner_key = (
            hashlib.sha256(owner_seed).digest()
            if owner_seed is not None
            else secrets.token_bytes(32)
        )

    def _keystream(self, nonce: bytes, length: int) -> bytes:
        out = bytearray()
        counter = 0
        while len(out) < length:
            block = hmac.new(
                self._owner_key,
                nonce + counter.to_bytes(4, "big"),
                hashlib.sha256,
            ).digest()
            out.extend(block)
            counter += 1
        return bytes(out[:length])

    def seal(
        self,
        data_56b: bytes,
        state_dir: Path,
        *,
        bind_pcr7: bool = False,
    ) -> dict[str, Any]:
        _forbid_pcr7(bind_pcr7)
        if not isinstance(data_56b, (bytes, bytearray)) or len(data_56b) != KDEWALLET_HASH_LEN:
            raise ValueError(f"Expected {KDEWALLET_HASH_LEN} bytes to seal")

        target_dir = Path(state_dir)
        target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        nonce = secrets.token_bytes(16)
        stream = self._keystream(nonce, len(data_56b))
        cipher = bytes(a ^ b for a, b in zip(bytes(data_56b), stream))
        tag = hmac.new(self._owner_key, b"ESYS_TR_RH_OWNER|" + nonce + cipher, hashlib.sha256).digest()

        pub_blob = b"MOCK_TPM2B_PUBLIC_OWNER_V1:" + nonce
        priv_blob = tag + cipher
        _atomic_write_bytes_0600(target_dir / SEAL_PUB_FILENAME, pub_blob)
        _atomic_write_bytes_0600(target_dir / SEAL_PRIV_FILENAME, priv_blob)
        return _write_seal_metadata(target_dir, self.tpm_device, len(data_56b))

    def unseal(self, state_dir: Path) -> bytes:
        target_dir = Path(state_dir)
        pub_path = target_dir / SEAL_PUB_FILENAME
        priv_path = target_dir / SEAL_PRIV_FILENAME
        if not (pub_path.is_file() and priv_path.is_file()):
            raise FileNotFoundError("TPM wallet seal artifacts are not present")

        pub_blob = pub_path.read_bytes()
        priv_blob = priv_path.read_bytes()
        prefix = b"MOCK_TPM2B_PUBLIC_OWNER_V1:"
        if not pub_blob.startswith(prefix) or len(pub_blob) != len(prefix) + 16:
            raise RuntimeError("Corrupt mock TPM2B_PUBLIC blob")
        if len(priv_blob) != 32 + KDEWALLET_HASH_LEN:
            raise RuntimeError("Corrupt mock TPM2B_PRIVATE blob")

        nonce = pub_blob[len(prefix) :]
        tag = priv_blob[:32]
        cipher = priv_blob[32:]
        expected_tag = hmac.new(
            self._owner_key,
            b"ESYS_TR_RH_OWNER|" + nonce + cipher,
            hashlib.sha256,
        ).digest()
        if not hmac.compare_digest(tag, expected_tag):
            raise RuntimeError("TPM Owner Hierarchy authentication tag mismatch")

        stream = self._keystream(nonce, len(cipher))
        return bytes(a ^ b for a, b in zip(cipher, stream))

    def seal_secret(
        self,
        secret_bytes: bytes,
        state_dir: Path,
        *,
        pub_filename: str = GNOME_SEAL_PUB_FILENAME,
        priv_filename: str = GNOME_SEAL_PRIV_FILENAME,
        bind_pcr7: bool = False,
    ) -> None:
        _forbid_pcr7(bind_pcr7)
        if not isinstance(secret_bytes, (bytes, bytearray)) or not (1 <= len(secret_bytes) <= MAX_GNOME_SECRET_LEN):
            raise ValueError(f"Expected 1..{MAX_GNOME_SECRET_LEN} bytes to seal")
        target_dir = Path(state_dir)
        target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        nonce = secrets.token_bytes(16)
        stream = self._keystream(nonce, len(secret_bytes))
        cipher = bytes(a ^ b for a, b in zip(bytes(secret_bytes), stream))
        tag = hmac.new(self._owner_key, b"ESYS_TR_RH_OWNER_VAR|" + nonce + cipher, hashlib.sha256).digest()
        _atomic_write_bytes_0600(target_dir / pub_filename, b"MOCK_TPM2B_PUBLIC_OWNER_VAR1:" + nonce)
        _atomic_write_bytes_0600(target_dir / priv_filename, tag + cipher)

    def unseal_secret(
        self,
        state_dir: Path,
        *,
        pub_filename: str = GNOME_SEAL_PUB_FILENAME,
        priv_filename: str = GNOME_SEAL_PRIV_FILENAME,
    ) -> bytes:
        target_dir = Path(state_dir)
        pub_path = target_dir / pub_filename
        priv_path = target_dir / priv_filename
        if not (pub_path.is_file() and priv_path.is_file()):
            raise FileNotFoundError("TPM gnome-keyring seal artifacts are not present")
        pub_blob = pub_path.read_bytes()
        priv_blob = priv_path.read_bytes()
        prefix = b"MOCK_TPM2B_PUBLIC_OWNER_VAR1:"
        if not pub_blob.startswith(prefix) or len(pub_blob) != len(prefix) + 16:
            raise RuntimeError("Corrupt mock TPM2B_PUBLIC var blob")
        if len(priv_blob) <= 32 or len(priv_blob) > 32 + MAX_GNOME_SECRET_LEN:
            raise RuntimeError("Corrupt mock TPM2B_PRIVATE var blob")
        nonce = pub_blob[len(prefix) :]
        tag = priv_blob[:32]
        cipher = priv_blob[32:]
        expected_tag = hmac.new(self._owner_key, b"ESYS_TR_RH_OWNER_VAR|" + nonce + cipher, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected_tag):
            raise RuntimeError("TPM Owner Hierarchy authentication tag mismatch")
        stream = self._keystream(nonce, len(cipher))
        return bytes(a ^ b for a, b in zip(cipher, stream))


class TpmWalletManager:
    """Manages KDE Wallet (`ksecretd` / `kwalletd6`) TPM 2.0 Owner sealing and silent login auto-open."""

    def __init__(
        self,
        *,
        state_dir: Path | None = None,
        config_dir: Path | None = None,
        salt_path: Path | None = None,
        audit_path: Path | None = None,
        backend: TpmBackend | None = None,
        tpm_device: str = DEFAULT_TPM_DEVICE,
        bind_pcr7: bool = False,
        system_flag: Path = DEFAULT_SYSTEM_FLAG,
        cmdline_path: Path = DEFAULT_CMDLINE_PATH,
        cmd_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        poll_attempts: int = 15,
        poll_interval_s: float = 0.1,
    ) -> None:
        _forbid_pcr7(bind_pcr7)
        self.state_dir = Path(state_dir).expanduser() if state_dir is not None else default_state_dir()
        self.config_dir = Path(config_dir).expanduser() if config_dir is not None else default_config_dir()
        self.salt_path = Path(salt_path).expanduser() if salt_path is not None else default_kwallet_salt_path()
        self.audit_path = Path(audit_path).expanduser() if audit_path is not None else default_audit_path()
        self.cmd_runner = cmd_runner if cmd_runner is not None else _default_cmd_runner
        self.backend: TpmBackend = (
            backend
            if backend is not None
            else Tpm2ToolsBackend(tpm_device=tpm_device, cmd_runner=self.cmd_runner)
        )
        self.system_flag = Path(system_flag)
        self.cmdline_path = Path(cmdline_path)
        self.sleep_fn = sleep_fn
        self.poll_attempts = max(1, int(poll_attempts))
        self.poll_interval_s = float(poll_interval_s)

    @property
    def pub_path(self) -> Path:
        return self.state_dir / SEAL_PUB_FILENAME

    @property
    def priv_path(self) -> Path:
        return self.state_dir / SEAL_PRIV_FILENAME

    @property
    def meta_path(self) -> Path:
        return self.state_dir / SEAL_META_FILENAME

    @property
    def gnome_pub_path(self) -> Path:
        return self.state_dir / GNOME_SEAL_PUB_FILENAME

    @property
    def gnome_priv_path(self) -> Path:
        return self.state_dir / GNOME_SEAL_PRIV_FILENAME

    def is_enrolled(self) -> bool:
        """Return True when sealed TPM public and private artifacts exist."""
        return self.pub_path.is_file() and self.priv_path.is_file()

    def is_gnome_keyring_enrolled(self) -> bool:
        """Return True when sealed TPM gnome-keyring unlock blobs exist."""
        return self.gnome_pub_path.is_file() and self.gnome_priv_path.is_file()

    def seal_wallet(self, password: str, *, bind_pcr7: bool = False) -> dict[str, Any]:
        """Derive the 56-byte KDE Wallet hash (plus gnome-keyring secret when <=128B) and seal into TPM 2.0 Owner Hierarchy (No PCR 7)."""
        _forbid_pcr7(bind_pcr7)
        if not password:
            raise ValueError("Wallet password cannot be empty")

        salt = ensure_kdewallet_salt(self.salt_path)
        hash_56b = derive_kdewallet_hash(password, salt)
        meta = self.backend.seal(hash_56b, self.state_dir, bind_pcr7=False)
        pw_bytes = password.encode("utf-8")
        gnome_sealed = False
        if hasattr(self.backend, "seal_secret") and 1 <= len(pw_bytes) <= MAX_GNOME_SECRET_LEN:
            self.backend.seal_secret(pw_bytes, self.state_dir, bind_pcr7=False)
            gnome_sealed = True
        append_audit_event(
            "tpm_wallet_sealed",
            {
                "hierarchy": TPM_HIERARCHY,
                "bindPcr7": False,
                "tpmDevice": meta.get("tpmDevice", self.backend.tpm_device),
                "sealedBytes": KDEWALLET_HASH_LEN,
            },
            audit_path=self.audit_path,
        )
        return {
            "ok": True,
            "enrolled": True,
            "sealed": True,
            "hierarchy": TPM_HIERARCHY,
            "bindPcr7": False,
            "pcrBinding": "none (No PCR 7)",
            "tpmDevice": meta.get("tpmDevice", self.backend.tpm_device),
            "sealedBytes": KDEWALLET_HASH_LEN,
            "sealedAt": meta.get("createdAt"),
            "pubPath": str(self.pub_path),
            "privPath": str(self.priv_path),
            "gnomeKeyringSealed": gnome_sealed,
        }

    def seal_wallet_password(self, password: str, *, bind_pcr7: bool = False) -> dict[str, Any]:
        """Alias for `seal_wallet` used by the HP-OS Auth GUI control plane."""
        return self.seal_wallet(password, bind_pcr7=bind_pcr7)

    def clear_wallet_seal(self) -> dict[str, Any]:
        """Delete the sealed TPM wallet artifacts without touching user passwords in ksecretd."""
        removed: list[str] = []
        for path in (self.pub_path, self.priv_path, self.meta_path, self.gnome_pub_path, self.gnome_priv_path):
            if path.exists():
                path.unlink(missing_ok=True)
                removed.append(str(path))
        append_audit_event(
            "tpm_wallet_seal_cleared",
            {"removedFiles": removed},
            audit_path=self.audit_path,
        )
        return {
            "ok": True,
            "cleared": True,
            "hadSeal": bool(removed),
            "enrolled": False,
            "removedFiles": removed,
        }

    def clear_seal(self) -> dict[str, Any]:
        """Alias for `clear_wallet_seal` used by the HP-OS Auth GUI control plane."""
        return self.clear_wallet_seal()

    def _detect_keyring_backend(self) -> str:
        for kde_svc in ("org.kde.ksecretd", "org.kde.kwalletd6"):
            if _session_bus_env_for_service(kde_svc, cmd_runner=self.cmd_runner)[0]:
                return "ksecretd"
        if _session_bus_env_for_service("org.gnome.keyring", cmd_runner=self.cmd_runner)[0]:
            return "gnome-keyring"
        return "ksecretd"

    def _is_collection_unlocked(self) -> bool:
        has_owner, bus_env = _session_bus_env_for_service(
            "org.freedesktop.secrets",
            cmd_runner=self.cmd_runner,
        )
        if not has_owner:
            return False
        for obj_path in (
            "/org/freedesktop/secrets/collection/kdewallet",
            "/org/freedesktop/secrets/collection/login",
            "/org/freedesktop/secrets/aliases/default",
        ):
            res = self.cmd_runner(
                [
                    "busctl",
                    "--user",
                    "get-property",
                    "org.freedesktop.secrets",
                    obj_path,
                    "org.freedesktop.Secret.Collection",
                    "Locked",
                ],
                env=bus_env,
                timeout=SECRET_SERVICE_TIMEOUT_S,
            )
            if res.returncode != 0:
                continue
            tokens = res.stdout.decode("utf-8", errors="replace").strip().split()
            if len(tokens) >= 2 and tokens[0] == "b":
                return tokens[1].lower() == "false"
        return False

    def _unlock_gnome_keyring_dbus(self, secret_bytes: bytes, bus_env: dict[str, str] | None) -> bool:
        """Unlock gnome-keyring login collection in-place over a single D-Bus connection without restarting the daemon."""
        target_addr = (bus_env or {}).get("DBUS_SESSION_BUS_ADDRESS") or os.environ.get("DBUS_SESSION_BUS_ADDRESS")
        try:
            import dbus  # type: ignore[import-not-found]

            conn = (
                dbus.bus.BusConnection(target_addr)
                if target_addr
                else dbus.SessionBus(private=True)
            )
            try:
                svc_obj = conn.get_object("org.freedesktop.secrets", "/org/freedesktop/secrets")
                svc_iface = dbus.Interface(svc_obj, "org.freedesktop.Secret.Service")
                _out, sess_path = svc_iface.OpenSession("plain", dbus.String("", variant_level=1))
                try:
                    internal_iface = dbus.Interface(
                        svc_obj,
                        "org.gnome.keyring.InternalUnsupportedGuiltRiddenInterface",
                    )
                    secret_struct = dbus.Struct(
                        (
                            dbus.ObjectPath(str(sess_path)),
                            dbus.Array([], signature="y"),
                            dbus.Array([dbus.Byte(b) for b in secret_bytes], signature="y"),
                            dbus.String("text/plain"),
                        ),
                        signature="oayays",
                    )
                    internal_iface.UnlockWithMasterPassword(
                        dbus.ObjectPath("/org/freedesktop/secrets/collection/login"),
                        secret_struct,
                    )
                finally:
                    try:
                        sess_obj = conn.get_object("org.freedesktop.secrets", str(sess_path))
                        dbus.Interface(sess_obj, "org.freedesktop.Secret.Session").Close()
                    except Exception:
                        pass
                return True
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
        except Exception:
            pass

        # Fallback: Ubuntu system /usr/bin/python3 with gi.repository.Gio over stdin pipe (zero argv/file secrets)
        sys_py = "/usr/bin/python3"
        if Path(sys_py).is_file():
            helper = (
                "import os, sys\n"
                "pw = sys.stdin.buffer.read()\n"
                "from gi.repository import Gio, GLib\n"
                "bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)\n"
                "_, sp = bus.call_sync('org.freedesktop.secrets','/org/freedesktop/secrets',"
                "'org.freedesktop.Secret.Service','OpenSession',"
                "GLib.Variant('(sv)',('plain',GLib.Variant('s',''))),GLib.VariantType('(vo)'),"
                "Gio.DBusCallFlags.NONE,5000,None).unpack()\n"
                "try:\n"
                "  bus.call_sync('org.freedesktop.secrets','/org/freedesktop/secrets',"
                "'org.gnome.keyring.InternalUnsupportedGuiltRiddenInterface','UnlockWithMasterPassword',"
                "GLib.Variant('(o(oayays))',('/org/freedesktop/secrets/collection/login',(sp,[],list(pw),'text/plain'))),"
                "None,Gio.DBusCallFlags.NONE,5000,None)\n"
                "finally:\n"
                "  bus.call_sync('org.freedesktop.secrets',sp,'org.freedesktop.Secret.Session','Close',None,None,Gio.DBusCallFlags.NONE,5000,None)\n"
            )
            res = self.cmd_runner([sys_py, "-c", helper], input_bytes=secret_bytes, env=bus_env, timeout=SECRET_SERVICE_TIMEOUT_S)
            return res.returncode == 0
        return False

    def unlock_wallet(self) -> dict[str, Any]:
        """Unseal and auto-open ksecretd/kwalletd6 (`pamOpen`) or gnome-keyring (`UnlockWithMasterPassword`)."""
        escape_state = is_escaped(
            config_dir=self.config_dir,
            system_flag=self.system_flag,
            cmdline_path=self.cmdline_path,
        )
        if escape_state["escaped"]:
            return {
                "ok": True,
                "unlocked": False,
                "skipped": "escape_valve_active",
            }

        keyring_backend = self._detect_keyring_backend()
        if keyring_backend == "gnome-keyring":
            if self._is_collection_unlocked():
                return {
                    "ok": True,
                    "unlocked": True,
                    "ksecretdOpen": True,
                    "keyringBackend": "gnome-keyring",
                    "skipped": "already_unlocked_by_pam",
                    "hierarchy": TPM_HIERARCHY,
                    "bindPcr7": False,
                }
            if not self.is_gnome_keyring_enrolled() or not hasattr(self.backend, "unseal_secret"):
                return {
                    "ok": True,
                    "unlocked": False,
                    "skipped": "not_enrolled",
                }
            _has_svc, svc_env = _session_bus_env_for_service("org.gnome.keyring", cmd_runner=self.cmd_runner)
            secret_buf = bytearray(self.backend.unseal_secret(self.state_dir))
            try:
                self._unlock_gnome_keyring_dbus(bytes(secret_buf), svc_env)
            finally:
                for idx in range(len(secret_buf)):
                    secret_buf[idx] = 0
            gnome_open = False
            for attempt in range(self.poll_attempts):
                if self._is_collection_unlocked():
                    gnome_open = True
                    break
                if attempt + 1 < self.poll_attempts and self.poll_interval_s > 0:
                    self.sleep_fn(self.poll_interval_s)
            append_audit_event(
                "tpm_wallet_unlocked",
                {
                    "unlocked": gnome_open,
                    "ksecretdOpen": gnome_open,
                    "keyringBackend": "gnome-keyring",
                    "hierarchy": TPM_HIERARCHY,
                    "bindPcr7": False,
                },
                audit_path=self.audit_path,
            )
            return {
                "ok": True,
                "unlocked": gnome_open,
                "ksecretdOpen": gnome_open,
                "keyringBackend": "gnome-keyring",
                "hierarchy": TPM_HIERARCHY,
                "bindPcr7": False,
            }

        if not self.is_enrolled():
            return {
                "ok": True,
                "unlocked": False,
                "skipped": "not_enrolled",
            }

        hash_56b = self.backend.unseal(self.state_dir)
        if len(hash_56b) != KDEWALLET_HASH_LEN:
            raise RuntimeError(f"Expected {KDEWALLET_HASH_LEN} unsealed bytes; got {len(hash_56b)}")

        byte_args = [str(KDEWALLET_HASH_LEN), *[str(b) for b in hash_56b]]

        # CRITICAL: org.kde.KWallet.pamOpen carries D-Bus flag `no-reply`; `--expect-reply=false`
        # prevents busctl from stalling 25s waiting for a reply that ksecretd never sends.
        default_bus_env = (
            _candidate_session_bus_envs()[-1]
            if getattr(self.cmd_runner, "_hpos_builtin_runner", False)
            else None
        )
        for service, obj_path in (
            ("org.kde.ksecretd", "/ksecretd"),
            ("org.kde.kwalletd6", "/modules/kwalletd6"),
        ):
            has_svc, svc_env = _session_bus_env_for_service(
                service,
                cmd_runner=self.cmd_runner,
            )
            target_env = svc_env if has_svc and svc_env is not None else default_bus_env
            self.cmd_runner(
                [
                    "busctl",
                    "--user",
                    "call",
                    "--expect-reply=false",
                    service,
                    obj_path,
                    "org.kde.KWallet",
                    "pamOpen",
                    "sayi",
                    "kdewallet",
                    *byte_args,
                    "0",
                ],
                env=target_env,
                timeout=SECRET_SERVICE_TIMEOUT_S,
            )

        ksecretd_open = False
        for attempt in range(self.poll_attempts):
            if self._is_collection_unlocked():
                ksecretd_open = True
                break
            if attempt + 1 < self.poll_attempts and self.poll_interval_s > 0:
                self.sleep_fn(self.poll_interval_s)

        append_audit_event(
            "tpm_wallet_unlocked",
            {
                "unlocked": ksecretd_open,
                "ksecretdOpen": ksecretd_open,
                "hierarchy": TPM_HIERARCHY,
                "bindPcr7": False,
            },
            audit_path=self.audit_path,
        )
        return {
            "ok": True,
            "unlocked": ksecretd_open,
            "ksecretdOpen": ksecretd_open,
            "hierarchy": TPM_HIERARCHY,
            "bindPcr7": False,
        }

    def status(self) -> dict[str, Any]:
        """Return TPM wallet enrollment metadata and live ksecretd lock state."""
        meta: dict[str, Any] | None = None
        if self.meta_path.is_file():
            try:
                parsed = json.loads(self.meta_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    meta = parsed
            except (OSError, json.JSONDecodeError):
                meta = None

        tpm_dev = self.backend.tpm_device
        tpm_present = tpm_dev.startswith("mock:") or Path(tpm_dev).exists()
        enrolled = self.is_enrolled()
        wallet_open = self._is_collection_unlocked()
        keyring_backend = self._detect_keyring_backend()
        ksecretd_active = (
            wallet_open
            or keyring_backend == "gnome-keyring"
            or shutil.which("ksecretd") is not None
            or shutil.which("kwalletd6") is not None
        )
        escape_state = is_escaped(
            config_dir=self.config_dir,
            system_flag=self.system_flag,
            cmdline_path=self.cmdline_path,
        )
        return {
            "enrolled": enrolled,
            "sealed": enrolled,
            "tpmDevice": tpm_dev,
            "tpmDevicePresent": tpm_present,
            "tpmAvailable": tpm_present,
            "hierarchy": TPM_HIERARCHY,
            "bindPcr7": False,
            "pcrBinding": "none (No PCR 7)",
            "keyringBackend": keyring_backend,
            "ksecretdOpen": wallet_open,
            "walletOpen": wallet_open,
            "ksecretdActive": ksecretd_active,
            "saltPresent": self.salt_path.is_file(),
            "sealedAt": meta.get("createdAt") if meta else None,
            "escaped": escape_state["escaped"],
            "meta": meta,
        }
