"""App-level encryption for PII columns (job_documents.text_enc). MultiFernet allows key rotation."""

from __future__ import annotations

import logging

from cryptography.fernet import Fernet, MultiFernet

log = logging.getLogger(__name__)


class Vault:
    def __init__(self, keys: str):
        if not keys:
            log.warning(
                "DATA_ENCRYPTION_KEY not set: using a per-process key (dev only, data unreadable after restart)"
            )
            keys = Fernet.generate_key().decode()
        self._f = MultiFernet([Fernet(k.strip().encode()) for k in keys.split(",") if k.strip()])

    def encrypt(self, text: str) -> bytes:
        return self._f.encrypt(text.encode("utf-8"))

    def decrypt(self, blob: bytes) -> str:
        return self._f.decrypt(bytes(blob)).decode("utf-8")
