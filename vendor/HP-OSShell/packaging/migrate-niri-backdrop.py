#!/usr/bin/env python3
"""Add the Niri overview backdrop layer-rule to existing HP-OS configs."""
import os
from pathlib import Path
import sys
import tempfile

RULE = '''// Place overview backdrop surfaces inside Niri's workspace overview backdrop
// so they never stack above awww-daemon on the desktop Background layer.
layer-rule {
    match namespace="quickshell:iiBackdrop"
    match namespace="quickshell:wBackdrop"
    place-within-backdrop true
    opacity 1.0
}
'''

ANCHORS = (
    '// Native compositor effects require Niri 26.04+. Xray uses wallpaper only.\n',
    'layer-rule {\n    match namespace="^(hpos|quickshell:iris-',
    'spawn-at-startup "hp-os" "run"\n',
)


def atomic_write(path: Path, data: str, mode: int) -> None:
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def migrate(path: Path) -> bool:
    if not path.exists():
        return False
    text = path.read_text()
    if 'place-within-backdrop' in text or 'quickshell:iiBackdrop' in text:
        return False
    anchor = next((candidate for candidate in ANCHORS if candidate in text), None)
    if anchor is None:
        return False
    mode = path.stat().st_mode & 0o777
    backup = path.with_name(path.name + '.before-backdrop-layer')
    if not backup.exists():
        atomic_write(backup, text, mode)
    updated = text.replace(anchor, RULE + anchor, 1)
    atomic_write(path, updated, mode)
    return True


if __name__ == '__main__':
    migrate(Path(sys.argv[1]))
