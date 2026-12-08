from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import platform
from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from ora_compare.domain.exceptions import CredentialStorageError
from ora_compare.domain.interfaces import ISecretStore

logger = logging.getLogger(__name__)

try:
    import keyring
    from keyring.errors import KeyringError

    KEYRING_AVAILABLE = True
except Exception:  # pragma: no cover
    KEYRING_AVAILABLE = False
    KeyringError = Exception  # type: ignore[misc, assignment]


class HybridCredentialVault(ISecretStore):
    """
    Stores credentials in Windows Credential Manager (via keyring) when available,
    with an encrypted local Fernet fallback vault so portable deployments work reliably.
    """

    SERVICE_NAME = "OraObjectComparator"

    def __init__(self, vault_file: Path = Path("data/vault.enc")) -> None:
        self._vault_file = vault_file
        self._vault_file.parent.mkdir(parents=True, exist_ok=True)
        self._fernet = Fernet(self._derive_machine_key())

    def _derive_machine_key(self) -> bytes:
        machine_seed = f"{platform.node()}:{os.getenv('USERNAME', 'local')}:OraCompareSaltV1"
        digest = hashlib.sha256(machine_seed.encode("utf-8")).digest()
        return base64.urlsafe_b64encode(digest)

    def _read_fallback_store(self) -> dict[str, str]:
        if not self._vault_file.exists():
            return {}
        try:
            encrypted_bytes = self._vault_file.read_bytes()
            if not encrypted_bytes:
                return {}
            decrypted = self._fernet.decrypt(encrypted_bytes)
            return json.loads(decrypted.decode("utf-8"))
        except (InvalidToken, json.JSONDecodeError, OSError) as exc:
            raise CredentialStorageError("Failed to read encrypted credential vault.") from exc

    def _write_fallback_store(self, data: dict[str, str]) -> None:
        try:
            raw = json.dumps(data).encode("utf-8")
            self._vault_file.write_bytes(self._fernet.encrypt(raw))
        except OSError as exc:
            raise CredentialStorageError("Failed to persist encrypted credential vault.") from exc

    def save_secret(self, key: str, plaintext: str) -> str:
        if KEYRING_AVAILABLE:
            try:
                keyring.set_password(self.SERVICE_NAME, key, plaintext)
                logger.info("Saved credential reference '%s' to OS Credential Manager.", key)
                return key
            except KeyringError:
                logger.warning("OS Credential Manager unavailable; falling back to encrypted vault.")

        store = self._read_fallback_store()
        store[key] = plaintext
        self._write_fallback_store(store)
        logger.info("Saved credential reference '%s' to encrypted local vault.", key)
        return key

    def get_secret(self, key: str) -> Optional[str]:
        if KEYRING_AVAILABLE:
            try:
                val = keyring.get_password(self.SERVICE_NAME, key)
                if val is not None:
                    return val
            except KeyringError:
                logger.warning("Failed reading OS Credential Manager; checking local vault.")

        store = self._read_fallback_store()
        return store.get(key)

    def delete_secret(self, key: str) -> None:
        if KEYRING_AVAILABLE:
            try:
                keyring.delete_password(self.SERVICE_NAME, key)
            except KeyringError:
                pass

        store = self._read_fallback_store()
        if key in store:
            del store[key]
            self._write_fallback_store(store)
