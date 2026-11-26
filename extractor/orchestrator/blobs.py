"""Blob storage behind a tiny interface (spec 01 §16.0). `local` (dev, single mode) keeps files on disk in
quarantine/ and clean/ folders; `azure` uses Azure Blob containers with the same names. Keys are always
"<container>/<name>"."""

from __future__ import annotations

import asyncio
import datetime as dt
import os
from pathlib import Path

CONTAINERS = ("quarantine", "clean")


def _split(key: str) -> tuple[str, str]:
    container, _, name = key.partition("/")
    if container not in CONTAINERS or not name or "/" in name or ".." in name:
        raise ValueError(f"invalid blob key {key!r}")
    return container, name


class LocalBlobStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        for container in CONTAINERS:
            (self.root / container).mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        container, name = _split(key)
        return self.root / container / name

    async def put(self, key: str, data: bytes) -> None:
        path = self._path(key)
        tmp = path.with_suffix(path.suffix + ".part")
        await asyncio.to_thread(tmp.write_bytes, data)
        await asyncio.to_thread(os.replace, tmp, path)

    async def get(self, key: str) -> bytes:
        return await asyncio.to_thread(self._path(key).read_bytes)

    async def exists(self, key: str) -> bool:
        return self._path(key).exists()

    async def move(self, src: str, dst: str) -> None:
        await asyncio.to_thread(os.replace, self._path(src), self._path(dst))

    async def delete(self, key: str) -> None:
        try:
            await asyncio.to_thread(self._path(key).unlink)
        except FileNotFoundError:
            pass

    async def list(self, container: str) -> list[tuple[str, dt.datetime]]:
        """Every file in `container`, as (key, last modified, UTC)."""
        return [
            (f"{container}/{f.name}", dt.datetime.fromtimestamp(f.stat().st_mtime, dt.UTC))
            for f in (self.root / container).iterdir()
            if f.is_file() and not f.name.endswith(".part")
        ]


class AzureBlobStore:
    """Azure Blob (or Azurite). Auth: a connection string (dev/Azurite) or the host's managed identity."""

    def __init__(self, *, connection_string: str = "", account_url: str = ""):
        from azure.storage.blob.aio import BlobServiceClient

        if connection_string:
            self.client = BlobServiceClient.from_connection_string(connection_string)
        else:
            from azure.identity.aio import DefaultAzureCredential

            self.client = BlobServiceClient(account_url, credential=DefaultAzureCredential())
        self._ready = False

    async def _ensure(self) -> None:
        if self._ready:
            return
        from azure.core.exceptions import ResourceExistsError

        for container in CONTAINERS:
            try:
                await self.client.create_container(container)
            except ResourceExistsError:
                pass
        self._ready = True

    def _blob(self, key: str):
        container, name = _split(key)
        return self.client.get_blob_client(container, name)

    async def put(self, key: str, data: bytes) -> None:
        await self._ensure()
        await self._blob(key).upload_blob(data, overwrite=True)

    async def get(self, key: str) -> bytes:
        stream = await self._blob(key).download_blob()
        return await stream.readall()

    async def exists(self, key: str) -> bool:
        return await self._blob(key).exists()

    async def move(self, src: str, dst: str) -> None:
        # Download + upload (files are ≤ 8 MB), then delete the source.
        await self._ensure()
        data = await self.get(src)
        await self.put(dst, data)
        await self.delete(src)

    async def close(self) -> None:
        await self.client.close()

    async def delete(self, key: str) -> None:
        from azure.core.exceptions import ResourceNotFoundError

        try:
            await self._blob(key).delete_blob()
        except ResourceNotFoundError:
            pass

    async def list(self, container: str) -> list[tuple[str, dt.datetime]]:
        """Every blob in `container`, as (key, last modified, UTC)."""
        client = self.client.get_container_client(container)
        return [(f"{container}/{b.name}", b.last_modified) async for b in client.list_blobs()]


def blob_store(settings):
    if settings.blob_backend == "azure":
        return AzureBlobStore(
            connection_string=settings.azure_storage_connection_string, account_url=settings.azure_storage_account_url
        )
    return LocalBlobStore(settings.blob_dir)
