"""HP-OS · GMT-OS Passkeys & Vault Desktop Control Center (`hp-os-auth-center`)."""

from __future__ import annotations

__version__ = "1.0.0"

__all__ = [
    "__version__",
    "HposAuthGuiServer",
    "create_server",
    "main",
]


def __getattr__(name: str):
    if name in ("HposAuthGuiServer", "create_server"):
        from . import server

        return getattr(server, name)
    if name == "main":
        from . import launcher

        return launcher.main
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
