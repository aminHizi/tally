"""Makes the folder a business can use without installing Python: dist/Tally/Tally.exe.

    pip install -e ".[package]"
    python packaging/build.py
"""
import shutil
import sys
from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist"
# Optional extras of the libraries used. Without them the folder is a fraction of the size.
UNUSED = ("wren", "wrenai", "pandas", "numpy", "pyarrow", "PIL", "matplotlib", "scipy", "IPython", "pytest", "hypothesis", "tkinter", "lxml")

if __name__ == "__main__":
    PyInstaller.__main__.run([
        str(ROOT / "packaging" / "start.py"), "--name", "Tally", "--onedir", "--console", "--noconfirm", "--clean",
        "--icon", str(ROOT / "packaging" / "tally.ico"),
        "--paths", str(ROOT), "--add-data", f"{ROOT / 'tally' / 'web'}:tally/web",
        "--collect-submodules", "keyring.backends", "--copy-metadata", "keyring",
        *(x for m in UNUSED for x in ("--exclude-module", m)),
        "--distpath", str(OUT), "--workpath", str(OUT / "work"), "--specpath", str(OUT / "work"),
    ])
    shutil.copy(ROOT / "packaging" / "READ ME FIRST.txt", OUT / "Tally")
    print("Zip this folder and send it:", OUT / "Tally")
