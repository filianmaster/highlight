# -*- mode: python ; coding: utf-8 -*-
# Рецепт сборки Highlight.exe (PyInstaller). Запускается из workflow на GitHub.
from PyInstaller.utils.hooks import collect_all, collect_submodules

datas = [("app/static", "app/static"), ("app/fonts", "app/fonts")]
binaries = []
hiddenimports = []

# Пакеты с собственными DLL и файлами, которые PyInstaller сам не находит
for pkg in ("faster_whisper", "ctranslate2", "onnxruntime", "av"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

# Пакеты, которые подгружают модули по имени
for pkg in ("uvicorn", "yt_dlp", "anthropic"):
    hiddenimports += collect_submodules(pkg)

a = Analysis(
    ["launcher.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "matplotlib", "IPython", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Highlight",
    debug=False,
    strip=False,
    upx=False,
    console=True,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="Highlight")
