from __future__ import annotations

import logging
import tarfile
import time
from pathlib import Path

logger = logging.getLogger(__name__)

EXPORTS_DIR = Path(__file__).resolve().parent.parent / "data" / "exports"


class ExportManager:
    """Manage .tar.gz archive creation and listing for world exports."""

    def __init__(self, world_name: str, exports_dir: Path = EXPORTS_DIR):
        """Initialize export manager for given world name."""
        self.world_name = world_name
        self.exports_dir = exports_dir
        self.world_dir = exports_dir / world_name

    def export(self) -> Path:
        """Create .tar.gz archive of assembled region files. Returns archive path."""
        if not self.world_dir.exists():
            raise FileNotFoundError(f"World directory not found: {self.world_dir}")

        if not list(self.world_dir.rglob("*.mca")):
            raise FileNotFoundError("No .mca files found in the exported world")

        timestamp = int(time.time())
        archive_name = f"{self.world_name}_{timestamp}.tar.gz"
        archive_path = self.exports_dir / archive_name

        logger.info("Creating archive: %s", archive_path)

        with tarfile.open(archive_path, "w:gz") as tar:
            for world_file in sorted(self.world_dir.rglob("*")):
                if not world_file.is_file():
                    continue
                arcname = f"{self.world_name}/{world_file.relative_to(self.world_dir).as_posix()}"
                tar.add(world_file, arcname=arcname)

        size_mb = archive_path.stat().st_size / (1024 * 1024)
        logger.info("Archive created: %s (%.2f MB)", archive_path, size_mb)

        return archive_path

    def list_archives(self) -> list[dict]:
        """List available export archives sorted newest first."""
        archives = []
        for f in self.exports_dir.glob(f"{self.world_name}_*.tar.gz"):
            archives.append(
                {
                    "name": f.name,
                    "path": str(f),
                    "size_mb": round(f.stat().st_size / (1024 * 1024), 2),
                }
            )
        return sorted(archives, key=lambda x: x["name"], reverse=True)

    def get_latest_archive(self) -> Path | None:
        """Return path to most recent archive, or None."""
        archives = self.list_archives()
        if archives:
            return Path(archives[0]["path"])
        return None

    def delete_archive(self, archive_name: str) -> bool:
        """Delete an export archive by name. Returns True if deleted."""
        archive_path = self.exports_dir / archive_name
        if archive_path.exists() and archive_path.parent == self.exports_dir:
            archive_path.unlink()
            logger.info("Deleted archive: %s", archive_path)
            return True
        return False
