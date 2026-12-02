from __future__ import annotations

import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap
from typing import Any

import pytest

from luvatrix_core.core.mcp_manager import (
    ATTACH_DISABLED_CODE,
    CONFIRMATION_REQUIRED_CODE,
    SESSION_NOT_FOUND_CODE,
    ConfirmationGate,
    ConfirmationRequest,
    ConfirmationRequiredError,
    LuvatrixMcpManagerServer,
)
from luvatrix_core.core.mcp_protocol import MCP_PROTOCOL_VERSION
from luvatrix_core.core.mcp_sessions import McpSessionRegistry
from luvatrix_core.install.manager import InstallManager

REPO_ROOT = Path(__file__).resolve().parents[1]

EXPECTED_TOOLS = {
    "init_app",
    "validate_app",
    "run_preview",
    "list_apps",
    "install_app",
    "update_app",
    "uninstall_app",
    "attach_session",
}


class _FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


def _rpc(method: str, params: dict[str, Any] | None = None, req_id: int | str = 1) -> dict[str, Any]:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def _tool_call(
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
    parsed = json.loads(content[0]["text"])
    return parsed, bool(result.get("isError", False))


def _make_server(
    tmp_path: Path,
    *,
    confirm_fn=None,
    clock: _FakeClock | None = None,
    token_ttl_s: float = 300.0,
    confirm_all_updates: bool = False,
    pid_alive_fn=None,
) -> tuple[LuvatrixMcpManagerServer, ConfirmationGate, InstallManager, McpSessionRegistry, Path]:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    install_root = tmp_path / "installed"
    apps_dir = tmp_path / "Applications"
    sessions_dir = tmp_path / "sessions"

    gate = ConfirmationGate(
        confirm_fn=confirm_fn,
        token_ttl_s=token_ttl_s,
        clock=clock,
    )
    install_manager = InstallManager(
        install_root=install_root,
        applications_dir=apps_dir,
        compile_launcher=False,
    )
    session_registry = McpSessionRegistry(
        sessions_dir=sessions_dir,
        pid_alive_fn=pid_alive_fn if pid_alive_fn is not None else (lambda pid: pid > 0),
    )
    server = LuvatrixMcpManagerServer(
        install_manager=install_manager,
        session_registry=session_registry,
        confirmation_gate=gate,
        workspace_root=workspace,
        confirm_all_updates=confirm_all_updates,
    )
    return server, gate, install_manager, session_registry, workspace


# ── MCP Protocol Handshake & Tool Discovery ─────────────────────────────────


def test_mcp_initialize_ping_and_tools_list(tmp_path: Path) -> None:
    server, _, _, _, _ = _make_server(tmp_path)

    init_resp = server.handle_request(_rpc("initialize", {"clientInfo": {"name": "cursor"}}, req_id=1))
    assert isinstance(init_resp, dict)
    assert init_resp["jsonrpc"] == "2.0"
    assert init_resp["id"] == 1
    assert init_resp["result"]["protocolVersion"] == MCP_PROTOCOL_VERSION
    assert init_resp["result"]["serverInfo"]["name"] == "luvatrix-mcp-manager"
    assert "tools" in init_resp["result"]["capabilities"]

    notif_resp = server.handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert notif_resp is None

    ping_resp = server.handle_request(_rpc("ping", req_id=2))
    assert ping_resp == {"jsonrpc": "2.0", "id": 2, "result": {}}

    list_resp = server.handle_request(_rpc("tools/list", req_id=3))
    assert isinstance(list_resp, dict)
    tools = list_resp["result"]["tools"]
    tool_names = {tool["name"] for tool in tools}
    assert tool_names == EXPECTED_TOOLS
    for tool in tools:
        assert isinstance(tool["description"], str) and tool["description"].strip()
        schema = tool["inputSchema"]
        assert isinstance(schema, dict)
        assert schema.get("type") == "object"
        assert isinstance(schema.get("properties"), dict)


def test_mcp_jsonrpc_error_handling(tmp_path: Path) -> None:
    server, _, _, _, _ = _make_server(tmp_path)

    bad_ver = server.handle_request({"jsonrpc": "1.0", "id": 1, "method": "ping"})
    assert isinstance(bad_ver, dict) and bad_ver["error"]["code"] == -32600

    unknown_method = server.handle_request(_rpc("nonexistent/method", req_id=2))
    assert isinstance(unknown_method, dict) and unknown_method["error"]["code"] == -32601

    unknown_tool = server.handle_request(_rpc("tools/call", {"name": "no_such_tool"}, req_id=3))
    assert isinstance(unknown_tool, dict) and unknown_tool["error"]["code"] == -32601

    bad_params = server.handle_request(_rpc("tools/call", {"name": "list_apps", "arguments": "nope"}, req_id=4))
    assert isinstance(bad_params, dict) and bad_params["error"]["code"] == -32602


# ── End-to-End Authoring Loop: init_app -> validate_app -> run_preview ──────


def test_python_template_init_validate_and_ephemeral_preview(tmp_path: Path) -> None:
    server, _, install_manager, _, workspace = _make_server(tmp_path)

    init_out, is_err = _tool_call(
        server,
        "init_app",
        {
            "app_dir": "py_hello",
            "template": "python",
            "app_id": "dev.luvatrix.py_hello",
            "title": "Py Hello",
        },
    )
    assert not is_err
    assert init_out["status"] == "ok"
    assert init_out["app_id"] == "dev.luvatrix.py_hello"
    assert init_out["template"] == "python"
    app_dir = workspace / "py_hello"
    assert (app_dir / "app.toml").is_file()
    assert (app_dir / "app_main.py").is_file()

    val_out, is_err = _tool_call(server, "validate_app", {"app_dir": "py_hello"})
    assert not is_err
    assert val_out["valid"] is True
    assert val_out["app_id"] == "dev.luvatrix.py_hello"
    assert len(val_out["content_sha256"]) == 64

    shot_rel = "preview_py.png"
    preview_out, is_err = _tool_call(
        server,
        "run_preview",
        {
            "app_dir": "py_hello",
            "ticks": 2,
            "capture_screenshot": True,
            "screenshot_path": shot_rel,
        },
    )
    assert not is_err
    assert preview_out["status"] == "ok"
    assert preview_out["app_id"] == "dev.luvatrix.py_hello"
    assert preview_out["ticks_run"] == 2
    assert preview_out["frames_presented"] >= 1
    assert preview_out["width"] > 0 and preview_out["height"] > 0
    shot_file = workspace / shot_rel
    assert shot_file.is_file()
    assert shot_file.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

    # Ephemeral preview MUST NOT mutate the install registry.
    assert install_manager.list_apps() == []
    assert not install_manager.registry.registry_path.exists()


@pytest.mark.skipif(shutil.which("node") is None, reason="node runtime not installed")
def test_node_polyglot_template_init_validate_and_ephemeral_preview(tmp_path: Path) -> None:
    server, _, install_manager, _, workspace = _make_server(tmp_path)

    init_out, is_err = _tool_call(
        server,
        "init_app",
        {
            "app_dir": "node_demo",
            "template": "node",
            "app_id": "dev.luvatrix.node_demo",
            "title": "Node Demo",
        },
    )
    assert not is_err
    assert init_out["status"] == "ok"
    assert init_out["template"] == "node"
    app_dir = workspace / "node_demo"
    assert (app_dir / "app.toml").is_file()
    assert (app_dir / "app.mjs").is_file()

    # Also verify "polyglot" alias works in a separate directory.
    poly_out, poly_err = _tool_call(
        server,
        "init_app",
        {"app_dir": "poly_demo", "template": "polyglot", "app_id": "dev.luvatrix.poly_demo"},
    )
    assert not poly_err
    assert poly_out["status"] == "ok"
    assert (workspace / "poly_demo" / "app.mjs").is_file()

    val_out, is_err = _tool_call(server, "validate_app", {"app_dir": "node_demo"})
    assert not is_err
    assert val_out["valid"] is True
    assert val_out["runtime_kind"] == "process"
    assert val_out["app_id"] == "dev.luvatrix.node_demo"

    preview_out, is_err = _tool_call(
        server,
        "run_preview",
        {"app_dir": "node_demo", "ticks": 2},
    )
    assert not is_err
    assert preview_out["status"] == "ok"
    assert preview_out["ticks_run"] == 2
    assert preview_out["frames_presented"] >= 1
    assert install_manager.list_apps() == []


@pytest.mark.skipif(shutil.which("node") is None, reason="node runtime not installed")
def test_node_template_supports_scene_graph_and_matrix_fallback(tmp_path: Path) -> None:
    server, _, _, _, workspace = _make_server(tmp_path)

    init_out, is_err = _tool_call(
        server,
        "init_app",
        {
            "app_dir": "node_fallback",
            "template": "node",
            "app_id": "dev.luvatrix.node_fallback",
            "title": "Node Fallback",
        },
    )
    assert not is_err
    assert init_out["status"] == "ok"
    app_dir = workspace / "node_fallback"
    app_mjs = app_dir / "app.mjs"
    assert app_mjs.is_file()

    def _drive_node_ipc(supports_scene_graph: bool) -> list[dict[str, Any]]:
        messages = [
            {
                "v": 3,
                "type": "host.hello",
                "app_id": "dev.luvatrix.node_fallback",
                "protocol_version": "3",
                "render": {
                    "supports_scene_graph": supports_scene_graph,
                    "preferred": "scene" if supports_scene_graph else "matrix",
                },
                "capabilities": ["window.write"],
            },
            {"v": 3, "type": "host.tick", "dt": 0.016, "render_permitted": True},
            {"v": 3, "type": "host.stop"},
        ]
        proc = subprocess.run(
            ["node", str(app_mjs)],
            cwd=str(app_dir),
            input="\n".join(json.dumps(m) for m in messages) + "\n",
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"stderr={proc.stderr!r}"
        return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]

    # Matrix-only host (supports_scene_graph=False) -> must fall back to matrix.submit
    matrix_msgs = _drive_node_ipc(supports_scene_graph=False)
    matrix_types = [m["type"] for m in matrix_msgs]
    assert "app.ready" in matrix_types
    assert "matrix.submit" in matrix_types
    assert "scene.submit" not in matrix_types
    assert "app.tick_done" in matrix_types
    assert "app.stop_ok" in matrix_types
    matrix_submit = next(m for m in matrix_msgs if m["type"] == "matrix.submit")
    assert matrix_submit["v"] == 3
    assert isinstance(matrix_submit["ops"], list) and len(matrix_submit["ops"]) >= 1
    assert any(op.get("op") == "solid_fill" for op in matrix_submit["ops"])

    # Scene-graph host (supports_scene_graph=True) -> must still emit scene.submit
    scene_msgs = _drive_node_ipc(supports_scene_graph=True)
    scene_types = [m["type"] for m in scene_msgs]
    assert "app.ready" in scene_types
    assert "scene.submit" in scene_types
    assert "matrix.submit" not in scene_types
    assert "app.tick_done" in scene_types
    assert "app.stop_ok" in scene_types
    scene_submit = next(m for m in scene_msgs if m["type"] == "scene.submit")
    node_types = [n["type"] for n in scene_submit["nodes"]]
    assert "RectNode" in node_types
    assert "TextNode" in node_types

    # Unmodified scaffold must run cleanly end-to-end under matrix-only headless CLI
    cli_proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "main.py"),
            "run-app",
            str(app_dir),
            "--render",
            "headless",
            "--ticks",
            "1",
            "--energy-safety",
            "off",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert cli_proc.returncode == 0, f"stderr={cli_proc.stderr!r}\nstdout={cli_proc.stdout!r}"
    assert "run complete: ticks=1" in cli_proc.stdout


def test_init_app_rejects_traversal_and_non_empty_dir_and_allows_empty_dir(tmp_path: Path) -> None:
    server, _, _, _, workspace = _make_server(tmp_path)

    # Reject path traversal outside workspace_root.
    esc_out, is_err = _tool_call(server, "init_app", {"app_dir": "../escaped_app"})
    assert is_err
    assert esc_out["status"] == "error"
    assert not (tmp_path / "escaped_app").exists()

    # Reject absolute path outside workspace_root.
    outside = tmp_path / "outside_dir"
    abs_out, is_err = _tool_call(server, "init_app", {"app_dir": str(outside)})
    assert is_err
    assert not outside.exists()

    # Reject non-empty existing directory and preserve its contents.
    existing = workspace / "non_empty"
    existing.mkdir()
    marker = existing / "keep.txt"
    marker.write_text("do-not-overwrite", encoding="utf-8")
    non_empty_out, is_err = _tool_call(server, "init_app", {"app_dir": "non_empty"})
    assert is_err
    assert marker.read_text(encoding="utf-8") == "do-not-overwrite"
    assert not (existing / "app.toml").exists()

    # Allow explicitly empty existing directory.
    empty = workspace / "empty_dir"
    empty.mkdir()
    ok_out, is_err = _tool_call(server, "init_app", {"app_dir": "empty_dir"})
    assert not is_err
    assert ok_out["status"] == "ok"
    assert (empty / "app.toml").is_file()


# ── Critical Security Tests: Confirmation Gate & Lifecycle ──────────────────


def test_silent_install_is_blocked_with_zero_writes(tmp_path: Path) -> None:
    server, _, install_manager, _, workspace = _make_server(tmp_path)

    _, err = _tool_call(
        server,
        "init_app",
        {"app_dir": "my_app", "template": "python", "app_id": "dev.luvatrix.my_app"},
    )
    assert not err

    val_out, _ = _tool_call(server, "validate_app", {"app_dir": "my_app"})
    expected_hash = val_out["content_sha256"]

    # Silent install without confirmation MUST fail closed and write NOTHING.
    out, is_err = _tool_call(server, "install_app", {"app_dir": "my_app"})
    assert not is_err
    assert out["status"] == "confirmation_required"
    assert out["code"] == CONFIRMATION_REQUIRED_CODE
    assert out["action"] == "install_app"
    assert out["app_id"] == "dev.luvatrix.my_app"
    assert out["content_sha256"] == expected_hash
    assert "window.write" in out["capabilities"]

    # Zero filesystem or registry writes occurred!
    assert install_manager.list_apps() == []
    assert not install_manager.install_root.exists()
    assert not install_manager.applications_dir.exists()


def test_confirmation_token_single_use_binding_ttl_and_full_lifecycle(tmp_path: Path) -> None:
    clock = _FakeClock()
    server, gate, install_manager, session_registry, workspace = _make_server(
        tmp_path, clock=clock, token_ttl_s=60.0
    )

    _, err = _tool_call(
        server,
        "init_app",
        {"app_dir": "secure_app", "template": "python", "app_id": "dev.luvatrix.secure_app"},
    )
    assert not err
    app_dir = workspace / "secure_app"
    source_sentinel = app_dir / "source_notes.txt"
    source_sentinel.write_text("user workspace must survive uninstall", encoding="utf-8")

    # Probe confirmation requirements first.
    probe, _ = _tool_call(server, "install_app", {"app_dir": "secure_app"})
    assert probe["code"] == CONFIRMATION_REQUIRED_CODE
    app_id = probe["app_id"]
    content_hash = probe["content_sha256"]
    caps = probe["capabilities"]

    # 1. Token bound to wrong content_sha256 MUST be rejected.
    wrong_hash_token = gate.issue_confirmation_token(
        "install_app", app_id, "0" * 64, caps
    )
    bad_hash_out, _ = _tool_call(
        server,
        "install_app",
        {"app_dir": "secure_app", "confirmation_token": wrong_hash_token},
    )
    assert bad_hash_out["code"] == CONFIRMATION_REQUIRED_CODE
    assert install_manager.list_apps() == []

    # 2. Token bound to wrong app_id MUST be rejected.
    wrong_app_token = gate.issue_confirmation_token(
        "install_app", "dev.luvatrix.other_app", content_hash, caps
    )
    bad_app_out, _ = _tool_call(
        server,
        "install_app",
        {"app_dir": "secure_app", "confirmation_token": wrong_app_token},
    )
    assert bad_app_out["code"] == CONFIRMATION_REQUIRED_CODE
    assert install_manager.list_apps() == []

    # 3. Expired token MUST be rejected.
    expired_token = gate.issue_confirmation_token("install_app", app_id, content_hash, caps)
    clock.advance(61.0)
    exp_out, _ = _tool_call(
        server,
        "install_app",
        {"app_dir": "secure_app", "confirmation_token": expired_token},
    )
    assert exp_out["code"] == CONFIRMATION_REQUIRED_CODE
    assert install_manager.list_apps() == []

    # 4. Valid fresh single-use token MUST succeed.
    valid_token = gate.issue_confirmation_token("install_app", app_id, content_hash, caps)
    installed_out, is_err = _tool_call(
        server,
        "install_app",
        {"app_dir": "secure_app", "confirmation_token": valid_token},
    )
    assert not is_err
    assert installed_out["status"] == "installed"
    assert installed_out["app_id"] == app_id
    assert installed_out["content_sha256"] == content_hash

    # 5. Replaying the consumed token MUST be rejected!
    replay_out, _ = _tool_call(
        server,
        "install_app",
        {"app_dir": "secure_app", "replace_existing": True, "confirmation_token": valid_token},
    )
    assert replay_out["code"] == CONFIRMATION_REQUIRED_CODE

    # 6. list_apps returns installed app + token-scrubbed sessions.
    secret_bearer = "super-secret-bearer-token-99999"
    session_registry.register_session(
        app_id,
        endpoint="http://127.0.0.1:41234",
        token=secret_bearer,
        pid=os.getpid(),
        attach_enabled=False,
        mode="installed",
        capabilities=("mcp.inspect",),
    )
    list_out, is_err = _tool_call(server, "list_apps")
    assert not is_err
    assert len(list_out["apps"]) == 1
    assert list_out["apps"][0]["record"]["app_id"] == app_id
    assert len(list_out["sessions"]) == 1
    assert list_out["sessions"][0]["app_id"] == app_id
    assert "token" not in list_out["sessions"][0]
    assert secret_bearer not in json.dumps(list_out)

    # 7. Same-capability code update succeeds without nagging.
    (app_dir / "app_main.py").write_text(
        (app_dir / "app_main.py").read_text(encoding="utf-8") + "\n# minor code tweak\n",
        encoding="utf-8",
    )
    same_cap_update, is_err = _tool_call(server, "update_app", {"app_id": app_id})
    assert not is_err
    assert same_cap_update["status"] == "updated"
    old_hash_after_minor = same_cap_update["content_sha256"]
    assert old_hash_after_minor != content_hash

    # 8. Capability-expanding update MUST block until re-confirmed!
    toml_text = (app_dir / "app.toml").read_text(encoding="utf-8")
    expanded_toml = toml_text.replace(
        'optional_capabilities = ["hdi.keyboard", "hdi.mouse"]',
        'optional_capabilities = ["hdi.keyboard", "hdi.mouse", "secrets.app", "network.hosts:api.example.com"]',
    )
    assert expanded_toml != toml_text
    (app_dir / "app.toml").write_text(expanded_toml, encoding="utf-8")

    blocked_update, is_err = _tool_call(server, "update_app", {"app_id": app_id})
    assert not is_err
    assert blocked_update["status"] == "confirmation_required"
    assert blocked_update["code"] == CONFIRMATION_REQUIRED_CODE
    assert blocked_update["action"] == "update_app"
    assert blocked_update["app_id"] == app_id
    assert "secrets.app" in blocked_update["capabilities"]
    assert "network.hosts:api.example.com" in blocked_update["capabilities"]
    # Registry remains at previous hash until confirmed.
    assert install_manager.registry.get(app_id).content_hash == old_hash_after_minor

    # Confirm capability-expanding update with fresh token.
    update_token = gate.issue_confirmation_token(
        "update_app",
        app_id,
        blocked_update["content_sha256"],
        blocked_update["capabilities"],
    )
    confirmed_update, is_err = _tool_call(
        server,
        "update_app",
        {"app_id": app_id, "confirmation_token": update_token},
    )
    assert not is_err
    assert confirmed_update["status"] == "updated"
    assert confirmed_update["content_sha256"] == blocked_update["content_sha256"]

    # 9. Unconfirmed uninstall MUST be blocked and preserve installed app.
    blocked_uninstall, is_err = _tool_call(server, "uninstall_app", {"app_id": app_id})
    assert not is_err
    assert blocked_uninstall["status"] == "confirmation_required"
    assert blocked_uninstall["code"] == CONFIRMATION_REQUIRED_CODE
    assert blocked_uninstall["action"] == "uninstall_app"
    assert install_manager.registry.get(app_id) is not None

    # 10. Confirmed uninstall removes install while preserving source workspace!
    uninstall_token = gate.issue_confirmation_token(
        "uninstall_app",
        app_id,
        blocked_uninstall["content_sha256"],
        blocked_uninstall["capabilities"],
    )
    uninstalled_out, is_err = _tool_call(
        server,
        "uninstall_app",
        {"app_id": app_id, "confirmation_token": uninstall_token},
    )
    assert not is_err
    assert uninstalled_out["status"] == "uninstalled"
    assert uninstalled_out["removed"] is True
    assert install_manager.list_apps() == []
    assert app_dir.is_dir()
    assert source_sentinel.read_text(encoding="utf-8") == "user workspace must survive uninstall"


def test_confirmation_callback_approve_and_deny(tmp_path: Path) -> None:
    seen: list[ConfirmationRequest] = []
    decision = {"allow": False}

    def _confirm(req: ConfirmationRequest) -> bool:
        seen.append(req)
        return decision["allow"]

    server, _, install_manager, _, _ = _make_server(tmp_path, confirm_fn=_confirm)
    _, err = _tool_call(
        server,
        "init_app",
        {"app_dir": "cb_app", "template": "python", "app_id": "dev.luvatrix.cb_app"},
    )
    assert not err

    denied_out, _ = _tool_call(server, "install_app", {"app_dir": "cb_app"})
    assert denied_out["code"] == CONFIRMATION_REQUIRED_CODE
    assert len(seen) == 1
    assert seen[0].action == "install_app"
    assert seen[0].app_id == "dev.luvatrix.cb_app"
    assert install_manager.list_apps() == []

    decision["allow"] = True
    approved_out, is_err = _tool_call(server, "install_app", {"app_dir": "cb_app"})
    assert not is_err
    assert approved_out["status"] == "installed"
    assert approved_out["confirmation_method"] == "callback"
    assert len(install_manager.list_apps()) == 1


def test_confirmation_gate_rejects_wrong_action_and_wrong_capabilities() -> None:
    gate = ConfirmationGate()
    req = ConfirmationRequest(
        action="install_app",
        app_id="dev.luvatrix.sample",
        content_sha256="a" * 64,
        capabilities=("window.write", "secrets.app"),
    )
    wrong_action_tok = gate.issue_confirmation_token(
        "uninstall_app", "dev.luvatrix.sample", "a" * 64, ("window.write", "secrets.app")
    )
    with pytest.raises(ConfirmationRequiredError) as exc_info:
        gate.require_confirmation(req, confirmation_token=wrong_action_tok)
    assert exc_info.value.to_payload()["code"] == CONFIRMATION_REQUIRED_CODE

    wrong_caps_tok = gate.issue_confirmation_token(
        "install_app", "dev.luvatrix.sample", "a" * 64, ("window.write",)
    )
    with pytest.raises(ConfirmationRequiredError):
        gate.require_confirmation(req, confirmation_token=wrong_caps_tok)

    # Capability ordering is normalized so differently ordered tuples match.
    good_tok = gate.issue_confirmation_token(
        "install_app", "dev.luvatrix.sample", "a" * 64, ("secrets.app", "window.write")
    )
    assert gate.require_confirmation(req, confirmation_token=good_tok) == "token"
    with pytest.raises(ConfirmationRequiredError):
        gate.require_confirmation(req, confirmation_token=good_tok)


def test_confirm_all_updates_policy_and_invalid_manifest_validation(tmp_path: Path) -> None:
    server, gate, _, _, workspace = _make_server(tmp_path, confirm_all_updates=True)

    # Invalid manifest returns structured valid=False without crashing.
    bad_dir = workspace / "broken_app"
    bad_dir.mkdir()
    (bad_dir / "app.toml").write_text("not = [valid toml", encoding="utf-8")
    val_out, _ = _tool_call(server, "validate_app", {"app_dir": "broken_app"})
    assert val_out["valid"] is False
    assert val_out["status"] == "invalid"
    assert val_out["errors"]

    # confirm_all_updates=True blocks even non-expanding updates until confirmed.
    _, err = _tool_call(
        server,
        "init_app",
        {"app_dir": "strict_upd", "template": "python", "app_id": "dev.luvatrix.strict_upd"},
    )
    assert not err
    probe, _ = _tool_call(server, "install_app", {"app_dir": "strict_upd"})
    inst_tok = gate.issue_confirmation_token(
        "install_app", probe["app_id"], probe["content_sha256"], probe["capabilities"]
    )
    inst_out, err = _tool_call(
        server, "install_app", {"app_dir": "strict_upd", "confirmation_token": inst_tok}
    )
    assert not err and inst_out["status"] == "installed"

    (workspace / "strict_upd" / "app_main.py").write_text(
        (workspace / "strict_upd" / "app_main.py").read_text(encoding="utf-8") + "\n# change\n",
        encoding="utf-8",
    )
    blocked, _ = _tool_call(server, "update_app", {"app_id": "dev.luvatrix.strict_upd"})
    assert blocked["code"] == CONFIRMATION_REQUIRED_CODE
    upd_tok = gate.issue_confirmation_token(
        "update_app", blocked["app_id"], blocked["content_sha256"], blocked["capabilities"]
    )
    done, err = _tool_call(
        server,
        "update_app",
        {"app_id": "dev.luvatrix.strict_upd", "confirmation_token": upd_tok},
    )
    assert not err and done["status"] == "updated"


# ── Session Attachment (Fail-Closed ATTACH_DISABLED) ────────────────────────


def test_attach_session_fail_closed_until_enabled(tmp_path: Path) -> None:
    alive_pids = {4242}
    server, _, _, session_registry, _ = _make_server(
        tmp_path, pid_alive_fn=lambda pid: pid in alive_pids
    )

    # Missing session -> SESSION_NOT_FOUND
    missing_out, is_err = _tool_call(server, "attach_session", {"app_id": "dev.luvatrix.missing"})
    assert is_err
    assert missing_out["code"] == SESSION_NOT_FOUND_CODE

    # Registered session with attach_enabled=False -> ATTACH_DISABLED (no token leaked)
    secret_tok = "tok-never-leak-on-attach"
    session_registry.register_session(
        "dev.luvatrix.live",
        endpoint="http://127.0.0.1:48123",
        token=secret_tok,
        pid=4242,
        attach_enabled=False,
        mode="installed",
        capabilities=("mcp.inspect", "mcp.control"),
    )
    disabled_out, is_err = _tool_call(server, "attach_session", {"app_id": "dev.luvatrix.live"})
    assert is_err
    assert disabled_out["code"] == ATTACH_DISABLED_CODE
    assert disabled_out["app_id"] == "dev.luvatrix.live"
    assert secret_tok not in json.dumps(disabled_out)

    # Enable attach toggle in McpSessionRegistry -> attach_session succeeds!
    session_registry.set_attach_enabled("dev.luvatrix.live", True)
    ok_out, is_err = _tool_call(server, "attach_session", {"app_id": "dev.luvatrix.live"})
    assert not is_err
    assert ok_out["status"] == "ok"
    assert ok_out["app_id"] == "dev.luvatrix.live"
    assert ok_out["endpoint"] == "http://127.0.0.1:48123"
    assert ok_out["pid"] == 4242
    assert ok_out["attach_enabled"] is True
    assert ok_out["mode"] == "installed"
    assert "mcp.inspect" in ok_out["capabilities"]
    assert Path(ok_out["session_path"]).is_file()
    assert secret_tok not in json.dumps(ok_out)

    # Dead PID session is pruned and fails with SESSION_NOT_FOUND.
    alive_pids.clear()
    stale_out, is_err = _tool_call(server, "attach_session", {"app_id": "dev.luvatrix.live"})
    assert is_err
    assert stale_out["code"] == SESSION_NOT_FOUND_CODE


# ── Stdio NDJSON Loop, CLI Plugin & Zero Eager Imports ──────────────────────


def test_serve_stdio_multi_request_ndjson_loop(tmp_path: Path) -> None:
    server, _, _, _, _ = _make_server(tmp_path)
    lines = [
        json.dumps(_rpc("initialize", req_id=10)),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        "",
        "not valid json {",
        json.dumps(_rpc("ping", req_id=11)),
        json.dumps(_rpc("tools/list", req_id=12)),
        json.dumps(_rpc("tools/call", {"name": "list_apps", "arguments": {}}, req_id=13)),
    ]
    in_stream = io.StringIO("\n".join(lines) + "\n")
    out_stream = io.StringIO()

    exit_code = server.serve_stdio(in_stream, out_stream)
    assert exit_code == 0

    responses = [json.loads(line) for line in out_stream.getvalue().splitlines() if line.strip()]
    # Notification and blank line emit nothing -> 5 responses total.
    assert len(responses) == 5
    assert responses[0]["id"] == 10
    assert responses[0]["result"]["protocolVersion"] == MCP_PROTOCOL_VERSION
    assert responses[1]["error"]["code"] == -32700
    assert responses[2] == {"jsonrpc": "2.0", "id": 11, "result": {}}
    assert {t["name"] for t in responses[3]["result"]["tools"]} == EXPECTED_TOOLS
    list_payload = json.loads(responses[4]["result"]["content"][0]["text"])
    assert list_payload["apps"] == []
    assert list_payload["sessions"] == []


def test_cli_mcp_manager_help_and_options(tmp_path: Path) -> None:
    proc = subprocess.run(
        [sys.executable, "main.py", "mcp-manager", "--help"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r}"
    for flag in ("--install-root", "--applications-dir", "--sessions-dir", "--workspace-root"):
        assert flag in proc.stdout

    # Smoke test piping NDJSON directly to `main.py mcp-manager`.
    ndjson_in = (
        json.dumps(_rpc("initialize", req_id=1))
        + "\n"
        + json.dumps(_rpc("ping", req_id=2))
        + "\n"
    )
    stdio_proc = subprocess.run(
        [
            sys.executable,
            "main.py",
            "mcp-manager",
            "--install-root",
            str(tmp_path / "inst"),
            "--applications-dir",
            str(tmp_path / "apps"),
            "--sessions-dir",
            str(tmp_path / "sess"),
            "--workspace-root",
            str(tmp_path / "ws"),
        ],
        cwd=str(REPO_ROOT),
        input=ndjson_in,
        capture_output=True,
        text=True,
        check=False,
    )
    assert stdio_proc.returncode == 0, f"stderr={stdio_proc.stderr!r}"
    lines = [json.loads(line) for line in stdio_proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 2
    assert lines[0]["result"]["protocolVersion"] == MCP_PROTOCOL_VERSION
    assert lines[1] == {"jsonrpc": "2.0", "id": 2, "result": {}}


def test_zero_eager_torch_or_macos_imports() -> None:
    probe = textwrap.dedent(
        """
        import builtins
        import sys

        blocked = ("torch", "AppKit", "Foundation", "Quartz", "objc", "Metal", "vulkan")
        for mod in blocked:
            sys.modules[mod] = None
        real_import = builtins.__import__

        def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
            root = name.split(".", 1)[0]
            if root in blocked:
                raise ModuleNotFoundError(f"{root} blocked for lazy-import check")
            return real_import(name, globals, locals, fromlist, level)

        builtins.__import__ = guarded_import

        import luvatrix_core.core.mcp_manager as mcp_manager
        import luvatrix_core.cli.commands.mcp_manager as cli_mcp_manager
        import main as cli_main

        parser = cli_main.build_parser()
        assert parser is not None
        assert mcp_manager.LuvatrixMcpManagerServer is not None
        assert cli_mcp_manager.register_cli_commands is not None
        for mod in blocked:
            assert sys.modules.get(mod) is None, f"unexpectedly imported {mod}"
        """
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r}\nstdout={proc.stdout!r}"
