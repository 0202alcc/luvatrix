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
        "from luvatrix.app import App\n\n\n"
        "class CounterApp(App):\n"
        "    def __init__(self):\n"
        "        self.count = 0\n"
        "        self.typed = \"\"\n\n"
        "    def init_browser(self, *, width, height, input_provider, manifest):\n"
        "        self.ctx = type(\n"
        "            \"Ctx\",\n"
        "            (),\n"
        "            {\n"
        "                \"input_provider\": input_provider,\n"
        "                \"width\": width,\n"
        "                \"height\": height,\n"
        "                \"default_coordinate_frame\": \"screen_tl\",\n"
        "                \"begin_scene_frame\": lambda self: None,\n"
        "                \"clear_scene\": lambda self, color: None,\n"
        "                \"draw_rect\": lambda self, **kw: None,\n"
        "                \"draw_text\": lambda self, text, **kw: print(f\"[draw] {text}\") or None,\n"
        "                \"finalize_scene_frame\": lambda self: {\n"
        "                    \"headers\": [3, 0, 5, 0],\n"
        "                    \"floats\": [10.0, 20.0, 30.0, 40.0, 1.0, 1.0, 1.0, 1.0],\n"
        "                    \"strings\": [str(self.typed)],\n"
        "                    \"width\": width,\n"
        "                    \"height\": height,\n"
        "                },\n"
        "            },\n"
        "        )()\n"
        "        self.input = SimpleInput(self.ctx)\n"
        "        self.display = None\n"
        "        self.setup()\n\n"
        "    def setup(self):\n"
        "        pass\n\n"
        "    def update(self, dt):\n"
        "        snapshot = self.input.snapshot()\n"
        "        key = str(snapshot.key_last)\n"
        "        if snapshot.key_state == \"down\" and len(key) == 1:\n"
        "            self.typed += key\n"
        "        self.count += 1\n\n"
        "    def render(self):\n"
        "        with self.frame(clear=(0, 0, 0, 255)):\n"
        "            pass\n\n"
        "    def loop_browser(self, dt):\n"
        "        self.update(dt)\n"
        "        self.render()\n"
        "        return self.ctx._builder.finish()\n\n\n"
        "class SimpleInput:\n"
        "    def __init__(self, ctx):\n"
        "        self.ctx = ctx\n\n"
        "    def snapshot(self, max_events=64, frame=None):\n"
        "        payload = self.ctx.input_provider()\n"
        "        return type(\n"
        "            \"State\",\n"
        "            (),\n"
        "            {\n"
        "                \"key_last\": str(payload.get(\"key_last\", \"\")),\n"
        "                \"key_state\": str(payload.get(\"key_state\", \"\")),\n"
        "                \"mouse_x\": payload.get(\"mouse_x\", 0.0),\n"
        "                \"mouse_y\": payload.get(\"mouse_y\", 0.0),\n"
        "                \"left_clicked\": payload.get(\"left_clicked\", False),\n"
        "                \"touch_count\": payload.get(\"touch_count\", 0),\n"
        "                \"keys_down\": payload.get(\"keys_down\", []),\n"
        "                \"key_events\": payload.get(\"key_events\", []),\n"
        "            },\n"
        "        )()\n\n\n"
        "def create():\n"
        "    return CounterApp()\n",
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
    assert "h" in frame["strings"]


def test_remote_target_load_validates_platform(tmp_path: Path) -> None:
    app_dir = _write_fixture_app(tmp_path)
    manifest = (app_dir / "app.toml").read_text(encoding="utf-8")
    (app_dir / "app.toml").write_text(
        manifest.replace('platform_support = ["web"]', 'platform_support = ["ios"]'),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="does not support web"):
        RemoteTarget.load(app_dir)