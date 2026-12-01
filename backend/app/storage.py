import hashlib
import json
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from backend.app.config import settings


def _safe_filename(filename: str) -> str:
    return os.path.basename(filename).replace(" ", "_")


class StorageClient:
    """
    Unified private object storage abstraction supporting both local filesystem
    (for local dev / pytest) and Private Azure Blob Storage (azblob://<container>/<blob>).
    """

    def _get_blob_service_client(self):
        from azure.storage.blob import BlobServiceClient

        if settings.AZURE_STORAGE_CONNECTION_STRING:
            return BlobServiceClient.from_connection_string(settings.AZURE_STORAGE_CONNECTION_STRING)
        if settings.AZURE_STORAGE_ACCOUNT_URL:
            from azure.identity import DefaultAzureCredential

            return BlobServiceClient(
                account_url=settings.AZURE_STORAGE_ACCOUNT_URL,
                credential=DefaultAzureCredential(),
            )
        raise RuntimeError("Azure Blob Storage configured without connection string or account URL.")

    async def save_raw_csv_upload(self, upload_file) -> tuple[str, str, int]:
        """
        Streams an UploadFile, computes SHA-256 checksum and byte size, and stores it
        in either Private Azure Blob Storage or local STORAGE_DIR.
        Returns: (storage_path, sha256_hex, file_size_bytes)
        """
        safe_name = _safe_filename(upload_file.filename or "dataset.csv")
        hasher = hashlib.sha256()
        file_size = 0

        if settings.effective_storage_backend == "azure_blob":
            with tempfile.NamedTemporaryFile(delete=False, suffix=".csv") as tmp:
                tmp_path = Path(tmp.name)
                while chunk := await upload_file.read(65536):
                    hasher.update(chunk)
                    file_size += len(chunk)
                    tmp.write(chunk)
            checksum = hasher.hexdigest()
            blob_name = f"raw/{checksum}_{safe_name}"
            try:
                client = self._get_blob_service_client()
                blob_client = client.get_blob_client(
                    container=settings.AZURE_STORAGE_CONTAINER,
                    blob=blob_name,
                )
                with open(tmp_path, "rb") as data:
                    blob_client.upload_blob(data, overwrite=True)
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass
            return f"azblob://{settings.AZURE_STORAGE_CONTAINER}/{blob_name}", checksum, file_size

        settings.STORAGE_DIR.mkdir(parents=True, exist_ok=True)
        local_target = settings.STORAGE_DIR / f"{int(time.time())}_{safe_name}"
        with open(local_target, "wb") as buffer:
            while chunk := await upload_file.read(65536):
                hasher.update(chunk)
                file_size += len(chunk)
                buffer.write(chunk)
        return str(local_target.resolve()), hasher.hexdigest(), file_size

    @contextmanager
    def open_csv_local_path(self, storage_path: str) -> Iterator[Path]:
        """
        Yields a local Path to the CSV file. For azblob:// paths, streams the private blob
        into a temporary file and deletes it on exit.
        """
        if storage_path.startswith("azblob://"):
            remainder = storage_path[len("azblob://") :]
            container_name, blob_name = remainder.split("/", 1)
            client = self._get_blob_service_client()
            blob_client = client.get_blob_client(container=container_name, blob=blob_name)
            with tempfile.NamedTemporaryFile(delete=False, suffix=".csv") as tmp:
                tmp_path = Path(tmp.name)
                downloader = blob_client.download_blob()
                downloader.readinto(tmp)
            try:
                yield tmp_path
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass
        else:
            yield Path(storage_path)

    def save_summary_json(self, dataset_id: str, version_number: int, summary_data: dict) -> str:
        """Persists the aggregate summary JSON in Private Azure Blob Storage or local STORAGE_DIR."""
        payload_bytes = json.dumps(summary_data, indent=2).encode("utf-8")
        filename = f"result_summary_{dataset_id}_v{version_number}.json"

        if settings.effective_storage_backend == "azure_blob":
            blob_name = f"results/{filename}"
            client = self._get_blob_service_client()
            blob_client = client.get_blob_client(
                container=settings.AZURE_STORAGE_CONTAINER,
                blob=blob_name,
            )
            blob_client.upload_blob(payload_bytes, overwrite=True)
            return f"azblob://{settings.AZURE_STORAGE_CONTAINER}/{blob_name}"

        settings.STORAGE_DIR.mkdir(parents=True, exist_ok=True)
        summary_output_path = settings.STORAGE_DIR / filename
        summary_output_path.write_bytes(payload_bytes)
        return str(summary_output_path)

    def load_summary_json_bytes(self, dataset_id: str, version_number: int) -> Optional[bytes]:
        """Loads summary JSON bytes from Private Azure Blob Storage or local STORAGE_DIR."""
        filename = f"result_summary_{dataset_id}_v{version_number}.json"
        if settings.effective_storage_backend == "azure_blob":
            blob_name = f"results/{filename}"
            client = self._get_blob_service_client()
            blob_client = client.get_blob_client(
                container=settings.AZURE_STORAGE_CONTAINER,
                blob=blob_name,
            )
            if not blob_client.exists():
                return None
            return blob_client.download_blob().readall()

        summary_file = settings.STORAGE_DIR / filename
        if not summary_file.exists():
            return None
        return summary_file.read_bytes()


storage_client = StorageClient()
