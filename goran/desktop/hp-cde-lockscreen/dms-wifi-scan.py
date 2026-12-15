#!/usr/bin/env python3
"""Remove DMS's periodic Wi-Fi scans; keep discovery on demand."""
from pathlib import Path
import re
import sys

TIMER_RE = re.compile(
    r"^    Timer \{\n"
    r"        interval: (?:10000|Timing\.poll)\n"
    r"        repeat: true\n"
    r"        running: root\.autoScan && root\.networkAvailable && root\.wifiEnabled(?: && !root\.wifiConnected)?\n"
    r"        onTriggered: root\.scanWifi\(\)\n"
    r"    \}\n",
    re.MULTILINE,
)


def replace_once_str(text, old, new, path):
    if new in text:
        return text
    if text.count(old) != 1:
        raise ValueError(f"Unsupported DMS scan anchor in {path}")
    return text.replace(old, new, 1)


def patch(shell):
    service = shell / "Services/DMSNetworkService.qml"
    text = service.read_text()
    marker = "    // FLEET_DMS_WIFI_ON_DEMAND: NetworkManager owns background discovery.\n"
    if marker not in text:
        updated, count = TIMER_RE.subn(marker, text)
        if count == 1:
            text = updated
        elif "onTriggered: root.scanWifi()" not in text:
            # DMS 1.5 has no QML scan timer. Preserve that revision unchanged.
            print("DMS has no periodic QML Wi-Fi scan timer; no change needed")
            return
        else:
            raise ValueError("Unsupported DMS Wi-Fi scan timer revision")
    pending = [(service, text)]
    for name, root in (
        ("Modules/ControlCenter/Details/NetworkDetail.qml", "root"),
        ("Modules/Settings/NetworkWifiTab.qml", "networkWifiTab"),
    ):
        target = shell / name
        addition = (
            f"    id: {root}\n"
            "    // Discover once when the Wi-Fi list is opened, even if cached.\n"
            "    onVisibleChanged: {\n"
            "        if (visible && NetworkService.wifiEnabled)\n"
            "            NetworkService.scanWifi();\n"
            "    }\n"
        )
        pending.append((target, replace_once_str(target.read_text(), f"    id: {root}\n", addition, target)))
    for path, content in pending:
        if path.read_text() != content:
            path.write_text(content)


if __name__ == "__main__":
    patch(Path(sys.argv[1]))
