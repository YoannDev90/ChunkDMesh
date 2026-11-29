"""Tests for the client region uploader."""

import hashlib
import json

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
