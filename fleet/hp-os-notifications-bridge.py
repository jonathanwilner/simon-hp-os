#!/usr/bin/env python3
"""Proxy org.freedesktop.Notifications from the systemd user bus to HP-OS Quickshell's private bus.

Chrome, Teams, BlueBubbles, and OST on HP-OS fleet hosts connect to the systemd
user bus (/run/user/$UID/bus) so org.freedesktop.secrets (gnome-keyring-daemon)
responds immediately without 25s timeouts. Meanwhile, HP-OS runs Quickshell on
an isolated private D-Bus session where Quickshell owns org.freedesktop.Notifications.

This daemon claims org.freedesktop.Notifications on the user bus inside HP-OS
sessions and forwards all method calls (including raw GVariant image-data hints)
and signals (ActionInvoked, NotificationClosed, NotificationReplied,
ActivationToken) between the user bus and the active Quickshell private bus,
reconnecting automatically across hp-os-runtime-refresh restarts and exiting
cleanly when the HP-OS session ends.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import signal
import sys


BUS_NAME = "org.freedesktop.Notifications"
OBJECT_PATH = "/org/freedesktop/Notifications"
INTERFACE_NAME = "org.freedesktop.Notifications"

INTROSPECTION_XML = """
<node>
  <interface name="org.freedesktop.Notifications">
    <method name="GetCapabilities">
      <arg direction="out" name="capabilities" type="as"/>
    </method>
    <method name="Notify">
      <arg direction="in" name="appName" type="s"/>
      <arg direction="in" name="replacesId" type="u"/>
      <arg direction="in" name="appIcon" type="s"/>
      <arg direction="in" name="summary" type="s"/>
      <arg direction="in" name="body" type="s"/>
      <arg direction="in" name="actions" type="as"/>
      <arg direction="in" name="hints" type="a{sv}"/>
      <arg direction="in" name="expireTimeout" type="i"/>
      <arg direction="out" name="id" type="u"/>
    </method>
    <method name="CloseNotification">
      <arg direction="in" name="id" type="u"/>
    </method>
    <method name="GetServerInformation">
      <arg direction="out" name="name" type="s"/>
      <arg direction="out" name="vendor" type="s"/>
      <arg direction="out" name="version" type="s"/>
      <arg direction="out" name="specVersion" type="s"/>
    </method>
    <signal name="NotificationClosed">
      <arg name="id" type="u"/>
      <arg name="reason" type="u"/>
    </signal>
    <signal name="ActionInvoked">
      <arg name="id" type="u"/>
      <arg name="actionKey" type="s"/>
    </signal>
    <signal name="NotificationReplied">
      <arg name="id" type="u"/>
      <arg name="replyText" type="s"/>
    </signal>
    <signal name="ActivationToken">
      <arg name="id" type="u"/>
      <arg name="activationToken" type="s"/>
    </signal>
  </interface>
</node>
"""


def default_user_bus_address() -> str:
    env_addr = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "").strip()
    if env_addr:
        return env_addr
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return f"unix:path={runtime_dir}/bus"


def default_runtime_bus_file() -> Path:
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(runtime_dir) / "hp-os-private-bus.address"


def has_active_hpos_session(proc_root: Path = Path("/proc")) -> bool:
    """Return True when the current user owns a live HP-OS session process."""
    if not proc_root.is_dir():
        return False
    uid = os.getuid()
    self_pid = os.getpid()
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == self_pid:
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
            cmdline_raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if not cmdline_raw:
            continue
        args = [part.decode("utf-8", errors="replace") for part in cmdline_raw.split(b"\x00") if part]
        if not args:
            continue
        joined = " ".join(args)
        exe_name = Path(args[0]).name
        if "/share/quickshell/inir" in joined and exe_name in {
            "qs",
            "quickshell",
            ".quickshell-wrapped",
            ".qs-wrapped",
        }:
            try:
                env_raw = (entry / "environ").read_bytes()
            except OSError:
                env_raw = b""
            if b"INIR_SAFE_PREVIEW=1" in env_raw.split(b"\x00"):
                continue
            return True
        if "session-supervisor.py" in joined and "/hp-os/" in joined:
            return True
        if exe_name in {"niri", ".niri-wrapped"} and "/hp-os/niri/config.kdl" in joined:
            return True
    return False


def discover_quickshell_bus_address(
    user_bus_addr: str,
    target_addr_file: Path | None = None,
    proc_root: Path = Path("/proc"),
) -> str | None:
    """Locate the live HP-OS Quickshell private DBUS_SESSION_BUS_ADDRESS."""
    if target_addr_file is not None:
        try:
            addr = target_addr_file.read_text(encoding="utf-8").strip()
            return addr if (addr and addr != user_bus_addr) else None
        except OSError:
            return None

    uid = os.getuid()
    candidates: list[tuple[int, str]] = []
    if proc_root.is_dir():
        for entry in proc_root.iterdir():
            name = entry.name
            if not name.isdigit():
                continue
            pid = int(name)
            try:
                st = entry.stat()
                if st.st_uid != uid:
                    continue
                cmdline_raw = (entry / "cmdline").read_bytes()
            except OSError:
                continue
            if not cmdline_raw:
                continue
            args = [part.decode("utf-8", errors="replace") for part in cmdline_raw.split(b"\x00") if part]
            if not args:
                continue
            joined = " ".join(args)
            if "/share/quickshell/inir" not in joined:
                continue
            exe_name = Path(args[0]).name
            if exe_name not in {"qs", "quickshell", ".quickshell-wrapped", ".qs-wrapped"} and "quickshell" not in joined:
                continue
            try:
                env_raw = (entry / "environ").read_bytes()
            except OSError:
                continue
            env_items = env_raw.split(b"\x00")
            if b"INIR_SAFE_PREVIEW=1" in env_items:
                continue
            bus_addr = None
            for item in env_items:
                if item.startswith(b"DBUS_SESSION_BUS_ADDRESS="):
                    bus_addr = item.split(b"=", 1)[1].decode("utf-8", errors="replace").strip()
                    break
            if bus_addr and bus_addr != user_bus_addr:
                candidates.append((pid, bus_addr))

    if candidates:
        # Prefer the newest Quickshell PID during overlapping restarts.
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]

    runtime_file = default_runtime_bus_file()
    if runtime_file.is_file() and has_active_hpos_session(proc_root):
        try:
            addr = runtime_file.read_text(encoding="utf-8").strip()
            if addr and addr != user_bus_addr:
                return addr
        except OSError:
            pass
    return None


def run_bridge(
    user_bus_addr: str,
    explicit_target_addr: str | None,
    target_addr_file: Path | None,
) -> int:
    import gi

    gi.require_version("Gio", "2.0")
    gi.require_version("GLib", "2.0")
    from gi.repository import Gio, GLib

    class NotificationsBridge:
        def __init__(self, loop: GLib.MainLoop) -> None:
            self.loop = loop
            self.user_bus_addr = user_bus_addr
            self.explicit_target_addr = explicit_target_addr
            self.target_addr_file = target_addr_file

            self.user_conn: Gio.DBusConnection | None = None
            self.reg_id: int = 0
            self.owner_id: int = 0

            self.target_addr: str | None = None
            self.target_conn: Gio.DBusConnection | None = None
            self.target_signal_sub_id: int = 0
            self.fallback_next_id: int = 900000

            node_info = Gio.DBusNodeInfo.new_for_xml(INTROSPECTION_XML)
            self.iface_info = node_info.lookup_interface(INTERFACE_NAME)
            if self.iface_info is None:
                raise RuntimeError(f"Failed to parse {INTERFACE_NAME} introspection XML")

        def start(self) -> None:
            self.user_conn = Gio.DBusConnection.new_for_address_sync(
                self.user_bus_addr,
                Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
                None,
            )
            self.user_conn.connect("closed", self._on_user_bus_closed)
            self.reg_id = self.user_conn.register_object(
                OBJECT_PATH,
                self.iface_info,
                self._on_method_call,
                None,
                None,
            )
            self._ensure_target_connection()
            self.owner_id = Gio.bus_own_name_on_connection(
                self.user_conn,
                BUS_NAME,
                Gio.BusNameOwnerFlags.ALLOW_REPLACEMENT | Gio.BusNameOwnerFlags.REPLACE,
                self._on_name_acquired,
                self._on_name_lost,
            )
            GLib.timeout_add_seconds(2, self._periodic_reconcile)

        def stop(self) -> None:
            self._reset_target()
            if self.owner_id:
                Gio.bus_unown_name(self.owner_id)
                self.owner_id = 0
            if self.user_conn is not None and self.reg_id:
                try:
                    self.user_conn.unregister_object(self.reg_id)
                except Exception:
                    pass
                self.reg_id = 0
            if self.loop.is_running():
                self.loop.quit()

        def _on_user_bus_closed(
            self,
            _conn: Gio.DBusConnection,
            _remote_peer_vanished: bool,
            _error: GLib.Error | None,
        ) -> None:
            if self.loop.is_running():
                self.loop.quit()

        def _on_name_acquired(self, _conn: Gio.DBusConnection, name: str) -> None:
            print(f"hp-os-notifications-bridge: acquired {name} on {self.user_bus_addr}", flush=True)

        def _on_name_lost(self, _conn: Gio.DBusConnection | None, name: str) -> None:
            print(f"hp-os-notifications-bridge: lost {name}; exiting cleanly", flush=True)
            if self.loop.is_running():
                self.loop.quit()

        def _resolve_desired_target_addr(self) -> str | None:
            if self.explicit_target_addr:
                return self.explicit_target_addr
            return discover_quickshell_bus_address(self.user_bus_addr, self.target_addr_file)

        def _reset_target(self) -> None:
            conn = self.target_conn
            sub_id = self.target_signal_sub_id
            self.target_conn = None
            self.target_addr = None
            self.target_signal_sub_id = 0
            if conn is not None:
                if sub_id:
                    try:
                        conn.signal_unsubscribe(sub_id)
                    except Exception:
                        pass
                if not conn.is_closed():
                    try:
                        conn.close_sync(None)
                    except Exception:
                        pass

        def _ensure_target_connection(self) -> Gio.DBusConnection | None:
            desired = self._resolve_desired_target_addr()
            if not desired:
                if self.target_conn is not None:
                    self._reset_target()
                return None

            if (
                self.target_conn is not None
                and not self.target_conn.is_closed()
                and self.target_addr == desired
            ):
                return self.target_conn

            self._reset_target()
            try:
                conn = Gio.DBusConnection.new_for_address_sync(
                    desired,
                    Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                    | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
                    None,
                )
            except GLib.Error as err:
                print(
                    f"hp-os-notifications-bridge: failed connecting to target {desired}: {err.message}",
                    file=sys.stderr,
                    flush=True,
                )
                return None

            conn.connect("closed", self._on_target_bus_closed)
            sub_id = conn.signal_subscribe(
                None,
                INTERFACE_NAME,
                None,
                OBJECT_PATH,
                None,
                Gio.DBusSignalFlags.NONE,
                self._on_target_signal,
            )
            self.target_conn = conn
            self.target_addr = desired
            self.target_signal_sub_id = sub_id
            print(f"hp-os-notifications-bridge: attached to HP-OS bus {desired}", flush=True)
            return conn

        def _on_target_bus_closed(
            self,
            conn: Gio.DBusConnection,
            _remote_peer_vanished: bool,
            _error: GLib.Error | None,
        ) -> None:
            if conn is self.target_conn:
                self._reset_target()

        def _periodic_reconcile(self) -> bool:
            if (
                not self.explicit_target_addr
                and self.target_addr_file is None
                and not has_active_hpos_session()
            ):
                print("hp-os-notifications-bridge: HP-OS session ended; exiting cleanly", flush=True)
                self.stop()
                return False
            self._ensure_target_connection()
            return True

        def _on_target_signal(
            self,
            _conn: Gio.DBusConnection,
            _sender_name: str | None,
            _object_path: str,
            _interface_name: str,
            signal_name: str,
            parameters: GLib.Variant,
        ) -> None:
            if self.user_conn is None or self.user_conn.is_closed():
                return
            if signal_name not in {
                "NotificationClosed",
                "ActionInvoked",
                "NotificationReplied",
                "ActivationToken",
            }:
                return
            try:
                self.user_conn.emit_signal(
                    None,
                    OBJECT_PATH,
                    INTERFACE_NAME,
                    signal_name,
                    parameters,
                )
            except GLib.Error as err:
                print(
                    f"hp-os-notifications-bridge: failed forwarding signal {signal_name}: {err.message}",
                    file=sys.stderr,
                    flush=True,
                )

        def _fallback_reply(self, method_name: str) -> GLib.Variant | None:
            if method_name == "GetServerInformation":
                return GLib.Variant("(ssss)", ("hp-os-notifications-bridge", "hp-os", "1.0", "1.2"))
            if method_name == "GetCapabilities":
                return GLib.Variant("(as)", (["actions", "body", "persistence"],))
            if method_name == "Notify":
                self.fallback_next_id += 1
                return GLib.Variant("(u)", (self.fallback_next_id,))
            if method_name == "CloseNotification":
                return GLib.Variant("()", ())
            return None

        def _forward_call(
            self,
            method_name: str,
            parameters: GLib.Variant,
            invocation: Gio.DBusMethodInvocation,
            attempts_left: int,
        ) -> None:
            conn = self._ensure_target_connection()
            if conn is None:
                if attempts_left > 0:
                    GLib.timeout_add(
                        250,
                        self._retry_forward,
                        method_name,
                        parameters,
                        invocation,
                        attempts_left - 1,
                    )
                    return
                fallback = self._fallback_reply(method_name)
                if fallback is not None:
                    invocation.return_value(fallback)
                else:
                    invocation.return_dbus_error(
                        "org.freedesktop.DBus.Error.UnknownMethod",
                        f"Unsupported method {method_name}",
                    )
                return

            def on_done(source: Gio.DBusConnection, res: Gio.AsyncResult) -> None:
                try:
                    reply = source.call_finish(res)
                    invocation.return_value(reply)
                except GLib.Error as err:
                    if source is self.target_conn:
                        self._reset_target()
                    if attempts_left > 0:
                        GLib.timeout_add(
                            200,
                            self._retry_forward,
                            method_name,
                            parameters,
                            invocation,
                            attempts_left - 1,
                        )
                        return
                    fallback = self._fallback_reply(method_name)
                    if fallback is not None:
                        print(
                            f"hp-os-notifications-bridge: target {method_name} failed ({err.message}); using fallback",
                            file=sys.stderr,
                            flush=True,
                        )
                        invocation.return_value(fallback)
                    else:
                        invocation.return_gerror(err)

            conn.call(
                BUS_NAME,
                OBJECT_PATH,
                INTERFACE_NAME,
                method_name,
                parameters,
                None,
                Gio.DBusCallFlags.NONE,
                5000,
                None,
                on_done,
            )

        def _retry_forward(
            self,
            method_name: str,
            parameters: GLib.Variant,
            invocation: Gio.DBusMethodInvocation,
            attempts_left: int,
        ) -> bool:
            self._forward_call(method_name, parameters, invocation, attempts_left)
            return False

        def _on_method_call(
            self,
            _conn: Gio.DBusConnection,
            _sender: str,
            _object_path: str,
            _interface_name: str,
            method_name: str,
            parameters: GLib.Variant,
            invocation: Gio.DBusMethodInvocation,
        ) -> None:
            self._forward_call(method_name, parameters, invocation, attempts_left=2)

    loop = GLib.MainLoop()
    bridge = NotificationsBridge(loop=loop)

    def handle_sig(_signum: int, _frame: object) -> None:
        GLib.idle_add(bridge.stop)

    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)

    bridge.start()
    loop.run()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--user-bus-address",
        default=default_user_bus_address(),
        help="D-Bus address where org.freedesktop.Notifications will be owned",
    )
    parser.add_argument(
        "--target-bus-address",
        default=None,
        help="Explicit target private D-Bus address (defaults to live HP-OS Quickshell discovery)",
    )
    parser.add_argument(
        "--target-bus-address-file",
        default=None,
        help="Optional file containing the target private D-Bus address (re-read on reconnect)",
    )
    parser.add_argument(
        "--check-active-session",
        action="store_true",
        help="Exit 0 when an HP-OS session is active for this user, else 1",
    )
    args = parser.parse_args()

    if args.check_active_session:
        return 0 if has_active_hpos_session() else 1

    return run_bridge(
        user_bus_addr=args.user_bus_address,
        explicit_target_addr=args.target_bus_address,
        target_addr_file=Path(args.target_bus_address_file) if args.target_bus_address_file else None,
    )


if __name__ == "__main__":
    sys.exit(main())
