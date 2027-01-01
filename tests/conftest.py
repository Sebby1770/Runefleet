"""Shared fixtures for Studio integration tests."""

import socket
import threading
import time

import pytest


@pytest.fixture
def demo_url(tmp_path):
    pytest.importorskip("fastapi")
    uvicorn = pytest.importorskip("uvicorn")
    from runefleet.demo import _seed
    from runefleet.studio import create_studio_app
    from runefleet.workspace import StudioSettings

    app = create_studio_app(settings=StudioSettings(database=tmp_path / "demo.db"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, loop="asyncio", ws="none", log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            until = time.monotonic() + 10
            while not server.started:
                assert thread.is_alive() and time.monotonic() < until
                time.sleep(0.01)
            _seed(port)
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()
