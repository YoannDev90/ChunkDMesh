"""Tests for the client region uploader."""

import hashlib
import json
import struct
import threading
import time
import zlib

import httpx
import zstd
from uploader import RegionUploader


def test_hover_batch_uses_one_request():
    requests = []

    def handler(request):
        requests.append(request)
        items = json.loads(zstd.decompress(request.content))
        return httpx.Response(200, json={"status": "ok", "count": len(items)})

    uploader = RegionUploader("http://server", "token")
    uploader._client.close()
    uploader._client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        result = uploader.upload_hover_batch({(1, 2): {"block": "stone"}, (3, 4): {"block": "grass"}})
    finally:
        uploader.close()

    assert result["count"] == 2
    assert len(requests) == 1
    assert requests[0].url.path == "/tiles/hover/batch"

    items = json.loads(zstd.decompress(requests[0].content))
    assert {(item["chunk_x"], item["chunk_z"]) for item in items} == {(1, 2), (3, 4)}


def test_upload_file_streams_raw_bytes_and_hashes(tmp_path):
    data = b"region-data" * 200_000
    path = tmp_path / "r.0.0.mca"
    path.write_bytes(data)
    expected_hash = hashlib.sha256(data).hexdigest()
    requests = []

    def handler(request):
        requests.append(request)
        assert request.headers["X-Content-Encoding"] == "identity"
        assert request.content == data
        return httpx.Response(200, json={"status": "received", "hash": expected_hash})

    uploader = RegionUploader("http://server", "token")
    uploader._client.close()
    uploader._client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        result = uploader.upload_file(7, path)
    finally:
        uploader.close()

    assert result["client_hash"] == expected_hash
    assert len(requests) == 1


def test_upload_tiles_batch_keeps_several_batches_in_flight(tmp_path):
    tile_paths = {}
    for index in range(120):
        path = tmp_path / f"chunk_{index}_0.png"
        path.write_bytes(b"png")
        tile_paths[path.stem] = path

    lock = threading.Lock()
    in_flight = 0
    max_in_flight = 0
    request_count = 0

    def handler(request):
        nonlocal in_flight, max_in_flight, request_count
        data = zstd.decompress(request.content)
        count = 0
        offset = 0
        while offset + 12 <= len(data):
            size = struct.unpack_from("<I", data, offset + 8)[0]
            offset += 12 + size
            count += 1
        with lock:
            request_count += 1
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
        try:
            time.sleep(0.05)
            return httpx.Response(200, json={"status": "ok", "count": count})
        finally:
            with lock:
                in_flight -= 1

    uploader = RegionUploader("http://server", "token")
    uploader._client.close()
    uploader._client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        result = uploader.upload_tiles_batch(tile_paths, tmp_path)
    finally:
        uploader.close()

    assert result == {"uploaded": 120, "errors": []}
    assert request_count == 3
    assert max_in_flight > 1


def test_zlib_chunk_format_compresses_and_hashes_raw_bytes(tmp_path):
    data = b"region-data" * 200_000
    path = tmp_path / "r.0.0.mca"
    path.write_bytes(data)
    expected_hash = hashlib.sha256(data).hexdigest()

    def handler(request):
        assert request.headers["X-Content-Encoding"] == "zlib"
        assert zlib.decompress(request.content) == data
        return httpx.Response(200, json={"status": "received", "hash": expected_hash})

    uploader = RegionUploader("http://server", "token", chunk_format="zlib")
    uploader._client.close()
    uploader._client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        result = uploader.upload_file(7, path)
    finally:
        uploader.close()

    assert result["client_hash"] == expected_hash


def test_invalid_chunk_format_falls_back_to_sha256():
    uploader = RegionUploader("http://server", "token", chunk_format=None)
    try:
        assert uploader.chunk_format == "sha256"
    finally:
        uploader.close()
