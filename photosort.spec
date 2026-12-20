# PyInstaller build recipe (used by the GitHub build). Run:  pyinstaller photosort.spec
from PyInstaller.utils.hooks import collect_all

datas = [("models/*.onnx", "models")]
binaries, hiddenimports = [], []
for pkg in ("onnxruntime",):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

a = Analysis(["main.py"], pathex=["."], binaries=binaries, datas=datas, hiddenimports=hiddenimports,
             excludes=["torch", "tensorflow", "matplotlib", "tkinter", "scipy", "pandas", "IPython"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="PhotoSort", console=False,
          icon="installer/icon.ico" if __import__("os").path.exists("installer/icon.ico") else None)
coll = COLLECT(exe, a.binaries, a.datas, name="PhotoSort")
