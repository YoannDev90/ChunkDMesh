"""Tests for storage manager dedup and thread safety."""

import hashlib

from storage_manager import ChunkStorage


class TestChunkStorage:
    def test_write_and_read(self, tmp_path):
        storage = ChunkStorage(tmp_path)
        sha, size = storage.write_mca("r.0.0.mca", b"test data")
        assert len(sha) == 64
        assert size == 9
        data = storage.read_mca("r.0.0.mca")
        assert data == b"test data"

    def test_write_from_path_moves_temp_and_dedups(self, tmp_path):
        storage = ChunkStorage(tmp_path)
        source = storage.temp_path(".mca.tmp")
        source.write_bytes(b"streamed data")
        digest = hashlib.sha256(b"streamed data").hexdigest()

        sha, size = storage.write_mca_from_path("r.2.2.mca", source, digest, 13)

        assert (sha, size) == (digest, 13)
        assert not source.exists()
        assert (tmp_path / "r.2.2.mca").read_bytes() == b"streamed data"

        duplicate = storage.temp_path(".mca.tmp")
        duplicate.write_bytes(b"streamed data")
        storage.write_mca_from_path("r.3.3.mca", duplicate, digest, 13)
        assert not duplicate.exists()
        assert (tmp_path / "r.2.2.mca").stat().st_nlink >= 2

    def test_dedup_creates_hardlink(self, tmp_path):
        storage = ChunkStorage(tmp_path)
        storage.write_mca("r.0.0.mca", b"dedup test")
        storage.write_mca("r.1.1.mca", b"dedup test")
        p1 = tmp_path / "r.0.0.mca"
        p2 = tmp_path / "r.1.1.mca"
        assert p1.stat().st_nlink >= 2
        assert p2.stat().st_nlink >= 2

    def test_read_nonexistent(self, tmp_path):
        storage = ChunkStorage(tmp_path)
        assert storage.read_mca("nope.mca") is None

    def test_list_regions(self, tmp_path):
        storage = ChunkStorage(tmp_path)
        storage.write_mca("r.0.0.mca", b"data1")
        storage.write_mca("r.1.0.mca", b"data2")
        regions = storage.list_regions()
        assert "r.0.0.mca" in regions
        assert "r.1.0.mca" in regions


def test_storage_quota_rejects_when_full(monkeypatch):
    import pytest
    from fastapi import HTTPException
    from routes import tasks

    class FullStorage:
        def total_size_mb(self):
            return 10.0

    monkeypatch.setattr(tasks, "MAX_STORAGE_MB", 5)
    with pytest.raises(HTTPException) as exc:
        tasks._enforce_storage_quota(FullStorage())
    assert exc.value.status_code == 507


def test_storage_quota_is_disabled_by_default(monkeypatch):
    from routes import tasks

    class FullStorage:
        def total_size_mb(self):
            return 10.0

    monkeypatch.setattr(tasks, "MAX_STORAGE_MB", 0)
    tasks._enforce_storage_quota(FullStorage())
