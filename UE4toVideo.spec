# -*- mode: python ; coding: utf-8 -*-
import glob


a = Analysis(
    ['app/desktop_tk.py'],
    pathex=['app', 'scripts', 'src/core'],
    binaries=[],
    datas=[('config/camera_presets.json', 'config'), ('assets/icon.ico', 'assets'), ('assets/utv.jpeg', 'assets')]
          + [(p, 'assets') for p in glob.glob('assets/*.gif')]
          + [(p, 'assets') for p in glob.glob('assets/notice_box*.png')],
    hiddenimports=['uuid', 'logging', 'argparse', 're', 'struct', 'select', 'socket', 'threading', 'runpy', 'traceback', 'subprocess', 'json', 'time', 'mimetypes', 'webbrowser', 'http.server', 'urllib.request', 'zlib', 'shutil', 'xml', 'xml.etree', 'xml.etree.ElementTree', 'xml.parsers', 'xml.parsers.expat', 'pyexpat', '_elementtree', 'hashlib', 'tempfile', 'fractions', 'math'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['numpy'],  # JPEG 显示不依赖数值计算扩展
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='UE4toVideo',
    icon='assets/icon.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
