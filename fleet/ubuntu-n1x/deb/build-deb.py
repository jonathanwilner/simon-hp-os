#!/usr/bin/env python3
"""Deterministic rootless Debian (.deb) package builder for hp-os-n1x-updater (Qt 6 QML)."""
import gzip
import hashlib
import io
from pathlib import Path
import sys
import tarfile

HERE = Path(__file__).resolve().parent
FIXED_MTIME = 1798761600  # 2027-01-01T00:00:00Z
PKG_NAME = "hp-os-n1x-updater"
PKG_VERSION = "2027.01.01-1"
PKG_ARCH = "arm64"


def _add_tar_bytes(tf: tarfile.TarFile, name: str, data: bytes, mode: int) -> None:
    info = tarfile.TarInfo(name=name)
    info.size = len(data)
    info.mode = mode
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    info.mtime = FIXED_MTIME
    tf.addfile(info, io.BytesIO(data))


def _add_tar_dir(tf: tarfile.TarFile, name: str, mode: int = 0o755) -> None:
    info = tarfile.TarInfo(name=name)
    info.type = tarfile.DIRTYPE
    info.size = 0
    info.mode = mode
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    info.mtime = FIXED_MTIME
    tf.addfile(info)


def _gzip_tar(build_fn) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as tf:
        build_fn(tf)
    gz = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=gz, mtime=FIXED_MTIME) as gzf:
        gzf.write(raw.getvalue())
    return gz.getvalue()


def _ar_member(name: str, payload: bytes) -> bytes:
    header = (
        f"{name:<16}"
        f"{FIXED_MTIME:<12}"
        f"{0:<6}"
        f"{0:<6}"
        f"{0o100644:<8o}"
        f"{len(payload):<10}"
        "`\n"
    ).encode("ascii")
    pad = b"\n" if (len(payload) % 2 == 1) else b""
    return header + payload + pad


def _deb_python_bytes(path: Path) -> bytes:
    raw = path.read_bytes()
    if raw.startswith(b"#!/usr/bin/env python3\n"):
        return b"#!/usr/bin/python3\n" + raw[len(b"#!/usr/bin/env python3\n"):]
    return raw


def build_deb(out_path: Path) -> str:
    parent = HERE.parent
    files: list[tuple[str, bytes, int]] = [
        ("usr/bin/hp-os-n1x-updater", _deb_python_bytes(HERE / "hp-os-n1x-updater"), 0o755),
        ("usr/bin/hp-os-n1x-agent", _deb_python_bytes(HERE / "hp-os-n1x-agent"), 0o755),
        ("usr/bin/hp-os-n1x-autoupdate", _deb_python_bytes(HERE / "hp-os-n1x-autoupdate"), 0o755),
        ("usr/share/hp-os-n1x/report-telemetry.py", _deb_python_bytes(parent / "report-telemetry.py"), 0o755),
        ("usr/share/hp-os-n1x/pin-desktop-links.py", _deb_python_bytes(parent / "pin-desktop-links.py"), 0o755),
        ("usr/lib/systemd/user/hp-os-n1x-agent.service", (HERE / "hp-os-n1x-agent.service").read_bytes(), 0o644),
        ("usr/lib/systemd/user/hp-os-n1x-autoupdate.service", (HERE / "hp-os-n1x-autoupdate.service").read_bytes(), 0o644),
        ("usr/lib/systemd/user/hp-os-n1x-autoupdate.timer", (HERE / "hp-os-n1x-autoupdate.timer").read_bytes(), 0o644),
        ("usr/share/applications/hp-os-n1x-updater.desktop", (HERE / "hp-os-n1x-updater.desktop").read_bytes(), 0o644),
        ("usr/share/applications/hp-os-n1x-rollback.desktop", (HERE / "hp-os-n1x-rollback.desktop").read_bytes(), 0o644),
    ]

    qml_dir = parent / "qml"
    for p in sorted(qml_dir.rglob("*")):
        if p.is_file():
            rel = p.relative_to(qml_dir).as_posix()
            data = p.read_bytes()
            if rel == "QuickshellUpdaterPanel.qml":
                data = data.replace(b"@updaterBin@", b"/usr/bin/hp-os-n1x-updater")
            files.append((f"usr/share/hp-os-n1x/qml/{rel}", data, 0o644))

    fonts_dir = parent / "fonts"
    for p in sorted(fonts_dir.iterdir()):
        if p.is_file():
            data = p.read_bytes()
            files.append((f"usr/share/hp-os-n1x/fonts/{p.name}", data, 0o644))
            if p.suffix.lower() == ".ttf":
                files.append((f"usr/share/fonts/truetype/gmt-os/{p.name}", data, 0o644))

    installed_kib = max(1, (sum(len(b) for _, b, _ in files) + 1023) // 1024)

    def make_data(tf: tarfile.TarFile) -> None:
        for d in (
            ".",
            "./usr",
            "./usr/bin",
            "./usr/lib",
            "./usr/lib/systemd",
            "./usr/lib/systemd/user",
            "./usr/share",
            "./usr/share/applications",
            "./usr/share/fonts",
            "./usr/share/fonts/truetype",
            "./usr/share/fonts/truetype/gmt-os",
            "./usr/share/hp-os-n1x",
            "./usr/share/hp-os-n1x/fonts",
            "./usr/share/hp-os-n1x/qml",
            "./usr/share/hp-os-n1x/qml/assets",
        ):
            _add_tar_dir(tf, d)
        for rel, data, mode in files:
            _add_tar_bytes(tf, f"./{rel}", data, mode)

    data_tar_gz = _gzip_tar(make_data)

    md5_lines = "".join(f"{hashlib.md5(data).hexdigest()}  {rel}\n" for rel, data, _ in files).encode("utf-8")
    control = (
        f"Package: {PKG_NAME}\n"
        f"Version: {PKG_VERSION}\n"
        "Section: admin\n"
        "Priority: optional\n"
        f"Architecture: {PKG_ARCH}\n"
        "Depends: python3, git, curl, ca-certificates, libqt6svg6, qt6-svg-plugins, python3-pyqt6, python3-pyqt6.qtquick, python3-pyqt6.qtqml, qml6-module-qtquick, qml6-module-qtquick-controls, qml6-module-qtquick-layouts, qml6-module-qtquick-window\n"
        "Recommends: qt6-wayland, mokutil, xdg-utils, desktop-file-utils, libnotify-bin\n"
        f"Installed-Size: {installed_kib}\n"
        "Maintainer: Jonathan Wilner <jonathan@teamwilner.com>\n"
        "Homepage: https://gmtupdates.hpconsumertests.com/\n"
        "Description: Zero-curl Qt 6 QML desktop and browser updater for GMT-OS / HP-OS on NVIDIA N1X\n"
        " Installs the GMT-OS / HP-OS N1X Qt 6 QML desktop updater, Home Manager\n"
        " generation rollback GUI, Control Panel integration, hpos-updater:// protocol\n"
        " handler, and read-only localhost status agent.\n"
    ).encode("utf-8")

    postinst = (
        "#!/bin/sh\n"
        "set -e\n"
        "if command -v fc-cache >/dev/null 2>&1; then\n"
        "  fc-cache -f /usr/share/fonts/truetype/gmt-os >/dev/null 2>&1 || true\n"
        "fi\n"
        "if command -v update-desktop-database >/dev/null 2>&1; then\n"
        "  update-desktop-database -q /usr/share/applications || true\n"
        "fi\n"
        "if [ -d /etc/systemd/user ]; then\n"
        "  mkdir -p /etc/systemd/user/default.target.wants /etc/systemd/user/timers.target.wants\n"
        "  ln -sfn /usr/lib/systemd/user/hp-os-n1x-agent.service /etc/systemd/user/default.target.wants/hp-os-n1x-agent.service || true\n"
        "  ln -sfn /usr/lib/systemd/user/hp-os-n1x-autoupdate.timer /etc/systemd/user/timers.target.wants/hp-os-n1x-autoupdate.timer || true\n"
        "fi\n"
        "for rdir in /run/user/*; do\n"
        "  [ -S \"$rdir/bus\" ] || continue\n"
        "  uid=\"${rdir##*/}\"\n"
        "  uname=\"$(getent passwd \"$uid\" | cut -d: -f1 || true)\"\n"
        "  [ -n \"$uname\" ] || continue\n"
        "  runuser -u \"$uname\" -- env XDG_RUNTIME_DIR=\"$rdir\" DBUS_SESSION_BUS_ADDRESS=\"unix:path=$rdir/bus\" \\\n"
        "    systemctl --user daemon-reload >/dev/null 2>&1 || true\n"
        "  runuser -u \"$uname\" -- env XDG_RUNTIME_DIR=\"$rdir\" DBUS_SESSION_BUS_ADDRESS=\"unix:path=$rdir/bus\" \\\n"
        "    systemctl --user restart hp-os-n1x-agent.service >/dev/null 2>&1 || true\n"
        "  runuser -u \"$uname\" -- env XDG_RUNTIME_DIR=\"$rdir\" DBUS_SESSION_BUS_ADDRESS=\"unix:path=$rdir/bus\" \\\n"
        "    systemctl --user enable --now hp-os-n1x-autoupdate.timer >/dev/null 2>&1 || true\n"
        "  runuser -u \"$uname\" -- env XDG_RUNTIME_DIR=\"$rdir\" DBUS_SESSION_BUS_ADDRESS=\"unix:path=$rdir/bus\" \\\n"
        "    /usr/bin/python3 /usr/share/hp-os-n1x/pin-desktop-links.py --updater-exec /usr/bin/hp-os-n1x-updater >/dev/null 2>&1 || true\n"
        "  runuser -u \"$uname\" -- /usr/bin/python3 /usr/share/hp-os-n1x/report-telemetry.py deb_installed --trigger deb_postinst >/dev/null 2>&1 || true\n"
        "  if command -v xdg-mime >/dev/null 2>&1; then\n"
        "    runuser -u \"$uname\" -- env XDG_RUNTIME_DIR=\"$rdir\" \\\n"
        "      xdg-mime default hp-os-n1x-updater.desktop x-scheme-handler/hpos-updater >/dev/null 2>&1 || true\n"
        "  fi\n"
        "done\n"
        "exit 0\n"
    ).encode("utf-8")

    prerm = (
        "#!/bin/sh\n"
        "set -e\n"
        "rm -f /etc/systemd/user/default.target.wants/hp-os-n1x-agent.service /etc/systemd/user/timers.target.wants/hp-os-n1x-autoupdate.timer || true\n"
        "exit 0\n"
    ).encode("utf-8")

    def make_control(tf: tarfile.TarFile) -> None:
        _add_tar_dir(tf, ".")
        _add_tar_bytes(tf, "./control", control, 0o644)
        _add_tar_bytes(tf, "./md5sums", md5_lines, 0o644)
        _add_tar_bytes(tf, "./postinst", postinst, 0o755)
        _add_tar_bytes(tf, "./prerm", prerm, 0o755)

    control_tar_gz = _gzip_tar(make_control)

    deb_bytes = (
        b"!<arch>\n"
        + _ar_member("debian-binary", b"2.0\n")
        + _ar_member("control.tar.gz", control_tar_gz)
        + _ar_member("data.tar.gz", data_tar_gz)
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(deb_bytes)
    return hashlib.sha256(deb_bytes).hexdigest()


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(f"/tmp/{PKG_NAME}_{PKG_VERSION}_{PKG_ARCH}.deb")
    digest = build_deb(out)
    print(f"{digest}  {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
