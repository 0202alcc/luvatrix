from __future__ import annotations

import importlib.util
import json
from http.server import ThreadingHTTPServer
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from luvatrix_core.core.app_runtime import AppRuntime
from luvatrix_core.core.hdi_thread import HDIThread
from luvatrix_core.core.scene_graph import Camera3DNode, CircleNode, ClearNode, Cube3DNode, GroundPlane3DNode, SceneFrame, ShaderRectNode, TextNode
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.core.window_matrix import WindowMatrix
from luvatrix_core.platform.web.build import build_web_app
from luvatrix_core.platform.web.command_buffer import OP_CAMERA_3D, OP_CIRCLE, OP_CLEAR, OP_CUBE_3D, OP_GROUND_PLANE_3D, OP_SHADER_RECT, OP_TEXT, encode_scene_frame


ROOT = Path(__file__).resolve().parents[1]
FULL_SUITE = ROOT / "examples" / "full_suite_interactive"


def _runtime() -> AppRuntime:
    return AppRuntime(
        matrix=WindowMatrix(height=1, width=1),
        hdi=HDIThread(source=None),
        sensor_manager=SensorManagerThread(providers={}),
        host_os="web",
    )


def test_manifest_parses_web_config() -> None:
    manifest = _runtime().load_manifest(FULL_SUITE)

    assert "web" in manifest.platform_support
    assert manifest.web.pyodide_packages == []
    assert manifest.web.assets == []
    assert manifest.web.api_base_url == "/api"


def test_build_web_writes_static_runtime(tmp_path: Path) -> None:
    result = build_web_app(FULL_SUITE, tmp_path / "dist")

    assert result.index_path.exists()
    assert (result.out_dir / "runtime" / "luvatrix-web.js").exists()
    assert (result.out_dir / "runtime" / "command-buffer.js").exists()
    assert (result.out_dir / "runtime" / "renderers.js").exists()
    assert (result.out_dir / "py" / "luvatrix" / "app.py").exists()
    assert (result.out_dir / "app" / "app_main.py").exists()
    assert (result.out_dir / "app_manifest.json").exists()
    assert (result.out_dir / "app_files.json").exists()
    payload = json.loads((result.out_dir / "app_manifest.json").read_text(encoding="utf-8"))
    assert payload["web"]["api_base_url"] == "/api"
    assert payload["entrypoint"] == "app_main:create"


def test_build_web_can_write_inside_app_without_recursing(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    shutil.copytree(FULL_SUITE, app_dir)

    result = build_web_app(app_dir, app_dir / "dist-web")

    assert result.index_path.exists()
    assert not (result.out_dir / "app" / "dist-web").exists()


def test_command_buffer_encodes_v1_opcodes() -> None:
    frame = SceneFrame(
        revision=1,
        logical_width=320,
        logical_height=240,
        display_width=320,
        display_height=240,
        ts_ns=1,
        nodes=(
            ClearNode((1, 2, 3, 255)),
            ShaderRectNode(0, 0, 320, 240, shader="full_suite_background", uniforms=(1.0, 2.0, 3.0)),
            Camera3DNode(position=(0, 0, 5), target=(0, 0, 0)),
            Cube3DNode(rotation=(0.1, 0.2, 0.3)),
            GroundPlane3DNode(center=(0, 0, -10), width=20, depth=20, z_index=0),
            CircleNode(10, 20, 5, (255, 0, 0, 128)),
            TextNode("hello", 4, 8, font_size_px=12),
        ),
    )

    encoded = encode_scene_frame(frame)
    opcodes = [encoded.headers[0], encoded.headers[4], encoded.headers[8], encoded.headers[12], encoded.headers[16], encoded.headers[20], encoded.headers[24]]

    assert opcodes == [OP_CLEAR, OP_SHADER_RECT, OP_CAMERA_3D, OP_CUBE_3D, OP_GROUND_PLANE_3D, OP_CIRCLE, OP_TEXT]
    assert encoded.strings[0] == "hello"
    assert encoded.width == 320
    assert encoded.height == 240
    assert encoded.headers[8 + 2] == 12
    assert encoded.headers[12 + 2] == 15
    assert encoded.headers[16 + 2] == 9


def test_browser_shim_runs_full_suite_one_frame(tmp_path: Path) -> None:
    dist = build_web_app(FULL_SUITE, tmp_path / "dist").out_dir
    script = f"""
import importlib, sys
sys.path.insert(0, {str(dist / "py")!r})
sys.path.insert(0, {str(dist / "app")!r})
module = importlib.import_module("app_main")
app = module.create()
manifest = {{"display": {{"default_coordinate_frame": "screen_tl"}}}}
app.init_browser(width=320, height=640, input_provider=lambda: {{"mouse_x": 10, "mouse_y": 20, "mouse_in_window": True}}, manifest=manifest)
frame = app.loop_browser(1 / 60)
assert frame["headers"][0] == 1
assert 2 in frame["headers"]
assert 4 in frame["headers"]
assert 5 in frame["headers"]
"""
    completed = subprocess.run([sys.executable, "-c", script], check=False, text=True, capture_output=True)

    assert completed.returncode == 0, completed.stderr


def test_python_shim_command_builder_emits_text() -> None:
    shim_path = ROOT / "luvatrix_core" / "platform" / "web" / "python_shim" / "luvatrix" / "app.py"
    spec = importlib.util.spec_from_file_location("luvatrix_web_shim_for_test", shim_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    builder = module.CommandBufferBuilder(100, 80)
    builder.clear((0, 0, 0, 255))
    builder.text("abc", x=1, y=2)
    builder.camera3d(position=(0, 0, 5), target=(0, 0, 0), up=(0, 1, 0), fov_deg=60, near=0.1, far=100)
    builder.cube3d(center=(0, 0, 0), size=1, rotation=(0, 0, 0), color_rgba=(80, 180, 255, 255), edge_rgba=(255, 255, 255, 255))
    builder.ground_plane3d(center=(0, 0, -10), width=20, depth=20, color_rgba=(26, 46, 34, 255))
    encoded = builder.finish()

    assert encoded["headers"][0] == module.OP_CLEAR
    assert encoded["headers"][4] == module.OP_TEXT
    assert encoded["headers"][9] == module.OP_CAMERA_3D
    assert encoded["headers"][13] == module.OP_CUBE_3D
    assert encoded["headers"][17] == module.OP_GROUND_PLANE_3D
    assert encoded["strings"][0] == "abc"


def test_python_shim_scene_helpers_use_default_coordinate_frame() -> None:
    shim_path = ROOT / "luvatrix_core" / "platform" / "web" / "python_shim" / "luvatrix" / "app.py"
    spec = importlib.util.spec_from_file_location("luvatrix_web_coords_shim_for_test", shim_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    class Demo(module.App):
        def render(self):
            with self.frame(clear=(0, 0, 0, 255)) as frame:
                frame.rect(x=0, y=0, width=10, height=10, color=(255, 255, 255, 255))

    app = Demo()
    manifest = {"display": {"default_coordinate_frame": "cartesian_center"}}
    app.init_browser(width=100, height=100, input_provider=lambda: {}, manifest=manifest)

    encoded = app.loop_browser(1 / 60)

    rect_header_offset = 4
    assert encoded["headers"][rect_header_offset] == module.OP_RECT
    float_start = encoded["headers"][rect_header_offset + 1]
    assert encoded["floats"][float_start : float_start + 4] == [50.0, 40.0, 10.0, 10.0]


def test_python_shim_exposes_scrollbar_controller() -> None:
    shim_path = ROOT / "luvatrix_core" / "platform" / "web" / "python_shim" / "luvatrix" / "app.py"
    spec = importlib.util.spec_from_file_location("luvatrix_web_scrollbar_shim_for_test", shim_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    controller = module.ScrollbarController("vertical")
    state = module.InputState(mouse_x=5, mouse_y=80, left_clicked=True, left_down=True)

    update = controller.update(
        state,
        x=0,
        y=0,
        width=12,
        height=100,
        content_extent=500,
        viewport_extent=100,
        offset=0,
    )

    assert update.consumed
    assert update.dragging
    assert update.offset > 0


def test_node_runtime_assets_when_node_available() -> None:
    node = shutil_which("node")
    if node is None:
        pytest.skip("node is not installed")
    completed = subprocess.run(
        [
            node,
            "--test",
            str(ROOT / "tests" / "web_runtime" / "command_buffer_test.mjs"),
            str(ROOT / "tests" / "web_runtime" / "input_test.mjs"),
            str(ROOT / "tests" / "web_runtime" / "renderer_dpr_test.mjs"),
            str(ROOT / "tests" / "web_runtime" / "keyboard_viewport_test.mjs"),
        ],
        check=False,
        text=True,
        capture_output=True,
    )
    if completed.returncode < 0 and "Library not loaded" in completed.stderr:
        pytest.skip("node is installed but cannot load its dynamic libraries")
    assert completed.returncode == 0, completed.stderr + completed.stdout


def _load_python_shim(module_name: str):
    shim_path = ROOT / "luvatrix_core" / "platform" / "web" / "python_shim" / "luvatrix" / "app.py"
    spec = importlib.util.spec_from_file_location(module_name, shim_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_python_shim_scene_frame_text_forwards_font_family_and_max_width() -> None:
    module = _load_python_shim("luvatrix_web_text_shim_for_test")

    class Demo(module.App):
        def render(self):
            with self.frame(clear=(0, 0, 0, 255)) as frame:
                frame.text("hello", x=4, y=8, font_family="Switzer", max_width_px=120.0)

    app = Demo()
    app.init_browser(width=100, height=100, input_provider=lambda: {}, manifest={})
    encoded = app.loop_browser(1 / 60)

    text_header_offset = 4
    assert encoded["headers"][text_header_offset] == module.OP_TEXT
    float_start = encoded["headers"][text_header_offset + 1]
    floats = encoded["floats"][float_start : float_start + 9]
    assert floats[7] == 120.0
    text_id = encoded["headers"][text_header_offset + 3]
    font_id = encoded["headers"][text_header_offset + 4]
    assert encoded["strings"][text_id] == "hello"
    assert encoded["strings"][font_id] == "Switzer"


def test_python_shim_scene_frame_text_rejects_non_positive_max_width() -> None:
    module = _load_python_shim("luvatrix_web_text_max_width_shim_for_test")
    app = module.App()
    app.init_browser(width=100, height=100, input_provider=lambda: {}, manifest={})

    with pytest.raises(ValueError):
        with app.frame(clear=(0, 0, 0, 255)) as frame:
            frame.text("hello", x=0, y=0, max_width_px=0.0)


def test_python_shim_input_manager_drains_key_event_queue() -> None:
    module = _load_python_shim("luvatrix_web_input_events_shim_for_test")
    payload = {
        "mouse_x": 1.0,
        "mouse_y": 2.0,
        "mouse_in_window": True,
        "keys_down": ["b"],
        "key_events": [
            {"key": "a", "state": "down", "repeat": False},
            {"key": "b", "state": "down", "repeat": False},
            {"key": "a", "state": "up", "repeat": False},
        ],
    }
    ctx = module.BrowserAppContext(width=100, height=100, input_provider=lambda: payload, manifest={})
    manager = module.InputManager(ctx)

    state = manager.snapshot()

    assert state.key_events == [
        {"key": "a", "state": "down", "repeat": False},
        {"key": "b", "state": "down", "repeat": False},
        {"key": "a", "state": "up", "repeat": False},
    ]
    assert state.key_last == "a"
    assert state.key_state == "up"
    assert state.keys_down == ["b"]
    assert state.mouse_x == 1.0

    state = manager.snapshot(max_events=2)
    assert len(state.key_events) == 2
    assert state.key_state == "down"

    with pytest.raises(ValueError):
        manager.snapshot(max_events=0)


def test_python_shim_input_manager_keeps_legacy_state_payload_support() -> None:
    module = _load_python_shim("luvatrix_web_legacy_input_shim_for_test")
    payload = {"mouse_x": 3.0, "mouse_y": 4.0, "mouse_in_window": True, "key_last": "z", "key_state": "down"}
    ctx = module.BrowserAppContext(width=100, height=100, input_provider=lambda: payload, manifest={})
    manager = module.InputManager(ctx)

    state = manager.snapshot()

    assert state.key_events == []
    assert state.key_last == "z"
    assert state.key_state == "down"
    assert state.mouse_x == 3.0


def test_python_shim_scene_frame_image_emits_image_command() -> None:
    module = _load_python_shim("luvatrix_web_image_shim_for_test")

    class Demo(module.App):
        def render(self):
            with self.frame(clear=(0, 0, 0, 255)) as frame:
                frame.image("assets/wordmark.png", x=10, y=20, width=100, height=50, opacity=0.5)

    app = Demo()
    app.init_browser(width=200, height=200, input_provider=lambda: {}, manifest={})
    encoded = app.loop_browser(1 / 60)

    image_header_offset = 4
    assert encoded["headers"][image_header_offset] == module.OP_IMAGE
    float_start = encoded["headers"][image_header_offset + 1]
    floats = encoded["floats"][float_start : float_start + 5]
    assert floats == [10.0, 20.0, 100.0, 50.0, 0.5]
    asset_id = encoded["headers"][image_header_offset + 3]
    assert encoded["strings"][asset_id] == "assets/wordmark.png"


def test_python_shim_scene_frame_image_honors_coordinate_frames() -> None:
    module = _load_python_shim("luvatrix_web_image_coords_shim_for_test")

    class Demo(module.App):
        def render(self):
            with self.frame(clear=(0, 0, 0, 255)) as frame:
                frame.image("assets/wordmark.png", x=0, y=0, width=10, height=10)

    app = Demo()
    manifest = {"display": {"default_coordinate_frame": "cartesian_center"}}
    app.init_browser(width=100, height=100, input_provider=lambda: {}, manifest=manifest)
    encoded = app.loop_browser(1 / 60)

    image_header_offset = 4
    float_start = encoded["headers"][image_header_offset + 1]
    floats = encoded["floats"][float_start : float_start + 5]
    assert floats[0:4] == [50.0, 40.0, 10.0, 10.0]
    assert floats[4] == 1.0


def test_python_shim_scene_frame_image_validates_arguments() -> None:
    module = _load_python_shim("luvatrix_web_image_invalid_shim_for_test")
    app = module.App()
    app.init_browser(width=100, height=100, input_provider=lambda: {}, manifest={})

    with pytest.raises(ValueError):
        with app.frame(clear=(0, 0, 0, 255)) as frame:
            frame.image("", x=0, y=0, width=10, height=10)

    with pytest.raises(ValueError):
        with app.frame(clear=(0, 0, 0, 255)) as frame:
            frame.image("assets/wordmark.png", x=0, y=0, width=0, height=10)

    with pytest.raises(ValueError):
        with app.frame(clear=(0, 0, 0, 255)) as frame:
            frame.image("assets/wordmark.png", x=0, y=0, width=10, height=10, opacity=1.5)


def test_serve_web_app_sends_cross_origin_isolation_headers(tmp_path: Path) -> None:
    import http.client
    import threading

    from luvatrix_core.platform.web.server import web_request_handler

    (tmp_path / "index.html").write_text("<html><body>ok</body></html>", encoding="utf-8")
    server = ThreadingHTTPServer(("127.0.0.1", 0), web_request_handler(tmp_path))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        conn.request("GET", "/index.html")
        response = conn.getresponse()
        body = response.read().decode(encoding="utf-8")
        conn.close()
        assert response.status == 200
        assert response.getheader("Cross-Origin-Opener-Policy") == "same-origin"
        assert response.getheader("Cross-Origin-Embedder-Policy") == "require-corp"
        assert response.getheader("Cross-Origin-Resource-Policy") == "same-origin"
        assert "ok" in body
    finally:
        server.shutdown()
        server.server_close()


def shutil_which(binary: str) -> str | None:
    from shutil import which

    return which(binary)
