"""RED: the remote client build is Pyodide-free and ships a WS-only page.

The no-Pyodide requirement is a hard gate: the browser must make zero Pyodide
network fetches. The test fails today because the build command and the
client artifacts don't exist yet.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_remote_client_build_is_pyodide_free() -> None:
    from luvatrix_core.platform.web.remote_server import build_remote_client

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "client"
        build_remote_client(out)
        # The page and all shipped JS must contain no Pyodide references.
        for path in out.rglob("*.js"):
            assert "pyodide" not in path.read_text(encoding="utf-8").lower(), path
        for path in out.rglob("*.html"):
            assert "pyodide" not in path.read_text(encoding="utf-8").lower(), path
        html = (out / "index.html").read_text(encoding="utf-8")
        assert "WebSocket" in html
        # The client reuses the existing renderer/input contracts.
        shipped = [p.name for p in out.rglob("*.js")]
        assert any("render" in name or "client" in name for name in shipped)


def test_remote_client_assets_reuse_web_renderer() -> None:
    from luvatrix_core.platform.web.remote_server import build_remote_client

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "client"
        build_remote_client(out)
        shipped = "\n".join(p.read_text(encoding="utf-8") for p in out.rglob("*.js"))
        # The command-buffer opcodes the app emits are understood by the shipped JS.
        assert "OPCODES" in shipped or "opcode" in shipped.lower()


def test_main_cli_exposes_serve_web_remote() -> None:
    result = subprocess.run(
        [sys.executable, "main.py", "--help"],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        timeout=120,
    )
    assert "serve-web-remote" in result.stdout, result.stdout[-400:]


def test_remote_client_ships_input_on_touch_and_pointer_events() -> None:
    from luvatrix_core.platform.web.remote_server import build_remote_client

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "client"
        build_remote_client(out)
        glue = (out / "client.js").read_text(encoding="utf-8")
        # Touch/pointer snapshots must ship in the same tick the adapter
        # records them: on WebKit the 33ms interval can race endFrame and
        # drop the tap state entirely (taps silently doing nothing).
        for event in ("touchstart", "touchend", "pointerdown"):
            needle = f'canvas.addEventListener("{event}", () => sendInput()'
            assert needle in glue, f"shipped client does not ship input on {event}"


def test_remote_client_dev_gate_accepts_hash_param() -> None:
    from luvatrix_core.platform.web.remote_server import build_remote_client

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "client"
        build_remote_client(out)
        glue = (out / "client.js").read_text(encoding="utf-8")
        # In-app browsers can strip the query string; #dev=taps must also
        # activate the dev tap indicator.
        assert "location.search" in glue, "query-string dev gate missing"
        assert "location.hash" in glue, "hash dev gate missing"

def test_remote_client_wires_device_pixel_ratio() -> None:
    """RED: the thin client must render into a DPR-scaled backing store.

    A 3x phone upscales a 1x backing store into a pixelated blur; the client
    must scale the canvas backing store by devicePixelRatio, keep the
    CSS->scene input mapping DPR-independent, and position the keyboard proxy
    from the server scene size rather than the backing store.
    """
    from luvatrix_core.platform.web.remote_server import build_remote_client

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "client"
        build_remote_client(out)
        glue = (out / "client.js").read_text(encoding="utf-8")
        assert "devicePixelRatio" in glue, "client must read the device pixel ratio"
        assert "setSceneSize" in glue, "client must keep input mapping DPR-independent"
        assert "renderer.render(frame, { dpr })" in glue, "render must receive the dpr"
        assert "sceneWidth" in glue, "keyboard proxy positioning must use scene size"
