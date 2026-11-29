"""Tests for client-side mod archive extraction."""

import zipfile
from pathlib import Path

import httpx
import pytest
from asset_manager import AssetManager


def _make_zip(path, entries):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _manager(tmp_path):
    return AssetManager("http://server", "token", work_dir=tmp_path / "work")


def test_blocks_sibling_directory_with_shared_prefix(tmp_path):
    archive = tmp_path / "mods.zip"
    _make_zip(archive, {"../mods_evil/evil.txt": b"owned"})

    with pytest.raises(RuntimeError, match="Path traversal"):
        _manager(tmp_path).extract_mods(archive, dest=tmp_path / "mods")

    assert not (tmp_path / "mods_evil" / "evil.txt").exists()


def test_blocks_absolute_paths(tmp_path):
    archive = tmp_path / "mods.zip"
    _make_zip(archive, {"/tmp/evil.txt": b"owned"})

    with pytest.raises(RuntimeError, match="Path traversal"):
        _manager(tmp_path).extract_mods(archive, dest=tmp_path / "mods")


def test_extracts_safe_entries(tmp_path):
    archive = tmp_path / "mods.zip"
    _make_zip(archive, {"good.jar": b"jar", "config/a.txt": b"a"})

    mods_dir = _manager(tmp_path).extract_mods(archive, dest=tmp_path / "mods")

    assert (mods_dir / "good.jar").read_bytes() == b"jar"
    assert (mods_dir / "config" / "a.txt").read_bytes() == b"a"


def test_p2p_download_is_used_when_available(tmp_path):
    manager = AssetManager("http://server", "token", work_dir=tmp_path / "work", use_p2p=True)

    def fake_p2p():
        path = manager.work_dir / "mods.zip"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"p2p-mods")
        return path

    manager._download_mods_p2p = fake_p2p
    assert manager.download_mods() == manager.work_dir / "mods.zip"


def test_p2p_failure_falls_back_to_http_and_seeds(tmp_path):
    manager = AssetManager("http://server", "token", work_dir=tmp_path / "work", use_p2p=True)
    called = []

    def fail_p2p():
        raise RuntimeError("libtorrent is not installed")

    def fake_http(zip_path):
        called.append(zip_path)
        zip_path.write_bytes(b"http-mods")

    manager._download_mods_p2p = fail_p2p
    manager._download_mods_http = fake_http
    manager._start_seeding = lambda: called.append("seed")

    assert manager.download_mods() == manager.work_dir / "mods.zip"
    assert called == [manager.work_dir / "mods.zip", "seed"]


def test_p2p_success_keeps_seeder_until_close(tmp_path, monkeypatch):
    import p2p

    class FakeSeeder:
        instances = []

        def __init__(self, save_path):
            self.save_path = save_path
            self.shutdown_called = False
            self.__class__.instances.append(self)

        def add_torrent(self, torrent_path):
            (Path(self.save_path) / "mods.zip").write_bytes(b"p2p-mods")
            return "mods.zip"

        def wait_for_completion(self, name, timeout):
            return True

        def shutdown(self):
            self.shutdown_called = True

    monkeypatch.setattr(p2p, "TorrentSeeder", FakeSeeder)
    manager = AssetManager("http://server", "token", work_dir=tmp_path / "work", use_p2p=True)
    manager._get = lambda path: httpx.Response(200, content=b"torrent")

    path = manager._download_mods_p2p()

    assert path == manager.work_dir / "mods.zip"
    seeder = FakeSeeder.instances[0]
    assert manager._seeder is seeder
    assert seeder.shutdown_called is False
    manager.close()
    assert seeder.shutdown_called is True
    assert manager._seeder is None
