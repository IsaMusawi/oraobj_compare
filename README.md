# Oracle Database Object Comparator (Procedure & Type)

Aplikasi desktop berbasis Python (PySide6) dengan arsitektur **Clean Architecture** untuk membandingkan object Oracle Database (`PROCEDURE` dan `TYPE`) antar environment (`DEV`, `QA`, `UAT`, `PRODLIKE`) dan multi-database secara paralel.

## Fitur Utama (v1.1.0)
- **Multi-Sheet Excel Support & Sheet Selector**: Mendukung pemilihan sheet `PROCEDURE` (`PROCEDURE`, `Procedure`, `procedure`) dan `TYPE` (`TYPE`, `Type`, `type`) secara bersamaan maupun satuan melalui dialog pemilihan sheet dan toolbar selector.
- **Multi-Prefix Excel & Target Mapping (Comma-Separated)**: Mendukung lebih dari satu prefix Excel yang dipisahkan koma (contoh: `REU, REU_OLD, REU_BKP`) untuk dipetakan ke daftar prefix database target (contoh: `REU, REU_POTGA, REU_POTPEN`).
- **High-Speed Oracle Extraction**: Mendukung `DBA_SOURCE` / `ALL_SOURCE` otomatis, connection pooling, dan bulk schema prefetch untuk menangani 5.000+ object tanpa freeze UI.
- **Araxis Merge / Beyond Compare Style Diff Viewer**: Side-by-side comparison, line & intra-line word highlight, bezier connector gutter, synchronized scrolling, next/prev diff, filter show only differences, serta copy left-to-right / right-to-left.
- **SQLite State Persistence**: Menyimpan konfigurasi koneksi, aturan prefix, status progress per schema (`NOT COMPARED`, `IN PROGRESS`, `COMPARED`, `ERROR`), dan hasil compare.
- **Credential Security**: Penyimpanan password terenkripsi menggunakan Windows Credential Manager (`keyring`) dengan fallback lokal terenkripsi `Fernet`, masking password di UI, dan sanitasi otomatis di log.

## Cara Instalasi & Menjalankan (Git Bash / PowerShell / CMD)

```bash
python -m venv .venv
# Git Bash:
source .venv/Scripts/activate
# atau CMD:
# .venv\Scripts\activate

pip install -r requirements.txt
pip install -e . --no-build-isolation
python -m ora_compare.main
```

## Menjalankan Unit & Integration Test

```bash
pytest -v
```

## Build Executable Windows (.EXE)

```bash
pyinstaller --clean --noconfirm ora_compare.spec
```
