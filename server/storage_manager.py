import hashlib
import logging
import os
import shutil
import tempfile
import threading
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)

REGIONS_DIR = Path(__file__).resolve().parent.parent / "data" / "regions"
WORLD_META_DIR = Path(__file__).resolve().parent.parent / "data" / "world_meta"


class ChunkStorage:
    """Flat region storage with content dedup.

    All .mca files land in data/regions/ — one flat dir, no per-batch nesting.
    Dedup via SHA-256 blobs in data/regions/.blobs/ + hardlinks.
    """

    _write_lock = threading.Lock()

    def __init__(self, regions_dir: Path = REGIONS_DIR):
        """Initialize storage with flat regions directory."""
        self.regions_dir = regions_dir
        self.regions_dir.mkdir(parents=True, exist_ok=True)

    def _blob_path(self, sha256: str) -> Path:
        d = self.regions_dir / ".blobs"
        d.mkdir(parents=True, exist_ok=True)
        return d / sha256

    def temp_path(self, suffix: str = ".tmp") -> Path:
        """Create a unique temporary path inside the storage directory."""
        fd, name = tempfile.mkstemp(dir=self.regions_dir, prefix=".upload-", suffix=suffix)
        os.close(fd)
        return Path(name)

    def _link_blob_to_dest(self, blob: Path, filename: str) -> None:
        """Expose a blob under its region filename, replacing stale contents."""
        dest = self.regions_dir / filename
        if dest.exists():
            try:
                if dest.samefile(blob):
                    return
            except OSError:
                pass
            # A retry may produce different bytes for the same region name.
            # Replace atomically so the stored file matches the latest upload.
            tmp_dest = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.tmp")
            try:
                try:
                    tmp_dest.hardlink_to(blob)
                except OSError:
                    shutil.copy2(blob, tmp_dest)
                tmp_dest.replace(dest)
            finally:
                tmp_dest.unlink(missing_ok=True)
        else:
            try:
                dest.hardlink_to(blob)
            except OSError:
                shutil.copy2(blob, dest)

    def write_mca_from_path(self, filename: str, source: Path, sha256: str, raw_size: int) -> tuple[str, int]:
        """Store a completed temp file with dedup. Returns (sha256, raw_size)."""
        with self._write_lock:
            blob = self._blob_path(sha256)
            if not blob.exists():
                try:
                    source.replace(blob)
                except OSError:
                    shutil.copy2(source, blob)
                    source.unlink(missing_ok=True)
            else:
                source.unlink(missing_ok=True)

            self._link_blob_to_dest(blob, filename)

        return sha256, raw_size

    def write_mca(self, filename: str, data: bytes) -> tuple[str, int]:
        """Store region file with dedup. Returns (sha256, raw_size)."""
        sha256 = hashlib.sha256(data).hexdigest()
        raw_size = len(data)

        tmp = self.temp_path(".mca.tmp")
        try:
            tmp.write_bytes(data)
            return self.write_mca_from_path(filename, tmp, sha256, raw_size)
        finally:
            tmp.unlink(missing_ok=True)

    def read_mca(self, filename: str) -> bytes | None:
        """Read region file bytes. Returns None if missing."""
        path = self.regions_dir / filename
        return path.read_bytes() if path.exists() else None

    def get_mca_path(self, filename: str) -> Path | None:
        """Return path to region file if it exists."""
        path = self.regions_dir / filename
        return path if path.exists() else None

    def get_mca_hash(self, filename: str) -> str | None:
        """Compute SHA-256 hash of a stored .mca file."""
        path = self.regions_dir / filename
        if not path.exists():
            return None
        from constants import compute_file_hash

        return compute_file_hash(path)

    def list_regions(self) -> list[str]:
        """List all stored .mca region filenames."""
        return sorted(f.name for f in self.regions_dir.iterdir() if f.suffix == ".mca")

    def total_size_mb(self) -> float:
        """Compute total storage size in MB (blobs or .mca files)."""
        blob_dir = self.regions_dir / ".blobs"
        if blob_dir.exists():
            total = sum(f.stat().st_size for f in blob_dir.iterdir() if f.is_file())
        else:
            total = sum(f.stat().st_size for f in self.regions_dir.iterdir() if f.is_file() and f.suffix == ".mca")
        return round(total / (1024 * 1024), 1)

    def compact_blobs(self) -> dict:
        """Remove unreferenced blobs."""
        blob_dir = self.regions_dir / ".blobs"
        if not blob_dir.exists():
            return {"removed": 0, "freed_mb": 0.0}

        referenced: set[str] = set()
        for f in self.regions_dir.iterdir():
            if f.is_file() and f.suffix == ".mca":
                try:
                    if f.stat().st_nlink > 1:
                        bname = f.resolve().name
                        if len(bname) == 64:
                            referenced.add(bname)
                except Exception:
                    pass

        removed = 0
        freed = 0
        for blob in blob_dir.iterdir():
            if blob.name not in referenced:
                freed += blob.stat().st_size
                blob.unlink()
                removed += 1

        logger.info("Compact blobs: removed %d, freed %.1f MB", removed, freed / (1024 * 1024))
        return {"removed": removed, "freed_mb": round(freed / (1024 * 1024), 1)}
