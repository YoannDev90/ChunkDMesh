"""Tests for client-side mod archive extraction."""

import zipfile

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
