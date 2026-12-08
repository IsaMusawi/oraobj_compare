# Oracle Database Object Comparator (Procedure & Type)

Aplikasi desktop berbasis Python (PySide6) dengan arsitektur **Clean Architecture** untuk membandingkan object Oracle Database (`PROCEDURE` dan `TYPE`) antar environment (`DEV`, `QA`, `UAT`, `PRODLIKE`) dan multi-database secara paralel.

## Fitur Utama
- **Excel Object Ingestion**: Mendukung sheet `PROCEDURE` / `Procedure` / `procedure` dengan kolom `OWNER`, `OBJECT NAME`, `REMARK`, dan `PIC`.
- **Suffix-Based Prefix Mapping**: Ekspansi otomatis kandidat nama object (mis. `USP_CEK_DATA_REU` -> `USP_CEK_DATA_REU`, `USP_CEK_DATA_REU_POTGA`, `USP_CEK_DATA_REU_POTPEN`).
- **High-Speed Oracle Extraction**: Mendukung `DBA_SOURCE` / `ALL_SOURCE` otomatis, connection pooling, dan bulk schema prefetch untuk menangani 5.000+ object tanpa freeze UI.
- **Araxis Merge / Beyond Compare Style Diff Viewer**: Side-by-side comparison, line & intra-line word highlight, bezier connector gutter, synchronized scrolling, next/prev diff, filter show only differences, serta copy left-to-right / right-to-left.
- **SQLite State Persistence**: Menyimpan konfigurasi koneksi, aturan prefix, status progress per schema (`NOT COMPARED`, `IN PROGRESS`, `COMPARED`, `ERROR`), dan hasil compare.
- **Credential Security**: Penyimpanan password terenkripsi menggunakan Windows Credential Manager (`keyring`) dengan fallback lokal terenkripsi `Fernet`, masking password di UI, dan sanitasi otomatis di log.
- **SQL Export**: Ekspor single file (`<OBJECT>_<ENV>.sql`), folder batch (`export/<ENV>/<SCHEMA>/<OBJECT>.sql`), serta laporan compare (`Combined SQL` / `Unified Diff`).

## Cara Instalasi & Menjalankan

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate

pip install -r requirements.txt
set PYTHONPATH=src
python -m ora_compare.main
```

## Menjalankan Unit & Integration Test

```bash
set PYTHONPATH=src
pytest -v
```

## Build Executable Windows (.EXE)

```bash
pyinstaller --clean --noconfirm ora_compare.spec
```

Hasil build tersedia di `dist/OraObjectComparator/OraObjectComparator.exe`.
# oraobj_compare
