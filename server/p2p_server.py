"""Server-side torrent file creation for mods.zip distribution."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

TORRENTS_DIR = Path(__file__).resolve().parent.parent / "data" / "torrents"


def _ensure_dir():
    TORRENTS_DIR.mkdir(parents=True, exist_ok=True)


def _hash_file(path: Path, piece_size: int = 256 * 1024) -> bytes:
    """Compute concatenated SHA-1 hashes of file pieces for torrent."""
    pieces = b""
    with open(path, "rb") as f:
        while True:
            data = f.read(piece_size)
            if not data:
                break
            pieces += hashlib.sha1(data).digest()
    return pieces


def _encode_bytes(data: bytes) -> bytes:
    """Bencode-encode a byte string."""
    return str(len(data)).encode() + b":" + data


def _encode_int(n: int) -> bytes:
    """Bencode-encode an integer."""
    return b"i" + str(n).encode() + b"e"


def _encode_string(s: str) -> bytes:
    return _encode_bytes(s.encode())


def _encode_list(items: list) -> bytes:
    """Bencode-encode a list."""
    return b"l" + b"".join(_encode_value(item) for item in items) + b"e"


def _key_bytes(key) -> bytes:
    return key.encode() if isinstance(key, str) else key


def _encode_dict(d: dict) -> bytes:
    """Bencode-encode a dictionary with sorted byte-string keys."""
    result = b"d"
    for key, value in sorted(d.items(), key=lambda item: _key_bytes(item[0])):
        result += _encode_bytes(_key_bytes(key))
        result += _encode_value(value)
    return result + b"e"


def _encode_value(value) -> bytes:
    """Bencode-encode any supported value."""
    if isinstance(value, bytes):
        return _encode_bytes(value)
    if isinstance(value, bool):
        return _encode_int(int(value))
    if isinstance(value, int):
        return _encode_int(value)
    if isinstance(value, str):
        return _encode_string(value)
    if isinstance(value, (list, tuple)):
        return _encode_list(list(value))
    if isinstance(value, dict):
        return _encode_dict(value)
    raise TypeError(f"Cannot bencode {type(value).__name__}")


def create_torrent(
    file_path: Path,
    trackers: list[str] | None = None,
    piece_size: int = 256 * 1024,
) -> Path:
    """Create a .torrent file for P2P distribution of mods.zip."""
    if trackers is None:
        trackers = ["udp://tracker.opentrackr.org:1337/announce"]

    _ensure_dir()

    file_size = file_path.stat().st_size
    pieces = _hash_file(file_path, piece_size)

    info = {
        "name": file_path.name,
        "piece length": piece_size,
        "length": file_size,
        "pieces": pieces,
    }

    torrent = {
        "announce": trackers[0],
        "announce-list": [trackers],
        "created by": "ChunkDMesh",
        "creation date": int(time.time()),
        "info": info,
    }

    torrent_path = TORRENTS_DIR / (file_path.stem + ".torrent")
    with open(torrent_path, "wb") as f:
        f.write(_encode_dict(torrent))

    return torrent_path
