"""Client-side benchmark: generates a small zone to measure chunk generation speed."""

import queue
import secrets
import threading
import time
from pathlib import Path

import httpx


class BenchmarkRunner:
    """Runs a local chunk generation benchmark and submits results."""

    def __init__(self, server_url: str, token: str):
        self.server_url = server_url.rstrip("/")
        self.token = token
        self.headers = {"Authorization": f"Bearer {token}"}

    def run(
        self,
        java_bin: str,
        server_jar: str,
        server_dir: str,
        radius: int = 2,
        dimension: str = "overworld",
        seed: int = 12345,
    ) -> dict:
        """Run benchmark: start server, generate chunks, measure perf.

        Args:
            java_bin: Path to java binary.
            server_jar: Path to server JAR.
            server_dir: Server directory.
            radius: Generation radius in chunks.
            dimension: Dimension name.
            seed: World seed.

        Returns: Dict with chunks_per_second, duration_seconds, chunks_generated.
        """
        import subprocess

        print(f"Running benchmark: radius={radius}, seed={seed}")

        rcon_password = secrets.token_hex(16)

        from server_properties import ServerProperties

        props = ServerProperties(
            level_seed=str(seed),
            rcon_password=rcon_password,
            max_players="20",
            view_distance="8",
        )
        props.write(Path(server_dir) / "server.properties")

        cmd = [
            java_bin,
            "-Xmx2G",
            "-Xms512M",
            "-jar",
            server_jar,
            "nogui",
        ]

        start_time = time.time()
        proc = subprocess.Popen(
            cmd,
            cwd=server_dir,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )

        output: queue.Queue[str] = queue.Queue()
        drain = threading.Event()

        def _read_output():
            for line in proc.stdout:
                if not drain.is_set():
                    output.put(line)

        threading.Thread(target=_read_output, daemon=True).start()

        ready = False
        deadline = time.time() + 180
        while time.time() < deadline:
            try:
                line = output.get(timeout=1).rstrip()
            except queue.Empty:
                if proc.poll() is not None:
                    break
                continue
            if "Done" in line or "RCON listener started" in line:
                ready = True
                drain.set()
                break
            if proc.poll() is not None:
                break

        if not ready:
            drain.set()
            proc.kill()
            raise RuntimeError("Server did not start for benchmark")

        ready_time = time.time() - start_time
        print(f"  Server ready in {ready_time:.1f}s")

        rcon_port = 25575

        rcon = None
        try:
            from rcon_client import ChunkyController, RCONConnection

            rcon = RCONConnection("127.0.0.1", port=rcon_port, password=rcon_password)
            if not rcon.connect(retries=10, delay=2.0):
                print("  RCON connection failed")
                chunks_per_second = 0
                gen_duration = 0
                total_chunks = 0
                return {
                    "chunks_per_second": 0.0,
                    "duration_seconds": 0.0,
                    "chunks_generated": 0,
                }
            chunky = ChunkyController(rcon)
            start_resp = chunky.start(
                world="world",
                dimension=dimension,
                center_x=0,
                center_z=0,
                radius=radius,
                shape="square",
            )
            if "confirm" in start_resp.lower():
                rcon.run("chunky", "confirm")
                start_resp = chunky.start(
                    world="world",
                    dimension=dimension,
                    center_x=0,
                    center_z=0,
                    radius=radius,
                    shape="square",
                )
            if any(marker in start_resp.lower() for marker in ("unknown", "not running", "error")):
                raise RuntimeError(f"Chunky did not start: {start_resp}")

            gen_start = time.time()
            time.sleep(1)
            while True:
                resp = chunky.status()
                if "not running" in resp.lower() or "done" in resp.lower():
                    break
                time.sleep(0.5)
                elapsed = time.time() - gen_start
                if elapsed > 120:
                    chunky.cancel()
                    break

            gen_duration = time.time() - gen_start
            total_chunks = (radius * 2 + 1) ** 2
            chunks_per_second = total_chunks / gen_duration if gen_duration > 0 else 0

        except Exception as e:
            print(f"  Benchmark failed: {e}")
            chunks_per_second = 0
            gen_duration = 0
            total_chunks = 0
        finally:
            if rcon is not None:
                rcon.disconnect()
            try:
                proc.stdin.write("stop\n")
                proc.stdin.flush()
                proc.wait(timeout=15)
            except (BrokenPipeError, OSError, subprocess.TimeoutExpired):
                proc.kill()

        result = {
            "chunks_per_second": round(chunks_per_second, 2),
            "duration_seconds": round(gen_duration, 2),
            "chunks_generated": total_chunks,
        }
        print(f"  Result: {chunks_per_second:.1f} chunks/s ({total_chunks} in {gen_duration:.1f}s)")
        return result

    def submit(self, result: dict) -> dict:
        """Submit benchmark result to server.

        Args:
            result: Benchmark result dict.

        Returns: Server response dict.
        """
        with httpx.Client(follow_redirects=True, timeout=30) as client:
            resp = client.post(
                f"{self.server_url}/benchmark",
                json=result,
                headers=self.headers,
            )
            resp.raise_for_status()
            return resp.json()
