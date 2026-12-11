"""RED: server-side remote target runs the app protocol and emits command buffers.

The remote target loads an app's entrypoint (``app.toml`` + ``app_main:create``)
in normal Python — no Pyodide — against the web shim's context shape, drives
``update``/``render`` per tick, and returns the exact command buffer
``loop_browser`` would produce. Input snapshots injected by the host flow into
the app's ``InputManager``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from luvatrix_core.platform.web.remote import RemoteTarget


def _write_fixture_app(root: Path) -> Path:
    app_dir = root / "counter_app"
    app_dir.mkdir(parents=True)
    (app_dir / "app.toml").write_text(
        'app_id = "remote.counter"\n'
        'protocol_version = "3"\n'
        'entrypoint = "app_main:create"\n'
        'platform_support = ["web"]\n',
        encoding="utf-8",
    )
    (app_dir / "app_main.py").write_text(
        """from luvatrix.app import App

FIXTURE_APP = None


class CounterApp(App):
    def __init__(self):
        self.count = 0
        self.typed = ""

    def init_browser(self, *, width, height, input_provider, manifest):
        global FIXTURE_APP
        FIXTURE_APP = self
        holder = [self.typed]

        def begin(**kw):
            return None

        def clear(color_rgba=None):
            return None

        def rect(**kw):
            return None

        def text(t=None, **kw):
            return None

        def finalize():
            return {
                "headers": [1, 0, 4, 0, 3, 4, 5, 0],
                "floats": [10.0, 20.0, 30.0, 40.0, 1.0, 1.0, 1.0, 1.0],
                "strings": [str(holder[0])],
                "width": width,
                "height": height,
            }

        self.ctx = type(
            "Ctx",
            (),
            {
                "input_provider": staticmethod(input_provider),
                "width": width,
                "height": height,
                "default_coordinate_frame": "screen_tl",
                "supports_scene_graph": True,
                "begin_scene_frame": lambda self, **kw: None,
                "clear_scene": lambda self, color_rgba=None: None,
                "draw_rect": lambda self, **kw: None,
                "draw_text": lambda self, text=None, **kw: None,
                "finalize_scene_frame": lambda self: {
                    "headers": [1, 0, 4, 0, 3, 4, 5, 0],
                    "floats": [10.0, 20.0, 30.0, 40.0, 1.0, 1.0, 1.0, 1.0],
                    "strings": [str(holder[0])],
                    "width": width,
                    "height": height,
                },
            },
        )()
        self.input = _SimpleInput(self.ctx)
        self.display = None
        self.setup()

    def setup(self):
        pass

    def update(self, dt):
        snapshot = self.input.snapshot()
        key = str(snapshot.key_last)
        if snapshot.key_state == "down" and len(key) == 1:
            self.typed += key
        self.count += 1

    def render(self):
        self._frame = self.frame(clear=(0, 0, 0, 255))

    def loop_browser(self, dt):
        self.update(dt)
        self.render()
        return self.ctx.finalize_scene_frame()


class _SimpleInput:
    def __init__(self, ctx):
        self.ctx = ctx

    def snapshot(self, max_events=64, frame=None):
        payload = self.ctx.input_provider()
        return type(
            "State",
            (),
            {
                "key_last": str(payload.get("key_last", "")),
                "key_state": str(payload.get("key_state", "")),
                "mouse_x": payload.get("mouse_x", 0.0),
                "mouse_y": payload.get("mouse_y", 0.0),
                "left_clicked": payload.get("left_clicked", False),
                "touch_count": payload.get("touch_count", 0),
                "keys_down": payload.get("keys_down", []),
                "key_events": payload.get("key_events", []),
            },
        )()


def create():
    return CounterApp()
""",
        encoding="utf-8",
    )
    return app_dir


def test_remote_target_loads_app_and_emits_frames(tmp_path: Path) -> None:
    app_dir = _write_fixture_app(tmp_path)
    target = RemoteTarget.load(app_dir)
    target.init_browser(width=402, height=874)
    frame = target.loop(0.016)
    assert isinstance(frame, dict)
    assert frame["width"] == 402 and frame["height"] == 874
    # The fixture emitted one text op and one rect op.
    assert 3 in frame["headers"]  # OP_TEXT
    assert 1 in frame["headers"]  # OP_CLEAR


def test_remote_target_input_round_trips_into_the_app(tmp_path: Path) -> None:
    app_dir = _write_fixture_app(tmp_path)
    target = RemoteTarget.load(app_dir)
    target.init_browser(width=402, height=874)
    target.loop(0.016)
    target.push_input({"key_last": "h", "key_state": "down", "keys_down": [], "key_events": []})
    frame = target.loop(0.016)
    assert target._app.typed == "h"


def test_remote_target_load_validates_platform(tmp_path: Path) -> None:
    app_dir = _write_fixture_app(tmp_path)
    manifest = (app_dir / "app.toml").read_text(encoding="utf-8")
    (app_dir / "app.toml").write_text(
        manifest.replace('platform_support = ["web"]', 'platform_support = ["ios"]'),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="does not support web"):
        RemoteTarget.load(app_dir)