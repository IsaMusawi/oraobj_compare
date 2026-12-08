from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from ora_compare.domain.interfaces import IConfigRepository, ISecretStore
from ora_compare.domain.models import DbConnectionConfig
from ora_compare.infrastructure.oracle.connection_manager import OracleConnectionManager


class ConnectionConfigDialog(QDialog):
    """GUI dialog for managing multi-environment Oracle connections with password masking."""

    def __init__(
        self,
        config_repo: IConfigRepository,
        secret_store: ISecretStore,
        conn_manager: OracleConnectionManager,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Oracle Environment & Database Connection Manager")
        self.resize(680, 400)
        self._config_repo = config_repo
        self._secret_store = secret_store
        self._conn_manager = conn_manager

        self._setup_ui()
        self._refresh_db_list()

    def _setup_ui(self) -> None:
        root = QHBoxLayout(self)

        left_col = QVBoxLayout()
        self.cmb_env = QComboBox()
        self.cmb_env.addItems(self._config_repo.list_environments())
        self.lst_dbs = QListWidget()
        left_col.addWidget(self.cmb_env)
        left_col.addWidget(self.lst_dbs)
        root.addLayout(left_col, 1)

        right_col = QVBoxLayout()
        form = QFormLayout()
        self.txt_db_name = QLineEdit()
        self.txt_db_name.setPlaceholderText("e.g. DB_CORE")
        self.txt_host = QLineEdit()
        self.spn_port = QSpinBox()
        self.spn_port.setRange(1, 65535)
        self.spn_port.setValue(1521)
        self.txt_service = QLineEdit()
        self.txt_user = QLineEdit()
        self.txt_password = QLineEdit()
        self.txt_password.setEchoMode(QLineEdit.EchoMode.Password)

        form.addRow("Database Alias:", self.txt_db_name)
        form.addRow("Host:", self.txt_host)
        form.addRow("Port:", self.spn_port)
        form.addRow("Service Name:", self.txt_service)
        form.addRow("Username:", self.txt_user)
        form.addRow("Password:", self.txt_password)
        right_col.addLayout(form)

        btn_bar = QHBoxLayout()
        self.btn_test = QPushButton("Test Connection")
        self.btn_save = QPushButton("Save")
        self.btn_delete = QPushButton("Delete")
        btn_bar.addWidget(self.btn_test)
        btn_bar.addWidget(self.btn_save)
        btn_bar.addWidget(self.btn_delete)
        right_col.addLayout(btn_bar)
        root.addLayout(right_col, 2)

        self.cmb_env.currentTextChanged.connect(self._refresh_db_list)
        self.lst_dbs.currentTextChanged.connect(self._load_selected_db)
        self.btn_test.clicked.connect(self._test_conn)
        self.btn_save.clicked.connect(self._save_conn)
        self.btn_delete.clicked.connect(self._delete_conn)

    def _refresh_db_list(self) -> None:
        self.lst_dbs.clear()
        env = self.cmb_env.currentText()
        for db in self._config_repo.get_databases_by_env(env):
            self.lst_dbs.addItem(db.db_name)

    def _load_selected_db(self, db_name: str) -> None:
        if not db_name:
            return
        env = self.cmb_env.currentText()
        cfg = self._config_repo.get_database(env, db_name)
        if cfg:
            self.txt_db_name.setText(cfg.db_name)
            self.txt_host.setText(cfg.host)
            self.spn_port.setValue(cfg.port)
            self.txt_service.setText(cfg.service_name)
            self.txt_user.setText(cfg.username)
            self.txt_password.setText(self._secret_store.get_secret(cfg.secret_ref) or "")

    def _build_config(self) -> DbConnectionConfig:
        env = self.cmb_env.currentText().upper()
        db_name = self.txt_db_name.text().strip().upper()
        secret_ref = f"{env}:{db_name}"
        return DbConnectionConfig(
            env_name=env,
            db_name=db_name,
            host=self.txt_host.text().strip(),
            port=self.spn_port.value(),
            service_name=self.txt_service.text().strip(),
            username=self.txt_user.text().strip(),
            secret_ref=secret_ref,
        )

    def _test_conn(self) -> None:
        cfg = self._build_config()
        ok, msg = self._conn_manager.test_connection(cfg, self.txt_password.text())
        if ok:
            QMessageBox.information(self, "Connection Test", msg)
        else:
            QMessageBox.warning(self, "Connection Test", msg)

    def _save_conn(self) -> None:
        cfg = self._build_config()
        if not cfg.db_name or not cfg.host or not cfg.service_name or not cfg.username:
            QMessageBox.warning(self, "Validation", "Semua field wajib diisi.")
            return
        self._secret_store.save_secret(cfg.secret_ref, self.txt_password.text())
        self._config_repo.upsert_database(cfg)
        self._conn_manager.get_pool(cfg.env_name, cfg.db_name, force_recreate=True)
        self._refresh_db_list()
        QMessageBox.information(self, "Saved", f"Konfigurasi {cfg.env_name}.{cfg.db_name} tersimpan.")

    def _delete_conn(self) -> None:
        env = self.cmb_env.currentText().upper()
        db_name = self.txt_db_name.text().strip().upper()
        if db_name:
            self._secret_store.delete_secret(f"{env}:{db_name}")
            self._config_repo.delete_database(env, db_name)
            self._refresh_db_list()
