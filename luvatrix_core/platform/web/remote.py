"""Server-side remote target: run the app protocol in normal Python.

Mirrors what the browser runtime does with Pyodide — import the app entrypoint
against the web shim's context shape, pump ``update``/``render`` on the host
loop, and hand back the exact command buffer ``loop_browser`` produces — but
with no browser and no Pyodide. The thin web client renders these buffers.

The context/input classes come from the web python shim (``python_shim/
luvatrix/app.py``), which is plain Python; its ``InputManager`` reads whatever
dict ``input_provider`` returns, so the host injects input snapshots pushed by
the WebSocket client.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

from luvatrix_core.core.app_runtime import AppRuntime
from luvatrix_core.core.hdi_thread import HDIThread
from luvatrix_core.core.window_matrix import WindowMatrix
from luvatrix_core.core.sensor_manager import SensorManagerThread


class _MatrixStub:
    width = 1
    height = 1


def _load_shim_module():
    """Import the web python shim (pure Python) as a module."""
    import importlib.util

    shim_path = Path(__file__).with_name("python_shim") / "luvatrix" / "app.py"
    if not shim_path.is_file():
        raise FileNotFoundError(f"web python shim not found at {shim_path}")
    spec = importlib.util.spec_from_file_location("luvatrix_remote_webshim", shim_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("luvatrix_remote_webshim", module)
    spec.loader.exec_module(module)
    return module


class _NullHDISource:
    def snapshot(self, max_events: int = 64) -> list[dict[str, object]]:
        return []


class RemoteTarget:
    """A server-side instance of a web app, driven by the host loop."""

    def __init__(self, app: Any, manifest: Any) -> None:
        self._app = app
        self.manifest = manifest
        self._input_payload: dict[str, Any] = {
            "mouse_x": 0.0,
            "mouse_y": 0.0,
            "mouse_in_window": True,
            "left_down": False,
            "left_clicked": False,
            "right_down": False,
            "right_clicked": False,
            "key_last": "",
            "key_state": "",
            "keys_down": [],
            "touch_count": 0,
            "scroll_x": 0.0,
            "scroll_y": 0.0,
        }

    @classmethod
    def load(cls, app_dir: str | Path) -> RemoteTarget:
        """Load and validate an app directory for the web platform."""
        runtime = AppRuntime(
            matrix=WindowMatrix(height=1, width=1),
            hdi=HDIThread(source=_NullHDISource()),
            sensor_manager=SensorManagerThread(providers={}),
            host_os="web",
        )
        app_path = Path(app_dir).resolve()
        manifest = runtime.load_manifest(app_path)
        if manifest.platform_support and "web" not in manifest.platform_support:
            raise RuntimeError(
                f"app `{manifest.app_id}` does not support web; "
                f"supported={','.join(sorted(manifest.platform_support))}"
            )
        if not app_path.is_dir():
            raise FileNotFoundError(f"app directory not found: {app_path}")

        sys.path.insert(0, str(app_path))
        module_name, symbol_name = manifest.entrypoint.split(":", 1)
        try:
            module = importlib.import_module(module_name)
            app = getattr(module, symbol_name)()
        finally:
            try:
                sys.path.remove(str(app_path))
            except ValueError:
                pass
            # Drop the import cache entry so a second load (tests, or a
            # second app reusing the same module name) imports fresh code.
            sys.modules.pop(module_name, None)
        return cls(app, manifest)

    def init_browser(self, *, width: int, height: int) -> None:
        """Wire the app to the remote context and run its ``setup``."""
        self._app.init_browser(
            width=width,
            height=height,
            input_provider=lambda: dict(self._input_payload),
            manifest={
                "display": {
                    "native_width": width,
                    "native_height": height,
                    "title": self.manifest.display_title or self.manifest.app_id,
                    "default_coordinate_frame": "screen_tl",
                }
            },
        )

    def push_input(self, payload: dict[str, Any]) -> None:
        """Feed one input snapshot (the browser client's per-frame state)."""
        self._input_payload.update(payload)
        self._input_payload["left_clicked"] = bool(payload.get("left_clicked", False))
        self._input_payload["right_clicked"] = bool(payload.get("right_clicked", False))
        if "scroll_x" not in payload:
            self._input_payload["scroll_x"] = 0.0
        if "scroll_y" not in payload:
            self._input_payload["scroll_y"] = 0.0

    def resize(self, width: int, height: int, dpr: float | None = None) -> None:
        """Resize the app's browser context (the client viewport) in place.

        No setup() re-run: the app reads the context dimensions on its next
        render/layout pass, so a viewport change re-layouts the same session
        deterministically. ``dpr`` (the client's reported devicePixelRatio)
        lands on the context too: layouts that quantize to the device-pixel
        grid need the real ratio, not a default.
        """
        ctx = getattr(self._app, "ctx", None)
        if ctx is None:
            return
        ctx.width = int(width)
        ctx.height = int(height)
        if dpr is not None and float(dpr) > 0:
            ctx.device_pixel_ratio = float(dpr)

    def set_device_pixel_ratio(self, dpr: float) -> None:
        """Store the client's reported devicePixelRatio on the app context."""
        ctx = getattr(self._app, "ctx", None)
        if ctx is None:
            return
        if dpr is not None and float(dpr) > 0:
            ctx.device_pixel_ratio = float(dpr)

    def loop(self, dt: float) -> dict[str, Any]:
        """One app tick; returns the command buffer for the client to render."""
        return self._app.loop_browser(dt)

    def teardown(self) -> None:
        teardown = getattr(self._app, "teardown_browser", None)
        if callable(teardown):
            teardown()