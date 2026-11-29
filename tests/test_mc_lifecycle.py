"""Tests for Minecraft server lifecycle helpers."""

from pathlib import Path

from mc_lifecycle import MCLifecycle


class FakeAssetManager:
    def __init__(self):
        self.seeds = []

    def write_server_properties(self, seed=None):
        self.seeds.append(seed)
        return Path("server.properties")


class FakeServer:
    def __init__(self, **kwargs):
        self.stopped = False
        self.started = False

    def stop(self):
        self.stopped = True

    def start(self):
        self.started = True

    def wait_until_ready(self, timeout=300):
        return True


def test_restart_for_rcon_keeps_seed(tmp_path, monkeypatch):
    import instance_runner

    monkeypatch.setattr(instance_runner, "MCServer", FakeServer)
    asset_mgr = FakeAssetManager()
    lifecycle = MCLifecycle(
        server_dir=tmp_path,
        java_bin=Path("java"),
        jar_path=Path("server.jar"),
        asset_mgr=asset_mgr,
        seed=123456,
        mc_version="1.20.4",
        log_fn=lambda *args: None,
    )
    lifecycle.server = FakeServer()
    lifecycle.start_log_stream = lambda: None

    assert lifecycle.restart_for_rcon() is True
    assert asset_mgr.seeds == [123456]
