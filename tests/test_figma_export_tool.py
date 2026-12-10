"""Offline contracts for tools/figma_export.py (NATIVE-04 asset pipeline).

The export helper automates the fallback bake flow: it derives the bake
list with the codegen's public ``compute_bake_assets`` and exports each
node through the Figma REST image endpoint — SVG first, PNG@2x raster
twin — writing store-side assets plus a manifest. These tests pin the
offline behavior only (an injected transport; no network, no real
token): the REST URL surface, the SVG/PNG twin layout, manifest
determinism, and the token boundary — the read-only Figma token is read
from the environment only and may never appear in an argument, an
output file, or a log line. Unittest-style with no pytest imports so
the module stays deterministic-lane eligible.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


def _load_tool():
    path = ROOT / "tools" / "figma_export.py"
    spec = importlib.util.spec_from_file_location("figma_export_tool", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _rgba_from_hex(hex_color: str) -> dict[str, float]:
    value = hex_color.lstrip("#")
    return {
        "r": int(value[0:2], 16) / 255.0,
        "g": int(value[2:4], 16) / 255.0,
        "b": int(value[4:6], 16) / 255.0,
        "a": 1.0,
    }


def _solid(hex_color: str) -> dict[str, object]:
    return {"type": "SOLID", "visible": True, "opacity": 1.0, "color": _rgba_from_hex(hex_color)}


def _node(node_id: str, name: str, kind: str, x: float, y: float, w: float, h: float, **extra):
    node: dict[str, object] = {
        "id": node_id,
        "name": name,
        "type": kind,
        "absoluteBoundingBox": {"x": x, "y": y, "width": w, "height": h},
        "relativeTransform": [[1, 0, x], [0, 1, y]],
    }
    node.update(extra)
    return node


def _mini_document() -> dict[str, object]:
    """Frame with one bakeable vector, one manifested vector, one hidden
    vector, and one rect: only the bakeable vector may export."""
    return {
        "name": "mini fixture",
        "document": {
            "id": "0:0",
            "name": "Document",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "1:1",
                    "name": "Page",
                    "type": "CANVAS",
                    "children": [
                        _node(
                            "F:1",
                            "mini frame",
                            "FRAME",
                            0,
                            0,
                            100,
                            100,
                            children=[
                                _node("F:2", "logo", "VECTOR", 8, 8, 16, 16, fills=[_solid("#262b27")]),
                                _node("F:3", "icon", "VECTOR", 32, 8, 16, 16, fills=[_solid("#262b27")]),
                                _node("F:4", "hidden logo", "VECTOR", 60, 8, 16, 16, visible=False),
                                _node("F:5", "chip", "RECTANGLE", 8, 40, 80, 20, fills=[_solid("#f1f1ea")]),
                            ],
                        )
                    ],
                }
            ],
        },
        "components": {},
        "componentSets": {},
    }


FILE_KEY = "FILEKEY123"
TOKEN = "fig_token_test_value_0123456789"
MANIFEST_ASSETS = {"F:3": "assets/icons/icon.svg"}
EXPECTED_BAKE = {"F:2": "assets/baked/logo-f_2.svg"}
EXPECTED_SVG_URL = f"https://api.figma.com/v1/images/{FILE_KEY}?ids=F%3A2&format=svg"
EXPECTED_PNG_URL = f"https://api.figma.com/v1/images/{FILE_KEY}?ids=F%3A2&format=png&scale=2"


class _FakeTransport:
    """Records calls and serves canned REST + asset bytes."""

    def __init__(self, *, fail_urls: frozenset[str] = frozenset()) -> None:
        self.calls: list[tuple[str, str, dict[str, str]]] = []
        self.fail_urls = fail_urls

    def __call__(self, method: str, url: str, *, headers: dict[str, str], data=None) -> bytes:
        self.calls.append((method, url, dict(headers)))
        if url in self.fail_urls:
            raise RuntimeError(f"HTTP {url.split('//', 1)[1].split('/', 1)[0]} returned 503 for this test")
        if url == EXPECTED_SVG_URL:
            return json.dumps({"images": {"F:2": "https://assets.test/logo.svg"}}).encode("utf-8")
        if url == EXPECTED_PNG_URL:
            return json.dumps({"images": {"F:2": "https://assets.test/logo@2x.png"}}).encode("utf-8")
        if url == "https://assets.test/logo.svg":
            return b"<svg xmlns='test'><rect/></svg>"
        if url == "https://assets.test/logo@2x.png":
            return b"\x89PNG fake raster twin"
        raise AssertionError(f"unexpected transport url: {url}")


class FigmaExportPlanTests(unittest.TestCase):
    def test_bake_export_plan_matches_compute_bake_assets(self) -> None:
        tool = _load_tool()
        plan = tool.bake_export_plan(_mini_document(), frame_id="F:1", assets=MANIFEST_ASSETS)
        self.assertEqual(plan, EXPECTED_BAKE)

    def test_plan_excludes_manifested_hidden_and_non_vector_nodes(self) -> None:
        tool = _load_tool()
        plan = tool.bake_export_plan(_mini_document(), frame_id="F:1", assets=MANIFEST_ASSETS)
        for node_id in ("F:3", "F:4", "F:5"):
            self.assertNotIn(node_id, plan)


class FigmaExportToolTests(unittest.TestCase):
    def test_export_writes_svg_and_raster_twins_with_manifest(self) -> None:
        tool = _load_tool()
        transport = _FakeTransport()
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            manifest = tool.export_bake_assets(
                _mini_document(),
                frame_id="F:1",
                file_key=FILE_KEY,
                out_dir=Path(tmp),
                token=TOKEN,
                assets=MANIFEST_ASSETS,
                transport=transport,
            )
            self.assertEqual(
                manifest,
                {
                    "F:2": {
                        "svg": "assets/baked/logo-f_2.svg",
                        "raster": "assets/baked/logo-f_2@2x.png",
                    }
                },
            )
            svg_path = Path(tmp) / "assets/baked/logo-f_2.svg"
            png_path = Path(tmp) / "assets/baked/logo-f_2@2x.png"
            self.assertEqual(svg_path.read_bytes(), b"<svg xmlns='test'><rect/></svg>")
            self.assertEqual(png_path.read_bytes(), b"\x89PNG fake raster twin")
            manifest_path = Path(tmp) / "manifest.json"
            self.assertEqual(
                json.loads(manifest_path.read_text(encoding="utf-8")),
                {"svg": {"F:2": "assets/baked/logo-f_2.svg"}, "raster": {"F:2": "assets/baked/logo-f_2@2x.png"}},
            )

    def test_rest_surface_is_the_images_endpoint_svg_first(self) -> None:
        tool = _load_tool()
        transport = _FakeTransport()
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            tool.export_bake_assets(
                _mini_document(),
                frame_id="F:1",
                file_key=FILE_KEY,
                out_dir=Path(tmp),
                token=TOKEN,
                assets=MANIFEST_ASSETS,
                transport=transport,
            )
        urls = [url for _method, url, _headers in transport.calls]
        self.assertEqual(urls[0], EXPECTED_SVG_URL)
        self.assertEqual(urls[1], EXPECTED_PNG_URL)

    def test_missing_token_fails_cleanly_with_no_requests_or_outputs(self) -> None:
        tool = _load_tool()
        transport = _FakeTransport()
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit) as ctx:
                tool.export_bake_assets(
                    _mini_document(),
                    frame_id="F:1",
                    file_key=FILE_KEY,
                    out_dir=Path(tmp),
                    token="",
                    assets=MANIFEST_ASSETS,
                    transport=transport,
                )
            self.assertIn("FIGMA_TOKEN", str(ctx.exception))
            self.assertEqual(transport.calls, [])
            self.assertEqual(list(Path(tmp).rglob("*")), [])

    def test_token_travels_only_in_the_authorization_header(self) -> None:
        tool = _load_tool()
        transport = _FakeTransport()
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            tool.export_bake_assets(
                _mini_document(),
                frame_id="F:1",
                file_key=FILE_KEY,
                out_dir=Path(tmp),
                token=TOKEN,
                assets=MANIFEST_ASSETS,
                transport=transport,
            )
            for method, url, headers in transport.calls:
                self.assertIn("X-FIGMA-TOKEN", headers, f"{method} {url} must authenticate")
            for written in Path(tmp).rglob("*"):
                if written.is_file():
                    self.assertNotIn(TOKEN.encode(), written.read_bytes(), str(written))
            for _method, url, _headers in transport.calls:
                self.assertNotIn(TOKEN, url)

    def test_transport_error_surfaces_without_partial_outputs(self) -> None:
        tool = _load_tool()
        transport = _FakeTransport(fail_urls=frozenset({EXPECTED_SVG_URL}))
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError):
                tool.export_bake_assets(
                    _mini_document(),
                    frame_id="F:1",
                    file_key=FILE_KEY,
                    out_dir=Path(tmp),
                    token=TOKEN,
                    assets=MANIFEST_ASSETS,
                    transport=transport,
                )
            self.assertFalse((Path(tmp) / "manifest.json").exists())
            self.assertEqual(list(Path(tmp).rglob("*.svg")), [])

    def test_manifest_output_is_deterministic(self) -> None:
        tool = _load_tool()
        import tempfile

        manifests = []
        for _ in range(2):
            with tempfile.TemporaryDirectory() as tmp:
                tool.export_bake_assets(
                    _mini_document(),
                    frame_id="F:1",
                    file_key=FILE_KEY,
                    out_dir=Path(tmp),
                    token=TOKEN,
                    assets=MANIFEST_ASSETS,
                    transport=_FakeTransport(),
                )
                manifests.append((Path(tmp) / "manifest.json").read_bytes())
        self.assertEqual(manifests[0], manifests[1])


if __name__ == "__main__":
    unittest.main()