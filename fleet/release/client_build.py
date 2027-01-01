#!/usr/bin/env python3
"""Build a client activation only after checking its complete GPU dependency graph.

Public installer/updater clients need no private builder credentials. Generic
closures build locally. NVIDIA-dependent closures are currently allowed only on
Goran. Evaluation cannot build through import-from-derivation, and builds cannot
be delegated through a machine's pre-existing remote builder configuration.
"""
import argparse
import json
from pathlib import Path
import platform
import re
import socket
import subprocess
import sys

import build_router

NO_IFD = ['--option', 'allow-import-from-derivation', 'false']


def is_local_arm64_nvidia_host(machine=None, pci_root=Path('/sys/bus/pci/devices')):
    """Return True on physical ARM64 hosts with an attached NVIDIA PCI device (0x10de)."""
    arch = platform.machine() if machine is None else machine
    if arch != 'aarch64' or not pci_root.is_dir():
        return False
    try:
        entries = list(pci_root.iterdir())
    except OSError:
        return False
    for dev in entries:
        try:
            if (dev / 'vendor').read_text().strip().lower() == '0x10de':
                return True
        except OSError:
            continue
    return False


def authorize(graph, derivation, hostname, local_arm64_nvidia=None):
    marked = build_router.classify(graph, [derivation])
    if local_arm64_nvidia is None:
        local_arm64_nvidia = is_local_arm64_nvidia_host()
    if marked[derivation] and hostname.split('.')[0] != 'goran' and not local_arm64_nvidia:
        raise ValueError(
            'This activation depends on NVIDIA/CUDA packages. '
            'NVIDIA builds require an ARM64 NVIDIA N1X host (Goran-only fleet lane); no build was started.'
        )
    return marked[derivation]


def build(installable, out_link):
    if not installable or '#' not in installable or installable.endswith('.drvPath'):
        raise ValueError('Pass a flake activation package installable, not a derivation attribute')
    derivation = subprocess.check_output(
        ['nix', 'eval', '--raw', '--no-update-lock-file', *NO_IFD,
         installable + '.drvPath'], text=True).strip()
    if not re.fullmatch(r'/nix/store/[a-z0-9]{32}-[^/\n]+\.drv', derivation):
        raise ValueError('Evaluation did not return a valid derivation path')
    graph = build_router.normalize_graph(json.loads(subprocess.check_output(
        ['nix', 'derivation', 'show', '--recursive', *NO_IFD, derivation], text=True)))
    authorize(graph, derivation, socket.gethostname())
    # Build the exact inspected derivation, avoiding a second flake evaluation
    # and keeping a change between evaluation and build from bypassing the gate.
    subprocess.run(['nix', 'build', '--no-update-lock-file', *NO_IFD,
                    '--option', 'builders', '', '--out-link', out_link,
                    derivation + '^*'], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('installable')
    parser.add_argument('--out-link', required=True)
    args = parser.parse_args()
    try:
        build(args.installable, args.out_link)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f'fleet-client-build: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
