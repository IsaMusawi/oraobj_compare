from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

from setuptools import Extension, setup

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
PKG_NAME = "ora_compare"
SRC_PKG_DIR = SRC_DIR / PKG_NAME
BUILD_DIR = ROOT_DIR / "build"
BUILD_PKG_DIR = BUILD_DIR / PKG_NAME
BUILD_TEMP_DIR = BUILD_DIR / "_temp"


def clean_build_output() -> None:
    """
    Membersihkan hasil compile lama di build/ tanpa menghapus
    create_env.bat dan start.bat yang berada di dalam build/.
    """
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    for target in (BUILD_PKG_DIR, BUILD_TEMP_DIR):
        if target.exists():
            shutil.rmtree(target)
    for generated_file in (BUILD_DIR / "launch.py", BUILD_DIR / "requirements.txt"):
        if generated_file.exists():
            generated_file.unlink()


def copy_package_scaffolding_and_assets() -> list[Path]:
    """
    Menyalin file __init__.py dan aset non-Python ke build/ora_compare,
    serta mengembalikan daftar file .py yang akan dikompilasi menjadi .pyd.
    """
    py_modules: list[Path] = []
    for src_path in sorted(SRC_PKG_DIR.rglob("*")):
        if src_path.is_dir() or "__pycache__" in src_path.parts:
            continue

        rel_path = src_path.relative_to(SRC_PKG_DIR)
        dest_path = BUILD_PKG_DIR / rel_path

        if src_path.suffix == ".py":
            if src_path.name == "__init__.py":
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_path, dest_path)
            else:
                py_modules.append(src_path)
        elif src_path.suffix not in {".pyc", ".pyo", ".c"}:
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_path, dest_path)

    return py_modules


def build_with_cython(py_modules: list[Path]) -> None:
    try:
        from Cython.Build import cythonize
    except ImportError as exc:
        raise RuntimeError(
            "Cython belum terinstal. Jalankan build\\create_env.bat terlebih dahulu."
        ) from exc

    extensions: list[Extension] = []
    for py_file in py_modules:
        rel_mod = py_file.relative_to(SRC_DIR).with_suffix("")
        dotted_name = ".".join(rel_mod.parts)
        extensions.append(Extension(name=dotted_name, sources=[str(py_file)]))

    ext_modules = cythonize(
        extensions,
        build_dir=str(BUILD_TEMP_DIR / "c_src"),
        nthreads=max(1, (os.cpu_count() or 2) - 1),
        compiler_directives={
            "language_level": "3",
            "binding": True,
            "annotation_typing": False,
        },
    )

    old_argv = sys.argv[:]
    try:
        sys.argv = [
            old_argv[0],
            "build_ext",
            "--build-lib",
            str(BUILD_DIR),
            "--build-temp",
            str(BUILD_TEMP_DIR / "obj"),
        ]
        setup(
            name=f"{PKG_NAME}_pyd",
            ext_modules=ext_modules,
            script_args=sys.argv[1:],
        )
    finally:
        sys.argv = old_argv


def build_with_nuitka(py_modules: list[Path]) -> None:
    import importlib.util

    if importlib.util.find_spec("nuitka") is None:
        raise RuntimeError(
            "Nuitka belum terinstal. Jalankan 'build\\create_env.bat nuitka' atau 'build_pyd.bat nuitka'."
        )

    total = len(py_modules)
    for idx, py_file in enumerate(py_modules, start=1):
        rel_dir = py_file.relative_to(SRC_PKG_DIR).parent
        out_dir = BUILD_PKG_DIR / rel_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        print(f"[{idx}/{total}] Compiling with Nuitka: {py_file.relative_to(ROOT_DIR)}")
        cmd = [
            sys.executable,
            "-m",
            "nuitka",
            "--module",
            str(py_file),
            f"--output-dir={out_dir}",
            "--remove-output",
            "--no-pyi-file",
        ]
        subprocess.run(cmd, check=True)


def write_distribution_files() -> None:
    # 1. Salin atau buat requirements.txt di dalam build/ untuk user
    root_req = ROOT_DIR / "requirements.txt"
    build_req = BUILD_DIR / "requirements.txt"
    if root_req.is_file():
        shutil.copy2(root_req, build_req)
    else:
        build_req.write_text("PySide6\noracledb\nopenpyxl\n", encoding="utf-8")

    # 2. Buat build/launch.py
    launcher_code = '''from __future__ import annotations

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
'''
    (BUILD_DIR / "launch.py").write_text(launcher_code, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Compile ora_compare menjadi modul binary .pyd")
    parser.add_argument(
        "--engine",
        choices=["cython", "nuitka"],
        default="cython",
        help="Engine kompilasi yang digunakan (default: cython)",
    )
    args = parser.parse_args()

    if not SRC_PKG_DIR.is_dir():
        print(f"[ERROR] Folder source tidak ditemukan: {SRC_PKG_DIR}")
        return 1

    print(f"[1/4] Membersihkan output compile lama di {BUILD_DIR} ...")
    clean_build_output()

    print("[2/4] Menyiapkan struktur paket dan aset ...")
    py_modules = copy_package_scaffolding_and_assets()
    print(f"      Ditemukan {len(py_modules)} modul Python untuk dikompilasi.")

    print(f"[3/4] Mengompilasi modul ke .pyd menggunakan {args.engine.upper()} ...")
    if args.engine == "nuitka":
        build_with_nuitka(py_modules)
    else:
        build_with_cython(py_modules)

    if BUILD_TEMP_DIR.exists():
        shutil.rmtree(BUILD_TEMP_DIR, ignore_errors=True)

    print("[4/4] Menyiapkan build\\launch.py dan build\\requirements.txt ...")
    write_distribution_files()

    pyd_files = list(BUILD_PKG_DIR.rglob("*.pyd"))
    print(f"\n[SUCCESS] Build selesai! Total {len(pyd_files)} file .pyd dihasilkan di {BUILD_PKG_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())