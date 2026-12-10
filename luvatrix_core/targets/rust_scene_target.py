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
the stage H hot-path rule for this row.

Red stage: every method is a stub raising ``NotImplementedError`` so the
stage A tests fail for the expected reason (RUST-07 test-first).
"""

from __future__ import annotations

from typing import Any

from luvatrix_core.core.scene_graph import SceneFrame
from luvatrix_core.targets.base import DisplayFrame, RenderTarget
from luvatrix_core.targets.scene_target import SceneRenderTarget

_STUB_MESSAGE = "rust scene target stub (RUST-07 red; implementation lands in the green commit)"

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


class RustSceneTarget(SceneRenderTarget):
    """SceneRenderTarget rendering through the Rust runtime bridge."""

    def __init__(self, target: RenderTarget, *, width: int | None = None, height: int | None = None) -> None:
        raise NotImplementedError(_STUB_MESSAGE)

    # -- SceneRenderTarget protocol (stubs for the red stage) --

    def start(self) -> None:
        raise NotImplementedError(_STUB_MESSAGE)

    def present_scene(self, frame: SceneFrame, target_present_time: float | None = None) -> None:
        raise NotImplementedError(_STUB_MESSAGE)

    def stop(self) -> None:
        raise NotImplementedError(_STUB_MESSAGE)

    def pump_events(self) -> None:
        raise NotImplementedError(_STUB_MESSAGE)

    def should_close(self) -> bool:
        raise NotImplementedError(_STUB_MESSAGE)

    def backing_scale(self) -> float:
        raise NotImplementedError(_STUB_MESSAGE)

    # -- diagnostics for tests and telemetry --

    @property
    def serialized_presents(self) -> int:
        raise NotImplementedError(_STUB_MESSAGE)

    @property
    def offset_revisions(self) -> int:
        raise NotImplementedError(_STUB_MESSAGE)

    @property
    def adapter_name(self) -> str:
        raise NotImplementedError(_STUB_MESSAGE)