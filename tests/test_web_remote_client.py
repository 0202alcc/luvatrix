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