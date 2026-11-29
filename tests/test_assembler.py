"""Tests for validated-region assembly."""

import pytest
from assembler import RegionAssembler
from db import Batch, Client, Task, Validation, World, get_db_session, init_db
from sqlalchemy import delete


@pytest.fixture(autouse=True)
async def clean_db():
    await init_db()
    async with get_db_session() as session:
        await session.execute(delete(Validation))
        await session.execute(delete(Batch))
        await session.execute(delete(Task))
        await session.execute(delete(World))
        await session.execute(delete(Client))
        await session.commit()
    yield


async def _seed_batches() -> None:
    async with get_db_session() as session:
        world = World(name="assemble-world", seed=1)
        session.add(world)
        await session.flush()
        session.add_all(
            [
                Batch(world_id=world.id, region_x=0, region_z=0, status="completed"),
                Batch(world_id=world.id, region_x=1, region_z=1, status="hash_error"),
                Batch(world_id=world.id, region_x=2, region_z=2, status="validated"),
            ]
        )
        await session.commit()


def _write_regions(regions_dir):
    regions_dir.mkdir(parents=True, exist_ok=True)
    for name in ("r.0.0.mca", "r.1.1.mca", "r.2.2.mca"):
        (regions_dir / name).write_bytes(name.encode())


def _assembled_names(exports_dir):
    region_dir = exports_dir / "assemble-world" / "world" / "region"
    return {path.name for path in region_dir.glob("*.mca")}


async def test_only_successful_batches_are_assembled(tmp_path):
    await _seed_batches()
    regions_dir = tmp_path / "regions"
    _write_regions(regions_dir)

    assembler = RegionAssembler(
        "assemble-world",
        exports_dir=tmp_path / "exports",
        regions_dir=regions_dir,
        verification=False,
    )
    result = await assembler.assemble()

    assert _assembled_names(tmp_path / "exports") == {"r.0.0.mca", "r.2.2.mca"}
    assert result["total"] == 2


async def test_verification_requires_validated_batches(tmp_path):
    await _seed_batches()
    regions_dir = tmp_path / "regions"
    _write_regions(regions_dir)

    assembler = RegionAssembler(
        "assemble-world",
        exports_dir=tmp_path / "exports",
        regions_dir=regions_dir,
        verification=True,
    )
    await assembler.assemble()

    assert _assembled_names(tmp_path / "exports") == {"r.2.2.mca"}


async def test_stale_export_files_are_removed(tmp_path):
    await _seed_batches()
    regions_dir = tmp_path / "regions"
    _write_regions(regions_dir)
    region_dir = tmp_path / "exports" / "assemble-world" / "world" / "region"
    region_dir.mkdir(parents=True)
    (region_dir / "r.9.9.mca").write_bytes(b"stale")

    assembler = RegionAssembler(
        "assemble-world",
        exports_dir=tmp_path / "exports",
        regions_dir=regions_dir,
        verification=False,
    )
    await assembler.assemble()

    assert "r.9.9.mca" not in _assembled_names(tmp_path / "exports")


async def test_metadata_is_copied_into_export(tmp_path):
    await _seed_batches()
    regions_dir = tmp_path / "regions"
    _write_regions(regions_dir)
    metadata_dir = tmp_path / "metadata"
    metadata_dir.mkdir()
    (metadata_dir / "level.dat").write_bytes(b"level")
    (metadata_dir / "data").mkdir()
    (metadata_dir / "data" / "idcounts.dat").write_bytes(b"data")

    assembler = RegionAssembler(
        "assemble-world",
        exports_dir=tmp_path / "exports",
        regions_dir=regions_dir,
        metadata_dir=metadata_dir,
    )
    await assembler.assemble()

    world_root = tmp_path / "exports" / "assemble-world" / "world"
    assert (world_root / "level.dat").read_bytes() == b"level"
    assert (world_root / "data" / "idcounts.dat").read_bytes() == b"data"


async def test_nether_regions_are_assembled_in_dimension_dir(tmp_path):
    await _seed_batches()
    regions_dir = tmp_path / "regions"
    _write_regions(regions_dir)

    assembler = RegionAssembler(
        "assemble-world",
        exports_dir=tmp_path / "exports",
        regions_dir=regions_dir,
        dimension="nether",
        metadata_dir=tmp_path / "missing",
    )
    await assembler.assemble()

    region_dir = tmp_path / "exports" / "assemble-world" / "world" / "DIM-1" / "region"
    assert {path.name for path in region_dir.glob("*.mca")} == {"r.0.0.mca", "r.2.2.mca"}


async def test_export_archive_contains_metadata_and_regions(tmp_path):
    from exporter import ExportManager

    world_dir = tmp_path / "exports" / "assemble-world"
    region_dir = world_dir / "world" / "region"
    region_dir.mkdir(parents=True)
    (region_dir / "r.0.0.mca").write_bytes(b"region")
    (world_dir / "world" / "level.dat").write_bytes(b"level")

    archive = ExportManager("assemble-world", exports_dir=tmp_path / "exports").export()

    import tarfile

    with tarfile.open(archive, "r:gz") as tar:
        names = set(tar.getnames())
    assert "assemble-world/world/region/r.0.0.mca" in names
    assert "assemble-world/world/level.dat" in names
