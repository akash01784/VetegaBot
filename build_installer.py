"""
Automated Build Script for Compiling VetegaBot via PyInstaller.
Usage:
    python build_installer.py
"""

import sys
import os
import subprocess
import shutil
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
SPEC_FILE = PROJECT_ROOT / "VetegaBot.spec"


def get_preferred_python() -> str:
    # Prefer isolated .venv python if it exists to avoid scanning heavy conda environments
    venv_py_win = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"
    venv_py_unix = PROJECT_ROOT / ".venv" / "bin" / "python"

    if venv_py_win.exists():
        return str(venv_py_win)
    elif venv_py_unix.exists():
        return str(venv_py_unix)
    return sys.executable


def build():
    python_bin = get_preferred_python()
    print("=" * 70)
    print("VetegaBot Standalone Binary Compiler")
    print(f"Target Platform: {sys.platform}")
    print(f"Working Directory: {PROJECT_ROOT}")
    print(f"Using Python: {python_bin}")
    print("=" * 70)

    # 1. Clean previous builds
    for dir_name in ["build", "dist"]:
        target_dir = PROJECT_ROOT / dir_name
        if target_dir.exists():
            print(f"Cleaning previous {dir_name}/ directory...")
            shutil.rmtree(target_dir, ignore_errors=True)

    # 2. Invoke PyInstaller
    cmd = [
        python_bin,
        "-m",
        "PyInstaller",
        "--clean",
        "--noconfirm",
        str(SPEC_FILE),
    ]

    print(f"Executing: {' '.join(cmd)}")
    result = subprocess.run(cmd, cwd=str(PROJECT_ROOT))

    if result.returncode == 0:
        print("=" * 70)
        print("BUILD SUCCESSFUL!")
        dist_dir = PROJECT_ROOT / "dist"
        print(f"Artifacts generated in: {dist_dir}")
        for item in dist_dir.glob("*"):
            print(f"  -> {item.name} ({item.stat().st_size / (1024 * 1024):.2f} MB)")
        print("=" * 70)
    else:
        print("=" * 70)
        print(f"BUILD FAILED with returncode {result.returncode}")
        print("=" * 70)
        sys.exit(result.returncode)


if __name__ == "__main__":
    build()
