from __future__ import annotations

import atexit
import logging
import threading
from contextlib import contextmanager
from typing import Generator

import oracledb

from ora_compare.domain.exceptions import DatabaseConnectionError
from ora_compare.domain.interfaces import IConfigRepository, ISecretStore
from ora_compare.domain.models import DbConnectionConfig

logger = logging.getLogger(__name__)


class OracleConnectionManager:
    """
    Thread-safe Oracle Connection Pool manager supporting multiple environments
    and databases with strict application-side READ ONLY session enforcement,
    automatic idle session reclamation, and zero leaked sessions.
    """

    def __init__(self, config_repo: IConfigRepository, secret_store: ISecretStore) -> None:
        self._config_repo = config_repo
        self._secret_store = secret_store
        self._pools: dict[tuple[str, str], oracledb.ConnectionPool] = {}
        self._lock = threading.RLock()
        atexit.register(self.close_all)

    def _build_dsn(self, cfg: DbConnectionConfig) -> str:
        return oracledb.makedsn(cfg.host, cfg.port, service_name=cfg.service_name)

    @staticmethod
    def _enforce_read_only_session(conn: oracledb.Connection, timeout_ms: int) -> None:
        """
        Mengunci sesi Oracle agar hanya mengizinkan transaksi READ ONLY
        tanpa memerlukan perubahan hak akses atau konfigurasi di server Oracle.
        """
        conn.autocommit = False
        conn.call_timeout = timeout_ms
        # Pastikan tidak ada transaksi terbuka dari pemakaian pool sebelumnya
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")

    def _create_pool(self, cfg: DbConnectionConfig) -> oracledb.ConnectionPool:
        password = self._secret_store.get_secret(cfg.secret_ref)
        if not password:
            raise DatabaseConnectionError(
                f"Credential tidak ditemukan untuk {cfg.env_name}.{cfg.db_name}."
            )
        dsn = self._build_dsn(cfg)
        try:
            pool = oracledb.create_pool(
                user=cfg.username,
                password=password,
                dsn=dsn,
                min=0,
                max=4,
                increment=1,
                timeout=60,
                max_lifetime_session=1800,
                ping_interval=30,
                getmode=oracledb.POOL_GETMODE_TIMEDWAIT,
                wait_timeout=10_000,
                tcp_connect_timeout=10.0,
            )
            logger.info(
                "Initialized read-only Oracle pool for %s.%s (%s:%s/%s)",
                cfg.env_name,
                cfg.db_name,
                cfg.host,
                cfg.port,
                cfg.service_name,
            )
            return pool
        except oracledb.Error as exc:
            logger.error("Failed creating Oracle pool for %s.%s: %s", cfg.env_name, cfg.db_name, exc)
            raise DatabaseConnectionError(
                f"Gagal terhubung ke {cfg.env_name}.{cfg.db_name}: {exc}"
            ) from exc

    def get_pool(self, env_name: str, db_name: str, force_recreate: bool = False) -> oracledb.ConnectionPool:
        key = (env_name.upper(), db_name.upper())
        with self._lock:
            if force_recreate and key in self._pools:
                try:
                    self._pools[key].close(force=True)
                except Exception:
                    pass
                del self._pools[key]

            if key not in self._pools:
                cfg = self._config_repo.get_database(key[0], key[1])
                if not cfg:
                    raise DatabaseConnectionError(
                        f"Konfigurasi database {key[0]}.{key[1]} belum terdaftar."
                    )
                self._pools[key] = self._create_pool(cfg)
            return self._pools[key]

    @contextmanager
    def acquire_connection(
        self, env_name: str, db_name: str
    ) -> Generator[oracledb.Connection, None, None]:
        cfg = self._config_repo.get_database(env_name.upper(), db_name.upper())
        timeout_ms = cfg.call_timeout_ms if cfg else 30000

        pool = self.get_pool(env_name, db_name)
        conn: oracledb.Connection | None = None
        try:
            conn = pool.acquire()
            try:
                conn.ping()
            except oracledb.Error:
                logger.warning("Stale Oracle session detected on %s.%s; rebuilding pool.", env_name, db_name)
                try:
                    pool.drop(conn)
                except Exception:
                    pass
                conn = None
                pool = self.get_pool(env_name, db_name, force_recreate=True)
                conn = pool.acquire()

            self._enforce_read_only_session(conn, timeout_ms)
            yield conn
        except oracledb.Error as exc:
            raise DatabaseConnectionError(f"Oracle session error ({env_name}.{db_name}): {exc}") from exc
        finally:
            if conn is not None:
                try:
                    # Tutup transaksi read-only agar tidak meninggalkan open transaction di V$TRANSACTION
                    conn.rollback()
                except Exception:
                    pass
                try:
                    pool.release(conn)
                except Exception:
                    try:
                        conn.close()
                    except Exception:
                        pass

    def test_connection(self, cfg: DbConnectionConfig, plain_password: str) -> tuple[bool, str]:
        dsn = self._build_dsn(cfg)
        try:
            with oracledb.connect(
                user=cfg.username,
                password=plain_password,
                dsn=dsn,
                tcp_connect_timeout=10.0,
            ) as conn:
                self._enforce_read_only_session(conn, timeout_ms=10_000)
                with conn.cursor() as cur:
                    cur.execute("SELECT SYS_CONTEXT('USERENV', 'DB_NAME') FROM DUAL")
                    row = cur.fetchone()
                    db_name = row[0] if row and row[0] else cfg.service_name
                conn.rollback()
                return True, f"Koneksi berhasil (Read-Only): {db_name} (Oracle {conn.version})"
        except oracledb.DatabaseError as exc:
            return False, f"Koneksi gagal: {exc}"
        except Exception as exc:
            return False, f"Network/System error: {exc}"

    def close_all(self) -> None:
        with self._lock:
            for key, pool in list(self._pools.items()):
                try:
                    pool.close(force=True)
                    logger.info("Closed Oracle pool for %s.%s", key[0], key[1])
                except Exception:
                    pass
            self._pools.clear()