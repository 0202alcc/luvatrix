from __future__ import annotations

import base64
import binascii
import os
from pathlib import Path
import select
import subprocess
import time
from typing import TYPE_CHECKING, Any, Callable, Mapping

from .process_ipc import (
    AssetStore,
    CONTROL_OP_TYPES,
    IPC_PROTOCOL_V2,
    IPC_PROTOCOL_V3,
    IpcProtocolError,
    IpcRpcError,
    IpcValidationError,
    IpcVersionError,
    NativeControlProxy,
    RpcContext,
    RpcDispatcher,
    RpcDispatcherProtocol,
    RpcMultiplexer,
    _bytes_to_rgba_array,
    attach_rpc_registry,
    build_host_hello,
    build_host_mcp_call,
    build_host_stop,
    build_host_tick,
    build_rpc_error,
    build_rpc_ok,
    decode_message,
    encode_message,
    negotiate_ipc_version,
    parse_scene_submit_payload,
    register_control_rpc_handlers,
    register_core_rpc_handlers,
    serialize_hdi_event,
    validate_envelope,
)

if TYPE_CHECKING:
    from .app_runtime import AppContext


def _validate_rgba_list(rgba: Any, label: str = "rgba") -> tuple[int, int, int, int]:
    if (
        not isinstance(rgba, list)
        or len(rgba) != 4
        or any((isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > 255) for v in rgba)
    ):
        raise IpcValidationError(f"{label} must be 4 uint8 ints")
    return (rgba[0], rgba[1], rgba[2], rgba[3])


class ProcessLifecycleClient:
    """Host-side lifecycle bridge for protocol v2 and v3 process apps over stdio NDJSON."""

    def __init__(
        self,
        command: list[str],
        *,
        cwd: Path,
        protocol_version: str = "2",
        rpc_dispatcher: RpcDispatcherProtocol | None = None,
        asset_store: AssetStore | None = None,
        hdi_max_events_per_tick: int = 128,
        control_event_provider: Callable[[], list[dict[str, Any]]] | None = None,
        desktop_event_provider: Callable[[], list[dict[str, Any]]] | None = None,
        control_op_handler: Callable[[dict[str, Any]], None] | None = None,
        window_op_handler: Callable[[dict[str, Any]], None] | None = None,
        native_controls_available: bool | None = None,
        native_control_capabilities: tuple[str, ...] = (),
        native_control_proxy: NativeControlProxy | None = None,
        native_control_bridge: Any | None = None,
        process_launcher: Callable[..., subprocess.Popen[Any]] | None = None,
        env_builder: Callable[[], dict[str, str]] | None = None,
        stop_timeout_s: float = 2.0,
        mcp_call_timeout_s: float = 5.0,
    ) -> None:
        if not command:
            raise ValueError("process command must not be empty")
        if hdi_max_events_per_tick <= 0:
            raise ValueError("hdi_max_events_per_tick must be > 0")
        if mcp_call_timeout_s <= 0:
            raise ValueError("mcp_call_timeout_s must be > 0")
        self._command = list(command)
        self._cwd = cwd
        self._protocol_version = str(protocol_version)
        self._target_wire_version = negotiate_ipc_version(self._protocol_version)
        self._negotiated_version: int | None = None
        self._proc: subprocess.Popen[Any] | None = None
        self._read_buf = bytearray()
        self._last_ctx: AppContext | None = None

        self._asset_store = asset_store if asset_store is not None else AssetStore()
        self._native_control_proxy = (
            native_control_proxy
            if native_control_proxy is not None
            else NativeControlProxy(
                bridge=native_control_bridge,
                on_event=lambda _ev: self.invalidate(),
            )
        )
        if rpc_dispatcher is None:
            default_dispatcher = RpcDispatcher()
            register_core_rpc_handlers(
                default_dispatcher,
                on_invalidate=lambda _reason: self.invalidate(),
                on_set_continuous_render=self._set_continuous_render,
            )
            register_control_rpc_handlers(default_dispatcher, self._native_control_proxy)
            attach_rpc_registry(default_dispatcher)
            self._rpc_dispatcher: RpcDispatcherProtocol = default_dispatcher
        else:
            self._rpc_dispatcher = rpc_dispatcher
        self._multiplexer = RpcMultiplexer(self._rpc_dispatcher)

        self._hdi_max_events_per_tick = int(hdi_max_events_per_tick)
        self._control_event_provider = control_event_provider
        self._desktop_event_provider = desktop_event_provider
        self._control_op_handler = control_op_handler
        self._window_op_handler = window_op_handler
        self._native_controls_available = (
            self._native_control_proxy.available
            if native_controls_available is None
            else bool(native_controls_available)
        )
        self._native_control_capabilities = (
            tuple(native_control_capabilities)
            if native_control_capabilities
            else (self._native_control_proxy.capabilities if self._native_controls_available else ())
        )
        self._process_launcher = process_launcher
        self._env_builder = env_builder
        self._stop_timeout_s = float(stop_timeout_s)
        self._mcp_call_timeout_s = float(mcp_call_timeout_s)

        self._continuous_render = True
        self._invalidated = True
        self._ticks_sent = 0
        self._idle_ticks_skipped = 0
        self._mcp_tools: tuple[dict[str, Any], ...] = ()
        self._mcp_state: dict[str, Any] = {}

    @property
    def negotiated_version(self) -> int | None:
        return self._negotiated_version

    @property
    def rpc_dispatcher(self) -> RpcDispatcherProtocol:
        return self._rpc_dispatcher

    @property
    def multiplexer(self) -> RpcMultiplexer:
        return self._multiplexer

    @property
    def asset_store(self) -> AssetStore:
        return self._asset_store

    @property
    def native_control_proxy(self) -> NativeControlProxy:
        return self._native_control_proxy

    @property
    def control_snapshots(self) -> list[dict[str, Any]]:
        return self._native_control_proxy.list_controls()

    @property
    def continuous_render(self) -> bool:
        return self._continuous_render

    @property
    def is_render_due(self) -> bool:
        return self._continuous_render or self._invalidated

    @property
    def ticks_sent(self) -> int:
        return self._ticks_sent

    @property
    def idle_ticks_skipped(self) -> int:
        return self._idle_ticks_skipped

    @property
    def mcp_tools(self) -> tuple[dict[str, Any], ...]:
        return self._mcp_tools

    @property
    def mcp_state(self) -> dict[str, Any]:
        return dict(self._mcp_state)

    def invalidate(self) -> None:
        """Request a render on the next tick when continuous_render is False."""
        self._invalidated = True

    def _set_continuous_render(self, enabled: bool) -> None:
        self._continuous_render = bool(enabled)
        if self._continuous_render:
            self._invalidated = True

    def init(self, ctx: AppContext) -> None:
        self._last_ctx = ctx
        self._read_buf.clear()
        self._continuous_render = True
        self._invalidated = True
        self._ticks_sent = 0
        self._idle_ticks_skipped = 0
        self._mcp_tools = ()
        self._mcp_state = {}

        env = self._env_builder() if self._env_builder is not None else self._build_process_env()
        launcher = self._process_launcher or subprocess.Popen
        self._proc = launcher(
            self._command,
            cwd=str(self._cwd),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=False,
            bufsize=0,
            env=env,
        )

        hello = build_host_hello(
            ctx=ctx,
            protocol_version=self._protocol_version,
            wire_version=self._target_wire_version,
            native_controls_available=self._native_controls_available,
            native_control_capabilities=self._native_control_capabilities,
        )
        self._send(hello)
        msg = self._recv()
        msg_type = msg.get("type")

        if self._target_wire_version == IPC_PROTOCOL_V2:
            if msg_type != "app.init_ok":
                raise IpcProtocolError(f"unexpected process init response: {msg}")
            self._negotiated_version = IPC_PROTOCOL_V2
            return

        # v3 handshake: accept v3 `app.ready`, or gracefully downgrade on legacy v2 `app.init_ok`.
        if msg_type == "app.init_ok":
            raw_v = msg.get("v")
            if raw_v is not None and raw_v != IPC_PROTOCOL_V2:
                raise IpcVersionError(f"invalid version on app.init_ok: {raw_v!r}")
            self._negotiated_version = IPC_PROTOCOL_V2
            return

        validated = validate_envelope(msg, expected_version=IPC_PROTOCOL_V3, direction="app_to_host")
        if validated["type"] != "app.ready":
            raise IpcProtocolError(f"unexpected process init response: {msg}")
        self._negotiated_version = IPC_PROTOCOL_V3
        if "continuous_render" in validated:
            self._continuous_render = bool(validated["continuous_render"])
        raw_tools = validated.get("mcp_tools")
        if isinstance(raw_tools, list):
            self._mcp_tools = tuple(dict(tool) for tool in raw_tools)

    def loop(self, ctx: AppContext, dt: float) -> None:
        self._last_ctx = ctx
        if self._negotiated_version == IPC_PROTOCOL_V2:
            self._send(
                build_host_tick(
                    ctx=ctx,
                    dt=dt,
                    ts_ns=time.time_ns(),
                    render_permitted=True,
                    hdi_events=[],
                    control_events=[],
                    desktop_events=[],
                    wire_version=IPC_PROTOCOL_V2,
                )
            )
            msg = self._recv()
            if msg.get("type") != "app.commands":
                raise IpcProtocolError(f"unexpected process tick response: {msg}")
            self._ticks_sent += 1
            self._apply_v2_commands(ctx, msg)
            return

        if self._negotiated_version != IPC_PROTOCOL_V3:
            raise IpcProtocolError("process lifecycle is not initialized")

        # Drain any unsolicited app messages (e.g., async app.invalidate or RPCs) before pacing check.
        self._drain_unsolicited_messages(ctx)

        hdi_events = [
            serialize_hdi_event(event)
            for event in ctx.poll_hdi_events(max_events=self._hdi_max_events_per_tick)
        ]
        control_events = self._native_control_proxy.drain_events()
        if self._control_event_provider is not None:
            control_events.extend(self._control_event_provider())
        desktop_events = list(self._desktop_event_provider()) if self._desktop_event_provider is not None else []

        if hdi_events or control_events or desktop_events:
            self._invalidated = True

        if not self._continuous_render and not self._invalidated:
            self._idle_ticks_skipped += 1
            return

        host_render_permitted = bool(getattr(ctx, "render_permitted", True))
        tick_render_permitted = host_render_permitted and (self._continuous_render or self._invalidated)
        if tick_render_permitted:
            self._invalidated = False

        tick_msg = build_host_tick(
            ctx=ctx,
            dt=dt,
            ts_ns=time.time_ns(),
            render_permitted=tick_render_permitted,
            hdi_events=hdi_events,
            control_events=control_events,
            desktop_events=desktop_events,
            wire_version=IPC_PROTOCOL_V3,
        )
        self._send(tick_msg)
        self._ticks_sent += 1

        while True:
            incoming = validate_envelope(self._recv(), expected_version=IPC_PROTOCOL_V3, direction="app_to_host")
            done = self._handle_v3_app_message(ctx, incoming)
            if done:
                return

    def call_mcp_tool(
        self,
        name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        ctx: AppContext | None = None,
        timeout_s: float | None = None,
    ) -> Any:
        """Invoke an app-defined MCP tool over IPC v3, multiplexing interleaved app RPCs."""
        if self._negotiated_version != IPC_PROTOCOL_V3:
            raise IpcProtocolError("call_mcp_tool requires an active IPC v3 session")
        active_ctx = ctx or self._last_ctx
        if active_ctx is None:
            raise IpcProtocolError("call_mcp_tool requires an initialized AppContext")

        effective_timeout = self._mcp_call_timeout_s if timeout_s is None else float(timeout_s)
        deadline = time.monotonic() + max(0.0, effective_timeout)
        req_id = self._multiplexer.allocate_req_id("mcp")
        self._multiplexer.register_pending(req_id, f"mcp:{name}")
        try:
            self._send(build_host_mcp_call(req_id=req_id, name=name, arguments=arguments))
            while True:
                resolved = self._multiplexer.pop_response(req_id)
                if resolved is not None:
                    return self._unwrap_mcp_result(resolved)
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    raise IpcRpcError(
                        "MCP_TOOL_TIMEOUT",
                        f"app MCP tool {name!r} timed out after {effective_timeout:.2f}s",
                    )
                try:
                    raw_msg = self._recv(timeout_s=remaining)
                except TimeoutError as exc:
                    raise IpcRpcError(
                        "MCP_TOOL_TIMEOUT",
                        f"app MCP tool {name!r} timed out after {effective_timeout:.2f}s",
                    ) from exc
                incoming = validate_envelope(raw_msg, expected_version=IPC_PROTOCOL_V3, direction="app_to_host")
                if incoming["type"] == "app.mcp_result":
                    resp_req_id = incoming["req_id"]
                    if resp_req_id == req_id:
                        self._multiplexer.cancel_pending(req_id)
                        return self._unwrap_mcp_result(incoming)
                    self._multiplexer.resolve_response(resp_req_id, incoming)
                    continue
                self._handle_v3_app_message(active_ctx, incoming)
        finally:
            self._multiplexer.cancel_pending(req_id)

    def stop(self, ctx: AppContext) -> None:
        _ = ctx
        if self._proc is None:
            self._native_control_proxy.close()
            return
        wire_version = self._negotiated_version or self._target_wire_version
        try:
            try:
                self._send(build_host_stop(wire_version=wire_version))
                _ = self._recv(timeout_s=min(self._stop_timeout_s, 1.0))
            except (BrokenPipeError, OSError, RuntimeError, TimeoutError):
                pass
        finally:
            self._native_control_proxy.close()
            proc = self._proc
            self._proc = None
            self._read_buf.clear()
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=self._stop_timeout_s)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass

    def _unwrap_mcp_result(self, payload: dict[str, Any]) -> Any:
        err = payload.get("error")
        if payload.get("ok") is False or err is not None:
            if isinstance(err, dict):
                raise IpcRpcError(
                    code=str(err.get("code", "MCP_TOOL_ERROR")),
                    message=str(err.get("message", "mcp tool call failed")),
                    details=err.get("details") if isinstance(err.get("details"), dict) else None,
                )
            raise IpcRpcError(code="MCP_TOOL_ERROR", message="mcp tool call failed")
        return payload.get("result")

    def _drain_unsolicited_messages(self, ctx: AppContext) -> None:
        while True:
            line = self._try_read_line_nonblocking()
            if line is None:
                return
            incoming = validate_envelope(decode_message(line), expected_version=IPC_PROTOCOL_V3, direction="app_to_host")
            if incoming["type"] == "app.mcp_result":
                self._multiplexer.resolve_response(incoming["req_id"], incoming)
                continue
            self._handle_v3_app_message(ctx, incoming)

    def _handle_v3_app_message(self, ctx: AppContext, msg: dict[str, Any]) -> bool:
        """Process one validated v3 app->host message. Returns True when a tick ends."""
        msg_type = msg["type"]
        if msg_type == "app.rpc_request":
            app_id = ctx.app_manifest.app_id if ctx.app_manifest is not None else None
            rpc_ctx = RpcContext(
                ctx=ctx,
                req_id=msg["req_id"],
                method=msg["method"],
                asset_store=self._asset_store,
                app_id=app_id,
            )
            response_wire = self._multiplexer.handle_app_rpc_request(msg, rpc_ctx)
            self._send(response_wire)
            return False

        if msg_type == "asset.upload":
            req_id = msg.get("req_id")
            try:
                result = self._asset_store.ingest_payload(msg).to_dict()
            except IpcValidationError as exc:
                if req_id is not None:
                    self._send(build_rpc_error(req_id, code="INVALID_PARAMS", message=str(exc)))
                    return False
                raise
            if req_id is not None:
                self._send(build_rpc_ok(req_id, result))
            return False

        if msg_type == "scene.submit":
            self._apply_scene_submit(ctx, msg)
            return False

        if msg_type == "scene.set_content_offset":
            self._apply_scene_content_offset(ctx, float(msg["x"]), float(msg["y"]))
            return False

        if msg_type == "matrix.submit":
            self._apply_matrix_submit(ctx, msg)
            return False

        if msg_type in CONTROL_OP_TYPES:
            req_id = msg.get("req_id")
            try:
                result = self._apply_control_op(msg)
            except IpcValidationError as exc:
                if req_id is not None:
                    self._send(build_rpc_error(req_id, code="INVALID_PARAMS", message=str(exc)))
                    return False
                raise
            if req_id is not None:
                self._send(build_rpc_ok(req_id, result))
            return False

        if msg_type == "window.configure":
            self._apply_window_configure(ctx, msg)
            return False

        if msg_type == "app.invalidate":
            self.invalidate()
            return False

        if msg_type == "app.set_continuous_render":
            self._set_continuous_render(bool(msg["enabled"]))
            return False

        if msg_type == "app.mcp_state_update":
            self._mcp_state = dict(msg["state"])
            return False

        if msg_type == "app.mcp_result":
            self._multiplexer.resolve_response(msg["req_id"], msg)
            return False

        if msg_type == "app.frame_response":
            self._apply_frame_response(ctx, msg)
            return True

        if msg_type == "app.tick_done":
            if "continuous_render" in msg:
                self._set_continuous_render(bool(msg["continuous_render"]))
            if msg.get("invalidate") is True:
                self.invalidate()
            return True

        raise IpcProtocolError(f"unexpected IPC v3 message during tick: {msg_type!r}")

    def _apply_frame_response(self, ctx: AppContext, msg: dict[str, Any]) -> None:
        if "scene" in msg and msg["scene"] is not None:
            self._apply_scene_submit(ctx, msg["scene"])
        if "content_offset" in msg and msg["content_offset"] is not None:
            offset = msg["content_offset"]
            if isinstance(offset, Mapping):
                self._apply_scene_content_offset(ctx, float(offset["x"]), float(offset["y"]))
            elif isinstance(offset, (list, tuple)) and len(offset) == 2:
                self._apply_scene_content_offset(ctx, float(offset[0]), float(offset[1]))
            else:
                raise IpcValidationError("app.frame_response.content_offset must be {x, y} or [x, y]")
        if "matrix" in msg and msg["matrix"] is not None:
            self._apply_matrix_submit(ctx, msg["matrix"])
        ops = msg.get("ops")
        if ops is not None:
            if not isinstance(ops, list):
                raise IpcValidationError("app.frame_response.ops must be a list")
            for op in ops:
                if not isinstance(op, dict):
                    raise IpcValidationError("app.frame_response op must be an object")
                op_name = op.get("op") or op.get("type")
                if op_name == "scene.submit":
                    self._apply_scene_submit(ctx, op)
                elif op_name == "scene.set_content_offset":
                    self._apply_scene_content_offset(ctx, float(op["x"]), float(op["y"]))
                elif op_name == "matrix.submit":
                    self._apply_matrix_submit(ctx, op)
                elif op_name == "asset.upload":
                    self._asset_store.ingest_payload(op)
                elif op_name in CONTROL_OP_TYPES:
                    self._apply_control_op(op)
                elif op_name == "window.configure":
                    self._apply_window_configure(ctx, op)
                elif op_name in {"invalidate", "app.invalidate"}:
                    self.invalidate()
                elif op_name in {"set_continuous_render", "app.set_continuous_render"}:
                    self._set_continuous_render(bool(op["enabled"]))
                else:
                    raise IpcValidationError(f"unsupported frame_response op: {op_name!r}")
        if "continuous_render" in msg:
            self._set_continuous_render(bool(msg["continuous_render"]))
        if msg.get("invalidate") is True:
            self.invalidate()

    def _apply_scene_submit(self, ctx: AppContext, payload: Mapping[str, Any]) -> None:
        clear_rgba, retained, content_offset, presentation_mode, adaptive_quality_tier, nodes = (
            parse_scene_submit_payload(payload, asset_store=self._asset_store)
        )
        ctx.begin_scene_frame(
            adaptive_quality_tier=adaptive_quality_tier,
            presentation_mode=presentation_mode,
            content_offset=content_offset,
            retained=retained,
        )
        try:
            if clear_rgba is not None:
                ctx.clear_scene(clear_rgba)
            for node in nodes:
                ctx.add_scene_node(node)
            ctx.finalize_scene_frame()
        except Exception:
            ctx._scene_nodes = None
            raise

    def _apply_scene_content_offset(self, ctx: AppContext, x: float, y: float) -> None:
        if not ctx.has_capability("window.write"):
            raise PermissionError("missing capability: window.write")
        ctx.set_scene_content_offset(x, y)

    def _apply_matrix_submit(self, ctx: AppContext, payload: Mapping[str, Any]) -> None:
        ops = payload.get("ops")
        if not isinstance(ops, list):
            raise IpcValidationError("matrix.submit.ops must be a list")
        from luvatrix_core import accel
        from .window_matrix import FullRewrite, ReplaceRect, ShiftFrame, WriteBatch, WriteOp

        pending: list[WriteOp] = []

        def _flush_pending() -> None:
            if pending:
                ctx.submit_write_batch(WriteBatch(list(pending)))
                pending.clear()

        for raw_op in ops:
            if not isinstance(raw_op, dict):
                raise IpcValidationError("matrix op must be an object")
            op_name = raw_op.get("op")
            if op_name == "solid_fill":
                rgba = _validate_rgba_list(raw_op.get("rgba"), "solid_fill.rgba")
                frame = accel.filled_rgba(ctx.matrix.height, ctx.matrix.width, rgba)
                pending.append(FullRewrite(frame, take_ownership=True))
            elif op_name == "replace_rect":
                x = raw_op.get("x")
                y = raw_op.get("y")
                w = raw_op.get("width")
                h = raw_op.get("height")
                if any(isinstance(v, bool) or not isinstance(v, int) for v in (x, y, w, h)):
                    raise IpcValidationError("replace_rect x, y, width, height must be integers")
                assert isinstance(x, int) and isinstance(y, int) and isinstance(w, int) and isinstance(h, int)
                if "image_id" in raw_op and raw_op["image_id"] is not None:
                    patch = self._asset_store.get(str(raw_op["image_id"]))
                    if patch is None:
                        raise IpcValidationError(f"unknown asset image_id for replace_rect: {raw_op['image_id']!r}")
                elif "rgba_b64" in raw_op and isinstance(raw_op["rgba_b64"], str):
                    try:
                        raw_bytes = base64.b64decode(raw_op["rgba_b64"].encode("ascii"), validate=True)
                    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
                        raise IpcValidationError(f"invalid replace_rect.rgba_b64: {exc}") from exc
                    patch = _bytes_to_rgba_array(raw_bytes, width=w, height=h)
                else:
                    raise IpcValidationError("replace_rect requires rgba_b64 or image_id")
                pending.append(ReplaceRect(x=x, y=y, width=w, height=h, rect_h_w_4=patch))
            elif op_name == "shift_frame":
                dx = raw_op.get("dx")
                dy = raw_op.get("dy")
                if isinstance(dx, bool) or not isinstance(dx, int) or isinstance(dy, bool) or not isinstance(dy, int):
                    raise IpcValidationError("shift_frame dx and dy must be integers")
                fill_rgba = _validate_rgba_list(raw_op.get("fill_rgba"), "shift_frame.fill_rgba")
                pending.append(
                    ShiftFrame(dx=dx, dy=dy, fill_rgba_4=accel.from_sequence(list(fill_rgba), (4,)))
                )
            elif op_name == "set_viewport":
                _flush_pending()
                x = raw_op.get("x")
                y = raw_op.get("y")
                w = raw_op.get("width")
                h = raw_op.get("height")
                if any(isinstance(v, bool) or not isinstance(v, int) for v in (x, y, w, h)):
                    raise IpcValidationError("set_viewport x, y, width, height must be integers")
                assert isinstance(x, int) and isinstance(y, int) and isinstance(w, int) and isinstance(h, int)
                ctx.set_matrix_viewport(
                    x=x,
                    y=y,
                    width=w,
                    height=h,
                    wrap_x=bool(raw_op.get("wrap_x", False)),
                    wrap_y=bool(raw_op.get("wrap_y", False)),
                )
            else:
                raise IpcValidationError(f"unsupported matrix op: {op_name!r}")

        _flush_pending()

    def _apply_control_op(self, op: dict[str, Any]) -> Any:
        result = self._native_control_proxy.apply_op(op)
        if self._control_op_handler is not None:
            self._control_op_handler(dict(op))
        return result

    def _apply_window_configure(self, ctx: AppContext, op: dict[str, Any]) -> None:
        if not ctx.has_capability("window.chrome"):
            raise PermissionError("missing capability: window.chrome")
        if self._window_op_handler is not None:
            self._window_op_handler(dict(op))

    def _apply_v2_commands(self, ctx: AppContext, msg: dict[str, Any]) -> None:
        ops = msg.get("ops", [])
        if not isinstance(ops, list):
            raise IpcValidationError("app.commands.ops must be a list")
        from luvatrix_core import accel
        from .window_matrix import FullRewrite, WriteBatch

        for op in ops:
            if not isinstance(op, dict):
                raise IpcValidationError("command op must be object")
            if op.get("op") != "solid_fill":
                raise IpcValidationError(f"unsupported process op: {op.get('op')}")
            rgba = _validate_rgba_list(op.get("rgba"), "solid_fill.rgba")
            frame = accel.filled_rgba(ctx.matrix.height, ctx.matrix.width, rgba)
            ctx.submit_write_batch(WriteBatch([FullRewrite(frame, take_ownership=True)]))

    def _apply_commands(self, ctx: AppContext, msg: dict[str, Any]) -> None:
        self._apply_v2_commands(ctx, msg)

    def _send(self, payload: dict[str, Any]) -> None:
        proc = self._require_proc()
        if proc.stdin is None:
            raise IpcProtocolError("process stdin unavailable")
        encoded = encode_message(payload)
        if getattr(proc, "text_mode", False) or hasattr(proc.stdin, "encoding"):
            proc.stdin.write(encoded)
        else:
            proc.stdin.write(encoded.encode("utf-8"))
        proc.stdin.flush()

    def _recv(self, *, timeout_s: float | None = None) -> dict[str, Any]:
        proc = self._require_proc()
        if proc.stdout is None:
            raise IpcProtocolError("process stdout unavailable")

        if hasattr(proc.stdout, "encoding"):
            line: str | bytes = proc.stdout.readline()
            if not line:
                raise IpcProtocolError(f"process protocol ended unexpectedly: {self._read_stderr_text(proc)}")
            return decode_message(line)

        fd = proc.stdout.fileno()
        deadline = None if timeout_s is None else (time.monotonic() + max(0.0, float(timeout_s)))
        while True:
            newline_idx = self._read_buf.find(b"\n")
            if newline_idx != -1:
                raw_line = bytes(self._read_buf[: newline_idx + 1])
                del self._read_buf[: newline_idx + 1]
                return decode_message(raw_line)
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    raise TimeoutError(f"timed out waiting for IPC message after {timeout_s}s")
                ready, _, _ = select.select([fd], [], [], remaining)
                if not ready:
                    raise TimeoutError(f"timed out waiting for IPC message after {timeout_s}s")
            chunk = os.read(fd, 65536)
            if not chunk:
                if self._read_buf:
                    raw_line = bytes(self._read_buf)
                    self._read_buf.clear()
                    return decode_message(raw_line)
                raise IpcProtocolError(f"process protocol ended unexpectedly: {self._read_stderr_text(proc)}")
            self._read_buf.extend(chunk)

    def _try_read_line_nonblocking(self) -> bytes | None:
        proc = self._require_proc()
        if proc.stdout is None or hasattr(proc.stdout, "encoding"):
            return None
        newline_idx = self._read_buf.find(b"\n")
        if newline_idx != -1:
            raw_line = bytes(self._read_buf[: newline_idx + 1])
            del self._read_buf[: newline_idx + 1]
            return raw_line
        fd = proc.stdout.fileno()
        try:
            ready, _, _ = select.select([fd], [], [], 0.0)
        except (OSError, ValueError):
            return None
        if not ready:
            return None
        while ready:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            self._read_buf.extend(chunk)
            newline_idx = self._read_buf.find(b"\n")
            if newline_idx != -1:
                raw_line = bytes(self._read_buf[: newline_idx + 1])
                del self._read_buf[: newline_idx + 1]
                return raw_line
            try:
                ready, _, _ = select.select([fd], [], [], 0.0)
            except (OSError, ValueError):
                break
        return None

    def _read_stderr_text(self, proc: subprocess.Popen[Any]) -> str:
        if proc.stderr is None:
            return ""
        try:
            raw = proc.stderr.read()
        except OSError:
            return ""
        if isinstance(raw, bytes):
            return raw.decode("utf-8", errors="replace").strip()
        return str(raw).strip()

    def _require_proc(self) -> subprocess.Popen[Any]:
        if self._proc is None:
            raise IpcProtocolError("process lifecycle is not initialized")
        return self._proc

    def _build_process_env(self) -> dict[str, str]:
        env = dict(os.environ)
        path_entries = []
        existing = env.get("PYTHONPATH")
        if existing:
            path_entries.extend([p for p in existing.split(os.pathsep) if p])
        repo_root = str(Path.cwd())
        if repo_root not in path_entries:
            path_entries.insert(0, repo_root)
        env["PYTHONPATH"] = os.pathsep.join(path_entries)
        env.setdefault("PYTHONUNBUFFERED", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        return env
