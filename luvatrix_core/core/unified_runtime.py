from __future__ import annotations

from dataclasses import dataclass
import logging
import math
from pathlib import Path
import time
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from .window_matrix import WindowMatrix

from luvatrix_core import accel
from luvatrix_core.targets.base import RenderTarget
from luvatrix_core.targets.scene_target import SceneRenderTarget

from .app_runtime import AppManifest, AppRuntime
from .display_runtime import DisplayRuntime
from .energy_safety import EnergySafetyController
from .frame_rate_controller import FrameRateController
from .hdi_thread import HDIThread
from .mcp_http import McpHttpServer
from .mcp_runtime import (
    McpRuntimeBridge,
    McpScreenshot,
    RingBufferLogHandler,
    generate_session_token,
    mcp_capabilities_for_allow,
    remove_discovery_file,
    scene_node_to_dict,
    write_discovery_file,
)
from .scene_display_runtime import SceneDisplayRuntime
from .scene_graph import SceneGraphBuffer
from .scene_rasterizer import rasterize_scene_frame
from .sensor_manager import SensorManagerThread


def _wire_scene_backing_scale(ctx, scene_target) -> None:
    """Connect the scene target's live backing scale to the app context.

    Targets that cannot report a scale simply lack the method (or return the
    protocol default of 1.0); the context falls back to 1.0 either way.
    """
    scale_getter = getattr(scene_target, "backing_scale", None)
    if callable(scale_getter):
        ctx.set_backing_scale_provider(scale_getter)


@dataclass(frozen=True)
class UnifiedRunResult:
    ticks_run: int
    frames_presented: int
    stopped_by_target_close: bool
    stopped_by_energy_safety: bool


@dataclass
class _McpSession:
    bridge: McpRuntimeBridge
    server: McpHttpServer
    log_handler: RingBufferLogHandler
    previous_root_log_level: int

    def shutdown(self, app_path: Path) -> None:
        self.server.stop()
        root = logging.getLogger()
        root.removeHandler(self.log_handler)
        root.setLevel(self.previous_root_log_level)
        remove_discovery_file(app_path)


class _ProcessMcpHookAdapter:
    """Bridges ``ProcessLifecycleClient`` properties/IPC calls to ``McpRuntimeBridge`` hooks."""

    def __init__(self, client: Any, ctx: Any) -> None:
        self._client = client
        self._ctx = ctx

    def mcp_tools(self) -> list[dict[str, Any]]:
        return [dict(tool) for tool in self._client.mcp_tools]

    def mcp_call(self, name: str, arguments: dict[str, Any]) -> Any:
        return self._client.call_mcp_tool(name, arguments, ctx=self._ctx)

    def mcp_state(self) -> dict[str, Any]:
        return self._client.mcp_state


class _RollingRate:
    def __init__(self) -> None:
        self._window_start = time.perf_counter()
        self._window_count = 0
        self._last_rate = 0.0

    def mark(self) -> None:
        self._window_count += 1
        now = time.perf_counter()
        elapsed = now - self._window_start
        if elapsed >= 0.5:
            self._last_rate = self._window_count / max(1e-6, elapsed)
            self._window_count = 0
            self._window_start = now

    @property
    def rate(self) -> float:
        return float(self._last_rate)


class UnifiedRuntime:
    """Runs app lifecycle and display presentation in one loop."""

    def __init__(
        self,
        matrix: WindowMatrix,
        target: RenderTarget,
        hdi: HDIThread,
        sensor_manager: SensorManagerThread,
        capability_decider: Callable[[str], bool] | None = None,
        capability_audit_logger: Callable[[dict[str, object]], None] | None = None,
        energy_safety: EnergySafetyController | None = None,
        logical_width_px: float | None = None,
        logical_height_px: float | None = None,
        scene_target: SceneRenderTarget | None = None,
        render_mode: str = "auto",
        active_provider: Callable[[], bool] | None = None,
        vsync_read_fd: int | None = None,
        host_os: str | None = None,
        host_arch: str | None = None,
        mcp_enabled: bool = False,
    ) -> None:
        if render_mode not in ("auto", "matrix", "scene"):
            raise ValueError("render_mode must be one of: auto, matrix, scene")
        self._mcp_enabled = mcp_enabled
        self._capability_audit_logger = capability_audit_logger
        self._hdi = hdi
        self._render_mode = render_mode
        self._scene_target = scene_target
        self._active_provider = active_provider
        self._vsync_read_fd = vsync_read_fd
        self._app_loop_rate = _RollingRate()
        self._app_loop_ticks = 0
        self._frames_presented = 0
        self._scene_buffer = SceneGraphBuffer() if scene_target is not None and render_mode in ("auto", "scene") else None
        if render_mode == "scene" and scene_target is None:
            raise ValueError("render_mode='scene' requires a scene_target")
        self._matrix = matrix
        self._target = target
        self._app_runtime = AppRuntime(
            matrix=matrix,
            hdi=hdi,
            sensor_manager=sensor_manager,
            capability_decider=capability_decider,
            capability_audit_logger=capability_audit_logger,
            logical_width_px=logical_width_px,
            logical_height_px=logical_height_px,
            scene_buffer=self._scene_buffer,
            host_os=host_os,
            host_arch=host_arch,
        )
        self._display_runtime = DisplayRuntime(matrix=matrix, target=target)
        self._scene_display_runtime = (
            SceneDisplayRuntime(
                scene_buffer=self._scene_buffer,
                target=scene_target,
                active_provider=active_provider,
                vsync_read_fd=vsync_read_fd,
            )
            if self._scene_buffer is not None and scene_target is not None
            else None
        )
        self._energy_safety = energy_safety
        self._last_error: Exception | None = None
        self._active_lifecycle: object | None = None

    @property
    def last_error(self) -> Exception | None:
        return self._last_error

    def _is_active(self) -> bool:
        if self._active_provider is None:
            return True
        try:
            return bool(self._active_provider())
        except Exception:  # noqa: BLE001
            return True

    def _resolve_scene_target_vsync_fd(self) -> int | None:
        if self._scene_target is None:
            return None
        getter = getattr(self._scene_target, "vsync_read_fd", None)
        try:
            fd = getter() if callable(getter) else getter
        except Exception:  # noqa: BLE001
            return None
        if isinstance(fd, int) and not isinstance(fd, bool) and fd >= 0:
            return fd
        return None

    def _runtime_telemetry(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "app_loop_fps": self._app_loop_rate.rate,
            "app_loop_ticks": int(self._app_loop_ticks),
            "app_active": int(self._is_active()),
            "frames_presented": int(self._frames_presented),
            "scene_deduplicated_submissions": (
                int(self._scene_buffer.deduplicated_submissions) if self._scene_buffer is not None else 0
            ),
        }
        if self._scene_display_runtime is not None:
            scene = self._scene_display_runtime.telemetry()
            payload.update(
                {
                    "present_attempt_fps": scene.present_attempt_fps,
                    "present_success_fps": scene.present_success_fps,
                    "last_present_ms": scene.last_present_ms,
                    "frames_presented": scene.frames_presented,
                    "last_presented_revision": scene.last_presented_revision,
                    "coalesced_frames": scene.coalesced_frames,
                    "repeat_presents": scene.repeat_presents,
                    "skipped_inactive": scene.skipped_inactive,
                    "present_attempts": scene.present_attempts,
                    "next_drawable_nil": scene.next_drawable_nil,
                    "next_drawable_slow": scene.next_drawable_slow,
                    "present_commits": scene.present_commits,
                    "scene_last_error": scene.last_error,
                    "last_nd_ms_x10": scene.last_nd_ms_x10,
                    "last_enc_ms_x10": scene.last_enc_ms_x10,
                    "last_txt_ms_x10": scene.last_txt_ms_x10,
                    "last_ovl_ms_x10": scene.last_ovl_ms_x10,
                    "last_cmt_ms_x10": scene.last_cmt_ms_x10,
                    "geometry_cache_hits": scene.geometry_cache_hits,
                    "stream_buffer_writes": scene.stream_buffer_writes,
                }
            )
        if self._active_lifecycle is not None and hasattr(self._active_lifecycle, "control_snapshots"):
            payload["native_controls"] = list(getattr(self._active_lifecycle, "control_snapshots"))
        return payload

    def run_app(
        self,
        app_dir: str | Path,
        *,
        max_ticks: int | None = 1,
        target_fps: int = 60,
        present_fps: int | None = None,
        display_timeout: float = 0.0,
        on_targets_started: "Callable[[], None] | None" = None,
        before_lifecycle_init: "Callable[[], None] | None" = None,
        defer_hdi_polling_until_first_frame: bool = False,
        defer_optional_sensor_polling_until_first_frame: bool = False,
    ) -> UnifiedRunResult:
        if max_ticks is not None and max_ticks <= 0:
            raise ValueError("max_ticks must be > 0")
        rate = FrameRateController(target_fps=target_fps, present_fps=present_fps)
        app_path = Path(app_dir).resolve()
        manifest = self._app_runtime.load_manifest(app_path)
        mcp_bridge = self._build_mcp_bridge(manifest) if self._mcp_enabled else None
        effective_render_mode = self._render_mode
        if effective_render_mode == "auto":
            if manifest.render_preferred == "matrix":
                effective_render_mode = "matrix"
            elif manifest.render_preferred == "scene" and self._scene_target is not None:
                effective_render_mode = "scene"
        debug_policy_profile = self._app_runtime.resolve_debug_policy_profile(manifest)
        granted = self._app_runtime.resolve_capabilities(manifest)
        ctx = self._app_runtime.build_context(granted_capabilities=granted, manifest=manifest)
        ctx.runtime_telemetry_provider = self._runtime_telemetry
        _wire_scene_backing_scale(ctx, self._scene_target)
        resolved = self._app_runtime.resolve_variant(app_path, manifest)
        if manifest.runtime_kind == "process":
            from .process_runtime import ProcessLifecycleClient  # noqa: PLC0415
            lifecycle = ProcessLifecycleClient(
                manifest.process_command,
                cwd=resolved.module_dir,
                protocol_version=manifest.protocol_version,
            )
        else:
            lifecycle = self._app_runtime.load_lifecycle(
                resolved.module_dir,
                resolved.entrypoint,
                app_root=app_path,
            )
        self._active_lifecycle = lifecycle
        # For in-process apps, start MCP serving right after the lifecycle
        # object exists. For process-lane apps, start right after
        # lifecycle.init(ctx) so app-defined tools announced in `app.ready`
        # are registered before clients can discover the session.
        mcp_session: _McpSession | None = None
        if mcp_bridge is not None and manifest.runtime_kind != "process":
            bridge, log_handler = mcp_bridge
            bridge.register_app_hooks(lifecycle)
            mcp_session = self._serve_mcp_session(bridge, log_handler, manifest, app_path)
        runtime_state_setter = self._build_origin_refs_state_setter(lifecycle)
        self._enable_granted_sensors(ctx.sensor_manager, granted)

        ticks_run = 0
        frames_presented = 0
        stopped_by_target_close = False
        stopped_by_energy_safety = False
        started = False
        active_targets: list[object] = []
        if self._scene_target is not None and effective_render_mode in ("auto", "scene"):
            active_targets.append(self._scene_target)
        if effective_render_mode == "matrix" or (effective_render_mode == "auto" and self._scene_target is None):
            active_targets.append(self._target)
        self._configure_target_debug_menu(
            manifest.app_id,
            debug_policy_profile,
            runtime_origin_refs_state_setter=runtime_state_setter,
            targets=active_targets,
        )
        for active_target in active_targets:
            active_target.start()
        started = True
        if on_targets_started is not None:
            on_targets_started()

        last_known_size: list[tuple[float, float]] = [
            (float(ctx.display_width_px), float(ctx.display_height_px))
        ]
        resizable_targets: list[object] = [
            t for t in active_targets if bool(getattr(t, "resizable", False))
        ]

        def _apply_live_resize(raw_w: float, raw_h: float) -> None:
            w = float(raw_w)
            h = float(raw_h)
            if w <= 0.0 or h <= 0.0 or not (math.isfinite(w) and math.isfinite(h)):
                return
            prev_w, prev_h = last_known_size[0]
            if abs(prev_w - w) <= 1e-6 and abs(prev_h - h) <= 1e-6:
                return
            last_known_size[0] = (w, h)
            ctx.set_logical_size(w, h)
            from .native_controls import active_native_control_bridge

            bridge = active_native_control_bridge()
            if bridge is not None:
                set_extent = getattr(bridge, "set_logical_extent", None)
                if callable(set_extent):
                    try:
                        set_extent(w, h)
                    except Exception:  # noqa: BLE001
                        pass
            set_hdi_extent = getattr(ctx.hdi, "set_target_extent", None)
            if callable(set_hdi_extent):
                try:
                    set_hdi_extent(w, h)
                except Exception:  # noqa: BLE001
                    pass
            for r_target in resizable_targets:
                updater = getattr(r_target, "update_size", None)
                if callable(updater):
                    try:
                        updater(w, h)
                    except Exception:  # noqa: BLE001
                        pass
            invalidate_fn = getattr(lifecycle, "invalidate", None)
            if callable(invalidate_fn):
                try:
                    invalidate_fn()
                except Exception:  # noqa: BLE001
                    pass

        for r_target in resizable_targets:
            reg_cb = getattr(r_target, "set_resize_callback", None)
            if callable(reg_cb):
                try:
                    reg_cb(_apply_live_resize)
                except Exception:  # noqa: BLE001
                    pass
        scene_present_loop_started = False
        if self._scene_display_runtime is not None and self._scene_target in active_targets:
            effective_present_fps = present_fps or target_fps
            set_vsync_fps = getattr(self._scene_target, "set_vsync_preferred_fps", None)
            if callable(set_vsync_fps):
                try:
                    set_vsync_fps(int(effective_present_fps))
                except Exception:  # noqa: BLE001
                    pass
            if self._vsync_read_fd is None:
                target_vsync_fd = self._resolve_scene_target_vsync_fd()
                if target_vsync_fd is not None:
                    self._scene_display_runtime.set_vsync_read_fd(target_vsync_fd)
            self._scene_display_runtime.start_present_loop(
                present_fps=effective_present_fps,
                repeat_latest=False,
            )
            scene_present_loop_started = True
        required_hdi_capability = any(
            capability.startswith("hdi.") for capability in manifest.required_capabilities
        )
        hdi_started = not (defer_hdi_polling_until_first_frame and not required_hdi_capability)
        if hdi_started:
            ctx.hdi.start()
        required_sensor_capability = any(
            capability.startswith("sensor.") for capability in manifest.required_capabilities
        )
        sensor_manager_started = not (
            defer_optional_sensor_polling_until_first_frame and not required_sensor_capability
        )
        if sensor_manager_started:
            ctx.sensor_manager.start()
        deferred_sensor_deadline = time.perf_counter() + 0.1
        deferred_hdi_deadline = time.perf_counter() + 0.1
        last = time.perf_counter()
        was_active = self._is_active()
        try:
            if before_lifecycle_init is not None:
                before_lifecycle_init()
            lifecycle.init(ctx)
            if mcp_bridge is not None and mcp_session is None:
                bridge, log_handler = mcp_bridge
                bridge.register_app_hooks(_ProcessMcpHookAdapter(lifecycle, ctx))
                mcp_session = self._serve_mcp_session(bridge, log_handler, manifest, app_path)
            tick_idx = 0
            while max_ticks is None or tick_idx < max_ticks:
                tick_started_at = time.perf_counter()
                for active_target in active_targets:
                    active_target.pump_events()
                for r_target in resizable_targets:
                    size_getter = getattr(r_target, "content_size", None)
                    if callable(size_getter):
                        try:
                            live_size = size_getter()
                        except Exception:  # noqa: BLE001
                            live_size = None
                        if live_size is not None and len(live_size) == 2:
                            _apply_live_resize(live_size[0], live_size[1])
                if (
                    scene_present_loop_started
                    and self._scene_display_runtime is not None
                    and self._scene_display_runtime.last_error is not None
                ):
                    raise self._scene_display_runtime.last_error
                if any(bool(active_target.should_close()) for active_target in active_targets):
                    stopped_by_target_close = True
                    break
                if mcp_session is not None and mcp_session.bridge.stop_requested:
                    break
                if mcp_session is not None and not mcp_session.bridge.gate.tick_permitted():
                    # MCP gate closed: keep pumping targets, idle briefly, and
                    # reset the dt anchor so resuming does not produce a huge dt.
                    rate.reset_deadline()
                    last = time.perf_counter()
                    time.sleep(0.01)
                    continue
                now = time.perf_counter()
                active = self._is_active()
                if not active:
                    rate.reset_deadline()
                    was_active = False
                    last = now
                    time.sleep(0.02)
                    continue
                if not was_active:
                    last = now
                    was_active = True
                dt = max(0.0, now - last)
                last = now
                throttle_multiplier = 1.0
                if self._energy_safety is not None:
                    decision = self._energy_safety.evaluate()
                    throttle_multiplier = max(1.0, decision.throttle_multiplier)
                    if decision.should_shutdown:
                        stopped_by_energy_safety = True
                        break
                matrix_present_due = (
                    not scene_present_loop_started and rate.should_present(now)
                )
                ctx.set_render_permitted(
                    True if scene_present_loop_started else matrix_present_due
                )
                ctx.hdi.collect_once()
                scene_rev_before = self._scene_buffer.revision if self._scene_buffer is not None else 0
                matrix_rev_before = int(self._matrix.revision)
                lifecycle.loop(ctx, dt)
                scene_rev_after = self._scene_buffer.revision if self._scene_buffer is not None else 0
                matrix_rev_after = int(self._matrix.revision)
                submitted_this_tick = (
                    scene_rev_after != scene_rev_before or matrix_rev_after != matrix_rev_before
                )
                continuous_render = bool(
                    getattr(
                        lifecycle,
                        "continuous_render",
                        getattr(lifecycle, "_continuous_render", True),
                    )
                )
                allow_precision_spin = continuous_render or submitted_this_tick
                if mcp_session is not None:
                    mcp_session.bridge.drain_app_calls()
                self._app_loop_ticks += 1
                self._app_loop_rate.mark()
                ticks_run += 1
                tick_idx += 1
                if matrix_present_due:
                    matrix_tick = self._display_runtime.run_once(timeout=display_timeout)
                    if matrix_tick is not None:
                        frames_presented += 1
                        self._frames_presented = frames_presented
                if not sensor_manager_started:
                    scene_frames = (
                        self._scene_display_runtime.frames_presented
                        if scene_present_loop_started and self._scene_display_runtime is not None
                        else 0
                    )
                    if frames_presented > 0 or scene_frames > 0 or time.perf_counter() >= deferred_sensor_deadline:
                        ctx.sensor_manager.start()
                        sensor_manager_started = True
                if not hdi_started:
                    scene_frames = (
                        self._scene_display_runtime.frames_presented
                        if scene_present_loop_started and self._scene_display_runtime is not None
                        else 0
                    )
                    if frames_presented > 0 or scene_frames > 0 or time.perf_counter() >= deferred_hdi_deadline:
                        ctx.hdi.start()
                        hdi_started = True
                rate.wait_for_next_tick(
                    loop_started_at=tick_started_at,
                    loop_finished_at=time.perf_counter(),
                    throttle_multiplier=throttle_multiplier,
                    allow_precision_spin=allow_precision_spin,
                )
        except KeyboardInterrupt:
            # Treat Ctrl+C the same way as a normal target-close stop so callers
            # get a graceful exit path instead of a traceback.
            stopped_by_target_close = True
        except Exception as exc:  # noqa: BLE001
            self._last_error = exc
            raise
        finally:
            try:
                lifecycle.stop(ctx)
            finally:
                if hdi_started:
                    ctx.hdi.stop()
                ctx.sensor_manager.stop()
                if started:
                    if scene_present_loop_started and self._scene_display_runtime is not None:
                        self._scene_display_runtime.stop_present_loop()
                        if self._vsync_read_fd is None:
                            self._scene_display_runtime.set_vsync_read_fd(None)
                        if self._scene_display_runtime.frames_presented == 0:
                            self._scene_display_runtime.run_once(timeout=0.0, repeat_latest=True)
                    for active_target in reversed(active_targets):
                        reg_cb = getattr(active_target, "set_resize_callback", None)
                        if callable(reg_cb):
                            try:
                                reg_cb(None)
                            except Exception:  # noqa: BLE001
                                pass
                        active_target.stop()
                if mcp_session is not None:
                    mcp_session.shutdown(app_path)
                self._active_lifecycle = None
        if scene_present_loop_started and self._scene_display_runtime is not None:
            frames_presented = self._scene_display_runtime.frames_presented
            self._frames_presented = frames_presented
        return UnifiedRunResult(
            ticks_run=ticks_run,
            frames_presented=frames_presented,
            stopped_by_target_close=stopped_by_target_close,
            stopped_by_energy_safety=stopped_by_energy_safety,
        )

    def _build_mcp_bridge(self, manifest: AppManifest) -> tuple[McpRuntimeBridge, RingBufferLogHandler]:
        """Validate MCP eligibility and build the tool bridge for this run."""
        if not manifest.mcp.enabled:
            raise ValueError(
                "MCP mode requested but the app has not opted in: "
                "set [mcp] enabled = true in app.toml"
            )
        log_handler = RingBufferLogHandler()
        bridge = McpRuntimeBridge(
            app_id=manifest.app_id,
            granted_capabilities=mcp_capabilities_for_allow(manifest.mcp.allow),
            state_provider=self._runtime_telemetry,
            screenshot_provider=self._mcp_screenshot,
            scene_tree_provider=self._mcp_scene_tree,
            log_provider=log_handler.entries,
            input_injector=self._hdi.inject_synthetic_event,
            audit_logger=self._capability_audit_logger,
        )
        return bridge, log_handler

    def _serve_mcp_session(
        self,
        bridge: McpRuntimeBridge,
        log_handler: RingBufferLogHandler,
        manifest: AppManifest,
        app_path: Path,
    ) -> _McpSession:
        """Start log capture, HTTP transport, and the discovery file."""
        root_logger = logging.getLogger()
        previous_root_log_level = root_logger.level
        # app_logs is only useful if typical INFO-level app logging flows;
        # lowered for the session and restored on shutdown.
        if root_logger.level > logging.INFO:
            root_logger.setLevel(logging.INFO)
        root_logger.addHandler(log_handler)
        token = generate_session_token()
        server = McpHttpServer(bridge.dispatcher(), token=token)
        try:
            server.start()
        except Exception:
            root_logger.removeHandler(log_handler)
            root_logger.setLevel(previous_root_log_level)
            raise
        write_discovery_file(
            app_path,
            url=server.url,
            token=token,
            app_id=manifest.app_id,
            capabilities=bridge.granted_capabilities,
        )
        return _McpSession(
            bridge=bridge,
            server=server,
            log_handler=log_handler,
            previous_root_log_level=previous_root_log_level,
        )

    def _mcp_screenshot(self) -> McpScreenshot:
        """Read back the current frame: retained scene raster when available, else matrix."""
        if self._scene_buffer is not None:
            frame = self._scene_buffer.latest_frame()
            if frame is not None:
                raster = accel.to_contiguous_numpy(rasterize_scene_frame(frame))
                return McpScreenshot(
                    width=int(raster.shape[1]),
                    height=int(raster.shape[0]),
                    source="scene_retained",
                    rgba=raster.tobytes(),
                )
        snapshot = accel.to_contiguous_numpy(self._matrix.read_snapshot())
        return McpScreenshot(
            width=int(snapshot.shape[1]),
            height=int(snapshot.shape[0]),
            source="matrix",
            rgba=snapshot.tobytes(),
        )

    def _mcp_scene_tree(self) -> dict[str, Any]:
        if self._scene_buffer is None:
            return {"available": False, "reason": "scene render mode not active", "nodes": []}
        frame = self._scene_buffer.latest_frame()
        if frame is None:
            return {"available": False, "reason": "no scene frame submitted yet", "nodes": []}
        tree: dict[str, Any] = {
            "available": True,
            "revision": int(frame.revision),
            "logical_width": int(frame.logical_width),
            "logical_height": int(frame.logical_height),
            "retained": bool(frame.retained),
            "content_offset": [float(frame.content_offset_x), float(frame.content_offset_y)],
            "nodes": [scene_node_to_dict(node) for node in frame.nodes],
        }
        if self._active_lifecycle is not None and hasattr(self._active_lifecycle, "control_snapshots"):
            controls = list(getattr(self._active_lifecycle, "control_snapshots"))
            if controls:
                tree["controls"] = controls
        return tree

    def _enable_granted_sensors(self, sensor_manager: SensorManagerThread, granted_capabilities: set[str]) -> None:
        mapping = {
            "sensor.thermal": "thermal.temperature",
            "sensor.power": "power.voltage_current",
            "sensor.motion": "sensor.motion",
            "sensor.camera": ("camera.permission", "camera.device"),
            "sensor.display": "display.refresh",
            "sensor.microphone": "microphone.device",
            "sensor.speaker": "speaker.device",
        }
        for cap, sensor_types in mapping.items():
            if cap in granted_capabilities:
                if isinstance(sensor_types, str):
                    sensor_types = (sensor_types,)
                for sensor_type in sensor_types:
                    sensor_manager.set_sensor_enabled(sensor_type, True, actor="unified_runtime")

    def _build_origin_refs_state_setter(self, lifecycle) -> Callable[[], bool] | None:
        if not hasattr(lifecycle, "state"):
            return None

        def _toggle() -> bool:
            raw_state = getattr(lifecycle, "state", None)
            if not isinstance(raw_state, dict):
                raise RuntimeError("runtime lifecycle has no mutable state dictionary")
            current = bool(raw_state.get("origin_refs_enabled", False))
            next_value = not current
            raw_state["origin_refs_enabled"] = next_value
            raw_state["force_full_invalidation"] = True
            raw_state["force_full_invalidation_reason"] = "debug-menu-origin-refs-toggle"
            return next_value

        return _toggle

    def _configure_target_debug_menu(
        self,
        app_id: str,
        profile: dict[str, object],
        *,
        runtime_origin_refs_state_setter: Callable[[], bool] | None = None,
        targets: list[object] | None = None,
    ) -> None:
        for target in (targets or [self._target]):
            configure = getattr(target, "configure_debug_menu", None)
            if configure is None or not callable(configure):
                continue
            try:
                configure(
                    app_id=app_id,
                    profile=profile,
                    artifact_dir="artifacts/debug_menu/runtime",
                    runtime_origin_refs_state_setter=runtime_origin_refs_state_setter,
                )
            except TypeError:
                configure(
                    app_id=app_id,
                    profile=profile,
                    artifact_dir="artifacts/debug_menu/runtime",
                )
