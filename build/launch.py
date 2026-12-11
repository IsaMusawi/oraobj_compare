from __future__ import annotations

import os
import runpy
import sys
from pathlib import Path

BUILD_DIR = Path(__file__).resolve().parent
SRC_DIR = BUILD_DIR.parent / "src"

os.chdir(BUILD_DIR)

# Pastikan modul dimuat dari build/ (.pyd), bukan dari ../src/ (.py)
sys.path = [p for p in sys.path if Path(p).resolve() != SRC_DIR.resolve()]
if str(BUILD_DIR) not in sys.path:
    sys.path.insert(0, str(BUILD_DIR))


def launch() -> None:
    import ora_compare.presentation.main_window as mw

    print(f"[BUILD RUNTIME] Loaded main_window from: {mw.__file__}")

    if (BUILD_DIR / "ora_compare" / "__main__.pyd").exists() or (
        BUILD_DIR / "ora_compare" / "__main__.py"
    ).exists():
        runpy.run_module("ora_compare", run_name="__main__", alter_sys=True)
        return

    from ora_compare.main import main  # type: ignore[import-not-found]

    main()


if __name__ == "__main__":
    launch()
