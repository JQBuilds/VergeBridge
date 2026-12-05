from pathlib import Path

root = Path(SPECPATH)
assets = ["remote_hook.sh", "remote_control.sh", "remote_relay.py", "mirrors_worker.py"]
a = Analysis(
    [str(root / "spb_server.py")],
    datas=[(str(root / asset), ".") for asset in assets],
    excludes=["tkinter", "PySide6", "PyQt5", "PyQt6", "matplotlib", "numpy", "scipy"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, name="spb-engine", console=True, upx=False)
