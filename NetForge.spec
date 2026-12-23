# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for NetForge - single-file Windows executable."""

import os

from PyInstaller.utils.hooks import collect_submodules

block_cipher = None
root = os.path.abspath('.')


def _data_files():
    """The data/ folder for the bundle, without data/snapshots.

    Snapshots are ZIPs of this machine's own settings (which can hold
    passwords), so they must never ship inside a build.
    """
    data = os.path.join(root, 'data')
    out = []
    for folder, dirs, files in os.walk(data):
        rel = os.path.relpath(folder, data)
        if rel == '.':
            dirs[:] = [d for d in dirs if d.lower() != 'snapshots']
        dest = 'data' if rel == '.' else os.path.join('data', rel)
        out.extend((os.path.join(folder, f), dest) for f in sorted(files))
    return out


a = Analysis(
    ['NetForge.py'],
    pathex=[root],
    binaries=[],
    datas=[
        *_data_files(),
        (os.path.join(root, 'NetForge.ico'), '.'),
    ],
    hiddenimports=collect_submodules('netforge'),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['unittest', 'pydoc', 'doctest'],
    noarchive=False,
    cipher=block_cipher,
)

pyz = PYZ(a.pure, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='NetForge',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    console=False,
    icon='NetForge.ico',
)
