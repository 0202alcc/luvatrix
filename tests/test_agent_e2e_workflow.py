"""Full end-to-end headless AI-agent workflow tests and Cursor Skill contract checks.

Covers Wave 7 P4-PR3:
- Structural contract verification for ``skills/luvatrix-app/SKILL.md`` and
  ``skills/luvatrix-app/mcp.json.example``.
- End-to-end headless Python workflow driving ``LuvatrixMcpManagerServer``,
  live ``UnifiedRuntime`` ``--mcp`` inspection (``app_state``, ``app_scene_tree``,
  ``app_screenshot`` RGBA/PNG verification, ``app_input``, ``app_stop``),
  ``run_preview``, confirmation-gated ``install_app``, ``list_apps``,
  ``run-app --installed``, fail-closed ``attach_session`` toggle via
  ``McpSessionRegistry``, and confirmed ``uninstall_app`` preserving workspace.
- End-to-end headless polyglot Node.js workflow (both ``init_app(template="node")``
  and ``examples/polyglot_demo``) over IPC v3.
- Torch-free and platform-lazy import hygiene verification.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import struct
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.parse import urlsplit

import pytest

from luvatrix_core.core.hdi_thread import HDIEvent, HDIEventSource, HDIThread
from luvatrix_core.core.mcp_manager import (
    ATTACH_DISABLED_CODE,
    CONFIRMATION_REQUIRED_CODE,
    ConfirmationGate,
    LuvatrixMcpManagerServer,
    _encode_rgba_png,
)
from luvatrix_core.core.mcp_protocol import MCP_PROTOCOL_VERSION
from luvatrix_core.core.mcp_runtime import discovery_file_path, read_discovery_file
from luvatrix_core.core.mcp_sessions import McpSessionRegistry
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.core.unified_runtime import UnifiedRuntime
from luvatrix_core.core.window_matrix import WindowMatrix
from luvatrix_core.install.manager import InstallManager
from luvatrix_core.targets.base import DisplayFrame, RenderTarget
from luvatrix_core.targets.cpu_scene_target import CpuSceneTarget

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = REPO_ROOT / "skills" / "luvatrix-app"
SKILL_MD = SKILL_DIR / "SKILL.md"
MCP_JSON_EXAMPLE = SKILL_DIR / "mcp.json.example"
POLYGLOT_DEMO_DIR = REPO_ROOT / "examples" / "polyglot_demo"

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

ALL_MCP_MANAGER_TOOLS = (
    "init_app",
    "validate_app",
    "run_preview",
    "list_apps",
    "install_app",
    "update_app",
    "uninstall_app",
    "attach_session",
)


class _NoopHDISource(HDIEventSource):
    def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
        _ = (window_active, ts_ns)
        return []


class _RecordingTarget(RenderTarget):
    def __init__(self) -> None:
        self.presented: list[DisplayFrame] = []

    def start(self) -> None:
        pass

    def present_frame(self, frame: DisplayFrame) -> None:
        self.presented.append(frame)

    def stop(self) -> None:
        pass

    def pump_events(self) -> None:
        pass

    def should_close(self) -> bool:
        return False


def _rpc(method: str, params: dict[str, Any] | None = None, req_id: int | str = 1) -> dict[str, Any]:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def _call_manager_tool(
    server: LuvatrixMcpManagerServer,
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    req_id: int = 1,
) -> tuple[dict[str, Any], bool]:
    response = server.handle_request(
        _rpc("tools/call", {"name": name, "arguments": arguments or {}}, req_id=req_id)
    )
    assert isinstance(response, dict)
    assert "result" in response, f"unexpected JSON-RPC error: {response}"
    result = response["result"]
    content = result["content"]
    assert isinstance(content, list) and len(content) == 1
    assert content[0]["type"] == "text"
    return json.loads(content[0]["text"]), bool(result.get("isError", False))


def _post_loopback_json(
    url: str,
    payload: object,
    *,
    bearer_credential: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """POST JSON strictly to a loopback HTTP endpoint without urllib.urlopen."""
    parsed = urlsplit(url)
    assert parsed.scheme == "http", f"expected http loopback url, got {url!r}"
    assert parsed.hostname in ("127.0.0.1", "localhost"), f"non-loopback host: {parsed.hostname!r}"
    assert parsed.port is not None

    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if bearer_credential is not None:
        headers["Authorization"] = f"Bearer {bearer_credential}"

    path = parsed.path or "/"
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=10.0)
    try:
        conn.request("POST", path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        return resp.status, (json.loads(raw) if raw else {})
    finally:
        conn.close()


def _assert_valid_png(png_bytes: bytes, *, expected_width: int, expected_height: int) -> None:
    assert png_bytes.startswith(PNG_SIGNATURE), "missing PNG magic signature"
    assert len(png_bytes) >= 33, "PNG buffer truncated before IHDR"
    chunk_len, chunk_type = struct.unpack("!I4s", png_bytes[8:16])
    assert chunk_len == 13
    assert chunk_type == b"IHDR"
    width, height, bit_depth, color_type = struct.unpack("!IIBB", png_bytes[16:26])
    assert (width, height) == (expected_width, expected_height)
    assert bit_depth == 8
    assert color_type == 6  # RGBA


def _run_cli_subprocess(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "main.py"), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )


def _make_manager_env(
    tmp_path: Path,
    *,
    workspace_scoped: bool = True,
) -> tuple[LuvatrixMcpManagerServer, ConfirmationGate, InstallManager, McpSessionRegistry, Path, Path]:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    install_root = tmp_path / "installed"
    apps_dir = tmp_path / "Applications"
    sessions_dir = tmp_path / "sessions"

    gate = ConfirmationGate()
    install_manager = InstallManager(
        install_root=install_root,
        applications_dir=apps_dir,
        compile_launcher=False,
    )
    session_registry = McpSessionRegistry(
        sessions_dir=sessions_dir,
        pid_alive_fn=lambda pid: pid > 0,
    )
    server = LuvatrixMcpManagerServer(
        install_manager=install_manager,
        session_registry=session_registry,
        confirmation_gate=gate,
        workspace_root=workspace if workspace_scoped else None,
    )
    return server, gate, install_manager, session_registry, workspace, install_root


def _parse_frontmatter(markdown_text: str) -> tuple[dict[str, str], str]:
    """Parse simple YAML frontmatter delimited by ``---`` lines using stdlib only."""
    lines = markdown_text.splitlines()
    assert lines and lines[0].strip() == "---", "SKILL.md must begin with YAML frontmatter delimiter '---'"
    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    assert end_idx is not None, "SKILL.md YAML frontmatter missing closing '---'"

    frontmatter: dict[str, str] = {}
    current_key: str | None = None
    for raw_line in lines[1:end_idx]:
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        if raw_line[0].isspace() and current_key is not None:
            continuation = raw_line.strip()
            existing = frontmatter[current_key]
            frontmatter[current_key] = f"{existing} {continuation}".strip()
            continue
        assert ":" in raw_line, f"invalid YAML frontmatter line: {raw_line!r}"
        key, value = raw_line.split(":", 1)
        key = key.strip()
        val = value.strip()
        if val in (">", "|", ">-", "|-"):
            val = ""
        elif len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        frontmatter[key] = val
        current_key = key

    body = "\n".join(lines[end_idx + 1 :])
    return frontmatter, body


# ── 1. Bundled Cursor Skill Structural Contract Tests ───────────────────────


def test_skill_md_exists_and_has_valid_frontmatter() -> None:
    assert SKILL_MD.is_file(), f"missing bundled Cursor skill at {SKILL_MD}"
    text = SKILL_MD.read_text(encoding="utf-8")
    frontmatter, body = _parse_frontmatter(text)
    assert frontmatter.get("name") == "luvatrix-app"
    description = frontmatter.get("description", "")
    assert isinstance(description, str) and len(description) >= 30
    assert "luvatrix" in description.lower()
    assert body.strip(), "SKILL.md body must not be empty"


def test_skill_md_documents_runtime_modes_and_polyglot_demo() -> None:
    text = SKILL_MD.read_text(encoding="utf-8")
    for token in (
        "RemoteAppContext",
        "app_main:create",
        "run-worker",
        "[runtime]",
        'kind = "process"',
        "command =",
        "stdio_jsonl",
        "examples/polyglot_demo",
    ):
        assert token in text, f"SKILL.md missing runtime mode reference: {token!r}"


def test_skill_md_documents_all_mcp_manager_tools_and_cursor_config() -> None:
    text = SKILL_MD.read_text(encoding="utf-8")
    assert "luvatrix mcp-manager" in text
    assert ".cursor/mcp.json" in text
    for tool_name in ALL_MCP_MANAGER_TOOLS:
        assert tool_name in text, f"SKILL.md missing mcp-manager tool: {tool_name!r}"

    # Verify any fenced ```json block containing mcpServers in SKILL.md is valid JSON.
    json_blocks = re.findall(r"```json\s*\n(.*?)\n```", text, flags=re.DOTALL)
    mcp_blocks = [block for block in json_blocks if "mcpServers" in block]
    assert mcp_blocks, "SKILL.md must include a ready-to-paste ```json .cursor/mcp.json snippet"
    for block in mcp_blocks:
        parsed = json.loads(block)
        assert isinstance(parsed.get("mcpServers"), dict)
        assert parsed["mcpServers"], "mcpServers snippet must define at least one server"


def test_skill_md_documents_headless_mcp_verification_loop() -> None:
    text = SKILL_MD.read_text(encoding="utf-8")
    for token in (
        "--render headless --mcp",
        "app_state",
        "app_scene_tree",
        "app_screenshot",
        "app_input",
        "app_stop",
        "app_logs",
        "app_pause",
        "app_step",
        "app_resume",
        "mcp-proxy",
    ):
        assert token in text, f"SKILL.md missing headless --mcp verification item: {token!r}"


def test_skill_md_documents_security_sandbox_capabilities_and_host_broker() -> None:
    text = SKILL_MD.read_text(encoding="utf-8")
    lower = text.lower()
    for term in (
        "seatbelt",
        "bwrap",
        "appcontainer",
        "fail-closed",
        "tier 0",
        "tier 1",
        "tier 2",
        "tier 3",
    ):
        assert term in lower, f"SKILL.md missing security/sandbox concept: {term!r}"

    for exact_token in (
        "CONFIRMATION_REQUIRED",
        "attach_enabled",
        "ATTACH_DISABLED",
        "mcp.call",
        "ai.sample",
    ):
        assert exact_token in text, f"SKILL.md missing security invariant token: {exact_token!r}"


def test_skill_md_documents_packaging_and_sharing() -> None:
    text = SKILL_MD.read_text(encoding="utf-8")
    for token in (
        "install-app",
        "update-app",
        "uninstall-app",
        "export-app",
        "--standalone",
        ".lvx",
    ):
        assert token in text, f"SKILL.md missing packaging/sharing command or format: {token!r}"


def test_bundled_mcp_json_example_is_valid_and_launches_mcp_manager() -> None:
    assert MCP_JSON_EXAMPLE.is_file(), f"missing companion MCP config snippet at {MCP_JSON_EXAMPLE}"
    parsed = json.loads(MCP_JSON_EXAMPLE.read_text(encoding="utf-8"))
    assert isinstance(parsed, dict)
    servers = parsed.get("mcpServers")
    assert isinstance(servers, dict) and servers
    found_manager = False
    for cfg in servers.values():
        assert isinstance(cfg, dict)
        cmd = cfg.get("command")
        args = cfg.get("args", [])
        assert isinstance(cmd, str) and cmd.strip()
        assert isinstance(args, list) and all(isinstance(a, str) for a in args)
        joined = " ".join([cmd, *args])
        if "mcp-manager" in joined:
            found_manager = True
    assert found_manager, "mcp.json.example must configure a server invoking 'mcp-manager'"


# ── 2. Full End-to-End Headless AI-Agent Python Workflow ────────────────────


def test_agent_e2e_python_workflow(tmp_path: Path) -> None:
    server, gate, _install_mgr, session_registry, workspace, install_root = _make_manager_env(tmp_path)

    # 0. MCP manager handshake & tool discovery
    init_resp = server.handle_request(_rpc("initialize", {"clientInfo": {"name": "cursor-agent"}}, req_id=1))
    assert isinstance(init_resp, dict)
    assert init_resp["result"]["protocolVersion"] == MCP_PROTOCOL_VERSION
    list_resp = server.handle_request(_rpc("tools/list", req_id=2))
    assert isinstance(list_resp, dict)
    assert {t["name"] for t in list_resp["result"]["tools"]} == set(ALL_MCP_MANAGER_TOOLS)

    # 1. init_app (Python template)
    app_id = "dev.luvatrix.e2e_py"
    init_payload, init_err = _call_manager_tool(
        server,
        "init_app",
        {
            "app_dir": "py_agent_app",
            "template": "python",
            "app_id": app_id,
            "title": "E2E Python App",
        },
        req_id=3,
    )
    assert init_err is False, init_payload
    assert init_payload["status"] == "ok"
    app_dir = Path(init_payload["app_dir"])
    assert app_dir == (workspace / "py_agent_app").resolve()
    assert (app_dir / "app.toml").is_file()
    assert (app_dir / "app_main.py").is_file()

    # 2. validate_app
    val_payload, val_err = _call_manager_tool(
        server,
        "validate_app",
        {"app_dir": str(app_dir), "render": "headless"},
        req_id=4,
    )
    assert val_err is False, val_payload
    assert val_payload["valid"] is True
    assert val_payload["app_id"] == app_id
    assert val_payload["runtime_kind"] == "python_inproc"
    expected_hash = val_payload["content_sha256"]
    assert isinstance(expected_hash, str) and len(expected_hash) == 64

    # 3. Live headless --mcp inspection loop on the scaffolded Python app
    target = _RecordingTarget()
    scene_target = CpuSceneTarget(target)
    sensors = SensorManagerThread(providers={})
    sensors.start()
    runtime = UnifiedRuntime(
        matrix=WindowMatrix(width=160, height=120),
        target=target,
        hdi=HDIThread(
            source=_NoopHDISource(),
            window_geometry_provider=lambda: (0.0, 0.0, 160.0, 120.0),
            target_extent_provider=lambda: (160.0, 120.0),
        ),
        sensor_manager=sensors,
        capability_decider=lambda _cap: True,
        logical_width_px=160.0,
        logical_height_px=120.0,
        scene_target=scene_target,
        render_mode="scene",
        mcp_enabled=True,
    )
    run_outcome: dict[str, Any] = {}
    run_thread = threading.Thread(
        target=lambda: run_outcome.setdefault(
            "result", runtime.run_app(app_dir, max_ticks=None, target_fps=120)
        ),
        daemon=True,
    )
    run_thread.start()

    discovery = discovery_file_path(app_dir)
    deadline = time.monotonic() + 10.0
    while not discovery.exists():
        assert time.monotonic() < deadline, "MCP discovery file was not created for Python app"
        time.sleep(0.01)

    if os.name == "posix":
        assert stat.S_IMODE(discovery.stat().st_mode) == 0o600
    info = read_discovery_file(app_dir)
    live_cred = str(info["token"])

    # Unauthenticated request must be rejected with 401
    unauth_status, _ = _post_loopback_json(info["url"], _rpc("ping", req_id=10))
    assert unauth_status == 401

    def _call_live(req_id: int, tool_name: str, arguments: dict[str, Any] | None = None) -> tuple[bool, Any]:
        status, body = _post_loopback_json(
            info["url"],
            _rpc("tools/call", {"name": tool_name, "arguments": arguments or {}}, req_id=req_id),
            bearer_credential=live_cred,
        )
        assert status == 200, body
        is_err = bool(body["result"]["isError"])
        text = body["result"]["content"][0]["text"]
        return is_err, (text if is_err else json.loads(text))

    try:
        # app_state (wait for at least 1 rendered frame)
        state_data: dict[str, Any] = {}
        wait_deadline = time.monotonic() + 5.0
        while time.monotonic() < wait_deadline:
            is_err, state_data = _call_live(11, "app_state")
            assert is_err is False, state_data
            if target.presented:
                break
            time.sleep(0.01)
        assert state_data["app_id"] == app_id
        assert target.presented, "expected at least one rendered frame from Python app"

        # app_scene_tree
        is_err, tree_data = _call_live(12, "app_scene_tree")
        assert is_err is False, tree_data
        assert tree_data["available"] is True
        node_types = [node["type"] for node in tree_data["nodes"]]
        assert "ClearNode" in node_types
        assert node_types.count("RectNode") >= 2

        # app_screenshot (RGBA verification + PNG round-trip check)
        is_err, shot_data = _call_live(13, "app_screenshot")
        assert is_err is False, shot_data
        assert (shot_data["width"], shot_data["height"]) == (160, 120)
        assert shot_data["format"] == "raw_rgba"
        rgba = base64.b64decode(shot_data["data_base64"])
        assert len(rgba) == 160 * 120 * 4
        # Corner (0, 0) is clear color (18, 22, 32, 255)
        assert rgba[0:4] == bytes([18, 22, 32, 255])
        # Pixel inside first rect (x=24, y=24) is blue (40, 160, 240, 255)
        px_offset = (24 * 160 + 24) * 4
        assert rgba[px_offset : px_offset + 4] == bytes([40, 160, 240, 255])
        png_bytes = _encode_rgba_png(shot_data["width"], shot_data["height"], rgba)
        _assert_valid_png(png_bytes, expected_width=160, expected_height=120)

        # app_input
        is_err, inp_data = _call_live(
            14,
            "app_input",
            {
                "events": [
                    {"device": "mouse", "event_type": "click", "payload": {"x": 24.0, "y": 24.0, "button": 0}},
                    {"device": "keyboard", "event_type": "press", "payload": {"key": "a", "phase": "down"}},
                ]
            },
        )
        assert is_err is False, inp_data
        assert inp_data["accepted"] == 2
    finally:
        # app_stop
        stop_err, stop_data = _call_live(15, "app_stop")
        assert stop_err is False, stop_data
        assert stop_data["stopping"] is True
        run_thread.join(timeout=10.0)
        sensors.stop()
        assert not run_thread.is_alive()
        assert not discovery.exists()

    # 4. run_preview (ephemeral headless + PNG screenshot; zero registry mutations)
    preview_payload, preview_err = _call_manager_tool(
        server,
        "run_preview",
        {
            "app_dir": str(app_dir),
            "ticks": 2,
            "capture_screenshot": True,
            "screenshot_path": "preview_py.png",
        },
        req_id=20,
    )
    assert preview_err is False, preview_payload
    assert preview_payload["status"] == "ok"
    assert preview_payload["ticks_run"] == 2
    assert preview_payload["frames_presented"] >= 1
    preview_png = Path(preview_payload["screenshot_path"])
    assert preview_png.is_file()
    _assert_valid_png(preview_png.read_bytes(), expected_width=160, expected_height=120)

    list_before, list_err = _call_manager_tool(server, "list_apps", {}, req_id=21)
    assert list_err is False
    assert list_before["apps"] == []

    # 5. Silent install_app MUST BE BLOCKED with CONFIRMATION_REQUIRED and zero writes
    blocked_install, blocked_err = _call_manager_tool(
        server,
        "install_app",
        {"app_dir": str(app_dir)},
        req_id=22,
    )
    assert blocked_err is False
    assert blocked_install["status"] == "confirmation_required"
    assert blocked_install["code"] == CONFIRMATION_REQUIRED_CODE
    assert blocked_install["app_id"] == app_id
    assert blocked_install["content_sha256"] == expected_hash
    assert blocked_install["capabilities"] == sorted(
        set(val_payload["required_capabilities"]) | set(val_payload["optional_capabilities"])
    )

    list_still_empty, _ = _call_manager_tool(server, "list_apps", {}, req_id=23)
    assert list_still_empty["apps"] == []
    assert not (install_root / "apps" / app_id).exists()

    # 6. Human-confirmed install_app succeeds with single-use HMAC token
    install_token = gate.issue_confirmation_token(
        "install_app",
        blocked_install["app_id"],
        blocked_install["content_sha256"],
        blocked_install["capabilities"],
    )
    installed_payload, inst_err = _call_manager_tool(
        server,
        "install_app",
        {"app_dir": str(app_dir), "confirmation_token": install_token},
        req_id=24,
    )
    assert inst_err is False, installed_payload
    assert installed_payload["status"] == "installed"
    assert installed_payload["confirmation_method"] == "token"
    assert installed_payload["app_id"] == app_id

    # Replaying the single-use confirmation token MUST fail
    replay_payload, _ = _call_manager_tool(
        server,
        "install_app",
        {"app_dir": str(app_dir), "replace_existing": True, "confirmation_token": install_token},
        req_id=25,
    )
    assert replay_payload["code"] == CONFIRMATION_REQUIRED_CODE

    # 7. list_apps shows installed app with valid integrity
    listed_after, _ = _call_manager_tool(server, "list_apps", {}, req_id=26)
    assert [a["record"]["app_id"] for a in listed_after["apps"]] == [app_id]
    assert listed_after["apps"][0]["integrity_ok"] is True

    # 8. run-app --installed --render headless --ticks 1
    run_proc = _run_cli_subprocess(
        [
            "run-app",
            "--installed",
            app_id,
            "--install-root",
            str(install_root),
            "--render",
            "headless",
            "--ticks",
            "1",
            "--energy-safety",
            "off",
        ]
    )
    assert run_proc.returncode == 0, run_proc.stderr
    assert "run complete: ticks=1" in run_proc.stdout

    # 9. attach_session blocked by default (ATTACH_DISABLED), then allowed after opt-in
    session_secret = secrets.token_urlsafe(24)
    session_registry.register_session(
        app_id,
        endpoint="http://127.0.0.1:48201/mcp",
        token=session_secret,
        pid=os.getpid(),
        attach_enabled=False,
        mode="installed",
        capabilities=("mcp.inspect", "mcp.input", "mcp.control", "mcp.app"),
    )

    listed_with_session, _ = _call_manager_tool(server, "list_apps", {"include_sessions": True}, req_id=27)
    assert len(listed_with_session["sessions"]) == 1
    assert listed_with_session["sessions"][0]["attach_enabled"] is False
    assert session_secret not in json.dumps(listed_with_session)

    attach_blocked, attach_blocked_err = _call_manager_tool(
        server,
        "attach_session",
        {"app_id": app_id},
        req_id=28,
    )
    assert attach_blocked_err is True
    assert attach_blocked["code"] == ATTACH_DISABLED_CODE
    assert attach_blocked["attach_enabled"] is False
    assert session_secret not in json.dumps(attach_blocked)

    session_registry.set_attach_enabled(app_id, True)
    attach_ok, attach_ok_err = _call_manager_tool(
        server,
        "attach_session",
        {"app_id": app_id},
        req_id=29,
    )
    assert attach_ok_err is False, attach_ok
    assert attach_ok["status"] == "ok"
    assert attach_ok["attach_enabled"] is True
    assert attach_ok["endpoint"] == "http://127.0.0.1:48201/mcp"
    assert "mcp-proxy" in attach_ok["proxy_command"]
    assert session_secret not in json.dumps(attach_ok)

    # 10. Silent uninstall_app blocked, then human-confirmed uninstall_app preserves source workspace
    uninst_blocked, uninst_blocked_err = _call_manager_tool(
        server,
        "uninstall_app",
        {"app_id": app_id},
        req_id=30,
    )
    assert uninst_blocked_err is False
    assert uninst_blocked["code"] == CONFIRMATION_REQUIRED_CODE

    uninst_token = gate.issue_confirmation_token(
        "uninstall_app",
        uninst_blocked["app_id"],
        uninst_blocked["content_sha256"],
        uninst_blocked["capabilities"],
    )
    uninst_ok, uninst_err = _call_manager_tool(
        server,
        "uninstall_app",
        {"app_id": app_id, "confirmation_token": uninst_token},
        req_id=31,
    )
    assert uninst_err is False, uninst_ok
    assert uninst_ok["status"] == "uninstalled"
    assert uninst_ok["removed"] is True

    list_final, _ = _call_manager_tool(server, "list_apps", {"include_sessions": False}, req_id=32)
    assert list_final["apps"] == []
    # Source workspace MUST remain completely intact
    assert app_dir.is_dir()
    assert (app_dir / "app.toml").is_file()
    assert (app_dir / "app_main.py").is_file()


# ── 3. Full End-to-End Headless Polyglot Node.js Workflows ──────────────────


def test_agent_e2e_polyglot_node_workflow(tmp_path: Path) -> None:
    if shutil.which("node") is None:
        pytest.skip("node runtime not available in PATH")

    server, gate, _install_mgr, _session_registry, workspace, install_root = _make_manager_env(tmp_path)

    # 1. init_app (Node.js / polyglot IPC v3 template)
    app_id = "dev.luvatrix.e2e_node"
    init_payload, init_err = _call_manager_tool(
        server,
        "init_app",
        {
            "app_dir": "node_agent_app",
            "template": "node",
            "app_id": app_id,
            "title": "E2E Node App",
        },
        req_id=101,
    )
    assert init_err is False, init_payload
    assert init_payload["status"] == "ok"
    assert init_payload["template"] == "node"
    app_dir = Path(init_payload["app_dir"])
    assert app_dir == (workspace / "node_agent_app").resolve()
    assert (app_dir / "app.toml").is_file()
    app_mjs = app_dir / "app.mjs"
    assert app_mjs.is_file()

    # Authoring refinement (as documented in skills/luvatrix-app/SKILL.md):
    # honor host.hello.render.supports_scene_graph and fall back to matrix.submit
    # when running under matrix-only headless targets (e.g. `run-app --render headless`).
    starter_src = app_mjs.read_text(encoding="utf-8")
    updated_src = starter_src.replace(
        "let ticks = 0;",
        "let ticks = 0;\nlet supportsSceneGraph = true;",
        1,
    ).replace(
        '  if (msg.type === "host.hello") {\n',
        '  if (msg.type === "host.hello") {\n    supportsSceneGraph = Boolean(msg.render?.supports_scene_graph ?? true);\n',
        1,
    ).replace(
        "    if (msg.render_permitted !== false) {\n      send({\n        v: V,\n        type: \"scene.submit\",",
        '    if (msg.render_permitted !== false && !supportsSceneGraph) {\n'
        '      send({ v: V, type: "matrix.submit", ops: [{ op: "solid_fill", rgba: [18, 22, 32, 255] }] });\n'
        "    } else if (msg.render_permitted !== false) {\n      send({\n        v: V,\n        type: \"scene.submit\",",
        1,
    )
    assert updated_src != starter_src
    app_mjs.write_text(updated_src, encoding="utf-8")

    # 2. validate_app
    val_payload, val_err = _call_manager_tool(
        server,
        "validate_app",
        {"app_dir": str(app_dir), "render": "headless"},
        req_id=102,
    )
    assert val_err is False, val_payload
    assert val_payload["valid"] is True
    assert val_payload["runtime_kind"] == "process"
    expected_hash = val_payload["content_sha256"]
    assert isinstance(expected_hash, str) and len(expected_hash) == 64

    # 3. run_preview (verifies Node IPC v3 worker + PNG screenshot + zero registry writes)
    preview_payload, preview_err = _call_manager_tool(
        server,
        "run_preview",
        {
            "app_dir": str(app_dir),
            "ticks": 2,
            "capture_screenshot": True,
            "screenshot_path": "preview_node.png",
        },
        req_id=103,
    )
    assert preview_err is False, preview_payload
    assert preview_payload["status"] == "ok"
    assert preview_payload["runtime_kind"] == "process"
    assert preview_payload["ticks_run"] == 2
    assert preview_payload["frames_presented"] >= 1
    preview_png = Path(preview_payload["screenshot_path"])
    assert preview_png.is_file()
    _assert_valid_png(preview_png.read_bytes(), expected_width=160, expected_height=120)

    # 4. Live headless --mcp inspection on the scaffolded Node IPC v3 app
    target = _RecordingTarget()
    scene_target = CpuSceneTarget(target)
    sensors = SensorManagerThread(providers={})
    sensors.start()
    runtime = UnifiedRuntime(
        matrix=WindowMatrix(width=160, height=120),
        target=target,
        hdi=HDIThread(
            source=_NoopHDISource(),
            window_geometry_provider=lambda: (0.0, 0.0, 160.0, 120.0),
            target_extent_provider=lambda: (160.0, 120.0),
        ),
        sensor_manager=sensors,
        capability_decider=lambda _cap: True,
        logical_width_px=160.0,
        logical_height_px=120.0,
        scene_target=scene_target,
        render_mode="scene",
        mcp_enabled=True,
    )
    run_thread = threading.Thread(
        target=lambda: runtime.run_app(app_dir, max_ticks=None, target_fps=120),
        daemon=True,
    )
    run_thread.start()

    discovery = discovery_file_path(app_dir)
    deadline = time.monotonic() + 10.0
    while not discovery.exists():
        assert time.monotonic() < deadline, "MCP discovery file was not created for Node app"
        time.sleep(0.01)
    info = read_discovery_file(app_dir)
    live_cred = str(info["token"])

    def _call_live(req_id: int, tool_name: str, arguments: dict[str, Any] | None = None) -> tuple[bool, Any]:
        status, body = _post_loopback_json(
            info["url"],
            _rpc("tools/call", {"name": tool_name, "arguments": arguments or {}}, req_id=req_id),
            bearer_credential=live_cred,
        )
        assert status == 200, body
        is_err = bool(body["result"]["isError"])
        text = body["result"]["content"][0]["text"]
        return is_err, (text if is_err else json.loads(text))

    try:
        state_data: dict[str, Any] = {}
        wait_deadline = time.monotonic() + 5.0
        while time.monotonic() < wait_deadline:
            is_err, state_data = _call_live(110, "app_state")
            assert is_err is False, state_data
            if state_data.get("app", {}).get("ticks", 0) >= 1:
                break
            time.sleep(0.02)
        assert state_data["app_id"] == app_id
        assert state_data["app"]["ticks"] >= 1

        is_err, tree_data = _call_live(111, "app_scene_tree")
        assert is_err is False, tree_data
        assert tree_data["available"] is True
        node_types = [node["type"] for node in tree_data["nodes"]]
        assert "RectNode" in node_types
        assert "TextNode" in node_types

        is_err, status_data = _call_live(112, "status")
        assert is_err is False, status_data
        assert status_data["ticks"] >= 1
    finally:
        _call_live(113, "app_stop")
        run_thread.join(timeout=10.0)
        sensors.stop()
        assert not run_thread.is_alive()
        assert not discovery.exists()

    # 5. Silent install_app BLOCKED -> human-confirmed install_app succeeds
    blocked_install, _ = _call_manager_tool(
        server,
        "install_app",
        {"app_dir": str(app_dir)},
        req_id=104,
    )
    assert blocked_install["status"] == "confirmation_required"
    assert blocked_install["code"] == CONFIRMATION_REQUIRED_CODE
    assert blocked_install["content_sha256"] == expected_hash

    install_token = gate.issue_confirmation_token(
        "install_app",
        blocked_install["app_id"],
        blocked_install["content_sha256"],
        blocked_install["capabilities"],
    )
    installed_payload, inst_err = _call_manager_tool(
        server,
        "install_app",
        {"app_dir": str(app_dir), "confirmation_token": install_token},
        req_id=105,
    )
    assert inst_err is False, installed_payload
    assert installed_payload["status"] == "installed"
    assert installed_payload["record"]["runtime_kind"] == "process"

    # 6. run-app --installed --render headless --ticks 1
    run_proc = _run_cli_subprocess(
        [
            "run-app",
            "--installed",
            app_id,
            "--install-root",
            str(install_root),
            "--render",
            "headless",
            "--ticks",
            "1",
            "--energy-safety",
            "off",
        ]
    )
    assert run_proc.returncode == 0, run_proc.stderr
    assert "run complete: ticks=1" in run_proc.stdout

    # 7. Confirmed uninstall_app preserves source workspace
    uninst_blocked, _ = _call_manager_tool(server, "uninstall_app", {"app_id": app_id}, req_id=106)
    assert uninst_blocked["code"] == CONFIRMATION_REQUIRED_CODE
    uninst_token = gate.issue_confirmation_token(
        "uninstall_app",
        uninst_blocked["app_id"],
        uninst_blocked["content_sha256"],
        uninst_blocked["capabilities"],
    )
    uninst_ok, uninst_err = _call_manager_tool(
        server,
        "uninstall_app",
        {"app_id": app_id, "confirmation_token": uninst_token},
        req_id=107,
    )
    assert uninst_err is False, uninst_ok
    assert uninst_ok["status"] == "uninstalled"
    assert uninst_ok["removed"] is True
    assert app_dir.is_dir()
    assert (app_dir / "app.toml").is_file()
    assert (app_dir / "app.mjs").is_file()


def test_agent_e2e_polyglot_demo_reference_app(tmp_path: Path) -> None:
    if shutil.which("node") is None:
        pytest.skip("node runtime not available in PATH")

    server, gate, _install_mgr, _session_registry, _workspace, install_root = _make_manager_env(
        tmp_path, workspace_scoped=False
    )

    val_payload, val_err = _call_manager_tool(
        server,
        "validate_app",
        {"app_dir": str(POLYGLOT_DEMO_DIR), "render": "headless"},
        req_id=201,
    )
    assert val_err is False, val_payload
    assert val_payload["valid"] is True
    assert val_payload["app_id"] == "examples.polyglot_demo"
    assert val_payload["runtime_kind"] == "process"

    preview_payload, preview_err = _call_manager_tool(
        server,
        "run_preview",
        {"app_dir": str(POLYGLOT_DEMO_DIR), "ticks": 2},
        req_id=202,
    )
    assert preview_err is False, preview_payload
    assert preview_payload["status"] == "ok"
    assert preview_payload["ticks_run"] == 2

    blocked_install, _ = _call_manager_tool(
        server,
        "install_app",
        {"app_dir": str(POLYGLOT_DEMO_DIR)},
        req_id=203,
    )
    assert blocked_install["code"] == CONFIRMATION_REQUIRED_CODE
    assert "secrets.app" in blocked_install["optional_capabilities"]

    install_token = gate.issue_confirmation_token(
        "install_app",
        blocked_install["app_id"],
        blocked_install["content_sha256"],
        blocked_install["capabilities"],
    )
    inst_payload, inst_err = _call_manager_tool(
        server,
        "install_app",
        {"app_dir": str(POLYGLOT_DEMO_DIR), "confirmation_token": install_token},
        req_id=204,
    )
    assert inst_err is False, inst_payload
    assert inst_payload["status"] == "installed"

    run_proc = _run_cli_subprocess(
        [
            "run-app",
            "--installed",
            "examples.polyglot_demo",
            "--install-root",
            str(install_root),
            "--render",
            "headless",
            "--ticks",
            "1",
            "--energy-safety",
            "off",
        ]
    )
    assert run_proc.returncode == 0, run_proc.stderr
    assert "run complete: ticks=1" in run_proc.stdout

    uninst_blocked, _ = _call_manager_tool(
        server,
        "uninstall_app",
        {"app_id": "examples.polyglot_demo"},
        req_id=205,
    )
    assert uninst_blocked["code"] == CONFIRMATION_REQUIRED_CODE
    uninst_token = gate.issue_confirmation_token(
        "uninstall_app",
        uninst_blocked["app_id"],
        uninst_blocked["content_sha256"],
        uninst_blocked["capabilities"],
    )
    uninst_ok, uninst_err = _call_manager_tool(
        server,
        "uninstall_app",
        {"app_id": "examples.polyglot_demo", "confirmation_token": uninst_token},
        req_id=206,
    )
    assert uninst_err is False, uninst_ok
    assert uninst_ok["removed"] is True
    assert POLYGLOT_DEMO_DIR.is_dir()
    assert (POLYGLOT_DEMO_DIR / "app.toml").is_file()
    assert (POLYGLOT_DEMO_DIR / "app.mjs").is_file()


# ── 4. Import Hygiene: Zero Eager Torch or macOS GUI Imports ────────────────


def test_agent_workflow_modules_stay_torch_and_macos_free() -> None:
    probe = (
        "import sys; "
        "import luvatrix_core.core.mcp_manager; "
        "import luvatrix_core.core.mcp_sessions; "
        "import luvatrix_core.core.host_broker; "
        "import luvatrix_core.install.manager; "
        "forbidden = ('torch', 'AppKit', 'Foundation', 'Metal', 'Quartz', 'objc'); "
        "loaded = [m for m in forbidden if m in sys.modules]; "
        "assert not loaded, f'unexpectedly imported: {loaded}'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
