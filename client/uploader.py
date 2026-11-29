from __future__ import annotations

import hashlib
import json
import struct
import tarfile
import tempfile
import time
import zlib
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import httpx
import zstd

_BATCH_SIZE = 50
_UPLOAD_WORKERS = 4
_SUPPORTED_CHUNK_FORMATS = {"sha256", "raw", "zlib", "zstd"}


class RegionUploader:
    """Handles .mca file upload, hashing, and tile upload to server."""

    def __init__(self, server_url: str, token: str, chunk_format: str = "sha256"):
        self.server_url = server_url.rstrip("/")
        self.token = token
        self.headers = {"Authorization": f"Bearer {token}"}
        normalized = str(chunk_format or "sha256").lower()
        self.chunk_format = normalized if normalized in _SUPPORTED_CHUNK_FORMATS else "sha256"
        self._client = httpx.Client(follow_redirects=True, timeout=120)

    def close(self) -> None:
        """Close the shared HTTP connection pool."""
        self._client.close()

    def __enter__(self) -> RegionUploader:
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def collect_mca_files(self, region_dir: Path) -> list[Path]:
        """List .mca files in region directory.

        Args:
            region_dir: Path to region directory.

        Returns: Sorted list of .mca file paths.
        """
        return sorted(region_dir.glob("*.mca"))

    def compute_hashes(self, mca_files: list[Path]) -> dict[str, str]:
        """Compute SHA-256 hashes for .mca files.

        Args:
            mca_files: List of .mca file paths.

        Returns: Dict mapping filename to hex digest.
        """
        hashes = {}
        for f in mca_files:
            sha256 = hashlib.sha256()
            with open(f, "rb") as fh:
                for chunk in iter(lambda: fh.read(1024 * 64), b""):
                    sha256.update(chunk)
            hashes[f.name] = sha256.hexdigest()
        return hashes

    def compress_zstd(self, data: bytes, level: int = 3) -> bytes:
        """Compress data using Zstandard.

        Args:
            data: Raw bytes to compress.
            level: Compression level.

        Returns: Compressed bytes.
        """
        return zstd.compress(data, level)

    @staticmethod
    def _iter_file(path: Path, hasher):
        """Yield file chunks while updating a SHA-256 hasher."""
        with path.open("rb") as fh:
            while chunk := fh.read(1024 * 1024):
                hasher.update(chunk)
                yield chunk

    def _encode_upload(self, mca_path: Path) -> tuple[bytes | None, str, str]:
        """Return (body, content_encoding, sha256); identity is streamed."""
        if self.chunk_format in ("sha256", "raw"):
            return None, "identity", ""
        raw = mca_path.read_bytes()
        sha256 = hashlib.sha256(raw).hexdigest()
        if self.chunk_format == "zlib":
            return zlib.compress(raw, 6), "zlib", sha256
        return self.compress_zstd(raw), "zstd", sha256

    def upload_file(self, batch_id: int, mca_path: Path, attempts: int = 3) -> dict:
        """Upload a .mca file using the configured chunk format."""
        for attempt in range(1, attempts + 1):
            body, encoding, client_hash = self._encode_upload(mca_path)
            hasher = None
            if body is None:
                hasher = hashlib.sha256()
                body = self._iter_file(mca_path, hasher)
            try:
                resp = self._client.put(
                    f"{self.server_url}/tasks/upload/{batch_id}",
                    content=body,
                    headers={
                        **self.headers,
                        "Content-Type": "application/octet-stream",
                        "Content-Encoding": encoding,
                        "X-Content-Encoding": encoding,
                        "X-Filename": mca_path.name,
                    },
                    timeout=120,
                )
                resp.raise_for_status()
                result = resp.json()
                result["client_hash"] = hasher.hexdigest() if hasher else client_hash
                return result
            except (httpx.HTTPError, OSError):
                if attempt == attempts:
                    raise
                time.sleep(2 ** (attempt - 1))
        raise RuntimeError("unreachable")

    def submit_hashes(self, batch_id: int, chunk_hashes: dict[str, str], attempts: int = 3) -> dict:
        """Submit file hashes to server for batch completion.

        Args:
            batch_id: Batch ID.
            chunk_hashes: Dict mapping filename to SHA-256 hash.

        Returns: Server response dict.
        """
        for attempt in range(1, attempts + 1):
            try:
                resp = self._client.post(
                    f"{self.server_url}/tasks/submit",
                    json={"batch_id": batch_id, "chunk_hashes": chunk_hashes},
                    headers=self.headers,
                    timeout=30,
                )
                resp.raise_for_status()
                return resp.json()
            except httpx.HTTPError:
                if attempt == attempts:
                    raise
                time.sleep(2 ** (attempt - 1))
        raise RuntimeError("unreachable")

    @staticmethod
    def _metadata_filter(tarinfo):
        """Keep world metadata while excluding region files already uploaded."""
        parts = Path(tarinfo.name).parts
        if "region" in parts or tarinfo.name.endswith("session.lock"):
            return None
        return tarinfo

    def upload_world_metadata(self, server_dir: Path) -> dict:
        """Upload level.dat, data, entities, poi and DIM* files as one tar.gz."""
        world_dir = server_dir / "world"
        if not world_dir.exists():
            raise FileNotFoundError(f"World directory not found: {world_dir}")

        with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as temp_file:
            archive_path = Path(temp_file.name)
        try:
            with tarfile.open(archive_path, "w:gz") as archive:
                for entry in ("level.dat", "data", "entities", "poi", "DIM-1", "DIM1", "datapacks"):
                    path = world_dir / entry
                    if path.exists():
                        archive.add(path, arcname=entry, filter=self._metadata_filter)

            with archive_path.open("rb") as body:
                resp = self._client.put(
                    f"{self.server_url}/tasks/world/metadata",
                    content=body,
                    headers={**self.headers, "Content-Type": "application/gzip"},
                    timeout=300,
                )
            resp.raise_for_status()
            return resp.json()
        finally:
            archive_path.unlink(missing_ok=True)

    def report_failure(self, batch_id: int, reason: str) -> dict:
        """Report a failed batch so the server can requeue it."""
        resp = self._client.post(
            f"{self.server_url}/tasks/fail",
            json={"batch_id": batch_id, "reason": reason},
            headers=self.headers,
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json()

    @staticmethod
    def _make_binary_payload(tiles: list[tuple[int, int, bytes]]) -> bytes:
        """Pack tiles into binary format: (chunk_x:i32, chunk_z:i32, size:u32, png_data)..."""
        buf = bytearray()
        for cx, cz, png in tiles:
            buf.extend(struct.pack("<iiI", cx, cz, len(png)))
            buf.extend(png)
        return bytes(buf)

    def _upload_batch(self, tiles: list[tuple[int, int, bytes]]) -> dict:
        """Send a batch of tiles to the server."""
        payload = self._make_binary_payload(tiles)
        compressed = self.compress_zstd(payload)

        resp = self._client.put(
            f"{self.server_url}/tiles/upload/batch",
            content=compressed,
            headers={**self.headers, "Content-Type": "application/octet-stream"},
            timeout=120,
        )
        resp.raise_for_status()
        return resp.json()

    def upload_tiles_batch(self, tile_paths: dict[str, Path], output_dir: Path) -> dict:
        """Upload multiple PNG tiles in batches, keeping several in flight."""
        uploaded = 0
        errors: list[str] = []
        pending: list[tuple[int, int, bytes]] = []

        def collect(futures: list[tuple[Future[dict], int]]) -> None:
            nonlocal uploaded
            for future, count in futures:
                try:
                    result = future.result()
                    uploaded += result.get("count", count)
                except Exception as e:
                    errors.append(f"batch of {count}: {e}")

        with ThreadPoolExecutor(max_workers=_UPLOAD_WORKERS) as pool:
            in_flight: list[tuple[Future[dict], int]] = []

            def submit(batch: list[tuple[int, int, bytes]]) -> None:
                in_flight.append((pool.submit(self._upload_batch, batch), len(batch)))
                if len(in_flight) >= _UPLOAD_WORKERS:
                    collect(in_flight)
                    in_flight.clear()

            for stem, png_path in tile_paths.items():
                parts = stem.split("_")
                if len(parts) != 3:
                    continue
                try:
                    chunk_x = int(parts[1])
                    chunk_z = int(parts[2])
                except ValueError:
                    continue

                pending.append((chunk_x, chunk_z, png_path.read_bytes()))
                if len(pending) >= _BATCH_SIZE:
                    submit(pending)
                    pending = []

            if pending:
                submit(pending)
            collect(in_flight)

        return {"uploaded": uploaded, "errors": errors}

    def upload_hover_data(self, chunk_x: int, chunk_z: int, terrain: dict) -> dict:
        """Upload hover/terrain JSON data for a chunk."""
        return self.upload_hover_batch({(chunk_x, chunk_z): terrain})

    def upload_hover_batch(self, hover_data: dict[tuple[int, int], dict]) -> dict:
        """Upload hover data for many chunks in one request."""
        payload = [
            {"chunk_x": chunk_x, "chunk_z": chunk_z, "terrain": terrain}
            for (chunk_x, chunk_z), terrain in hover_data.items()
        ]
        compressed = self.compress_zstd(json.dumps(payload, separators=(",", ":")).encode())

        resp = self._client.put(
            f"{self.server_url}/tiles/hover/batch",
            content=compressed,
            headers={
                **self.headers,
                "Content-Type": "application/octet-stream",
            },
            timeout=120,
        )
        resp.raise_for_status()
        return resp.json()

    def upload_batch(
        self,
        batch_id: int,
        region_dir: Path,
        region_coords: list[tuple[int, int]],
    ) -> dict:
        """Upload all .mca files in region and submit hashes.

        Args:
            batch_id: Batch ID.
            region_dir: Region directory path.
            region_coords: List of (rx, rz) region coordinates.

        Returns: Dict with upload results.

        Raises: FileNotFoundError if no .mca files found.
        """
        mca_files = self.collect_mca_files(region_dir)

        if not mca_files:
            raise FileNotFoundError(f"No .mca files found in {region_dir}")

        print(f"Found {len(mca_files)} .mca files")

        hashes: dict[str, str] = {}
        for mca in mca_files:
            name = mca.name
            print(f"Uploading {name} ({mca.stat().st_size} bytes)...")
            result = self.upload_file(batch_id, mca)
            hashes[name] = result["client_hash"]
            print(f"  -> {result}")

        print("Submitting hashes...")
        submit_result = self.submit_hashes(batch_id, hashes)
        print(f"Submit result: {submit_result}")

        return {
            "batch_id": batch_id,
            "files_uploaded": len(mca_files),
            "hashes": hashes,
            "submit_result": submit_result,
        }
