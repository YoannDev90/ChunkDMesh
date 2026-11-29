"""Tests for the client region uploader."""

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
