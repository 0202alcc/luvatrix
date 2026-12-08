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


def test_remote_client_injects_app_fonts() -> None:
    """RED: the thin client page must register the app's bundled fonts.

    The /app/ route serves the app's own assets, but nothing injected
    @font-face rules, so canvas text fell back to monospace on devices
    without the family installed. The build generates one @font-face per
    bundled font file (family from the stem, weight from a -NNN suffix),
    sourced from the same-origin /app/ route.
    """
    import inspect

    from luvatrix_core.platform.web import remote_server

    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "app"
        fonts = app / "assets" / "fonts"
        fonts.mkdir(parents=True)
        (fonts / "Switzer-400.ttf").write_bytes(b"fake")
        (fonts / "Switzer-600.ttf").write_bytes(b"fake")
        (fonts / "Phosphor.ttf").write_bytes(b"fake")
        out = Path(tmp) / "client"
        remote_server.build_remote_client(out, app_dir=app)
        html = (out / "index.html").read_text(encoding="utf-8")
        assert "@font-face" in html, "the page must register the app's fonts"
        assert 'font-family: "Switzer"' in html
        assert "font-weight: 400" in html
        assert "font-weight: 600" in html
        assert "./app/assets/fonts/Switzer-400.ttf" in html
        assert 'font-family: "Phosphor"' in html

        bare = Path(tmp) / "client2"
        remote_server.build_remote_client(bare)
        assert "@font-face" not in (bare / "index.html").read_text(encoding="utf-8"), (
            "no bundled fonts must mean no font-face block"
        )

    source = inspect.getsource(remote_server.run_remote_server)
    assert "build_remote_client(client_dir, app_dir=app_dir)" in source, (
        "the server must hand its app dir to the client build"
    )


def test_remote_client_reports_device_metrics_and_sizes_the_canvas() -> None:
    """RED: the client hello-reports its metrics and never stretches the canvas.

    One endpoint serves every device: on connect the client must report
    visualViewport size, devicePixelRatio, touch capability, and safe-area
    insets so the server can size that session; ongoing snapshots carry the
    viewport for re-layout on resize/rotation/URL-bar collapse. The canvas
    is sized in exact scene px (never CSS-stretched), and the stage uses
    touch-action: manipulation so iOS taps stay gesture-owned without the
    double-tap zoom delay.
    """
    from luvatrix_core.platform.web.remote_server import build_remote_client

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "client"
        build_remote_client(out)
        glue = (out / "client.js").read_text(encoding="utf-8")
        assert 'type: "hello"' in glue, "client must hello-report device metrics on connect"
        assert "visualViewport" in glue, "viewport metrics come from visualViewport"
        assert "safe-area-inset-top" in glue, "safe-area insets must be probed and reported"
        assert "maxTouchPoints" in glue, "touch capability must be reported"
        assert "snapshot.viewport" in glue, "snapshots must carry the viewport for re-layout"
        assert "style.width" in glue, "canvas CSS must be sized in exact scene px"
        html = (out / "index.html").read_text(encoding="utf-8")
        assert "touch-action: manipulation" in html, "stage must allow gesture-owned taps"


def test_remote_client_anchors_the_stage_to_the_visual_viewport() -> None:
    """RED: keyboard-open viewports must not leave a body-background void.

    iOS Safari shrinks visualViewport.height and grows offsetTop without a
    window resize; the stage must re-anchor to the visual viewport (offsets
    applied to the fixed-position canvas, updated on visualViewport resize
    AND scroll) and the page background must track the frame's clear color
    so no dark void shows between the stage and the keyboard.
    """
    from luvatrix_core.platform.web.remote_server import build_remote_client

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "client"
        build_remote_client(out)
        glue = (out / "client.js").read_text(encoding="utf-8")
        assert "anchorStage" in glue, "the stage must be anchored to the visual viewport"
        assert "visualViewport" in glue
        assert glue.count('addEventListener("scroll"') + glue.count("addEventListener('scroll'") >= 1, (
            "visual viewport pans (keyboard open) must re-anchor via the scroll event"
        )
        assert "position: fixed" in (out / "index.html").read_text(encoding="utf-8"), (
            "the stage must be fixed-positioned to follow the visual viewport"
        )
        assert "document.body.style.background" in glue, (
            "the page background must track the frame clear color so no dark void shows"
        )


def test_remote_client_settles_viewport_reports_and_pins_scroll() -> None:
    """RED: keyboard-cycle determinism client-side.

    iOS visualViewport resize bursts fire intermediate heights during the
    keyboard animation and may miss the final settled state; the client must
    re-report on a trailing settle timer so the settled metrics always win.
    iOS scroll-into-view on focus scrolls the document; the client pins the
    page scroll (window.scrollTo(0, 0)) so the layout viewport cannot drift.
    Snapshots must carry the devicePixelRatio alongside the viewport.
    """
    from luvatrix_core.platform.web.remote_server import build_remote_client

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "client"
        build_remote_client(out)
        glue = (out / "client.js").read_text(encoding="utf-8")
        assert "viewportSettleTimer" in glue, "viewport reports need a trailing settle timer"
        assert glue.count("sendInput") >= 6, "settle path must re-send input"
        assert "scrollTo(0, 0)" in glue, "iOS scroll-into-view must be pinned"
        assert "devicePixelRatio: deviceDpr()" in glue, "snapshots must carry the dpr"
        html = (out / "index.html").read_text(encoding="utf-8")
        assert "image-rendering: pixelated" in html, (
            "the canvas must not be CSS-smoothed when a frame lags the viewport"
        )


def test_remote_client_edge_triggers_the_keyboard_hint() -> None:
    """RED: the focusInput hint must not refocus the keyboard every frame.

    While the app holds the composer focused, every frame carried
    focusInput=true and the client re-focused the proxy on each one — on a
    real iPhone any tap anywhere re-opened the keyboard. The client must
    focus only on the hint's false->true transition and never blur from
    frames (the app drops the hint when the composer blurs).
    """
    from luvatrix_core.platform.web.remote_server import build_remote_client

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "client"
        build_remote_client(out)
        glue = (out / "client.js").read_text(encoding="utf-8")
        assert "focusHintSeen" in glue, "the hint must be edge-triggered"
        assert glue.count("msg.focusInput") <= 1, "the raw hint may only feed the edge detector"
        assert "focusInput && keyboard" not in glue, "per-frame refocus is the bug"


def test_remote_client_pins_visual_viewport_scroll() -> None:
    """RED: visualViewport pans must not strand the stage mid-keyboard-cycle.

    iOS pans the visual viewport (not the window) during keyboard
    show/hide, leaving offsetTop residue that shifts the anchored stage to
    different heights after each cycle. The pin must cover the visual
    viewport's own scroll event too.
    """
    from luvatrix_core.platform.web.remote_server import build_remote_client

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "client"
        build_remote_client(out)
        glue = (out / "client.js").read_text(encoding="utf-8")
        assert glue.count("scrollTo(0, 0)") >= 2, "the scroll pin must also run on visualViewport scroll"
        assert 'addEventListener("scroll", () => reanchor())' in glue or "scroll\", () => reanchor()" in glue, (
            "visualViewport scroll must at least re-anchor"
        )
