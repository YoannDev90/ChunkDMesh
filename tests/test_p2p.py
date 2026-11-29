"""Tests for the server-side bencode encoder and torrent creation."""

import p2p_server


def test_byte_values_are_length_prefixed():
    assert p2p_server._encode_dict({"pieces": b"\x01\x02"}) == b"d6:pieces2:\x01\x02e"


def test_dict_keys_are_sorted():
    assert p2p_server._encode_dict({"b": 1, "a": 2}) == b"d1:ai2e1:bi1ee"


def test_list_encoding():
    assert p2p_server._encode_list(["a", 1]) == b"l1:ai1ee"


def test_create_torrent_is_canonical_bencode(tmp_path, monkeypatch):
    monkeypatch.setattr(p2p_server, "TORRENTS_DIR", tmp_path)
    source = tmp_path / "mods.zip"
    source.write_bytes(b"hello world")

    torrent = p2p_server.create_torrent(source, piece_size=4)
    data = torrent.read_bytes()

    assert data.startswith(b"d8:announce")
    # 11 bytes / 4-byte pieces = 3 SHA-1 digests = 60 bytes.
    assert b"6:pieces60:" in data
    assert data.endswith(b"e")
