import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol


class FileTooLarge(Exception):
    pass


@dataclass(frozen=True)
class BlobInfo:
    size_bytes: int
    sha256: str


class StorageBackend(Protocol):
    """File contents are addressed by opaque IDs; metadata lives in the core."""

    def put(self, blob_id: str, source: BinaryIO, limit: int) -> BlobInfo: ...
    def open(self, blob_id: str) -> BinaryIO: ...
    def delete(self, blob_id: str) -> None: ...


class LocalStorage:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)

    def _path(self, blob_id: str):
        # Core IDs are hex UUIDs; the adapter accepts only those.
        if len(blob_id) != 32 or any(c not in "0123456789abcdef" for c in blob_id):
            raise ValueError("Invalid blob ID")
        return self.root / blob_id

    def put(self, blob_id, source, limit):
        dest = self._path(blob_id)
        size = 0
        digest = hashlib.sha256()
        created = False
        try:
            with dest.open("xb") as output:
                created = True
                while chunk := source.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise FileTooLarge("File exceeds configured size limit")
                    digest.update(chunk)
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
            return BlobInfo(size, digest.hexdigest())
        except BaseException:
            if created:
                dest.unlink(missing_ok=True)
            raise

    def open(self, blob_id):
        return self._path(blob_id).open("rb")

    def delete(self, blob_id):
        self._path(blob_id).unlink(missing_ok=True)
