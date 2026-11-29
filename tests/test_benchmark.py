"""Tests for the client generation benchmark."""

import io

from benchmark import BenchmarkRunner


class FakeProcess:
    def __init__(self, *args, **kwargs):
        self.stdin = io.StringIO()
        self.stdout = io.StringIO('[Server] Done (1.0s)! For help, type "help"\n')
        self.killed = False
        self.waited = False

    def poll(self):
        return None

    def wait(self, timeout=None):
        self.waited = True
        return 0

    def kill(self):
        self.killed = True


class FakeRcon:
    instances = []

    def __init__(self, *args, **kwargs):
        self.commands = []
        self.disconnected = False
        self.__class__.instances.append(self)

    def connect(self, retries=10, delay=2.0):
        return True

    def run(self, command, *args):
        self.commands.append((command, *args))
        return "ok"

    def disconnect(self):
        self.disconnected = True


class FakeChunky:
    start_calls = []

    def __init__(self, rcon):
        self.rcon = rcon

    def start(self, **kwargs):
        self.__class__.start_calls.append(kwargs)
        return "Chunky task started"

    def status(self):
        return "Chunky task is done"

    def cancel(self):
        return "cancelled"


def test_benchmark_uses_chunky_controller(monkeypatch, tmp_path):
    import subprocess

    import rcon_client

    monkeypatch.setattr(subprocess, "Popen", FakeProcess)
    monkeypatch.setattr(rcon_client, "RCONConnection", FakeRcon)
    monkeypatch.setattr(rcon_client, "ChunkyController", FakeChunky)

    result = BenchmarkRunner("http://server", "token").run(
        "java",
        "server.jar",
        str(tmp_path),
        radius=2,
        dimension="overworld",
        seed=1,
    )

    assert FakeChunky.start_calls == [
        {
            "world": "world",
            "dimension": "overworld",
            "center_x": 0,
            "center_z": 0,
            "radius": 2,
            "shape": "square",
        }
    ]
    assert result["chunks_generated"] == 25
    assert result["chunks_per_second"] > 0
    assert result["duration_seconds"] > 0
    assert FakeRcon.instances[-1].disconnected is True
