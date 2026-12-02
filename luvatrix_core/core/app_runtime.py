from __future__ import annotations

from dataclasses import dataclass, field
import importlib.util
from pathlib import Path, PurePosixPath, PureWindowsPath
import logging
import platform
import re
import sys
import time
import tomllib
from typing import TYPE_CHECKING, Callable, Literal, Protocol

if TYPE_CHECKING:
    import torch
    from .window_matrix import CallBlitEvent, FullRewrite, ReplaceRect, ShiftFrame, WindowMatrix, WriteBatch
    from luvatrix_ui.component_schema import ComponentBase, DisplayableArea
    from luvatrix_ui.controls.svg_component import SVGComponent
    from luvatrix_ui.controls.stained_glass_button import StainedGlassButtonComponent, StainedGlassButtonRenderBatch
    from luvatrix_ui.controls.svg_renderer import SVGRenderBatch
    from luvatrix_ui.text.component import TextComponent
    from luvatrix_ui.text.renderer import TextLayoutMetrics, TextMeasureRequest, TextRenderBatch

from .hdi_thread import HDIEvent, HDIThread
from .coordinates import CoordinateFrameRegistry
from .coordinates import PRESET_CARTESIAN_BL, PRESET_CARTESIAN_CENTER, PRESET_SCREEN_TL
from .frame_rate_controller import FrameRateController
from .mcp_protocol import MCP_ALLOW_NAMES
from .protocol_governance import CURRENT_PROTOCOL_VERSION, check_protocol_compatibility
from .sandbox import is_blocked_secret_env_var
from .scene_graph import (
    Camera3DNode,
    CircleNode,
    ClearNode,
    Cube3DNode,
    Cuboid3DNode,
    DotGrid3DNode,
    DotPlane3DNode,
    GroundPlane3DNode,
    Horizon3DNode,
    InfiniteDotPlane3DNode,
    InfiniteGrid3DNode,
    InfiniteGround3DNode,
    Image3DNode,
    Line3DNode,
    Model3DNode,
    RectNode,
    RoundedCuboid3DNode,
    RoundedRectNode,
    SceneBlitEvent,
    SceneFrame,
    SceneGraphBuffer,
    SceneNode,
    ShaderKind,
    ShaderRectNode,
    SceneTelemetry,
    Sphere3DNode,
    Text3DNode,
    TextNode,
)
from .sensor_manager import SensorManagerThread, SensorSample
from .matrix_viewport import MatrixViewport
from luvatrix_core.perf.copy_telemetry import (
    add_copy_telemetry,
    begin_copy_telemetry_frame,
    snapshot_copy_telemetry,
)

LOGGER = logging.getLogger(__name__)
APP_PROTOCOL_VERSION = CURRENT_PROTOCOL_VERSION


class AppLifecycle(Protocol):
    def init(self, ctx: "AppContext") -> None:
        ...

    def loop(self, ctx: "AppContext", dt: float) -> None:
        ...

    def stop(self, ctx: "AppContext") -> None:
        ...


class AppUIRenderer(Protocol):
    """Component-to-matrix compiler contract used by first-party app protocol UI frames."""

    def begin_frame(self, display: DisplayableArea, clear_color: tuple[int, int, int, int]) -> None:
        ...

    def measure_text(self, request: TextMeasureRequest) -> TextLayoutMetrics:
        ...

    def draw_text_batch(self, batch: TextRenderBatch) -> None:
        ...

    def draw_svg_batch(self, batch: SVGRenderBatch) -> None:
        ...

    def draw_stained_glass_button_batch(self, batch: StainedGlassButtonRenderBatch) -> None:
        ...

    def end_frame(self) -> torch.Tensor:
        ...


@dataclass(frozen=True)
class AppDebugPolicy:
    schema_version: int = 1
    enable_default_debug_root: bool = True
    disable_debug_root_approval: str | None = None
    non_macos_behavior: Literal["explicit_stub"] = "explicit_stub"
    non_macos_stub_capability: str = "debug.policy.non_macos.stub"
    non_macos_unsupported_reason: str = "macOS-first phase: explicit stub only"


@dataclass(frozen=True)
class AppWebConfig:
    pyodide_packages: list[str] = field(default_factory=list)
    assets: list[str] = field(default_factory=list)
    api_base_url: str = "/api"
    title: str | None = None
    short_name: str | None = None
    icon: str | None = None
    theme_color: str | None = None
    background_color: str | None = None


@dataclass(frozen=True)
class AppMcpConfig:
    """``[mcp]`` manifest section: app opt-in for MCP mode.

    MCP mode only activates when this section sets ``enabled = true`` AND the
    runtime is launched with MCP enabled (``run-app --mcp``). ``allow``
    restricts which runtime-side capability families the session grants.
    """

    enabled: bool = False
    allow: tuple[str, ...] = ("inspect", "input", "control", "app")


INSTALL_TITLEBAR_STYLES: tuple[str, ...] = ("default", "hidden_inset", "hidden")
SANDBOX_PROFILES: tuple[str, ...] = ("strict", "standard")


@dataclass(frozen=True)
class AppInstallConfig:
    """``[install]`` manifest section for desktop app packaging and launch behavior."""

    display_name: str | None = None
    bundle_id: str | None = None
    icon: str | None = None
    categories: tuple[str, ...] = ()
    url_schemes: tuple[str, ...] = ()
    background_agent: bool = False
    titlebar_style: Literal["default", "hidden_inset", "hidden"] = "default"
    editable: bool = False
    assets: tuple[str, ...] = ()

    @property
    def background_mode(self) -> bool:
        return self.background_agent


@dataclass(frozen=True)
class AppSandboxConfig:
    """``[runtime.sandbox]`` manifest section for OS-sandboxed process-lane apps."""

    enabled: bool = True
    profile: Literal["strict", "standard"] = "strict"
    allow_read: tuple[str, ...] = ()
    allow_write: tuple[str, ...] = ()
    allow_env: tuple[str, ...] = ()
    allow_network: bool = False
    allow_subprocess_exec: bool = False


@dataclass(frozen=True)
class AppManifest:
    app_id: str
    protocol_version: str
    entrypoint: str | None
    required_capabilities: list[str]
    optional_capabilities: list[str]
    platform_support: list[str]
    variants: list["AppVariant"]
    runtime_kind: Literal["python_inproc", "process"] = "python_inproc"
    runtime_transport: Literal["stdio_jsonl"] = "stdio_jsonl"
    process_command: list[str] = field(default_factory=list)
    min_runtime_protocol_version: str | None = None
    max_runtime_protocol_version: str | None = None
    debug_policy: AppDebugPolicy = field(default_factory=AppDebugPolicy)
    display_width: int | None = None
    display_height: int | None = None
    display_native_width: int | None = None
    display_native_height: int | None = None
    display_resizable: bool | None = None
    display_title: str | None = None
    display_icon: str | None = None
    display_bar_color_rgba: tuple[int, int, int, int] = (0, 0, 0, 255)
    display_default_coordinate_frame: str = PRESET_SCREEN_TL
    render_preferred: str = "auto"
    render_fallbacks: list[str] = field(default_factory=lambda: ["scene", "ui", "matrix"])
    web: AppWebConfig = field(default_factory=AppWebConfig)
    mcp: AppMcpConfig = field(default_factory=AppMcpConfig)
    install: AppInstallConfig = field(default_factory=AppInstallConfig)
    sandbox: AppSandboxConfig = field(default_factory=AppSandboxConfig)

    @property
    def runtime_sandbox(self) -> AppSandboxConfig:
        return self.sandbox


@dataclass(frozen=True)
class AppVariant:
    variant_id: str
    os: list[str]
    arch: list[str]
    module_root: str | None = None
    entrypoint: str | None = None
    command: list[str] | None = None


@dataclass(frozen=True)
class ResolvedAppVariant:
    variant_id: str
    entrypoint: str | None
    module_dir: Path
    command: list[str] = field(default_factory=list)


@dataclass
class AppContext:
    matrix: WindowMatrix
    hdi: HDIThread
    sensor_manager: SensorManagerThread
    granted_capabilities: set[str]
    security_audit_logger: Callable[[dict[str, object]], None] | None = None
    sensor_read_min_interval_s: float = 0.2
    logical_width_px: float | None = None
    logical_height_px: float | None = None
    coordinate_frames: CoordinateFrameRegistry | None = None
    scene_buffer: SceneGraphBuffer | None = None
    runtime_telemetry_provider: Callable[[], dict[str, object]] | None = None
    app_manifest: AppManifest | None = None
    _last_sensor_read_ns: dict[str, int] = field(default_factory=dict)
    _ui_renderer: AppUIRenderer | None = field(default=None, init=False, repr=False)
    _ui_display: DisplayableArea | None = field(default=None, init=False, repr=False)
    _ui_components: list[ComponentBase] = field(default_factory=list, init=False, repr=False)
    _ui_dirty_rects: list[tuple[int, int, int, int]] | None = field(default=None, init=False, repr=False)
    _ui_scroll_shift: tuple[int, int] | None = field(default=None, init=False, repr=False)
    _ui_clear_color: tuple[int, int, int, int] = field(default=(0, 0, 0, 255), init=False, repr=False)
    _last_ui_copy_telemetry: dict[str, int] = field(default_factory=dict, init=False, repr=False)
    _scene_nodes: list[SceneNode] | None = field(default=None, init=False, repr=False)
    _scene_started_ns: int = field(default=0, init=False, repr=False)
    _scene_quality_tier: int = field(default=0, init=False, repr=False)
    _scene_content_offset: tuple[float, float] = field(default=(0.0, 0.0), init=False, repr=False)
    _scene_retained: bool = field(default=False, init=False, repr=False)
    _render_permitted: bool = field(default=True, init=False, repr=False)
    _backing_scale_provider: Callable[[], float] | None = field(default=None, init=False, repr=False)
    _text_measure_provider: Callable[[str, float, str | None], float] | None = field(
        default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.logical_width_px is None:
            self.logical_width_px = float(self.matrix.width)
        if self.logical_height_px is None:
            self.logical_height_px = float(self.matrix.height)
        if self.coordinate_frames is None:
            default_frame = PRESET_SCREEN_TL
            if self.app_manifest is not None:
                default_frame = self.app_manifest.display_default_coordinate_frame
            self.coordinate_frames = CoordinateFrameRegistry(
                width=int(round(float(self.logical_width_px))),
                height=int(round(float(self.logical_height_px))),
                default_frame=default_frame,
            )

    @property
    def display_width_px(self) -> float:
        return float(self.logical_width_px if self.logical_width_px is not None else self.matrix.width)

    @property
    def display_height_px(self) -> float:
        return float(self.logical_height_px if self.logical_height_px is not None else self.matrix.height)

    def set_logical_size(self, width: float, height: float) -> bool:
        """Update logical viewport dimensions after a live window resize.

        Returns True when the dimensions actually changed.
        """
        w = float(width)
        h = float(height)
        if w <= 0.0 or h <= 0.0 or w != w or h != h:
            return False
        cur_w = float(self.logical_width_px) if self.logical_width_px is not None else float(self.matrix.width)
        cur_h = float(self.logical_height_px) if self.logical_height_px is not None else float(self.matrix.height)
        if abs(cur_w - w) <= 1e-6 and abs(cur_h - h) <= 1e-6:
            return False
        self.logical_width_px = w
        self.logical_height_px = h
        if self.coordinate_frames is not None:
            setter = getattr(self.coordinate_frames, "set_viewport", None)
            if callable(setter):
                setter(max(1, int(round(w))), max(1, int(round(h))))
        return True

    def set_window_title(self, title: str) -> None:
        """Update the host window title when a native control bridge is active."""
        from .native_controls import active_native_control_bridge

        bridge = active_native_control_bridge()
        if bridge is not None:
            setter = getattr(bridge, "set_window_title", None)
            if callable(setter):
                setter(str(title))

    def submit_write_batch(self, batch: WriteBatch) -> CallBlitEvent:
        self._require_capability("window.write")
        return self.matrix.submit_write_batch(batch)

    def set_matrix_viewport(
        self,
        x: int,
        y: int,
        width: int,
        height: int,
        *,
        wrap_x: bool = False,
        wrap_y: bool = False,
    ) -> CallBlitEvent:
        """Move the Matrix presentation viewport without rewriting its pixels."""
        self._require_capability("window.write")
        return self.matrix.set_presentation_viewport(
            MatrixViewport(x=int(x), y=int(y), width=int(width), height=int(height), wrap_x=wrap_x, wrap_y=wrap_y)
        )

    @property
    def backing_scale(self) -> float:
        """Display backing scale (device px per logical point); 1.0 when unknown.

        Apps use this to size raster payloads (album art, image caches) for the
        actual display: a 180pt slot on a 2x Retina screen wants ~360px.
        """
        provider = self._backing_scale_provider
        if provider is None:
            return 1.0
        try:
            return max(0.05, float(provider()))
        except Exception:  # noqa: BLE001 — best-effort; never break the app loop
            return 1.0

    def set_backing_scale_provider(self, provider: Callable[[], float] | None) -> None:
        """Set by the runtime to report the live display backing scale."""
        self._backing_scale_provider = provider

    def measure_text(self, text: str, *, font_size_px: float,
                     font_family: str | None = None) -> float:
        """Rendered advance width of ``text`` at ``font_size_px`` in ``font_family``.

        Matches what the scene rasterizer draws on this host (same font
        resolution + fallback cascade), so apps can position carets, underlines,
        and trailing decorations at the true end of a proportional string.
        Falls back to a mono-width heuristic when fonts are unavailable; never
        raises into the app loop.
        """
        if not text:
            return 0.0
        provider = self._text_measure_provider
        if provider is not None:
            try:
                return max(0.0, float(provider(text, float(font_size_px), font_family)))
            except Exception:  # noqa: BLE001 — best-effort; never break the app loop
                pass
        try:
            from luvatrix_core.core import font_fallback as ff

            chain = ff.get_font_chain(font_family or "Helvetica Neue", float(font_size_px))
            return max(0.0, float(ff.measure_runs(ff.split_runs(chain, text))[0]))
        except Exception:  # noqa: BLE001 — fonts/PIL missing: degrade, don't crash
            return max(0.0, float(len(text)) * float(font_size_px) * 0.5)

    def set_text_measure_provider(self, provider: Callable[[str, float, str | None], float] | None) -> None:
        """Set by the runtime to measure text with the active target's pipeline."""
        self._text_measure_provider = provider

    @property
    def render_permitted(self) -> bool:
        """Whether this app-loop tick can compose a Matrix frame for presentation."""
        return bool(self._render_permitted)

    def set_render_permitted(self, permitted: bool) -> None:
        """Set by the runtime to pace Matrix composition independently of updates."""
        self._render_permitted = bool(permitted)

    def poll_hdi_events(self, max_events: int, frame: str | None = None) -> list[HDIEvent]:
        if max_events <= 0:
            raise ValueError("max_events must be > 0")
        events = self.hdi.poll_events(max_events=max_events)
        gated = [self._gate_hdi_event(event) for event in events]
        return [self._transform_hdi_event(event, frame=frame) for event in gated]

    def consume_hdi_telemetry(self) -> dict[str, int]:
        consumer = getattr(self.hdi, "consume_telemetry", None)
        if consumer is None or not callable(consumer):
            return {}
        payload = consumer()
        if not isinstance(payload, dict):
            return {}
        out: dict[str, int] = {}
        for key, value in payload.items():
            try:
                out[str(key)] = int(value)
            except (TypeError, ValueError):
                continue
        return out

    def read_sensor(self, sensor_type: str) -> SensorSample:
        if not self._has_sensor_capability(sensor_type):
            self._audit_security("sensor_denied_capability", sensor_type=sensor_type)
            return SensorSample(
                sample_id=0,
                ts_ns=time.time_ns(),
                sensor_type=sensor_type,
                status="DENIED",
                value=None,
                unit=None,
            )
        now_ns = time.time_ns()
        min_delta_ns = int(self.sensor_read_min_interval_s * 1_000_000_000)
        last_ns = self._last_sensor_read_ns.get(sensor_type, 0)
        if now_ns - last_ns < min_delta_ns:
            self._audit_security("sensor_denied_rate_limit", sensor_type=sensor_type)
            return SensorSample(
                sample_id=0,
                ts_ns=now_ns,
                sensor_type=sensor_type,
                status="DENIED",
                value=None,
                unit=None,
            )
        self._last_sensor_read_ns[sensor_type] = now_ns
        sample = self.sensor_manager.read_sensor(sensor_type)
        return _sanitize_sensor_sample(sample, self.granted_capabilities)

    def read_matrix_snapshot(self) -> torch.Tensor:
        return self.matrix.read_snapshot()

    def has_capability(self, capability: str) -> bool:
        return capability in self.granted_capabilities

    @property
    def supports_scene_graph(self) -> bool:
        return self.scene_buffer is not None

    @property
    def default_coordinate_frame(self) -> str:
        assert self.coordinate_frames is not None
        return self.coordinate_frames.default_frame

    def set_default_coordinate_frame(self, frame_name: str) -> None:
        assert self.coordinate_frames is not None
        self.coordinate_frames.set_default_frame(frame_name)

    def define_coordinate_frame(
        self,
        name: str,
        origin: tuple[float, float],
        basis_x: tuple[float, float],
        basis_y: tuple[float, float],
    ) -> None:
        assert self.coordinate_frames is not None
        self.coordinate_frames.define_frame(name=name, origin=origin, basis_x=basis_x, basis_y=basis_y)

    def to_render_coords(self, x: float, y: float, frame: str | None = None) -> tuple[float, float]:
        assert self.coordinate_frames is not None
        return self.coordinate_frames.to_render_coords((float(x), float(y)), frame=frame)

    def from_render_coords(self, x: float, y: float, frame: str | None = None) -> tuple[float, float]:
        assert self.coordinate_frames is not None
        return self.coordinate_frames.from_render_coords((float(x), float(y)), frame=frame)

    def begin_ui_frame(
        self,
        renderer: AppUIRenderer,
        *,
        content_width_px: float | None = None,
        content_height_px: float | None = None,
        clear_color: tuple[int, int, int, int] = (0, 0, 0, 255),
        dirty_rects: list[tuple[int, int, int, int]] | None = None,
        scroll_shift: tuple[int, int] | None = None,
    ) -> None:
        from luvatrix_ui.component_schema import DisplayableArea  # lazy: avoids import cycle
        if self._ui_renderer is not None:
            raise RuntimeError("ui frame is already active")
        width = float(self.display_width_px if content_width_px is None else content_width_px)
        height = float(self.display_height_px if content_height_px is None else content_height_px)
        self._ui_display = DisplayableArea(
            content_width_px=width,
            content_height_px=height,
            viewport_width_px=float(self.matrix.width),
            viewport_height_px=float(self.matrix.height),
        )
        self._ui_renderer = renderer
        self._ui_components = []
        scale_x = float(self.matrix.width) / max(1.0, width)
        scale_y = float(self.matrix.height) / max(1.0, height)
        if dirty_rects is None:
            scaled_dirty_rects = None
        else:
            scaled_dirty_rects = [
                (
                    int(round(float(x) * scale_x)),
                    int(round(float(y) * scale_y)),
                    max(1, int(round(float(w) * scale_x))),
                    max(1, int(round(float(h) * scale_y))),
                )
                for (x, y, w, h) in dirty_rects
            ]
        self._ui_dirty_rects = _normalize_dirty_rects(scaled_dirty_rects, self.matrix.width, self.matrix.height)
        if scroll_shift is None:
            scaled_scroll_shift = None
        else:
            scaled_scroll_shift = (
                int(round(float(scroll_shift[0]) * scale_x)),
                int(round(float(scroll_shift[1]) * scale_y)),
            )
        self._ui_scroll_shift = _normalize_scroll_shift(scaled_scroll_shift)
        self._ui_clear_color = (
            int(clear_color[0]),
            int(clear_color[1]),
            int(clear_color[2]),
            int(clear_color[3]),
        )
        renderer.begin_frame(self._ui_display, clear_color)

    def mount_component(self, component: ComponentBase) -> None:
        if self._ui_renderer is None or self._ui_display is None:
            raise RuntimeError("ui frame is not active; call begin_ui_frame first")
        self._ui_components.append(component)

    def finalize_ui_frame(self) -> CallBlitEvent:
        from luvatrix_core import accel
        from .window_matrix import FullRewrite, ReplaceRect, ShiftFrame, WriteBatch
        from luvatrix_ui.text.component import TextComponent  # lazy: avoids import cycle
        from luvatrix_ui.text.renderer import TextRenderBatch
        from luvatrix_ui.controls.svg_component import SVGComponent
        from luvatrix_ui.controls.svg_renderer import SVGRenderBatch
        from luvatrix_ui.controls.stained_glass_button import StainedGlassButtonComponent, StainedGlassButtonRenderBatch
        if self._ui_renderer is None or self._ui_display is None:
            raise RuntimeError("ui frame is not active; call begin_ui_frame first")
        begin_copy_telemetry_frame()
        renderer = self._ui_renderer
        display = self._ui_display
        components = list(self._ui_components)
        try:
            for component in components:
                if isinstance(component, TextComponent):
                    command, _ = component.layout(
                        renderer,
                        display,
                        transformer=self.coordinate_frames,
                    )
                    renderer.draw_text_batch(TextRenderBatch(commands=(command,)))
                    continue
                if isinstance(component, SVGComponent):
                    command, _ = component.layout()
                    renderer.draw_svg_batch(SVGRenderBatch(commands=(command,)))
                    continue
                if isinstance(component, StainedGlassButtonComponent):
                    command, _ = component.layout()
                    renderer.draw_stained_glass_button_batch(StainedGlassButtonRenderBatch(commands=(command,)))
                    continue
                raise NotImplementedError(f"unsupported component type for ui frame: {type(component)!r}")
            frame = renderer.end_frame()
            if self._ui_dirty_rects:
                if self._ui_scroll_shift is not None and (self._ui_scroll_shift[0] != 0 or self._ui_scroll_shift[1] != 0):
                    fill = accel.from_sequence(list(self._ui_clear_color), (4,))
                    ops = [
                        ShiftFrame(dx=int(self._ui_scroll_shift[0]), dy=int(self._ui_scroll_shift[1]), fill_rgba_4=fill)
                    ]
                else:
                    ops = []
                ui_pack_ns = 0
                patch_bytes = 0
                for (x, y, w, h) in self._ui_dirty_rects:
                    started = time.perf_counter_ns()
                    patch = accel.clone(frame[y : y + h, x : x + w, :])
                    ui_pack_ns += time.perf_counter_ns() - started
                    patch_bytes += accel.numel(patch)
                    ops.append(
                        ReplaceRect(
                            x=x,
                            y=y,
                            width=w,
                            height=h,
                            rect_h_w_4=patch,
                        )
                    )
                add_copy_telemetry(
                    copy_count=max(0, len(self._ui_dirty_rects)),
                    copy_bytes=patch_bytes,
                    ui_pack_ns=ui_pack_ns,
                )
                return self.submit_write_batch(WriteBatch(ops))
            add_copy_telemetry(copy_count=1, copy_bytes=accel.numel(frame))
            return self.submit_write_batch(WriteBatch([FullRewrite(frame, take_ownership=True)]))
        finally:
            self._last_ui_copy_telemetry = snapshot_copy_telemetry()
            self._ui_renderer = None
            self._ui_display = None
            self._ui_components = []
            self._ui_dirty_rects = None
            self._ui_scroll_shift = None

    def consume_ui_copy_telemetry(self) -> dict[str, int]:
        payload = dict(self._last_ui_copy_telemetry)
        self._last_ui_copy_telemetry = {}
        return payload

    def runtime_telemetry(self) -> dict[str, object]:
        if self.runtime_telemetry_provider is None:
            return {}
        payload = self.runtime_telemetry_provider()
        return payload if isinstance(payload, dict) else {}

    def has_presented_frame(self) -> bool:
        """Return whether the runtime has successfully presented at least one frame."""
        try:
            return int(self.runtime_telemetry().get("frames_presented", 0)) > 0
        except (TypeError, ValueError):
            return False

    def begin_scene_frame(
        self,
        *,
        adaptive_quality_tier: int = 0,
        presentation_mode: str | None = None,
        content_offset: tuple[float, float] = (0.0, 0.0),
        retained: bool = False,
    ) -> None:
        self._require_capability("window.write")
        if self.scene_buffer is None:
            raise RuntimeError("scene graph rendering is not enabled for this runtime")
        if self._scene_nodes is not None:
            raise RuntimeError("scene frame is already active")
        self._scene_nodes = []
        self._scene_started_ns = time.perf_counter_ns()
        self._scene_quality_tier = int(adaptive_quality_tier)
        self._scene_presentation_mode = presentation_mode
        self._scene_content_offset = (float(content_offset[0]), float(content_offset[1]))
        self._scene_retained = bool(retained)

    def add_scene_node(self, node: SceneNode) -> None:
        if self._scene_nodes is None:
            raise RuntimeError("scene frame is not active; call begin_scene_frame first")
        self._scene_nodes.append(node)

    def clear_scene(self, color_rgba: tuple[int, int, int, int]) -> None:
        self.add_scene_node(ClearNode(color_rgba=color_rgba))

    def set_scene_content_offset(self, x: float, y: float) -> SceneBlitEvent | None:
        if self.scene_buffer is None:
            raise RuntimeError("scene graph rendering is not enabled for this runtime")
        return self.scene_buffer.submit_content_offset(float(x), float(y))

    def draw_shader_rect(
        self,
        *,
        x: float,
        y: float,
        width: float,
        height: float,
        shader: ShaderKind = "solid",
        color_rgba: tuple[int, int, int, int] = (0, 0, 0, 255),
        uniforms: tuple[float, ...] = (),
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            ShaderRectNode(
                x=x,
                y=y,
                width=width,
                height=height,
                shader=shader,
                color_rgba=color_rgba,
                uniforms=uniforms,
                z_index=z_index,
            )
        )

    def draw_rect(
        self,
        *,
        x: float,
        y: float,
        width: float,
        height: float,
        color_rgba: tuple[int, int, int, int],
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(RectNode(x=x, y=y, width=width, height=height, color_rgba=color_rgba, z_index=z_index))

    def draw_rounded_rect(
        self,
        *,
        x: float,
        y: float,
        width: float,
        height: float,
        radius: float,
        color_rgba: tuple[int, int, int, int],
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            RoundedRectNode(x=x, y=y, width=width, height=height, radius=radius, color_rgba=color_rgba, z_index=z_index)
        )

    def draw_circle(
        self,
        *,
        cx: float,
        cy: float,
        radius: float,
        fill_rgba: tuple[int, int, int, int],
        stroke_rgba: tuple[int, int, int, int] = (0, 0, 0, 0),
        stroke_width: float = 0.0,
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            CircleNode(
                cx=cx,
                cy=cy,
                radius=radius,
                fill_rgba=fill_rgba,
                stroke_rgba=stroke_rgba,
                stroke_width=stroke_width,
                z_index=z_index,
            )
        )

    def draw_text(
        self,
        text: str,
        *,
        x: float,
        y: float,
        font_family: str = "Comic Mono",
        font_size_px: float = 14.0,
        color_rgba: tuple[int, int, int, int] = (255, 255, 255, 255),
        max_width_px: float | None = None,
        rotation_deg: float = 0.0,
        z_index: int = 0,
        cache_key: str | None = None,
    ) -> None:
        self.add_scene_node(
            TextNode(
                text=text,
                x=x,
                y=y,
                font_family=font_family,
                font_size_px=font_size_px,
                color_rgba=color_rgba,
                max_width_px=max_width_px,
                rotation_deg=rotation_deg,
                z_index=z_index,
                cache_key=cache_key,
            )
        )

    def set_camera3d(
        self,
        *,
        position: tuple[float, float, float] = (0.0, 0.0, 5.0),
        target: tuple[float, float, float] = (0.0, 0.0, 0.0),
        up: tuple[float, float, float] = (0.0, 1.0, 0.0),
        fov_deg: float = 60.0,
        near: float = 0.1,
        far: float = 100.0,
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            Camera3DNode(
                position=position,
                target=target,
                up=up,
                fov_deg=fov_deg,
                near=near,
                far=far,
                z_index=z_index,
            )
        )

    def draw_cube3d(
        self,
        *,
        center: tuple[float, float, float] = (0.0, 0.0, 0.0),
        size: float = 1.0,
        rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
        color_rgba: tuple[int, int, int, int] = (80, 180, 255, 255),
        edge_rgba: tuple[int, int, int, int] = (255, 255, 255, 255),
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            Cube3DNode(
                center=center,
                size=size,
                rotation=rotation,
                color_rgba=color_rgba,
                edge_rgba=edge_rgba,
                z_index=z_index,
            )
        )

    def draw_cuboid3d(
        self,
        *,
        center: tuple[float, float, float] = (0.0, 0.0, 0.0),
        size: tuple[float, float, float] = (1.0, 1.0, 1.0),
        rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
        color_rgba: tuple[int, int, int, int] = (80, 180, 255, 255),
        edge_rgba: tuple[int, int, int, int] = (255, 255, 255, 255),
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            Cuboid3DNode(
                center=center,
                size=size,
                rotation=rotation,
                color_rgba=color_rgba,
                edge_rgba=edge_rgba,
                z_index=z_index,
            )
        )

    def draw_rounded_cuboid3d(
        self,
        *,
        center: tuple[float, float, float] = (0.0, 0.0, 0.0),
        size: tuple[float, float, float] = (1.0, 1.0, 1.0),
        rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
        radius: float = 0.25,
        color_rgba: tuple[int, int, int, int] = (80, 180, 255, 255),
        edge_rgba: tuple[int, int, int, int] = (255, 255, 255, 255),
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            RoundedCuboid3DNode(
                center=center,
                size=size,
                rotation=rotation,
                radius=radius,
                color_rgba=color_rgba,
                edge_rgba=edge_rgba,
                z_index=z_index,
            )
        )

    def draw_sphere3d(
        self,
        *,
        center: tuple[float, float, float] = (0.0, 0.0, 0.0),
        radius: float = 1.0,
        color_rgba: tuple[int, int, int, int] = (246, 208, 146, 255),
        edge_rgba: tuple[int, int, int, int] = (0, 0, 0, 0),
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            Sphere3DNode(
                center=center,
                radius=radius,
                color_rgba=color_rgba,
                edge_rgba=edge_rgba,
                z_index=z_index,
            )
        )

    def draw_model3d(
        self,
        *,
        asset: str,
        center: tuple[float, float, float] = (0.0, 0.0, 0.0),
        scale: tuple[float, float, float] = (1.0, 1.0, 1.0),
        rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
        color_rgba: tuple[int, int, int, int] = (198, 145, 255, 255),
        edge_rgba: tuple[int, int, int, int] = (0, 0, 0, 0),
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            Model3DNode(
                asset=asset,
                center=center,
                scale=scale,
                rotation=rotation,
                color_rgba=color_rgba,
                edge_rgba=edge_rgba,
                z_index=z_index,
            )
        )

    def draw_image3d(
        self,
        *,
        asset: str,
        center: tuple[float, float, float] = (0.0, 0.0, 0.0),
        size: tuple[float, float] = (1.0, 1.0),
        rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
        opacity: float = 1.0,
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            Image3DNode(
                asset=asset,
                center=center,
                size=size,
                rotation=rotation,
                opacity=opacity,
                z_index=z_index,
            )
        )

    def draw_dot_grid3d(
        self,
        *,
        center: tuple[float, float, float] = (0.0, 0.0, 0.0),
        extent: float = 8.0,
        spacing: float = 0.5,
        point_size: float = 2.0,
        color_rgba: tuple[int, int, int, int] = (120, 170, 220, 120),
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            DotGrid3DNode(
                center=center,
                extent=extent,
                spacing=spacing,
                point_size=point_size,
                color_rgba=color_rgba,
                z_index=z_index,
            )
        )

    def draw_line3d(
        self,
        *,
        start: tuple[float, float, float],
        end: tuple[float, float, float],
        color_rgba: tuple[int, int, int, int] = (255, 255, 255, 255),
        width: float = 1.0,
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(Line3DNode(start=start, end=end, color_rgba=color_rgba, width=width, z_index=z_index))

    def draw_dot_plane3d(
        self,
        *,
        center: tuple[float, float, float] = (0.0, 0.0, 0.0),
        width: float = 8.0,
        depth: float = 8.0,
        spacing: float = 0.5,
        point_size: float = 2.0,
        color_rgba: tuple[int, int, int, int] = (140, 190, 225, 170),
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            DotPlane3DNode(
                center=center,
                width=width,
                depth=depth,
                spacing=spacing,
                point_size=point_size,
                color_rgba=color_rgba,
                z_index=z_index,
            )
        )

    def draw_ground_plane3d(
        self,
        *,
        center: tuple[float, float, float] = (0.0, 0.0, -20.0),
        width: float = 40.0,
        depth: float = 40.0,
        color_rgba: tuple[int, int, int, int] = (26, 46, 34, 255),
        z_index: int = -20,
    ) -> None:
        self.add_scene_node(
            GroundPlane3DNode(center=center, width=width, depth=depth, color_rgba=color_rgba, z_index=z_index)
        )

    def draw_infinite_ground3d(
        self,
        *,
        y: float = 0.0,
        z_max: float = 0.0,
        render_distance: float = 120.0,
        color_rgba: tuple[int, int, int, int] = (26, 46, 34, 255),
        z_index: int = -20,
    ) -> None:
        self.add_scene_node(
            InfiniteGround3DNode(y=y, z_max=z_max, render_distance=render_distance, color_rgba=color_rgba, z_index=z_index)
        )

    def draw_infinite_dot_plane3d(
        self,
        *,
        y: float = 0.0,
        z_max: float = 0.0,
        spacing: float = 0.5,
        point_size: float = 2.0,
        render_distance: float = 80.0,
        color_rgba: tuple[int, int, int, int] = (140, 190, 225, 170),
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            InfiniteDotPlane3DNode(
                y=y,
                z_max=z_max,
                spacing=spacing,
                point_size=point_size,
                render_distance=render_distance,
                color_rgba=color_rgba,
                z_index=z_index,
            )
        )

    def draw_infinite_grid3d(
        self,
        *,
        y: float = 0.0,
        minor_spacing: float = 1.0,
        major_spacing: float = 5.0,
        render_distance: float = 180.0,
        minor_rgba: tuple[int, int, int, int] = (204, 212, 218, 95),
        major_rgba: tuple[int, int, int, int] = (58, 118, 190, 145),
        minor_width: float = 1.0,
        major_width: float = 1.35,
        z_index: int = -10,
    ) -> None:
        self.add_scene_node(
            InfiniteGrid3DNode(
                y=y,
                minor_spacing=minor_spacing,
                major_spacing=major_spacing,
                render_distance=render_distance,
                minor_rgba=minor_rgba,
                major_rgba=major_rgba,
                minor_width=minor_width,
                major_width=major_width,
                z_index=z_index,
            )
        )

    def draw_horizon3d(
        self,
        *,
        sky_rgba: tuple[int, int, int, int] = (228, 238, 246, 255),
        ground_rgba: tuple[int, int, int, int] = (236, 232, 220, 255),
        horizon_rgba: tuple[int, int, int, int] = (150, 160, 168, 255),
        sky_horizon_rgba: tuple[int, int, int, int] | None = None,
        horizon_width: float = 0.012,
        z_index: int = -100,
    ) -> None:
        self.add_scene_node(
            Horizon3DNode(
                sky_rgba=sky_rgba,
                ground_rgba=ground_rgba,
                horizon_rgba=horizon_rgba,
                sky_horizon_rgba=sky_horizon_rgba,
                horizon_width=horizon_width,
                z_index=z_index,
            )
        )

    def draw_text3d(
        self,
        text: str,
        *,
        position: tuple[float, float, float] = (0.0, 0.0, 0.0),
        height: float = 0.4,
        depth: float = 0.12,
        color_rgba: tuple[int, int, int, int] = (235, 246, 255, 255),
        side_rgba: tuple[int, int, int, int] = (48, 76, 98, 255),
        font_family: str = "Inter",
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            Text3DNode(
                text=text,
                position=position,
                height=height,
                depth=depth,
                color_rgba=color_rgba,
                side_rgba=side_rgba,
                font_family=font_family,
                z_index=z_index,
            )
        )

    def finalize_scene_frame(self) -> SceneBlitEvent:
        if self.scene_buffer is None:
            raise RuntimeError("scene graph rendering is not enabled for this runtime")
        if self._scene_nodes is None:
            raise RuntimeError("scene frame is not active; call begin_scene_frame first")
        scene_encode_ms = (time.perf_counter_ns() - self._scene_started_ns) / 1_000_000.0
        try:
            frame = SceneFrame(
                revision=0,
                logical_width=max(1, int(round(self.display_width_px))),
                logical_height=max(1, int(round(self.display_height_px))),
                display_width=int(self.matrix.width),
                display_height=int(self.matrix.height),
                ts_ns=time.time_ns(),
                nodes=tuple(self._scene_nodes),
                telemetry=SceneTelemetry(scene_encode_ms=scene_encode_ms),
                adaptive_quality_tier=int(self._scene_quality_tier),
                animation_t=time.perf_counter(),
                presentation_mode=getattr(self, "_scene_presentation_mode", None),
                content_offset_x=float(self._scene_content_offset[0]),
                content_offset_y=float(self._scene_content_offset[1]),
                retained=bool(self._scene_retained),
            )
            return self.scene_buffer.submit_if_changed(frame)
        finally:
            self._scene_nodes = None
            self._scene_started_ns = 0
            self._scene_quality_tier = 0
            self._scene_presentation_mode = None

    def _require_capability(self, capability: str) -> None:
        if capability not in self.granted_capabilities:
            raise PermissionError(f"missing capability: {capability}")

    def _gate_hdi_event(self, event: HDIEvent) -> HDIEvent:
        required = f"hdi.{event.device}"
        if required in self.granted_capabilities:
            return event
        return HDIEvent(
            event_id=event.event_id,
            ts_ns=event.ts_ns,
            window_id=event.window_id,
            device=event.device,
            event_type=event.event_type,
            status="DENIED",
            payload=None,
        )

    def _has_sensor_capability(self, sensor_type: str) -> bool:
        if "sensor.*" in self.granted_capabilities:
            return True
        if sensor_type in self.granted_capabilities:
            return True
        prefix = sensor_type.split(".", 1)[0]
        return f"sensor.{prefix}" in self.granted_capabilities

    def _audit_security(self, action: str, *, sensor_type: str) -> None:
        if self.security_audit_logger is None:
            return
        self.security_audit_logger(
            {
                "ts_ns": time.time_ns(),
                "action": action,
                "sensor_type": sensor_type,
                "actor": "app_context",
            }
        )

    def _transform_hdi_event(self, event: HDIEvent, frame: str | None) -> HDIEvent:
        if self.coordinate_frames is None:
            return event
        if event.payload is None or not isinstance(event.payload, dict):
            return event
        payload = dict(event.payload)
        if "x" in payload and "y" in payload:
            try:
                x = float(payload["x"])
                y = float(payload["y"])
                tx, ty = self.coordinate_frames.from_render_coords((x, y), frame=frame)
                payload["x"] = tx
                payload["y"] = ty
            except (TypeError, ValueError):
                return event
        if "delta_x" in payload and "delta_y" in payload:
            try:
                dx = float(payload["delta_x"])
                dy = float(payload["delta_y"])
                tdx, tdy = self.coordinate_frames.transform_vector(
                    (dx, dy),
                    from_frame="screen_tl",
                    to_frame=frame,
                )
                payload["delta_x"] = tdx
                payload["delta_y"] = tdy
            except (TypeError, ValueError):
                return event
        if "centroid_x" in payload and "centroid_y" in payload:
            try:
                x = float(payload["centroid_x"])
                y = float(payload["centroid_y"])
                tx, ty = self.coordinate_frames.from_render_coords((x, y), frame=frame)
                payload["centroid_x"] = tx
                payload["centroid_y"] = ty
            except (TypeError, ValueError):
                return event
        if "translation_x" in payload and "translation_y" in payload:
            try:
                dx = float(payload["translation_x"])
                dy = float(payload["translation_y"])
                tdx, tdy = self.coordinate_frames.transform_vector(
                    (dx, dy),
                    from_frame="screen_tl",
                    to_frame=frame,
                )
                payload["translation_x"] = tdx
                payload["translation_y"] = tdy
            except (TypeError, ValueError):
                return event
        return HDIEvent(
            event_id=event.event_id,
            ts_ns=event.ts_ns,
            window_id=event.window_id,
            device=event.device,
            event_type=event.event_type,
            status=event.status,
            payload=payload,
        )


@dataclass(frozen=True)
class AppDisplayConfig:
    """Parsed ``[display]`` section fields used for pre-launch window sizing."""

    width: int | None = None
    height: int | None = None
    native_width: int | None = None
    native_height: int | None = None
    resizable: bool | None = None
    bar_color_rgba: tuple[int, int, int, int] = (0, 0, 0, 255)
    title: str | None = None
    icon: str | None = None


def _coerce_optional_positive_int(value: object, field_name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer")
    return int(value)


def _coerce_optional_bool(value: object, field_name: str) -> bool | None:
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ValueError(f"{field_name} must be a boolean")
    return value


def read_app_display_spec(app_dir: str | Path) -> AppDisplayConfig:
    """Read the full ``[display]`` configuration from ``app.toml``."""
    toml_path = Path(app_dir) / "app.toml"
    if not toml_path.exists():
        return AppDisplayConfig()
    with toml_path.open("rb") as f:
        raw = tomllib.load(f)
    d = raw.get("display", {})
    if not isinstance(d, dict):
        return AppDisplayConfig()
    width = _coerce_optional_positive_int(d.get("width"), "display.width") if "width" in d else None
    height = _coerce_optional_positive_int(d.get("height"), "display.height") if "height" in d else None
    native_w = _coerce_optional_positive_int(d.get("native_width"), "display.native_width") if "native_width" in d else None
    native_h = _coerce_optional_positive_int(d.get("native_height"), "display.native_height") if "native_height" in d else None
    resizable = _coerce_optional_bool(d.get("resizable"), "display.resizable") if "resizable" in d else None
    bar = d.get("bar_color_rgba", [0, 0, 0, 255])
    title = str(d["title"]) if "title" in d else None
    icon = str(d["icon"]) if "icon" in d else None
    return AppDisplayConfig(
        width=width,
        height=height,
        native_width=native_w,
        native_height=native_h,
        resizable=resizable,
        bar_color_rgba=(int(bar[0]), int(bar[1]), int(bar[2]), int(bar[3])),
        title=title,
        icon=icon,
    )


def read_app_display_config(
    app_dir: str | Path,
) -> tuple[int | None, int | None, tuple[int, int, int, int], str | None, str | None]:
    """Return (native_width, native_height, bar_color_rgba, title, icon) from app.toml [display] section.

    Called before the runtime starts so callers can size the WindowMatrix and presenters
    before constructing UnifiedRuntime.  Returns (None, None, (0,0,0,255), None, None)
    when the [display] section is absent or the file does not exist.
    """
    spec = read_app_display_spec(app_dir)
    return spec.native_width, spec.native_height, spec.bar_color_rgba, spec.title, spec.icon


class AppRuntime:
    def __init__(
        self,
        matrix: WindowMatrix,
        hdi: HDIThread,
        sensor_manager: SensorManagerThread,
        capability_decider: Callable[[str], bool] | None = None,
        capability_audit_logger: Callable[[dict[str, object]], None] | None = None,
        host_os: str | None = None,
        host_arch: str | None = None,
        logical_width_px: float | None = None,
        logical_height_px: float | None = None,
        scene_buffer: SceneGraphBuffer | None = None,
    ) -> None:
        self._matrix = matrix
        self._hdi = hdi
        self._sensor_manager = sensor_manager
        self._logical_width_px = float(logical_width_px) if logical_width_px is not None else float(matrix.width)
        self._logical_height_px = float(logical_height_px) if logical_height_px is not None else float(matrix.height)
        self._scene_buffer = scene_buffer
        self._capability_decider = capability_decider or (lambda capability: True)
        self._capability_audit_logger = capability_audit_logger
        self._host_os = _normalize_os_name(host_os or platform.system())
        self._host_arch = _normalize_arch_name(host_arch or platform.machine())
        self._last_error: Exception | None = None

    @property
    def last_error(self) -> Exception | None:
        return self._last_error

    def load_manifest(self, app_dir: str | Path) -> AppManifest:
        app_path = Path(app_dir)
        manifest_path = app_path / "app.toml"
        if not manifest_path.exists():
            raise FileNotFoundError(f"app manifest not found: {manifest_path}")
        with manifest_path.open("rb") as f:
            raw = tomllib.load(f)
        try:
            app_id = str(raw["app_id"])
            protocol_version = str(raw["protocol_version"])
        except KeyError as exc:
            raise ValueError(f"manifest missing required field: {exc.args[0]}") from exc
        runtime_raw = raw.get("runtime", {})
        runtime_kind, runtime_transport, process_command, sandbox_config = _coerce_runtime_config(runtime_raw)
        raw_entrypoint = raw.get("entrypoint")
        if raw_entrypoint is None:
            if runtime_kind == "process":
                entrypoint: str | None = None
            else:
                raise ValueError("manifest missing required field: entrypoint")
        else:
            entrypoint = _coerce_optional_str(raw_entrypoint, "entrypoint")
        required = _coerce_string_list(raw.get("required_capabilities", []), "required_capabilities")
        optional = _coerce_string_list(raw.get("optional_capabilities", []), "optional_capabilities")
        platform_support = _coerce_string_list(raw.get("platform_support", []), "platform_support")
        variants = _coerce_variants(raw.get("variants", []))
        min_runtime_protocol_version = _coerce_optional_str(
            raw.get("min_runtime_protocol_version"), "min_runtime_protocol_version"
        )
        max_runtime_protocol_version = _coerce_optional_str(
            raw.get("max_runtime_protocol_version"), "max_runtime_protocol_version"
        )
        debug_policy = _coerce_debug_policy(raw.get("debug_policy", None))
        display_raw = raw.get("display", {})
        if not isinstance(display_raw, dict):
            raise ValueError("display must be a table/object")
        display_width = (
            _coerce_optional_positive_int(display_raw.get("width"), "display.width")
            if "width" in display_raw
            else None
        )
        display_height = (
            _coerce_optional_positive_int(display_raw.get("height"), "display.height")
            if "height" in display_raw
            else None
        )
        display_native_width = (
            _coerce_optional_positive_int(display_raw.get("native_width"), "display.native_width")
            if "native_width" in display_raw
            else None
        )
        display_native_height = (
            _coerce_optional_positive_int(display_raw.get("native_height"), "display.native_height")
            if "native_height" in display_raw
            else None
        )
        display_resizable = (
            _coerce_optional_bool(display_raw.get("resizable"), "display.resizable")
            if "resizable" in display_raw
            else None
        )
        display_title = _coerce_optional_str(display_raw.get("title"), "display.title")
        display_icon = _coerce_optional_str(display_raw.get("icon"), "display.icon")
        bar_raw = display_raw.get("bar_color_rgba", [0, 0, 0, 255])
        display_bar_color_rgba = (int(bar_raw[0]), int(bar_raw[1]), int(bar_raw[2]), int(bar_raw[3]))
        display_default_coordinate_frame = _coerce_optional_str(
            display_raw.get("default_coordinate_frame"),
            "display.default_coordinate_frame",
        ) or PRESET_SCREEN_TL
        render_raw = raw.get("render", {})
        render_preferred, render_fallbacks = _coerce_render_config(render_raw)
        web_config = _coerce_web_config(raw.get("web", None), display_title=display_title, display_icon=display_icon)
        mcp_config = _coerce_mcp_config(raw.get("mcp", None))
        install_config = _coerce_install_config(
            raw.get("install", None),
            display_title=display_title,
            display_icon=display_icon,
        )
        manifest = AppManifest(
            app_id=app_id,
            protocol_version=protocol_version,
            entrypoint=entrypoint,
            required_capabilities=required,
            optional_capabilities=optional,
            platform_support=platform_support,
            variants=variants,
            runtime_kind=runtime_kind,
            runtime_transport=runtime_transport,
            process_command=process_command,
            min_runtime_protocol_version=min_runtime_protocol_version,
            max_runtime_protocol_version=max_runtime_protocol_version,
            debug_policy=debug_policy,
            display_width=display_width,
            display_height=display_height,
            display_native_width=display_native_width,
            display_native_height=display_native_height,
            display_resizable=display_resizable,
            display_title=display_title,
            display_icon=display_icon,
            display_bar_color_rgba=display_bar_color_rgba,
            display_default_coordinate_frame=display_default_coordinate_frame,
            render_preferred=render_preferred,
            render_fallbacks=render_fallbacks,
            web=web_config,
            mcp=mcp_config,
            install=install_config,
            sandbox=sandbox_config,
        )
        self._validate_manifest(manifest)
        return manifest

    def run(
        self,
        app_dir: str | Path,
        *,
        max_ticks: int = 1,
        target_fps: int = 60,
        present_fps: int | None = None,
        on_tick: Callable[[], None] | None = None,
        should_continue: Callable[[], bool] | None = None,
    ) -> None:
        if max_ticks <= 0:
            raise ValueError("max_ticks must be > 0")
        rate = FrameRateController(target_fps=target_fps, present_fps=present_fps)

        app_path = Path(app_dir).resolve()
        manifest = self.load_manifest(app_path)
        granted = self.resolve_capabilities(manifest)
        ctx = self.build_context(granted_capabilities=granted, manifest=manifest)
        resolved = self.resolve_variant(app_path, manifest)
        if resolved.entrypoint is None:
            raise ValueError(f"app `{manifest.app_id}` requires an entrypoint for in-process execution")
        lifecycle = self.load_lifecycle(
            resolved.module_dir,
            resolved.entrypoint,
            app_root=app_path,
        )

        self._hdi.start()
        self._sensor_manager.start()
        started = False
        try:
            lifecycle.init(ctx)
            started = True
            last = time.perf_counter()
            for _ in range(max_ticks):
                if should_continue is not None and not should_continue():
                    break
                if on_tick is not None:
                    on_tick()
                now = time.perf_counter()
                dt = max(0.0, now - last)
                last = now
                lifecycle.loop(ctx, dt)
                sleep_for = rate.compute_sleep(loop_started_at=now, loop_finished_at=time.perf_counter())
                if sleep_for > 0:
                    time.sleep(sleep_for)
        except Exception as exc:  # noqa: BLE001
            self._last_error = exc
            raise
        finally:
            if started:
                try:
                    lifecycle.stop(ctx)
                except Exception as exc:  # noqa: BLE001
                    self._last_error = exc
                    raise
            self._hdi.stop()
            self._sensor_manager.stop()

    def resolve_capabilities(self, manifest: AppManifest) -> set[str]:
        granted: set[str] = set()
        denied_required: list[str] = []
        for capability in manifest.required_capabilities:
            if self._capability_decider(capability):
                granted.add(capability)
                self._audit_capability("granted_required", capability)
            else:
                denied_required.append(capability)
                self._audit_capability("denied_required", capability)
        if denied_required:
            raise PermissionError(
                "required capabilities denied: " + ", ".join(sorted(denied_required))
            )
        for capability in manifest.optional_capabilities:
            if self._capability_decider(capability):
                granted.add(capability)
                self._audit_capability("granted_optional", capability)
            else:
                self._audit_capability("denied_optional", capability)
        return granted

    def build_context(self, granted_capabilities: set[str], manifest: AppManifest | None = None) -> AppContext:
        default_frame = PRESET_SCREEN_TL
        if manifest is not None:
            default_frame = manifest.display_default_coordinate_frame
        return AppContext(
            matrix=self._matrix,
            hdi=self._hdi,
            sensor_manager=self._sensor_manager,
            granted_capabilities=granted_capabilities,
            security_audit_logger=self._capability_audit_logger,
            logical_width_px=self._logical_width_px,
            logical_height_px=self._logical_height_px,
            scene_buffer=self._scene_buffer,
            app_manifest=manifest,
            coordinate_frames=CoordinateFrameRegistry(
                width=int(round(self._logical_width_px)),
                height=int(round(self._logical_height_px)),
                default_frame=default_frame,
            ),
        )

    def resolve_debug_policy_profile(self, manifest: AppManifest) -> dict[str, object]:
        policy = manifest.debug_policy
        if self._host_os != "macos":
            return {
                "supported": False,
                "enable_default_debug_root": False,
                "declared_capabilities": [policy.non_macos_stub_capability],
                "unsupported_reason": policy.non_macos_unsupported_reason,
                "host_os": self._host_os,
            }
        if not policy.enable_default_debug_root:
            return {
                "supported": False,
                "enable_default_debug_root": False,
                "declared_capabilities": [],
                "unsupported_reason": "disabled by manifest debug_policy with explicit approval",
                "host_os": self._host_os,
            }
        return {
            "supported": True,
            "enable_default_debug_root": True,
            "declared_capabilities": ["debug.root.default"],
            "unsupported_reason": None,
            "host_os": self._host_os,
        }

    def load_lifecycle(
        self,
        app_dir: Path,
        entrypoint: str,
        *,
        app_root: Path | None = None,
    ) -> AppLifecycle:
        module_name, symbol_name = _parse_entrypoint(entrypoint)
        extra_paths = (app_root,) if app_root is not None else ()
        module = _load_module_from_app_dir(app_dir, module_name, extra_sys_paths=extra_paths)
        if not hasattr(module, symbol_name):
            raise ValueError(f"entrypoint symbol not found: {entrypoint}")
        symbol = getattr(module, symbol_name)
        lifecycle = symbol() if callable(symbol) else symbol
        for method_name in ("init", "loop", "stop"):
            method = getattr(lifecycle, method_name, None)
            if method is None or not callable(method):
                raise ValueError(f"entrypoint lifecycle missing callable `{method_name}`: {entrypoint}")
        return lifecycle

    def resolve_variant(self, app_dir: Path, manifest: AppManifest) -> ResolvedAppVariant:
        if manifest.platform_support and self._host_os not in manifest.platform_support:
            raise RuntimeError(
                f"app `{manifest.app_id}` does not support host os `{self._host_os}`; "
                f"supported={','.join(sorted(manifest.platform_support))}"
            )
        if not manifest.variants:
            command = list(manifest.process_command)
            _validate_resolved_command_within_app_dir(app_dir, app_dir, command, variant_id="default")
            return ResolvedAppVariant(
                variant_id="default",
                entrypoint=manifest.entrypoint,
                module_dir=app_dir,
                command=command,
            )

        candidates: list[AppVariant] = []
        for variant in manifest.variants:
            if self._host_os not in variant.os:
                continue
            if variant.arch and self._host_arch not in variant.arch:
                continue
            candidates.append(variant)
        if not candidates:
            raise RuntimeError(
                f"no app variant for host os={self._host_os} arch={self._host_arch} in `{manifest.app_id}`"
            )

        candidates.sort(key=lambda v: (0 if v.arch else 1, v.variant_id))
        selected = candidates[0]
        module_dir = app_dir
        if selected.module_root:
            candidate = (app_dir / selected.module_root).resolve()
            app_root = app_dir.resolve()
            if candidate != app_root and app_root not in candidate.parents:
                raise ValueError(f"variant `{selected.variant_id}` module_root escapes app directory")
            module_dir = candidate
        command = list(selected.command) if selected.command is not None else list(manifest.process_command)
        _validate_resolved_command_within_app_dir(app_dir, module_dir, command, variant_id=selected.variant_id)
        return ResolvedAppVariant(
            variant_id=selected.variant_id,
            entrypoint=selected.entrypoint or manifest.entrypoint,
            module_dir=module_dir,
            command=command,
        )

    def _validate_manifest(self, manifest: AppManifest) -> None:
        compat = check_protocol_compatibility(
            manifest.protocol_version,
            min_runtime_version=manifest.min_runtime_protocol_version,
            max_runtime_version=manifest.max_runtime_protocol_version,
        )
        if not compat.accepted:
            raise ValueError(compat.warning or "protocol compatibility check failed")
        if compat.warning:
            LOGGER.warning("%s", compat.warning)
        for os_name in manifest.platform_support:
            _normalize_os_name(os_name)
        variant_ids: set[str] = set()
        for variant in manifest.variants:
            if variant.variant_id in variant_ids:
                raise ValueError(f"duplicate variant id: {variant.variant_id}")
            variant_ids.add(variant.variant_id)
            if not variant.os:
                raise ValueError(f"variant `{variant.variant_id}` must declare at least one os")
            for os_name in variant.os:
                _normalize_os_name(os_name)
            for arch_name in variant.arch:
                _normalize_arch_name(arch_name)
        if manifest.runtime_kind == "python_inproc":
            if manifest.entrypoint is None:
                raise ValueError("manifest missing required field: entrypoint")
            _parse_entrypoint(manifest.entrypoint)
        elif manifest.entrypoint is not None:
            _parse_entrypoint(manifest.entrypoint)
        for variant in manifest.variants:
            if variant.entrypoint is not None:
                _parse_entrypoint(variant.entrypoint)
            if variant.command is not None:
                _validate_command(variant.command, f"variant `{variant.variant_id}` command")
        if manifest.process_command:
            _validate_command(manifest.process_command, "runtime.command")
        if manifest.runtime_kind == "process" and not manifest.process_command:
            if not manifest.variants or any(not variant.command for variant in manifest.variants):
                raise ValueError("runtime.kind=process requires runtime.command or per-variant command")
        if manifest.runtime_transport != "stdio_jsonl":
            raise ValueError(f"unsupported runtime transport: {manifest.runtime_transport}")
        if manifest.debug_policy.schema_version != 1:
            raise ValueError("debug_policy.schema_version must be 1")
        if manifest.debug_policy.non_macos_behavior != "explicit_stub":
            raise ValueError("debug_policy.non_macos_behavior must be explicit_stub")
        if (
            not manifest.debug_policy.enable_default_debug_root
            and not (manifest.debug_policy.disable_debug_root_approval or "").strip()
        ):
            raise ValueError(
                "debug_policy.disable_debug_root_approval is required when enable_default_debug_root=false"
            )
        _validate_coordinate_frame_name(manifest.display_default_coordinate_frame, "display.default_coordinate_frame")
        _validate_render_mode(manifest.render_preferred, "render.preferred", allow_auto=True)
        if not manifest.render_fallbacks:
            raise ValueError("render.fallbacks must contain at least one render mode")
        for idx, mode in enumerate(manifest.render_fallbacks):
            _validate_render_mode(mode, f"render.fallbacks[{idx}]", allow_auto=False)
        for idx, asset in enumerate(manifest.web.assets):
            if Path(asset).is_absolute() or ".." in Path(asset).parts:
                raise ValueError(f"web.assets[{idx}] must be a relative path inside the app directory")
        _validate_install_config(manifest.install)
        _validate_sandbox_config(manifest.sandbox)

    def _audit_capability(self, action: str, capability: str) -> None:
        if self._capability_audit_logger is None:
            return
        self._capability_audit_logger(
            {
                "ts_ns": time.time_ns(),
                "action": action,
                "capability": capability,
                "actor": "app_runtime",
            }
        )


def _coerce_string_list(value: object, field_name: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{field_name} must be a list")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{field_name} entries must be strings")
        out.append(item)
    return out


def _coerce_optional_str(value: object, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string if provided")
    return value


_BUNDLE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9][A-Za-z0-9_-]*)+$")
_URL_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*$")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_WINDOWS_ABS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


def _is_absolute_path(value: str) -> bool:
    return (
        value.startswith("/")
        or value.startswith("\\")
        or Path(value).is_absolute()
        or PurePosixPath(value).is_absolute()
        or PureWindowsPath(value).is_absolute()
        or bool(_WINDOWS_ABS_DRIVE_RE.match(value))
    )


def _validate_relative_app_path(value: str, field_name: str, *, allow_dot: bool = False) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty relative path inside the app directory")
    if "\x00" in value:
        raise ValueError(f"{field_name} must not contain null bytes")
    if value == "~" or value.startswith("~/") or value.startswith("~\\"):
        raise ValueError(f"{field_name} must be a relative path inside the app directory")
    if _is_absolute_path(value) or _WINDOWS_DRIVE_RE.match(value):
        raise ValueError(f"{field_name} must be a relative path inside the app directory (absolute paths are not allowed)")
    segments = [seg for seg in re.split(r"[\\/]+", value) if seg]
    if ".." in segments:
        raise ValueError(f"{field_name} must not contain '..' path escapes")
    if not allow_dot and (not segments or all(seg == "." for seg in segments)):
        raise ValueError(f"{field_name} must point to a path inside the app directory")
    return value


def _validate_command(command: list[str], field_name: str) -> list[str]:
    if not isinstance(command, list) or not command:
        raise ValueError(f"{field_name} must be a non-empty list of strings")
    for idx, item in enumerate(command):
        if not isinstance(item, str) or not item.strip() or "\x00" in item:
            raise ValueError(f"{field_name}[{idx}] must be a non-empty string without null bytes")
    executable = command[0]
    if executable == "~" or executable.startswith("~/") or executable.startswith("~\\"):
        raise ValueError(f"{field_name}[0] must not use home-directory path expansion")
    if _WINDOWS_DRIVE_RE.match(executable) and not _WINDOWS_ABS_DRIVE_RE.match(executable):
        raise ValueError(f"{field_name}[0] must not use a drive-relative path")
    segments = [seg for seg in re.split(r"[\\/]+", executable) if seg]
    if ".." in segments:
        raise ValueError(f"{field_name}[0] must not contain '..' path escapes")
    if not _is_absolute_path(executable) and (not segments or all(seg == "." for seg in segments)):
        raise ValueError(f"{field_name}[0] must reference an executable, not the current directory")
    return command


def _validate_resolved_command_within_app_dir(
    app_dir: Path,
    base_dir: Path,
    command: list[str],
    *,
    variant_id: str,
) -> None:
    if not command:
        return
    executable = command[0]
    if _is_absolute_path(executable):
        return
    if "/" not in executable and "\\" not in executable and not executable.startswith("."):
        return
    candidate = (base_dir / executable).resolve()
    app_root = app_dir.resolve()
    if candidate == app_root or app_root not in candidate.parents:
        raise ValueError(f"variant `{variant_id}` command escapes app directory: {executable}")


def _coerce_command(value: object, field_name: str, *, allow_empty: bool) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{field_name} must be a list")
    if not value:
        if allow_empty:
            return []
        raise ValueError(f"{field_name} must be a non-empty list of strings")
    command: list[str] = []
    for idx, item in enumerate(value):
        if not isinstance(item, str) or not item.strip() or "\x00" in item:
            raise ValueError(f"{field_name}[{idx}] must be a non-empty string without null bytes")
        command.append(item)
    return _validate_command(command, field_name)


def _coerce_strict_bool(value: object, field_name: str, *, default: bool) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError(f"{field_name} must be a boolean")
    return value


def _validate_sandbox_config(config: AppSandboxConfig) -> None:
    if not isinstance(config.enabled, bool):
        raise ValueError("runtime.sandbox.enabled must be a boolean")
    if config.profile not in SANDBOX_PROFILES:
        raise ValueError(
            "runtime.sandbox.profile must be one of: " + ", ".join(SANDBOX_PROFILES)
        )
    for idx, path in enumerate(config.allow_read):
        _validate_relative_app_path(path, f"runtime.sandbox.allow_read[{idx}]", allow_dot=True)
    for idx, path in enumerate(config.allow_write):
        _validate_relative_app_path(path, f"runtime.sandbox.allow_write[{idx}]", allow_dot=True)
    for idx, env_name in enumerate(config.allow_env):
        if not isinstance(env_name, str) or not _ENV_NAME_RE.fullmatch(env_name):
            raise ValueError(f"runtime.sandbox.allow_env[{idx}] must be a valid environment variable name")
        if is_blocked_secret_env_var(env_name):
            raise ValueError(
                f"runtime.sandbox.allow_env[{idx}] cannot include blocked secret or host variable: {env_name!r}"
            )
    if not isinstance(config.allow_network, bool):
        raise ValueError("runtime.sandbox.allow_network must be a boolean")
    if not isinstance(config.allow_subprocess_exec, bool):
        raise ValueError("runtime.sandbox.allow_subprocess_exec must be a boolean")


def _coerce_sandbox_config(value: object) -> AppSandboxConfig:
    if value is None:
        return AppSandboxConfig()
    if not isinstance(value, dict):
        raise ValueError("runtime.sandbox must be a table/object")
    enabled = _coerce_strict_bool(value.get("enabled"), "runtime.sandbox.enabled", default=True)
    raw_profile = _coerce_optional_str(value.get("profile"), "runtime.sandbox.profile")
    profile = "strict" if raw_profile is None else raw_profile
    if profile not in SANDBOX_PROFILES:
        raise ValueError(
            "runtime.sandbox.profile must be one of: " + ", ".join(SANDBOX_PROFILES)
        )
    allow_read = tuple(
        _validate_relative_app_path(item, f"runtime.sandbox.allow_read[{idx}]", allow_dot=True)
        for idx, item in enumerate(_coerce_string_list(value.get("allow_read", []), "runtime.sandbox.allow_read"))
    )
    allow_write = tuple(
        _validate_relative_app_path(item, f"runtime.sandbox.allow_write[{idx}]", allow_dot=True)
        for idx, item in enumerate(_coerce_string_list(value.get("allow_write", []), "runtime.sandbox.allow_write"))
    )
    allow_env_list = _coerce_string_list(value.get("allow_env", []), "runtime.sandbox.allow_env")
    allow_env: list[str] = []
    for idx, env_name in enumerate(allow_env_list):
        if not _ENV_NAME_RE.fullmatch(env_name):
            raise ValueError(f"runtime.sandbox.allow_env[{idx}] must be a valid environment variable name")
        if is_blocked_secret_env_var(env_name):
            raise ValueError(
                f"runtime.sandbox.allow_env[{idx}] cannot include blocked secret or host variable: {env_name!r}"
            )
        allow_env.append(env_name)
    allow_network = _coerce_strict_bool(value.get("allow_network"), "runtime.sandbox.allow_network", default=False)
    allow_subprocess_exec = _coerce_strict_bool(
        value.get("allow_subprocess_exec"),
        "runtime.sandbox.allow_subprocess_exec",
        default=False,
    )
    return AppSandboxConfig(
        enabled=enabled,
        profile=profile,  # type: ignore[arg-type]
        allow_read=allow_read,
        allow_write=allow_write,
        allow_env=tuple(allow_env),
        allow_network=allow_network,
        allow_subprocess_exec=allow_subprocess_exec,
    )


def _validate_install_config(config: AppInstallConfig) -> None:
    if config.display_name is not None and not config.display_name.strip():
        raise ValueError("install.display_name must be a non-empty string")
    if config.bundle_id is not None:
        if len(config.bundle_id) > 255 or not _BUNDLE_ID_RE.fullmatch(config.bundle_id):
            raise ValueError(
                f"install.bundle_id must be a valid reverse-DNS bundle identifier: {config.bundle_id!r}"
            )
    if config.icon is not None:
        _validate_relative_app_path(config.icon, "install.icon", allow_dot=False)
    for idx, category in enumerate(config.categories):
        if not isinstance(category, str) or not category.strip():
            raise ValueError(f"install.categories[{idx}] must be a non-empty string")
    for idx, scheme in enumerate(config.url_schemes):
        if not isinstance(scheme, str) or not _URL_SCHEME_RE.fullmatch(scheme):
            raise ValueError(f"install.url_schemes[{idx}] must be a valid URL scheme: {scheme!r}")
    if not isinstance(config.background_agent, bool):
        raise ValueError("install.background_agent must be a boolean")
    if config.titlebar_style not in INSTALL_TITLEBAR_STYLES:
        raise ValueError(
            "install.titlebar_style must be one of: " + ", ".join(INSTALL_TITLEBAR_STYLES)
        )
    if not isinstance(config.editable, bool):
        raise ValueError("install.editable must be a boolean")
    for idx, asset in enumerate(config.assets):
        _validate_relative_app_path(asset, f"install.assets[{idx}]", allow_dot=False)


def _coerce_install_config(
    value: object,
    *,
    display_title: str | None,
    display_icon: str | None,
) -> AppInstallConfig:
    if value is None:
        return AppInstallConfig(display_name=display_title, icon=display_icon)
    if not isinstance(value, dict):
        raise ValueError("install must be a table/object")

    if "display_name" in value:
        raw_display_name = _coerce_optional_str(value.get("display_name"), "install.display_name")
        if raw_display_name is None or not raw_display_name.strip():
            raise ValueError("install.display_name must be a non-empty string")
        display_name: str | None = raw_display_name
    else:
        display_name = display_title

    bundle_id = _coerce_optional_str(value.get("bundle_id"), "install.bundle_id")
    if bundle_id is not None and (len(bundle_id) > 255 or not _BUNDLE_ID_RE.fullmatch(bundle_id)):
        raise ValueError(f"install.bundle_id must be a valid reverse-DNS bundle identifier: {bundle_id!r}")

    if "icon" in value:
        raw_icon = _coerce_optional_str(value.get("icon"), "install.icon")
        if raw_icon is None:
            raise ValueError("install.icon must be a non-empty relative path inside the app directory")
        icon: str | None = _validate_relative_app_path(raw_icon, "install.icon", allow_dot=False)
    else:
        icon = display_icon

    has_categories = "categories" in value
    has_category = "category" in value
    if has_categories and has_category:
        raise ValueError("install cannot declare both `category` and `categories`")
    if has_category:
        single_cat = _coerce_optional_str(value.get("category"), "install.category")
        if single_cat is None or not single_cat.strip():
            raise ValueError("install.category must be a non-empty string")
        categories: tuple[str, ...] = (single_cat,)
    else:
        raw_categories = _coerce_string_list(value.get("categories", []), "install.categories")
        for idx, cat in enumerate(raw_categories):
            if not cat.strip():
                raise ValueError(f"install.categories[{idx}] must be a non-empty string")
        categories = tuple(raw_categories)

    raw_schemes = _coerce_string_list(value.get("url_schemes", []), "install.url_schemes")
    normalized_schemes: list[str] = []
    for idx, scheme in enumerate(raw_schemes):
        if not _URL_SCHEME_RE.fullmatch(scheme):
            raise ValueError(f"install.url_schemes[{idx}] must be a valid URL scheme: {scheme!r}")
        normalized_schemes.append(scheme.lower())

    has_bg_agent = "background_agent" in value
    has_bg_mode = "background_mode" in value
    bg_agent = _coerce_strict_bool(value.get("background_agent"), "install.background_agent", default=False)
    bg_mode = _coerce_strict_bool(value.get("background_mode"), "install.background_mode", default=False)
    if has_bg_agent and has_bg_mode and bg_agent != bg_mode:
        raise ValueError("install.background_agent and install.background_mode must match if both are provided")
    background_agent = bg_agent if has_bg_agent else bg_mode

    raw_titlebar = _coerce_optional_str(value.get("titlebar_style"), "install.titlebar_style")
    titlebar_style = "default" if raw_titlebar is None else raw_titlebar
    if titlebar_style not in INSTALL_TITLEBAR_STYLES:
        raise ValueError(
            "install.titlebar_style must be one of: " + ", ".join(INSTALL_TITLEBAR_STYLES)
        )

    editable = _coerce_strict_bool(value.get("editable"), "install.editable", default=False)
    raw_assets = _coerce_string_list(value.get("assets", []), "install.assets")
    assets = tuple(
        _validate_relative_app_path(asset, f"install.assets[{idx}]", allow_dot=False)
        for idx, asset in enumerate(raw_assets)
    )
    config = AppInstallConfig(
        display_name=display_name,
        bundle_id=bundle_id,
        icon=icon,
        categories=categories,
        url_schemes=tuple(normalized_schemes),
        background_agent=background_agent,
        titlebar_style=titlebar_style,  # type: ignore[arg-type]
        editable=editable,
        assets=assets,
    )
    _validate_install_config(config)
    return config


def _coerce_runtime_config(
    value: object,
) -> tuple[Literal["python_inproc", "process"], Literal["stdio_jsonl"], list[str], AppSandboxConfig]:
    if value is None:
        return ("python_inproc", "stdio_jsonl", [], AppSandboxConfig())
    if not isinstance(value, dict):
        raise ValueError("runtime must be a table/object")
    raw_kind = _coerce_optional_str(value.get("kind"), "runtime.kind") or "python_inproc"
    raw_transport = _coerce_optional_str(value.get("transport"), "runtime.transport") or "stdio_jsonl"
    command_raw = value.get("command", [])
    if raw_kind not in {"python_inproc", "process"}:
        raise ValueError(f"unsupported runtime kind: {raw_kind}")
    if raw_transport != "stdio_jsonl":
        raise ValueError(f"unsupported runtime transport: {raw_transport}")
    command = _coerce_command(command_raw, "runtime.command", allow_empty=True)
    sandbox = _coerce_sandbox_config(value.get("sandbox", None))
    return (raw_kind, raw_transport, command, sandbox)


def _coerce_render_config(value: object) -> tuple[str, list[str]]:
    if value is None:
        return ("auto", ["scene", "ui", "matrix"])
    if not isinstance(value, dict):
        raise ValueError("render must be a table/object")
    preferred = _coerce_optional_str(value.get("preferred"), "render.preferred") or "auto"
    raw_fallbacks = value.get("fallbacks", ["scene", "ui", "matrix"])
    fallbacks = _coerce_string_list(raw_fallbacks, "render.fallbacks")
    return (preferred, fallbacks)


_WEB_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")


def _validate_web_hex_color(value: str | None, field_name: str) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    if not _WEB_HEX_COLOR_RE.fullmatch(stripped):
        raise ValueError(f"{field_name} must be a hex color (#RGB, #RRGGBB, or #RRGGBBAA)")
    return stripped.lower()


def _coerce_web_config(value: object, *, display_title: str | None, display_icon: str | None) -> AppWebConfig:
    if value is None:
        return AppWebConfig(title=display_title, icon=display_icon)
    if not isinstance(value, dict):
        raise ValueError("web must be a table/object")
    packages = _coerce_string_list(value.get("pyodide_packages", []), "web.pyodide_packages")
    assets = _coerce_string_list(value.get("assets", []), "web.assets")
    api_base_url = _coerce_optional_str(value.get("api_base_url"), "web.api_base_url") or "/api"
    title = _coerce_optional_str(value.get("title"), "web.title") or display_title
    short_name = _coerce_optional_str(value.get("short_name"), "web.short_name")
    icon = _coerce_optional_str(value.get("icon"), "web.icon") or display_icon
    theme_color = _validate_web_hex_color(
        _coerce_optional_str(value.get("theme_color"), "web.theme_color"),
        "web.theme_color",
    )
    background_color = _validate_web_hex_color(
        _coerce_optional_str(value.get("background_color"), "web.background_color"),
        "web.background_color",
    )
    return AppWebConfig(
        pyodide_packages=packages,
        assets=assets,
        api_base_url=api_base_url,
        title=title,
        short_name=short_name,
        icon=icon,
        theme_color=theme_color,
        background_color=background_color,
    )


def _validate_render_mode(value: str, field_name: str, *, allow_auto: bool) -> None:
    allowed = {"scene", "ui", "matrix"}
    if allow_auto:
        allowed = allowed | {"auto"}
    if value not in allowed:
        raise ValueError(f"{field_name} must be one of: {', '.join(sorted(allowed))}")


def _validate_coordinate_frame_name(value: str, field_name: str) -> None:
    if value not in {PRESET_SCREEN_TL, PRESET_CARTESIAN_BL, PRESET_CARTESIAN_CENTER}:
        raise ValueError(
            f"{field_name} must be one of: {PRESET_SCREEN_TL}, {PRESET_CARTESIAN_BL}, {PRESET_CARTESIAN_CENTER}"
        )


def _coerce_debug_policy(value: object) -> AppDebugPolicy:
    if value is None:
        return AppDebugPolicy()
    if not isinstance(value, dict):
        raise ValueError("debug_policy must be a table/object")

    schema_version = value.get("schema_version", 1)
    if not isinstance(schema_version, int):
        raise ValueError("debug_policy.schema_version must be an integer")

    enable_default_debug_root = value.get("enable_default_debug_root", True)
    if not isinstance(enable_default_debug_root, bool):
        raise ValueError("debug_policy.enable_default_debug_root must be a boolean")

    disable_debug_root_approval = _coerce_optional_str(
        value.get("disable_debug_root_approval"),
        "debug_policy.disable_debug_root_approval",
    )

    non_macos_behavior = _coerce_optional_str(
        value.get("non_macos_behavior"),
        "debug_policy.non_macos_behavior",
    ) or "explicit_stub"
    if non_macos_behavior != "explicit_stub":
        raise ValueError("debug_policy.non_macos_behavior must be explicit_stub")

    non_macos_stub_capability = _coerce_optional_str(
        value.get("non_macos_stub_capability"),
        "debug_policy.non_macos_stub_capability",
    ) or "debug.policy.non_macos.stub"
    if not non_macos_stub_capability.startswith("debug.") or ".stub" not in non_macos_stub_capability:
        raise ValueError("debug_policy.non_macos_stub_capability must be a debug.* stub capability")

    non_macos_unsupported_reason = _coerce_optional_str(
        value.get("non_macos_unsupported_reason"),
        "debug_policy.non_macos_unsupported_reason",
    ) or "macOS-first phase: explicit stub only"

    return AppDebugPolicy(
        schema_version=schema_version,
        enable_default_debug_root=enable_default_debug_root,
        disable_debug_root_approval=disable_debug_root_approval,
        non_macos_behavior=non_macos_behavior,
        non_macos_stub_capability=non_macos_stub_capability,
        non_macos_unsupported_reason=non_macos_unsupported_reason,
    )


def _coerce_mcp_config(value: object) -> AppMcpConfig:
    if value is None:
        return AppMcpConfig()
    if not isinstance(value, dict):
        raise ValueError("mcp must be a table/object")

    enabled = value.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError("mcp.enabled must be a boolean")

    allow_raw = value.get("allow", list(MCP_ALLOW_NAMES))
    allow = tuple(_coerce_string_list(allow_raw, "mcp.allow"))
    unknown = [name for name in allow if name not in MCP_ALLOW_NAMES]
    if unknown:
        raise ValueError(
            "mcp.allow has unknown entries: "
            + ", ".join(sorted(unknown))
            + " (valid: "
            + ", ".join(MCP_ALLOW_NAMES)
            + ")"
        )

    return AppMcpConfig(enabled=enabled, allow=allow)


def _coerce_variants(value: object) -> list[AppVariant]:
    if not isinstance(value, list):
        raise ValueError("variants must be a list")
    variants: list[AppVariant] = []
    for idx, item in enumerate(value):
        if not isinstance(item, dict):
            raise ValueError("variants entries must be tables")
        try:
            variant_id = str(item["id"])
        except KeyError as exc:
            raise ValueError(f"variants[{idx}] missing required field: {exc.args[0]}") from exc
        os_list = _coerce_string_list(item.get("os", []), f"variants[{idx}].os")
        arch_list = _coerce_string_list(item.get("arch", []), f"variants[{idx}].arch")
        module_root = _coerce_optional_str(item.get("module_root"), f"variants[{idx}].module_root")
        entrypoint = _coerce_optional_str(item.get("entrypoint"), f"variants[{idx}].entrypoint")
        command: list[str] | None = None
        if "command" in item and item["command"] is not None:
            command = _coerce_command(item["command"], f"variants[{idx}].command", allow_empty=False)
        variants.append(
            AppVariant(
                variant_id=variant_id,
                os=[_normalize_os_name(x) for x in os_list],
                arch=[_normalize_arch_name(x) for x in arch_list],
                module_root=module_root,
                entrypoint=entrypoint,
                command=command,
            )
        )
    return variants


def _parse_entrypoint(entrypoint: str) -> tuple[str, str]:
    if ":" not in entrypoint:
        raise ValueError("entrypoint must use `module:symbol` format")
    module_name, symbol_name = entrypoint.split(":", 1)
    module_name = module_name.strip()
    symbol_name = symbol_name.strip()
    if not module_name or not symbol_name:
        raise ValueError("entrypoint must include non-empty module and symbol")
    return module_name, symbol_name


_MANAGED_APP_SYS_PATHS: set[str] = set()
_PROTECTED_TOP_LEVEL_MODULES: frozenset[str] = frozenset(
    {"luvatrix", "luvatrix_core", "luvatrix_ui", "luvatrix_plot", "pytest"}
)


def _is_path_within(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def _has_local_top_level_module(search_dirs: tuple[Path, ...], top_name: str) -> bool:
    for directory in search_dirs:
        if (
            (directory / f"{top_name}.py").is_file()
            or (directory / f"{top_name}.pyc").is_file()
            or (directory / top_name / "__init__.py").is_file()
            or (directory / top_name).is_dir()
        ):
            return True
    return False


def _ensure_app_import_paths(search_dirs: tuple[Path, ...]) -> None:
    """Keep app directories on ``sys.path`` without duplicates and prevent stale sibling shadowing."""
    ordered_dirs: list[Path] = []
    seen_strs: set[str] = set()
    for raw_dir in search_dirs:
        resolved = Path(raw_dir).resolve()
        resolved_str = str(resolved)
        if resolved_str not in seen_strs and resolved.is_dir():
            seen_strs.add(resolved_str)
            ordered_dirs.append(resolved)
    if not ordered_dirs:
        return

    ordered_tuple = tuple(ordered_dirs)
    previous_managed_dirs = tuple(
        Path(p) for p in _MANAGED_APP_SYS_PATHS if p not in seen_strs
    )

    if previous_managed_dirs:
        for mod_name, mod_obj in list(sys.modules.items()):
            top_name = mod_name.split(".", 1)[0]
            if top_name in _PROTECTED_TOP_LEVEL_MODULES or mod_name.startswith("luvatrix_app_"):
                continue
            mod_file = getattr(mod_obj, "__file__", None)
            if not isinstance(mod_file, str) or not mod_file:
                continue
            try:
                mod_path = Path(mod_file).resolve()
            except OSError:
                continue
            if any(_is_path_within(mod_path, cur_dir) for cur_dir in ordered_tuple):
                continue
            if any(_is_path_within(mod_path, prev_dir) for prev_dir in previous_managed_dirs):
                if _has_local_top_level_module(ordered_tuple, top_name):
                    sys.modules.pop(mod_name, None)

    # Place current app search dirs at the front in priority order without duplicates.
    # Persists on sys.path so lazy sibling imports inside create()/init()/loop() resolve.
    for directory in reversed(ordered_dirs):
        dir_str = str(directory)
        while dir_str in sys.path:
            sys.path.remove(dir_str)
        sys.path.insert(0, dir_str)
        _MANAGED_APP_SYS_PATHS.add(dir_str)
    importlib.invalidate_caches()


def _load_module_from_app_dir(
    app_dir: Path,
    module_name: str,
    *,
    extra_sys_paths: tuple[Path, ...] = (),
):
    rel_parts = module_name.split(".")
    module_path = app_dir.joinpath(*rel_parts).with_suffix(".py")
    if not module_path.exists():
        module_path = module_path.with_suffix(".pyc")
    if not module_path.exists():
        raise ValueError(f"entrypoint module file not found: {module_name}")
    _ensure_app_import_paths((module_path.parent, app_dir, *extra_sys_paths))
    unique_name = f"luvatrix_app_{abs(hash((str(app_dir), module_name)))}"
    spec = importlib.util.spec_from_file_location(unique_name, module_path)
    if spec is None or spec.loader is None:
        raise ValueError(f"unable to load entrypoint module: {module_name}")
    module = importlib.util.module_from_spec(spec)
    # Register before execution so decorators/introspection (e.g. dataclasses)
    # can resolve cls.__module__ during module import.
    sys.modules[unique_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(unique_name, None)
        raise
    return module


def _sanitize_sensor_sample(sample: SensorSample, granted_capabilities: set[str]) -> SensorSample:
    if sample.status != "OK" or sample.value is None:
        return sample
    if "sensor.high_precision" in granted_capabilities:
        return sample
    value = sample.value
    if sample.sensor_type == "thermal.temperature" and isinstance(value, (int, float)):
        value = round(float(value) * 2.0) / 2.0
    elif sample.sensor_type == "power.voltage_current" and isinstance(value, dict):
        out: dict[str, object] = {}
        for k, v in value.items():
            if isinstance(v, (int, float)):
                out[k] = round(float(v), 1)
            else:
                out[k] = v
        value = out
    elif sample.sensor_type == "sensor.motion" and isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if isinstance(v, (int, float)):
                out[k] = round(float(v), 0)
            else:
                out[k] = v
        value = out
    elif sample.sensor_type in {"camera.device", "microphone.device", "speaker.device"} and isinstance(value, dict):
        sanitized = {
            "available": bool(value.get("available", False)),
            "device_count": int(value.get("device_count", 0)),
            "default_present": bool(value.get("default_present", False)),
        }
        if sample.sensor_type == "camera.device":
            for key in (
                "status",
                "mode",
                "permission",
                "camera_id",
                "primary_camera_id",
                "secondary_camera_id",
                "active_camera_ids",
                "dual_supported",
                "dual_active",
                "inventory",
                "streams",
                "native",
                "raw_capture",
                "raw_controls",
                "preview_controls",
                "preview_quality",
                "preview_target_mode",
                "preview_pipeline_mode",
                "preview_pipeline",
                "preview_renderer",
                "preview_gpu_ready",
                "private_preview",
                "gpu_preview",
                "session_targets",
                "last_error",
            ):
                if key in value:
                    sanitized[key] = value[key]
        value = sanitized
    elif sample.sensor_type == "display.refresh" and isinstance(value, dict):
        sanitized = {}
        for key in (
            "supported_modes",
            "requested_refresh_hz",
            "selected_mode_id",
            "actual_refresh_hz",
            "surface_frame_rate_hz",
            "honored",
            "camera_active",
            "last_error",
        ):
            if key in value:
                sanitized[key] = value[key]
        value = sanitized
    return SensorSample(
        sample_id=sample.sample_id,
        ts_ns=sample.ts_ns,
        sensor_type=sample.sensor_type,
        status=sample.status,
        value=value,
        unit=sample.unit,
    )


def _normalize_dirty_rects(
    dirty_rects: list[tuple[int, int, int, int]] | None,
    matrix_width: int,
    matrix_height: int,
) -> list[tuple[int, int, int, int]] | None:
    if not dirty_rects:
        return None
    out: list[tuple[int, int, int, int]] = []
    for item in dirty_rects:
        if not isinstance(item, tuple) or len(item) != 4:
            continue
        try:
            x = int(item[0])
            y = int(item[1])
            w = int(item[2])
            h = int(item[3])
        except (TypeError, ValueError):
            continue
        if w <= 0 or h <= 0:
            continue
        if x >= matrix_width or y >= matrix_height:
            continue
        cx = max(0, x)
        cy = max(0, y)
        cw = min(w - max(0, -x), matrix_width - cx)
        ch = min(h - max(0, -y), matrix_height - cy)
        if cw <= 0 or ch <= 0:
            continue
        out.append((cx, cy, cw, ch))
    if not out:
        return None
    out.sort(key=lambda r: (r[1], r[0], r[2], r[3]))
    return out


def _normalize_scroll_shift(scroll_shift: tuple[int, int] | None) -> tuple[int, int] | None:
    if scroll_shift is None:
        return None
    if not isinstance(scroll_shift, tuple) or len(scroll_shift) != 2:
        return None
    try:
        dx = int(scroll_shift[0])
        dy = int(scroll_shift[1])
    except (TypeError, ValueError):
        return None
    return (dx, dy)


def _normalize_os_name(value: str) -> str:
    normalized = value.strip().lower().replace("_", "").replace("-", "")
    aliases = {
        "darwin": "macos",
        "macos": "macos",
        "osx": "macos",
        "mac": "macos",
        "windows": "windows",
        "win": "windows",
        "linux": "linux",
        "android": "android",
        "ios": "ios",
        "web": "web",
        "wasm": "web",
    }
    if normalized not in aliases:
        raise ValueError(f"unsupported os identifier: {value}")
    return aliases[normalized]


def _normalize_arch_name(value: str) -> str:
    normalized = value.strip().lower().replace("_", "").replace("-", "")
    aliases = {
        "arm64": "arm64",
        "aarch64": "arm64",
        "x8664": "x86_64",
        "amd64": "x86_64",
        "x64": "x86_64",
    }
    if normalized not in aliases:
        raise ValueError(f"unsupported arch identifier: {value}")
    return aliases[normalized]
