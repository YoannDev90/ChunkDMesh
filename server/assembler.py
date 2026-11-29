import logging
import shutil
from pathlib import Path

from db import Batch, World, get_db_session
from sqlalchemy import select
from storage_manager import REGIONS_DIR, WORLD_META_DIR

logger = logging.getLogger(__name__)

EXPORTS_DIR = Path(__file__).resolve().parent.parent / "data" / "exports"


class RegionAssembler:
    """Assemble validated region files from flat storage into an export dir.

    Only batches that belong to the configured world and reached a successful
    final state are copied. With verification enabled, only ``validated``
    batches qualify; otherwise ``completed`` (or ``validated``) do.
    """

    def __init__(
        self,
        world_name: str,
        exports_dir: Path = EXPORTS_DIR,
        regions_dir: Path = REGIONS_DIR,
        verification: bool = False,
        dimension: str = "overworld",
        metadata_dir: Path | None = None,
    ):
        """Initialize assembler for given world name."""
        self.world_name = world_name
        self.exports_dir = exports_dir
        self.regions_dir = regions_dir
        self.verification = verification
        self.dimension = dimension
        self.metadata_dir = metadata_dir if metadata_dir is not None else WORLD_META_DIR / world_name
        self.world_dir = exports_dir / world_name
        self.world_root = self.world_dir / "world"
        self.region_dir = self.world_root / self._dimension_subdir(dimension) / "region"

    @staticmethod
    def _dimension_subdir(dimension: str) -> str:
        """Map a Chunky dimension name to its Minecraft world subdirectory."""
        if dimension in ("nether", "the_nether", "minecraft:the_nether"):
            return "DIM-1"
        if dimension in ("end", "the_end", "minecraft:the_end"):
            return "DIM1"
        return ""

    async def _expected_filenames(self) -> set[str]:
        """Return the region filenames that are valid for this world."""
        statuses = ["validated"] if self.verification else ["completed", "validated"]
        async with get_db_session() as session:
            world_result = await session.execute(select(World).where(World.name == self.world_name).limit(1))
            world = world_result.scalar_one_or_none()
            if not world:
                return set()

            rows = (
                await session.execute(
                    select(Batch.region_x, Batch.region_z)
                    .where(Batch.world_id == world.id, Batch.status.in_(statuses))
                    .distinct()
                )
            ).all()
        return {f"r.{row.region_x}.{row.region_z}.mca" for row in rows}

    async def assemble(self) -> dict:
        """Copy validated region files for the world into the export dir."""
        expected = await self._expected_filenames()
        self.region_dir.mkdir(parents=True, exist_ok=True)

        if self.metadata_dir.exists():
            shutil.copytree(self.metadata_dir, self.world_root, dirs_exist_ok=True)

        # Drop files that are no longer part of the validated set.
        for stale in self.region_dir.glob("*.mca"):
            if stale.name not in expected:
                stale.unlink(missing_ok=True)

        errors: list[str] = []
        missing: list[str] = []
        assembled = 0

        for filename in sorted(expected):
            source = self.regions_dir / filename
            if not source.exists():
                missing.append(filename)
                continue

            dest = self.region_dir / filename
            if dest.exists():
                continue
            try:
                dest.hardlink_to(source)
            except OSError:
                try:
                    shutil.copy2(source, dest)
                except Exception as e:
                    errors.append(f"{filename}: {e}")
                    continue
            assembled += 1

        logger.info(
            "Assembled %d/%d validated regions to %s (missing=%d, errors=%d)",
            assembled,
            len(expected),
            self.region_dir,
            len(missing),
            len(errors),
        )
        return {
            "assembled": assembled,
            "total": len(expected),
            "missing": missing[:10],
            "errors": errors[:10],
        }

    def get_progress(self) -> dict:
        """Return assembly progress: file count and total size."""
        if not self.region_dir.exists():
            return {"total_files": 0, "total_size_mb": 0.0}
        files = list(self.region_dir.glob("*.mca"))
        size_mb = sum(f.stat().st_size for f in files) / (1024 * 1024)
        return {"total_files": len(files), "total_size_mb": round(size_mb, 1)}
