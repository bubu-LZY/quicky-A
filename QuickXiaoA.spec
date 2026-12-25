# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules

hiddenimports = sorted(
    set(
        collect_submodules("uvicorn")
        + collect_submodules("pystray")
        + [
            "app.main",
            "app.batch",
            "app.file_parse",
            "app.result_parse",
            "app.storage",
            "app.network",
            "app.agent",
            "app.skills",
            "app.schedules",
            "app.scheduler",
            "app.task_service",
            "app.code_runner",
            "app.mcp_server",
            "app.updater",
            "python_calamine",
            "charset_normalizer",
            "multipart",
            "openpyxl",
            "xlsxwriter",
            "PIL.Image",
            "PIL.ImageDraw",
        ]
    )
)

a = Analysis(
    ["run.py"],
    pathex=[],
    binaries=[],
    datas=[("web", "web"), ("assets", "assets")],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pandas", "numpy", "matplotlib"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="QuickXiaoA",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="assets/icon.ico",
)
