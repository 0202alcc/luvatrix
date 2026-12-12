"""SceneRenderTarget that renders retained scenes through the Rust bridge.

The opt-in ``--render rust`` path: ``SceneFrame`` in, scene v0 JSON via
:mod:`luvatrix_core.core.scene_format`, one wgpu present on the Rust
runtime, and the read-back RGBA frame forwarded to the wrapped
``RenderTarget`` — the same contract as ``CpuSceneTarget`` with the Rust
runtime in place of the CPU rasterizer. Existing targets are untouched;
when the optional ``luvatrix_core._runtime_bridge`` extension is missing,
construction fails with the build hint instead of silently falling back.

Transform-only revisions (the ``App.set_scene_content_offset`` path, where
the scene buffer reuses the previous nodes object) route through the
renderer's ``set_content_offset`` and skip re-serialization entirely —
the stage H hot-path rule for this row. Payload-backed image nodes sync
into the bridge's asset table per present (bytes never leave the table);
payload-less image nodes are geometry-only and are skipped, exactly like
the CPU target. Text nodes resolve fonts through ``LUVATRIX_FONT_DIRS``
(the ``font_fallback.py`` policy path).
"""

from __future__ import annotations

import json
from typing import Any

from luvatrix_core.core.scene_format import document_to_dict
from luvatrix_core.core.scene_graph import ImageNode, SceneFrame
from luvatrix_core.targets.base import DisplayFrame, RenderTarget
from luvatrix_core.targets.scene_target import SceneRenderTarget

BUILD_HINT = (
    "the rust render path requires the optional luvatrix_core._runtime_bridge extension; "
    "build it with: LUVATRIX_BUILD_RUST=1 uv run --with setuptools-rust "
    "python setup.py build_ext --inplace"
)


def _load_bridge() -> Any:
    try:
        import luvatrix_core._runtime_bridge as _bridge
    except ImportError as exc:  # pragma: no cover - depends on build state
        raise RuntimeError(BUILD_HINT) from exc
    return _bridge


def _payload_view(payload: Any):
    """Contiguous uint8 (H, W, 4) numpy view of an image payload, or None.

    Mirrors the rasterizer's ``_layer_payload_for_rs``: torch cpu uint8
    tensors convert through ``.numpy()``; everything else must already be
    a uint8 (H, W, 4) ndarray. Uncoercible payloads are geometry-only.
    """
    import numpy as np

    from luvatrix_core import accel

    torch = getattr(accel, "_torch", None)
    if torch is not None and torch.is_tensor(payload):
        if payload.dtype != torch.uint8 or not payload.is_cpu:
            return None
        payload = payload.contiguous().numpy()
    if not isinstance(payload, np.ndarray):
        return None
    if payload.dtype != np.uint8 or payload.ndim != 3 or int(payload.shape[2]) != 4:
        return None
    return np.ascontiguousarray(payload)


class RustSceneTarget(SceneRenderTarget):
    """SceneRenderTarget rendering through the Rust runtime bridge."""

    def __init__(self, target: RenderTarget, *, width: int | None = None, height: int | None = None) -> None:
        try:
            self._bridge = _load_bridge()
        except ImportError as exc:
            raise RuntimeError(BUILD_HINT) from exc
        self.target = target
        self._started = False
        self._renderer: Any = None
        self._renderer_size: tuple[int, int] | None = None
        self._assets: dict[str, tuple[int, int, bytes]] = {}
        self._last_frame: SceneFrame | None = None
        self._last_nodes: tuple | None = None
        self._last_key: tuple | None = None
        self._serialized_presents = 0
        self._offset_revisions = 0
        self._asset_sync_inserts = 0
        self._last_backing_scale = 1.0
        self._last_rgba: Any = None
        if width is not None and height is not None:
            self._renderer_for(int(width), int(height))

    # -- renderer lifecycle -------------------------------------------------

    def _renderer_for(self, width: int, height: int) -> Any:
        if self._renderer is not None and self._renderer_size == (width, height):
            return self._renderer
        renderer = self._bridge.SceneRenderer(width, height)
        for image_id, (asset_w, asset_h, payload) in self._assets.items():
            renderer.set_asset(image_id, asset_w, asset_h, payload)
        renderer.configure_fonts_from_env()
        self._renderer = renderer
        self._renderer_size = (width, height)
        return renderer

    # -- SceneRenderTarget protocol ------------------------------------------

    def backing_scale(self) -> float:
        """Display/logical pixel ratio of the last presented frame."""
        return float(self._last_backing_scale)

    def start(self) -> None:
        if self._started:
            return
        self.target.start()
        self._started = True

    def present_scene(self, frame: SceneFrame, target_present_time: float | None = None) -> None:
        _ = target_present_time
        if not self._started:
            raise RuntimeError("RustSceneTarget must be started before presenting scenes")

        import numpy as np

        display_width = max(1, int(frame.display_width))
        display_height = max(1, int(frame.display_height))

        # A repeat present of the identical frame object (the present
        # loop's repeat-latest path) forwards the cached output without
        # re-rendering.
        if frame is self._last_frame and self._last_rgba is not None:
            self.target.present_frame(
                DisplayFrame(
                    revision=frame.revision,
                    width=display_width,
                    height=display_height,
                    rgba=self._last_rgba,
                )
            )
            return

        key = self._frame_key(frame)
        renderer = self._renderer_for(display_width, display_height)

        # Transform-only revision: the scene buffer reused the previous
        # nodes object and only the offset moved. Route through the
        # renderer's transform path — no serialization, no geometry
        # rebuild (the retained-scroll contract).
        if (
            self._last_nodes is not None
            and frame.nodes is self._last_nodes
            and key == self._last_key
        ):
            renderer.set_content_offset(float(frame.content_offset_x), float(frame.content_offset_y))
            self._offset_revisions += 1
        else:
            rendered_ids = self._sync_assets(frame, renderer)
            renderer.present_document(self._emit_document(frame, rendered_ids))
            self._serialized_presents += 1

        buffer = bytearray(display_width * display_height * 4)
        renderer.frame_rgba_into(buffer)
        rgba = np.frombuffer(buffer, dtype=np.uint8).reshape(display_height, display_width, 4)

        self._last_backing_scale = max(0.05, float(frame.display_width) / max(1, int(frame.logical_width)))
        self._last_frame = frame
        self._last_nodes = frame.nodes
        self._last_key = key
        self._last_rgba = rgba

        self.target.present_frame(
            DisplayFrame(
                revision=frame.revision,
                width=display_width,
                height=display_height,
                rgba=rgba,
            )
        )

    def stop(self) -> None:
        if not self._started:
            return
        self.target.stop()
        self._started = False

    def pump_events(self) -> None:
        self.target.pump_events()

    def should_close(self) -> bool:
        return self.target.should_close()

    # -- internals -----------------------------------------------------------

    @staticmethod
    def _frame_key(frame: SceneFrame) -> tuple:
        return (
            int(frame.logical_width),
            int(frame.logical_height),
            int(frame.display_width),
            int(frame.display_height),
            frame.presentation_mode,
            bool(frame.retained),
        )

    def _sync_assets(self, frame: SceneFrame, renderer: Any) -> set[str]:
        """Sync this frame's payload-backed image assets into the table.

        Bytes never reach the filesystem: ids are opaque table keys and
        the runtime validates them fail-closed. Returns the ids that
        carry a payload this frame; payload-less image nodes stay
        geometry-only and are filtered from the emitted document.

        Churn bound (Bugbot pass 2): neither the Python mirror nor the
        Rust table evicts, so ids that drop out of the scene are retired
        here — a generation that loses ids swaps in a fresh table (the
        GPU texture LRU keys by content hash, so re-inserted identical
        payloads stay warm) and the mirror tracks only live ids.
        Unchanged payloads skip the re-hash + re-copy insert path.
        """
        current: dict[str, tuple[int, int, bytes]] = {}
        for node in frame.nodes:
            if not isinstance(node, ImageNode) or node.rgba is None:
                continue
            view = _payload_view(node.rgba)
            if view is None:
                continue
            height, width = int(view.shape[0]), int(view.shape[1])
            current[node.image_id] = (width, height, view.tobytes())

        retired = set(self._assets) - set(current)
        if retired:
            renderer.clear_assets()
            for image_id, (width, height, payload) in current.items():
                renderer.set_asset(image_id, width, height, payload)
                self._asset_sync_inserts += 1
            self._assets = current
            return set(current)

        for image_id, (width, height, payload) in current.items():
            if self._assets.get(image_id) == (width, height, payload):
                continue
            renderer.set_asset(image_id, width, height, payload)
            self._asset_sync_inserts += 1
            self._assets[image_id] = (width, height, payload)
        return set(current)

    @staticmethod
    def _emit_document(frame: SceneFrame, rendered_ids: set[str]) -> str:
        """Canonical scene v0 JSON, with geometry-only image nodes dropped."""
        payload = document_to_dict(frame)
        nodes = payload["frame"]["nodes"]
        if any(node.get("type") == "image" for node in nodes):
            payload["frame"]["nodes"] = [
                node
                for node in nodes
                if node.get("type") != "image" or node.get("image_id") in rendered_ids
            ]
        return json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False)

    # -- diagnostics for tests and telemetry ----------------------------------

    @property
    def serialized_presents(self) -> int:
        """Full serializations performed (the non-transform-only presents)."""
        return self._serialized_presents

    @property
    def offset_revisions(self) -> int:
        """Transform-only revisions routed through the renderer's offset path."""
        return self._offset_revisions

    @property
    def asset_ids(self) -> frozenset[str]:
        """Ids the mirror currently holds payloads for (live generation)."""
        return frozenset(self._assets)

    @property
    def asset_sync_inserts(self) -> int:
        """Payload inserts pushed into the renderer's asset table."""
        return self._asset_sync_inserts

    @property
    def adapter_name(self) -> str:
        if self._renderer is None:
            self._renderer_for(1, 1)
        return str(self._renderer.adapter_name())