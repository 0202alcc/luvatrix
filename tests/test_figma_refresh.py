"""Live Figma REST refresh tests (figma-7 decision).

The live path is opt-in: a read-only personal access token is read from
the FIGMA_TOKEN environment variable (the token value never enters the
repo, a fixture, a cache file, or an error message), documents and node
images are pulled from api.figma.com with an X-Figma-Token header, and
responses are cached on disk so the engine keeps rendering from
snapshots when no token is present. Tests stay fully offline through an
injected fake transport; CI never touches the network.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import Callable
from unittest import mock

from luvatrix_core.core.figma_components import build_component_library
from luvatrix_core.core.figma_refresh import (
    FigmaRefreshClient,
    FigmaRefreshError,
    FigmaRefreshResult,
)
from luvatrix_core.core.figma_scene import map_figma_frame_to_scene


# Fixture file key: deliberately low-entropy and obviously fake so secret
# scanners never mistake it for a credential.
_TEST_FILE_KEY = "file-key-fixture-000"


def _rgba_from_hex(hex_color: str) -> dict[str, float]:
    value = hex_color.lstrip("#")
    alpha = int(value[6:8], 16) / 255.0 if len(value) == 8 else 1.0
    return {
        "r": int(value[0:2], 16) / 255.0,
        "g": int(value[2:4], 16) / 255.0,
        "b": int(value[4:6], 16) / 255.0,
        "a": alpha,
    }


def _solid(hex_color: str) -> dict[str, object]:
    return {"type": "SOLID", "visible": True, "opacity": 1.0, "color": _rgba_from_hex(hex_color)}


def _document_payload() -> dict[str, object]:
    return {
        "name": "Nomic Platform v3",
        "schemaVersion": 0,
        "document": {
            "id": "0:0",
            "name": "Document",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "2388:41815",
                    "name": "- Assistant",
                    "type": "CANVAS",
                    "background": [_solid("#fafaf9")],
                    "children": [
                        {
                            "id": "2388:41817",
                            "name": "Main page",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                            "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                            "fills": [_solid("#fafaf9")],
                            "children": [
                                {
                                    "id": "2388:41824",
                                    "name": "Welcome fellow, nice to see you. What’s new?",
                                    "type": "TEXT",
                                    "absoluteBoundingBox": {"x": 810, "y": 424, "width": 488, "height": 32},
                                    "relativeTransform": [[1, 0, 810], [0, 1, 424]],
                                    "characters": "Welcome fellow, nice to see you. What’s new?",
                                    "style": {
                                        "fontFamily": "Switzer",
                                        "fontWeight": 600,
                                        "fontSize": 24,
                                        "lineHeightPx": 32,
                                        "letterSpacing": -2,
                                        "textAlignHorizontal": "CENTER",
                                        "textAlignVertical": "CENTER",
                                        "textCase": "ORIGINAL",
                                    },
                                    "fills": [_solid("#262b27")],
                                }
                            ],
                        }
                    ],
                }
            ],
        },
    }


class _FakeTransport:
    """Records requests and serves canned responses; never touches the network."""

    def __init__(self, responses: dict[str, tuple[int, bytes]]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
        self.calls.append((url, dict(headers)))
        for prefix, (status, body) in self.responses.items():
            if url.startswith(prefix):
                return status, body
        return 404, b'{"err": "not found"}'

    def calls_to(self, path: str) -> list[tuple[str, dict[str, str]]]:
        return [call for call in self.calls if path in call[0]]


def _client(
    tmp_path: Path,
    transport: Callable[[str, dict[str, str], float], tuple[int, bytes]],
    *,
    token: str | None = "secret-token-value",
) -> FigmaRefreshClient:
    return FigmaRefreshClient(
        token=token,
        file_key=_TEST_FILE_KEY,
        cache_dir=tmp_path,
        api_base="https://api.example.test",
        transport=transport,
    )


class LiveDocumentRefreshTests(unittest.TestCase):
    def test_live_fetch_parses_and_caches_the_document(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as raw_dir:
            tmp_path = Path(raw_dir)
            transport = _FakeTransport(
                {
                    "https://api.example.test/v1/files/": (
                        200,
                        json.dumps(_document_payload()).encode("utf-8"),
                    )
                }
            )
            client = _client(tmp_path, transport)

            result = client.fetch_document()

            self.assertEqual(result.source, "live")
            self.assertEqual(result.document.name, "Nomic Platform v3")
            self.assertIsNotNone(result.document.find_by_id("2388:41824"))
            self.assertTrue(result.cache_path is not None and result.cache_path.exists())
            self.assertTrue(any(f"/v1/files/{_TEST_FILE_KEY}" in url for url, _ in transport.calls))
            # The token rides the header only.
            headers = transport.calls[0][1]
            self.assertEqual(headers.get("X-Figma-Token"), "secret-token-value")
            # The cache file stores the payload, never the token.
            cached_text = result.cache_path.read_text(encoding="utf-8") if result.cache_path else ""
            self.assertIn("Nomic Platform v3", cached_text)
            self.assertNotIn("secret-token-value", cached_text)

    def test_live_fetch_can_scope_to_node_ids(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as raw_dir:
            tmp_path = Path(raw_dir)
            transport = _FakeTransport(
                {"https://api.example.test/v1/files/": (200, json.dumps(_document_payload()).encode("utf-8"))}
            )
            client = _client(tmp_path, transport)

            client.fetch_document(node_ids=["2388:41817"])

            url = transport.calls[0][0]
            self.assertIn("ids=2388%3A41817", url)

    def test_scoped_fetch_writes_scope_tagged_cache_file(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as raw_dir:
            tmp_path = Path(raw_dir)
            transport = _FakeTransport(
                {"https://api.example.test/v1/files/": (200, json.dumps(_document_payload()).encode("utf-8"))}
            )
            client = _client(tmp_path, transport)

            result = client.fetch_document(node_ids=["2388:41817"])

            assert result.cache_path is not None
            self.assertNotEqual(result.cache_path.name, "file-key-fixture-000.document.json")
            self.assertIn("2388-41817", result.cache_path.name)
            cached_files = sorted(path.name for path in tmp_path.iterdir())
            self.assertEqual(cached_files, [result.cache_path.name])
            # Re-fetching the same scope reuses its own cache entry.
            calls_after_live = len(transport.calls)
            second = client.fetch_document(node_ids=["2388:41817"])
            self.assertEqual(second.source, "cache")
            self.assertEqual(len(transport.calls), calls_after_live)

    def test_scoped_fetch_does_not_poison_full_document_cache(self) -> None:
        import tempfile

        def _payload(name: str) -> bytes:
            payload = _document_payload()
            payload["name"] = name
            return json.dumps(payload).encode("utf-8")

        with tempfile.TemporaryDirectory() as raw_dir:
            tmp_path = Path(raw_dir)
            transport = _FakeTransport(
                {
                    "https://api.example.test/v1/files/file-key-fixture-000?ids=": (200, _payload("Scoped page")),
                    "https://api.example.test/v1/files/": (200, _payload("Nomic Platform v3")),
                }
            )
            client = _client(tmp_path, transport)

            full = client.fetch_document()
            self.assertEqual(full.source, "live")
            scoped = client.fetch_document(node_ids=["2388:41817"])
            self.assertEqual(scoped.document.name, "Scoped page")

            # The full-document cache is untouched by the scoped fetch.
            again = client.fetch_document()
            self.assertEqual(again.source, "cache")
            self.assertEqual(again.document.name, "Nomic Platform v3")

    def test_different_scopes_do_not_collide(self) -> None:
        import tempfile

        def _payload(name: str) -> bytes:
            payload = _document_payload()
            payload["name"] = name
            return json.dumps(payload).encode("utf-8")

        with tempfile.TemporaryDirectory() as raw_dir:
            tmp_path = Path(raw_dir)
            transport = _FakeTransport(
                {
                    "https://api.example.test/v1/files/file-key-fixture-000?ids=2388%3A41817": (
                        200,
                        _payload("Scoped main"),
                    ),
                    "https://api.example.test/v1/files/file-key-fixture-000?ids=6492%3A42089": (
                        200,
                        _payload("Scoped mobile"),
                    ),
                }
            )
            client = _client(tmp_path, transport)

            first = client.fetch_document(node_ids=["2388:41817"])
            second = client.fetch_document(node_ids=["6492:42089"])
            self.assertEqual(first.document.name, "Scoped main")
            self.assertEqual(second.document.name, "Scoped mobile")

            calls_after_live = len(transport.calls)
            cached_first = client.fetch_document(node_ids=["2388:41817"])
            self.assertEqual(cached_first.source, "cache")
            self.assertEqual(cached_first.document.name, "Scoped main")
            self.assertEqual(len(transport.calls), calls_after_live)
            cached_files = sorted(path.name for path in tmp_path.iterdir())
            self.assertEqual(len(cached_files), 2)

    def test_scoped_cache_served_without_token(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as raw_dir:
            tmp_path = Path(raw_dir)
            transport = _FakeTransport(
                {"https://api.example.test/v1/files/": (200, json.dumps(_document_payload()).encode("utf-8"))}
            )
            seeding_client = _client(tmp_path, transport)
            seeding_client.fetch_document(node_ids=["2388:41817"])

            offline_transport = _FakeTransport({})
            offline_client = _client(tmp_path, offline_transport, token=None)
            result = offline_client.fetch_document(node_ids=["2388:41817"])

            self.assertEqual(result.source, "cache")
            self.assertEqual(offline_transport.calls, [])

    def test_cached_document_served_without_refetch(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as raw_dir:
            tmp_path = Path(raw_dir)
            transport = _FakeTransport(
                {"https://api.example.test/v1/files/": (200, json.dumps(_document_payload()).encode("utf-8"))}
            )
            client = _client(tmp_path, transport)

            first = client.fetch_document()
            calls_after_live = len(transport.calls)
            second = client.fetch_document()

            self.assertEqual(second.source, "cache")
            self.assertEqual(len(transport.calls), calls_after_live)
            self.assertEqual(second.document.name, first.document.name)

    def test_force_refetches_even_with_cache(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as raw_dir:
            tmp_path = Path(raw_dir)
            transport = _FakeTransport(
                {"https://api.example.test/v1/files/": (200, json.dumps(_document_payload()).encode("utf-8"))}
            )
            client = _client(tmp_path, transport)

            client.fetch_document()
            calls_after_live = len(transport.calls)
            forced = client.fetch_document(force=True)

            self.assertEqual(forced.source, "live")
            self.assertEqual(len(transport.calls), calls_after_live + 1)

    def test_no_token_uses_cache_only(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as raw_dir:
            tmp_path = Path(raw_dir)
            seeded_transport = _FakeTransport(
                {"https://api.example.test/v1/files/": (200, json.dumps(_document_payload()).encode("utf-8"))}
            )
            seeded_client = _client(tmp_path, seeded_transport)
            seeded_client.fetch_document()

            offline_transport = _FakeTransport({})
            offline_client = _client(tmp_path, offline_transport, token=None)

            result = offline_client.fetch_document()

            self.assertEqual(result.source, "cache")
            self.assertEqual(offline_transport.calls, [])

    def test_no_token_and_no_cache_raises_with_actionable_message(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as raw_dir:
            transport = _FakeTransport({})
            client = _client(Path(raw_dir), transport, token=None)

            with self.assertRaises(FigmaRefreshError) as raised:
                client.fetch_document()

            message = str(raised.exception)
            self.assertIn("FIGMA_TOKEN", message)
            self.assertIn("cache", message)
            self.assertNotIn("secret-token-value", message)
            self.assertEqual(transport.calls, [])

    def test_http_error_raises_without_leaking_the_token(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as raw_dir:
            transport = _FakeTransport({"https://api.example.test/": (403, b'{"err": "forbidden"}')})
            client = _client(Path(raw_dir), transport)

            with self.assertRaises(FigmaRefreshError) as raised:
                client.fetch_document()

            message = str(raised.exception)
            self.assertIn("403", message)
            self.assertNotIn("secret-token-value", message)

    def test_from_env_reads_token_variable(self) -> None:
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as raw_dir:
            with mock.patch.dict(os.environ, {"FIGMA_TOKEN": "env-token-value"}):
                transport = _FakeTransport(
                    {"https://api.example.test/v1/files/": (200, json.dumps(_document_payload()).encode("utf-8"))}
                )
                client = FigmaRefreshClient.from_env(
                    file_key=_TEST_FILE_KEY,
                    cache_dir=Path(raw_dir),
                    api_base="https://api.example.test",
                    transport=transport,
                )
                client.fetch_document()

            headers = transport.calls[0][1]
            self.assertEqual(headers.get("X-Figma-Token"), "env-token-value")


class NodeImageRefreshTests(unittest.TestCase):
    def test_fetch_node_images_builds_ids_query(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as raw_dir:
            transport = _FakeTransport(
                {
                    "https://api.example.test/v1/images/": (
                        200,
                        b'{"images": {"2388:41817": "https://s3.example/img.png"}}',
                    )
                }
            )
            client = _client(Path(raw_dir), transport)

            images = client.fetch_node_images(["2388:41817"], image_format="png", scale=2)

            self.assertEqual(images, {"2388:41817": "https://s3.example/img.png"})
            url = transport.calls[0][0]
            self.assertIn(f"/v1/images/{_TEST_FILE_KEY}", url)
            self.assertIn("ids=2388%3A41817", url)
            self.assertIn("format=png", url)
            self.assertIn("scale=2", url)

    def test_fetch_image_fills_maps_refs_to_urls(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as raw_dir:
            transport = _FakeTransport(
                {
                    f"https://api.example.test/v1/files/{_TEST_FILE_KEY}/images": (
                        200,
                        b'{"meta": {"images": {"abc123": "https://s3.example/fill.png"}}}',
                    )
                }
            )
            client = _client(Path(raw_dir), transport)

            fills = client.fetch_image_fills()

            self.assertEqual(fills, {"abc123": "https://s3.example/fill.png"})

    def test_fetch_image_bytes_downloads_the_url(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as raw_dir:
            transport = _FakeTransport(
                {"https://s3.example/icon.svg": (200, b"<svg></svg>")}
            )
            client = _client(Path(raw_dir), transport)

            payload = client.fetch_image_bytes("https://s3.example/icon.svg")

            self.assertEqual(payload, b"<svg></svg>")
            # Asset URLs are public; the Figma token is not attached.
            headers = transport.calls[0][1]
            self.assertNotIn("X-Figma-Token", headers)


class RefreshFeedsEngineTests(unittest.TestCase):
    def test_refreshed_document_feeds_the_engine_offline(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as raw_dir:
            tmp_path = Path(raw_dir)
            transport = _FakeTransport(
                {"https://api.example.test/v1/files/": (200, json.dumps(_document_payload()).encode("utf-8"))}
            )
            client = _client(tmp_path, transport)

            refreshed: FigmaRefreshResult = client.fetch_document()
            root = refreshed.document.find_by_id("2388:41817")
            assert root is not None
            library = build_component_library(refreshed.document)
            mapping = map_figma_frame_to_scene(root, component_library=library)

            self.assertEqual(mapping.frame.logical_width, 1920)
            self.assertEqual(mapping.stats.texts, 1)
            from luvatrix_core.core.scene_graph import ClearNode

            clear = mapping.frame.nodes[0]
            self.assertIsInstance(clear, ClearNode)
            self.assertEqual(clear.color_rgba, (250, 250, 249, 255))

    def test_refresh_result_exposes_source_and_cache_path(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as raw_dir:
            tmp_path = Path(raw_dir)
            transport = _FakeTransport(
                {"https://api.example.test/v1/files/": (200, json.dumps(_document_payload()).encode("utf-8"))}
            )
            client = _client(tmp_path, transport)

            result = client.fetch_document()

            self.assertIsInstance(result, FigmaRefreshResult)
            self.assertEqual(result.source, "live")
            self.assertTrue(result.fetched_at > 0.0)


if __name__ == "__main__":
    unittest.main()