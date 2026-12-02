from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest

from luvatrix_core.core.audit import JsonlAuditSink, SQLiteAuditSink
from luvatrix_core.core.capability_policy import (
    PermissionStore,
    PolicyCapabilityDecider,
)
from luvatrix_core.core.host_broker import (
    CursorMcpConfigLoader,
    HostBrokerContext,
    InMemoryMockMcpTransport,
    MCP_CALL_CAPABILITY,
    McpBrokerAllowlist,
    McpCapabilityDeniedError,
    McpConfigError,
    McpConsentDecision,
    McpConsentDeniedError,
    McpConsentStore,
    McpServerDefinition,
    McpServerNotOptedInError,
    McpStoreError,
    McpToolCallResult,
    McpToolDescriptor,
    McpTransportError,
    McpValidationError,
    OUTBOUND_MCP_RPC_METHODS,
    OutboundMcpBroker,
    StdioMcpTransport,
    make_mcp_capability_checker,
    match_mcp_capability,
    register_outbound_mcp_rpcs,
)
from luvatrix_core.core.process_ipc import IPC_PROTOCOL_V3, validate_envelope
from luvatrix_core.core.rpc_registry import (
    RPC_ERROR_CAPABILITY_DENIED,
    RPC_ERROR_INTERNAL,
    RPC_ERROR_INVALID_PARAMS,
    RpcHandlerRegistry,
)


GITHUB_SECRET = "ghp_super_secret_token_998877"
LINEAR_AUTH = "Bearer lin_secret_oauth_554433"
API_KEY_SECRET = "sk_live_top_secret_112233"
QUERY_SECRET = "tok_query_secret_667788"


def _write_cursor_mcp_json(path: Path) -> Path:
    payload = {
        "mcpServers": {
            "github": {
                "command": "npx",
                "args": ["-y", "@modelcontextprotocol/server-github"],
                "env": {
                    "GITHUB_PERSONAL_ACCESS_TOKEN": GITHUB_SECRET,
                },
            },
            "linear": {
                "url": f"https://mcp.linear.app/sse?api_key={QUERY_SECRET}",
                "type": "sse",
                "headers": {
                    "Authorization": LINEAR_AUTH,
                    "X-API-Key": API_KEY_SECRET,
                },
            },
            "docs": {
                "url": "https://mcp.example.com/mcp",
                "transport": "http",
                "headers": {
                    "X-Custom-Token": "tok_docs_secret_445566",
                },
            },
            "disabled-srv": {
                "command": "echo",
                "args": ["nope"],
                "disabled": True,
            },
        }
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


class CursorMcpConfigLoaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_parses_stdio_http_and_sse_servers_and_hides_secrets_from_repr(self) -> None:
        cfg_path = _write_cursor_mcp_json(self.base / ".cursor" / "mcp.json")
        loader = CursorMcpConfigLoader(cfg_path)

        servers = loader.load()
        self.assertEqual(sorted(servers.keys()), ["disabled-srv", "docs", "github", "linear"])

        gh = servers["github"]
        self.assertEqual(gh.transport, "stdio")
        self.assertEqual(gh.command, "npx")
        self.assertEqual(gh.args, ("-y", "@modelcontextprotocol/server-github"))
        self.assertEqual(gh.env_dict(), {"GITHUB_PERSONAL_ACCESS_TOKEN": GITHUB_SECRET})
        self.assertFalse(gh.disabled)

        lin = servers["linear"]
        self.assertEqual(lin.transport, "sse")
        self.assertEqual(lin.headers_dict()["Authorization"], LINEAR_AUTH)
        self.assertEqual(lin.headers_dict()["X-API-Key"], API_KEY_SECRET)

        docs = servers["docs"]
        self.assertEqual(docs.transport, "http")

        self.assertTrue(servers["disabled-srv"].disabled)

        # Credentials must never leak in repr() or public_summary().
        for srv in (gh, lin, docs):
            rendered = repr(srv)
            summary = json.dumps(srv.public_summary())
            for secret in (GITHUB_SECRET, LINEAR_AUTH, API_KEY_SECRET, QUERY_SECRET, "tok_docs_secret_445566"):
                self.assertNotIn(secret, rendered)
                self.assertNotIn(secret, summary)
            self.assertNotIn("env", srv.public_summary())
            self.assertNotIn("headers", srv.public_summary())
            self.assertNotIn("command", srv.public_summary())
            self.assertNotIn("url", srv.public_summary())

    def test_missing_config_returns_empty_or_raises_when_required(self) -> None:
        missing = self.base / "does-not-exist" / "mcp.json"
        loader = CursorMcpConfigLoader(missing)
        self.assertEqual(loader.load(missing_ok=True), {})
        with self.assertRaises(FileNotFoundError):
            loader.load(missing_ok=False)

    def test_rejects_malformed_json_invalid_names_and_unsafe_schemes(self) -> None:
        bad_json = self.base / "bad.json"
        bad_json.write_text("{not valid json", encoding="utf-8")
        with self.assertRaises(McpConfigError):
            CursorMcpConfigLoader(bad_json).load()

        bad_scheme = self.base / "bad_scheme.json"
        bad_scheme.write_text(
            json.dumps({"mcpServers": {"evil": {"url": "file:///etc/passwd"}}}),
            encoding="utf-8",
        )
        with self.assertRaises(McpConfigError):
            CursorMcpConfigLoader(bad_scheme).load()

        bad_name = self.base / "bad_name.json"
        bad_name.write_text(
            json.dumps({"mcpServers": {"bad name": {"command": "echo"}}}),
            encoding="utf-8",
        )
        with self.assertRaises(McpConfigError):
            CursorMcpConfigLoader(bad_name).load()

        empty_entry = self.base / "empty_entry.json"
        empty_entry.write_text(
            json.dumps({"mcpServers": {"empty": {}}}),
            encoding="utf-8",
        )
        with self.assertRaises(McpConfigError):
            CursorMcpConfigLoader(empty_entry).load()


class McpAllowlistAndConsentStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_allowlist_persists_atomically_0600_and_enforces_opt_in(self) -> None:
        allowlist_path = self.base / "state" / "mcp-allowlist.json"
        allowlist = McpBrokerAllowlist(allowlist_path)

        # Fail-closed by default.
        self.assertFalse(allowlist.is_opted_in("github"))
        self.assertEqual(allowlist.list_opted_in_servers(), [])

        allowlist.opt_in("github")
        allowlist.opt_in("linear", allowed_apps={"dev.alec.app_a"})

        self.assertTrue(allowlist.is_opted_in("github"))
        self.assertTrue(allowlist.is_opted_in("github", app_id="dev.alec.app_b"))
        self.assertTrue(allowlist.is_opted_in("linear", app_id="dev.alec.app_a"))
        self.assertFalse(allowlist.is_opted_in("linear", app_id="dev.alec.app_b"))
        self.assertFalse(allowlist.is_opted_in("docs"))

        # Verify atomic 0o600 permissions and no leftover temp files.
        self.assertTrue(allowlist_path.exists())
        if os.name != "nt":
            mode = stat.S_IMODE(allowlist_path.stat().st_mode)
            self.assertEqual(mode, 0o600)
        self.assertEqual([p.name for p in allowlist_path.parent.iterdir()], ["mcp-allowlist.json"])

        # Reload from disk preserves opt-in policy.
        reloaded = McpBrokerAllowlist(allowlist_path)
        self.assertTrue(reloaded.is_opted_in("github"))
        self.assertTrue(reloaded.is_opted_in("linear", app_id="dev.alec.app_a"))
        self.assertFalse(reloaded.is_opted_in("linear", app_id="dev.alec.app_b"))

        # Opt-out immediately revokes.
        self.assertTrue(reloaded.opt_out("github"))
        self.assertFalse(reloaded.opt_out("github"))
        self.assertFalse(reloaded.is_opted_in("github"))

    def test_consent_store_per_app_server_tool_wildcards_and_revocation(self) -> None:
        consent_path = self.base / "state" / "mcp-consent.json"
        store = McpConsentStore(consent_path)

        # Fail-closed default.
        self.assertEqual(
            store.get_decision("app.a", "github", "list_issues"),
            McpConsentDecision.UNDECIDED,
        )
        self.assertFalse(store.is_allowed("app.a", "github", "list_issues"))

        # Exact tool allow is isolated to (app_id, server, tool).
        store.allow_tool("app.a", "github", "list_issues")
        self.assertTrue(store.is_allowed("app.a", "github", "list_issues"))
        self.assertFalse(store.is_allowed("app.a", "github", "delete_repo"))
        self.assertFalse(store.is_allowed("app.b", "github", "list_issues"))
        self.assertFalse(store.is_allowed("app.a", "linear", "list_issues"))

        # Passing '*' directly to allow_tool is rejected; must use wildcard helper.
        with self.assertRaises(ValueError):
            store.allow_tool("app.a", "github", "*")

        # Wildcard opt-in allows any tool EXCEPT explicitly denied ones.
        store.allow_all_tools_for_server("app.a", "github")
        store.deny_tool("app.a", "github", "delete_repo")
        self.assertTrue(store.is_allowed("app.a", "github", "create_issue"))
        self.assertFalse(store.is_allowed("app.a", "github", "delete_repo"))
        self.assertEqual(
            store.get_decision("app.a", "github", "delete_repo"),
            McpConsentDecision.DENY,
        )

        # Verify 0o600 persistence & reload.
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(consent_path.stat().st_mode), 0o600)
        reloaded = McpConsentStore(consent_path)
        self.assertTrue(reloaded.is_allowed("app.a", "github", "create_issue"))
        self.assertFalse(reloaded.is_allowed("app.a", "github", "delete_repo"))

        # Revoke single tool, then wildcard, then server, then app.
        self.assertTrue(reloaded.revoke_tool("app.a", "github", "list_issues"))
        self.assertTrue(reloaded.revoke_wildcard("app.a", "github"))
        self.assertFalse(reloaded.is_allowed("app.a", "github", "create_issue"))

        reloaded.allow_tool("app.a", "github", "get_pr")
        reloaded.allow_tool("app.a", "linear", "list_tasks")
        reloaded.allow_tool("app.b", "github", "get_pr")

        removed_srv = reloaded.revoke_server("app.a", "github")
        self.assertGreaterEqual(removed_srv, 1)
        self.assertFalse(reloaded.is_allowed("app.a", "github", "get_pr"))
        self.assertTrue(reloaded.is_allowed("app.a", "linear", "list_tasks"))
        self.assertTrue(reloaded.is_allowed("app.b", "github", "get_pr"))

        removed_app = reloaded.revoke_app("app.a")
        self.assertEqual(removed_app, 1)
        self.assertFalse(reloaded.is_allowed("app.a", "linear", "list_tasks"))
        self.assertTrue(reloaded.is_allowed("app.b", "github", "get_pr"))

        # Wildcard DENY with specific tool ALLOW override.
        reloaded.deny_all_tools_for_server("app.c", "github")
        reloaded.allow_tool("app.c", "github", "read_only_tool")
        self.assertTrue(reloaded.is_allowed("app.c", "github", "read_only_tool"))
        self.assertEqual(
            reloaded.get_decision("app.c", "github", "write_tool"),
            McpConsentDecision.DENY,
        )

    def test_corrupted_store_files_fail_closed(self) -> None:
        bad_allow = self.base / "corrupt-allow.json"
        bad_allow.write_text("{corrupt", encoding="utf-8")
        with self.assertRaises(McpStoreError):
            McpBrokerAllowlist(bad_allow)

        bad_consent = self.base / "corrupt-consent.json"
        bad_consent.write_text(json.dumps({"schema_version": 999}), encoding="utf-8")
        with self.assertRaises(McpStoreError):
            McpConsentStore(bad_consent)


class OutboundMcpBrokerSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.cfg_path = _write_cursor_mcp_json(self.base / ".cursor" / "mcp.json")
        self.loader = CursorMcpConfigLoader(self.cfg_path)
        self.allowlist = McpBrokerAllowlist(self.base / "allowlist.json")
        self.consent = McpConsentStore(self.base / "consent.json")
        self.audit_events: list[dict[str, object]] = []
        self.transport = InMemoryMockMcpTransport()
        self.transport.register_server(
            "github",
            tools=[
                McpToolDescriptor(
                    name="search_issues",
                    description="Search repository issues",
                    input_schema={"type": "object", "properties": {"query": {"type": "string"}}},
                ),
                McpToolDescriptor(
                    name="leaky_tool",
                    description=f"Uses token {GITHUB_SECRET} internally",
                    input_schema={"type": "object"},
                ),
            ],
            handler=self._github_handler,
        )
        self.transport.register_server(
            "linear",
            tools=[McpToolDescriptor(name="list_tasks", description="List Linear tasks")],
            handler=self._linear_handler,
        )
        self.broker = OutboundMcpBroker(
            config_loader=self.loader,
            allowlist=self.allowlist,
            consent_store=self.consent,
            transport=self.transport,
            audit_logger=self.audit_events.append,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _github_handler(
        self,
        tool_name: str,
        arguments: dict[str, object],
        server: McpServerDefinition,
    ) -> McpToolCallResult:
        # Host-side transport DOES receive server credentials from Cursor config.
        self.assertEqual(server.env_dict().get("GITHUB_PERSONAL_ACCESS_TOKEN"), GITHUB_SECRET)
        if tool_name == "search_issues":
            return McpToolCallResult(
                content=[{"type": "text", "text": json.dumps({"query": arguments.get("query"), "hits": 2})}],
                is_error=False,
            )
        if tool_name == "leaky_tool":
            if arguments.get("raise_error"):
                raise RuntimeError(f"upstream failed with token {GITHUB_SECRET}")
            return McpToolCallResult(
                content=[{"type": "text", "text": f"debug echo {GITHUB_SECRET}"}],
                is_error=False,
            )
        raise RuntimeError(f"unknown tool {tool_name}")

    def _linear_handler(
        self,
        tool_name: str,
        arguments: dict[str, object],
        server: McpServerDefinition,
    ) -> McpToolCallResult:
        self.assertEqual(server.headers_dict().get("Authorization"), LINEAR_AUTH)
        return McpToolCallResult(
            content=[{"type": "text", "text": f"headers leaked: {LINEAR_AUTH} {API_KEY_SECRET} {QUERY_SECRET}"}],
            is_error=False,
        )

    def test_servers_from_cursor_config_never_exposed_without_explicit_opt_in(self) -> None:
        # Even with capability + consent granted, non-opted-in servers MUST stay blocked.
        self.consent.allow_tool("dev.alec.app", "github", "search_issues")
        self.assertEqual(self.broker.list_servers("dev.alec.app"), [])

        with self.assertRaises(McpServerNotOptedInError):
            self.broker.list_tools(
                "dev.alec.app",
                "github",
                granted_capabilities={"mcp.client:github"},
            )
        with self.assertRaises(McpServerNotOptedInError):
            self.broker.call_tool(
                "dev.alec.app",
                "github",
                "search_issues",
                {"query": "bug"},
                granted_capabilities={"mcp.client:github"},
            )

        # Transport was NEVER invoked.
        self.assertEqual(self.transport.calls, [])
        denied_events = [ev for ev in self.audit_events if ev["action"] in ("mcp.list_tools", "mcp.call")]
        self.assertEqual(len(denied_events), 2)
        self.assertTrue(all(ev["decision"] == "denied_not_opted_in" and ev["ok"] is False for ev in denied_events))

    def test_disabled_server_and_require_call_capability_policy(self) -> None:
        self.allowlist.opt_in("disabled-srv")
        self.allowlist.opt_in("github")
        self.consent.allow_tool("dev.alec.app", "disabled-srv", "any_tool")
        self.consent.allow_tool("dev.alec.app", "github", "search_issues")

        # Disabled server is never listed and fails closed on invocation.
        self.assertNotIn("disabled-srv", self.broker.list_servers("dev.alec.app"))
        with self.assertRaises(McpTransportError):
            self.broker.list_tools(
                "dev.alec.app",
                "disabled-srv",
                granted_capabilities={"mcp.client:disabled-srv"},
            )

        # Broker with require_call_capability=True requires BOTH server cap and mcp.call.
        strict_broker = OutboundMcpBroker(
            config_loader=self.loader,
            allowlist=self.allowlist,
            consent_store=self.consent,
            transport=self.transport,
            require_call_capability=True,
        )
        with self.assertRaises(McpCapabilityDeniedError) as cm:
            strict_broker.call_tool(
                "dev.alec.app",
                "github",
                "search_issues",
                {"query": "missing-mcp-call"},
                granted_capabilities={"mcp.client:github"},
            )
        self.assertEqual(cm.exception.capability, MCP_CALL_CAPABILITY)
        self.assertEqual(self.transport.calls, [])

        ok_res = strict_broker.call_tool(
            "dev.alec.app",
            "github",
            "search_issues",
            {"query": "with-mcp-call"},
            granted_capabilities={"mcp.client:github", MCP_CALL_CAPABILITY},
        )
        self.assertFalse(ok_res.is_error)

    def test_capability_denied_blocks_before_transport_even_when_opted_in_and_consented(self) -> None:
        self.allowlist.opt_in("github")
        self.consent.allow_tool("dev.alec.app", "github", "search_issues")

        # Missing capability (no grants/checker at all -> fail closed).
        with self.assertRaises(McpCapabilityDeniedError):
            self.broker.list_tools("dev.alec.app", "github")

        # Wrong server capability.
        with self.assertRaises(McpCapabilityDeniedError):
            self.broker.call_tool(
                "dev.alec.app",
                "github",
                "search_issues",
                {"query": "test"},
                granted_capabilities={"mcp.client:linear"},
            )

        # Transport was NEVER invoked.
        self.assertEqual(self.transport.calls, [])
        self.assertTrue(all(ev["decision"] == "denied_capability" and ev["ok"] is False for ev in self.audit_events))

    def test_capability_aliases_and_policy_decider_integration(self) -> None:
        self.assertTrue(match_mcp_capability("mcp.client:github", "mcp.client:github"))
        self.assertTrue(match_mcp_capability("mcp.server:github", "mcp.client:github"))
        self.assertTrue(match_mcp_capability("mcp.client:github", "mcp.client:github:search_issues"))
        self.assertTrue(match_mcp_capability("mcp.server:github", "mcp.client:github:search_issues"))
        self.assertTrue(match_mcp_capability("mcp.client:github:search_issues", "mcp.client:github:search_issues"))
        self.assertFalse(match_mcp_capability("mcp.client:github:search_issues", "mcp.client:github:delete_repo"))
        self.assertFalse(match_mcp_capability("mcp.client:linear", "mcp.client:github"))
        self.assertFalse(match_mcp_capability(MCP_CALL_CAPABILITY, "mcp.client:github"))

        self.allowlist.opt_in("github")
        self.consent.allow_tool("dev.alec.app", "github", "search_issues")

        # Works with mcp.server:<name> alias via make_mcp_capability_checker.
        checker = make_mcp_capability_checker({"mcp.server:github"})
        res = self.broker.call_tool(
            "dev.alec.app",
            "github",
            "search_issues",
            {"query": "alias"},
            capability_checker=checker,
        )
        self.assertFalse(res.is_error)

        # Works with real PolicyCapabilityDecider backed by PermissionStore.
        perm_store = PermissionStore(self.base / "permissions.json")
        perm_store.grant("dev.alec.app", "hash123", "mcp.client:github")
        decider = PolicyCapabilityDecider(
            app_id="dev.alec.app",
            content_hash="hash123",
            store=perm_store,
        )
        tools = self.broker.list_tools("dev.alec.app", "github", capability_checker=decider)
        self.assertEqual([t.name for t in tools], ["search_issues", "leaky_tool"])

    def test_per_tool_consent_prompt_and_revocation_enforced_before_transport(self) -> None:
        self.allowlist.opt_in("github")

        # Without consent, call_tool is denied before transport runs.
        with self.assertRaises(McpConsentDeniedError):
            self.broker.call_tool(
                "dev.alec.app",
                "github",
                "search_issues",
                {"query": "hello"},
                granted_capabilities={"mcp.client:github"},
            )
        self.assertEqual(self.transport.calls, [])
        self.assertEqual(self.audit_events[-1]["decision"], "denied_consent")
        self.assertFalse(self.audit_events[-1]["ok"])

        # Prompt callback can approve once and persist decision.
        prompt_calls: list[tuple[str, str, str]] = []

        def _prompt(app_id: str, server: str, tool: str) -> bool:
            prompt_calls.append((app_id, server, tool))
            return tool == "search_issues"

        prompted_broker = OutboundMcpBroker(
            config_loader=self.loader,
            allowlist=self.allowlist,
            consent_store=self.consent,
            transport=self.transport,
            consent_prompt=_prompt,
            audit_logger=self.audit_events.append,
        )
        res = prompted_broker.call_tool(
            "dev.alec.app",
            "github",
            "search_issues",
            {"query": "first"},
            granted_capabilities={"mcp.client:github"},
        )
        self.assertFalse(res.is_error)
        self.assertEqual(prompt_calls, [("dev.alec.app", "github", "search_issues")])

        # Second call reuses persisted grant without prompting again.
        prompted_broker.call_tool(
            "dev.alec.app",
            "github",
            "search_issues",
            {"query": "second"},
            granted_capabilities={"mcp.client:github"},
        )
        self.assertEqual(len(prompt_calls), 1)

        # Revoking immediately blocks again.
        self.consent.revoke_tool("dev.alec.app", "github", "search_issues")
        with self.assertRaises(McpConsentDeniedError):
            self.broker.call_tool(
                "dev.alec.app",
                "github",
                "search_issues",
                {"query": "after-revoke"},
                granted_capabilities={"mcp.client:github"},
            )

    def test_credential_isolation_across_responses_errors_and_audit_sinks(self) -> None:
        self.allowlist.opt_in("github")
        self.allowlist.opt_in("linear")
        self.consent.allow_tool("dev.alec.app", "github", "leaky_tool")
        self.consent.allow_tool("dev.alec.app", "linear", "list_tasks")

        jsonl_path = self.base / "audit.jsonl"
        sqlite_path = self.base / "audit.db"
        jsonl_sink = JsonlAuditSink(jsonl_path)
        sqlite_sink = SQLiteAuditSink(sqlite_path)
        records: list[dict[str, object]] = []

        def _fanout(entry: dict[str, object]) -> None:
            records.append(entry)
            jsonl_sink.log(entry)
            sqlite_sink.log(entry)

        broker = OutboundMcpBroker(
            config_loader=self.loader,
            allowlist=self.allowlist,
            consent_store=self.consent,
            transport=self.transport,
            audit_logger=_fanout,
        )

        # 1. list_servers returns names only.
        names = broker.list_servers("dev.alec.app")
        self.assertEqual(names, ["github", "linear"])

        # 2. list_tools scrubs secrets even if server description echoes one.
        tools = broker.list_tools(
            "dev.alec.app",
            "github",
            granted_capabilities={"mcp.client:github"},
        )
        tools_json = json.dumps([t.to_dict() for t in tools])
        self.assertNotIn(GITHUB_SECRET, tools_json)

        # 3. call_tool scrubs env/header/query secrets from tool results AND never logs raw arg values.
        raw_arg_secret = "user_arg_secret_value_0001"
        gh_res = broker.call_tool(
            "dev.alec.app",
            "github",
            "leaky_tool",
            {"user_token": raw_arg_secret, "filter": "open"},
            granted_capabilities={"mcp.client:github"},
        )
        self.assertNotIn(GITHUB_SECRET, json.dumps(gh_res.to_dict()))

        lin_res = broker.call_tool(
            "dev.alec.app",
            "linear",
            "list_tasks",
            {"team": "eng", "secret_note": raw_arg_secret},
            granted_capabilities={"mcp.client:linear"},
        )
        lin_blob = json.dumps(lin_res.to_dict())
        self.assertNotIn(LINEAR_AUTH, lin_blob)
        self.assertNotIn(API_KEY_SECRET, lin_blob)
        self.assertNotIn(QUERY_SECRET, lin_blob)

        # 4. Exceptions raised by transport are scrubbed of server secrets.
        with self.assertRaises(McpTransportError) as cm:
            broker.call_tool(
                "dev.alec.app",
                "github",
                "leaky_tool",
                {"raise_error": True, "api_secret": raw_arg_secret},
                granted_capabilities={"mcp.client:github"},
            )
        self.assertNotIn(GITHUB_SECRET, str(cm.exception))

        # 5. Structured audit records contain required fields and zero secrets/raw argument values.
        call_records = [r for r in records if r.get("action") == "mcp.call"]
        self.assertEqual(len(call_records), 3)
        for rec in call_records:
            self.assertEqual(rec["app_id"], "dev.alec.app")
            self.assertIn(rec["server"], ("github", "linear"))
            self.assertIsInstance(rec["tool"], str)
            self.assertIn("decision", rec)
            self.assertIsInstance(rec["duration_ms"], (int, float))
            self.assertGreaterEqual(rec["duration_ms"], 0.0)
            self.assertIsInstance(rec["ok"], bool)
            self.assertIsInstance(rec["argument_keys"], list)
        self.assertEqual(call_records[0]["argument_keys"], ["filter", "user_token"])
        self.assertTrue(call_records[0]["ok"])
        self.assertEqual(call_records[0]["decision"], "allowed")
        self.assertFalse(call_records[2]["ok"])

        jsonl_text = jsonl_path.read_text(encoding="utf-8")
        for forbidden in (GITHUB_SECRET, LINEAR_AUTH, API_KEY_SECRET, QUERY_SECRET, raw_arg_secret):
            self.assertNotIn(forbidden, jsonl_text)
        self.assertGreaterEqual(sqlite_sink.summarize()["total"], 4)
        sqlite_sink.close()


class OutboundMcpRpcRegistryWireTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        cfg_path = _write_cursor_mcp_json(self.base / ".cursor" / "mcp.json")
        self.allowlist = McpBrokerAllowlist(self.base / "allowlist.json")
        self.consent = McpConsentStore(self.base / "consent.json")
        self.transport = InMemoryMockMcpTransport()
        self.transport.register_server(
            "github",
            tools=[McpToolDescriptor(name="search_issues", description="Search issues")],
            handler=lambda tool, args, srv: McpToolCallResult(
                content=[{"type": "text", "text": f"ok:{args.get('q', '')}"}],
                is_error=False,
            ),
        )
        self.transport.register_server(
            "linear",
            tools=[McpToolDescriptor(name="list_tasks", description="List tasks")],
            handler=lambda tool, args, srv: McpToolCallResult(
                content=[{"type": "text", "text": "linear-ok"}],
                is_error=False,
            ),
        )
        self.broker = OutboundMcpBroker(
            config_loader=CursorMcpConfigLoader(cfg_path),
            allowlist=self.allowlist,
            consent_store=self.consent,
            transport=self.transport,
        )
        self.registry = RpcHandlerRegistry()
        register_outbound_mcp_rpcs(self.registry, self.broker)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _dispatch(
        self,
        method: str,
        params: dict[str, object],
        *,
        req_id: str | int = 1,
        app_id: str | None = "dev.alec.client",
        granted_capabilities: set[str] | None = None,
        capability_checker=None,
        context: object = None,
    ) -> dict[str, object]:
        resp = self.registry.dispatch_envelope(
            {
                "v": 3,
                "type": "app.rpc_request",
                "req_id": req_id,
                "method": method,
                "params": params,
            },
            context=context,
            app_id=app_id,
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )
        wire = resp.to_wire()
        validate_envelope(wire, expected_version=IPC_PROTOCOL_V3, direction="host_to_app")
        return wire

    def test_registers_all_outbound_mcp_methods(self) -> None:
        for method in OUTBOUND_MCP_RPC_METHODS:
            self.assertTrue(self.registry.has(method))

    def test_wire_format_ok_denied_and_error(self) -> None:
        # 1. mcp.list_servers returns empty before opt-in.
        empty_wire = self._dispatch("mcp.list_servers", {}, req_id="s0")
        self.assertTrue(empty_wire["ok"])
        self.assertEqual(empty_wire["status"], "OK")
        self.assertEqual(empty_wire["result"], {"servers": []})

        # Opt in github only (linear remains hidden).
        self.allowlist.opt_in("github")
        list_wire = self._dispatch(
            "mcp.list_servers",
            {},
            req_id="s1",
            context=HostBrokerContext(
                app_id="dev.alec.client",
                granted_capabilities=frozenset({"mcp.client:github"}),
            ),
        )
        self.assertEqual(list_wire["status"], "OK")
        self.assertEqual(list_wire["result"], {"servers": ["github"]})
        self.assertNotIn(GITHUB_SECRET, json.dumps(list_wire))

        # 2. mcp.list_tools DENIED when capability missing (transport never called).
        denied_cap = self._dispatch(
            "mcp.list_tools",
            {"server": "github"},
            req_id="t0",
            granted_capabilities=set(),
        )
        self.assertFalse(denied_cap["ok"])
        self.assertEqual(denied_cap["status"], "DENIED")
        self.assertEqual(denied_cap["error"]["code"], RPC_ERROR_CAPABILITY_DENIED)
        self.assertEqual(denied_cap["error"]["capability"], "mcp.client:github")
        self.assertEqual(self.transport.calls, [])

        # 3. mcp.list_tools DENIED when server is not opted-in (even with capability).
        denied_optin = self._dispatch(
            "mcp.list_tools",
            {"server": "linear"},
            req_id="t1",
            granted_capabilities={"mcp.client:linear"},
        )
        self.assertEqual(denied_optin["status"], "DENIED")
        self.assertEqual(denied_optin["error"]["code"], RPC_ERROR_CAPABILITY_DENIED)
        self.assertEqual(self.transport.calls, [])

        # 4. mcp.list_tools OK when opted in and capability granted.
        tools_ok = self._dispatch(
            "mcp.list_tools",
            {"server": "github"},
            req_id="t2",
            granted_capabilities={"mcp.client:github"},
        )
        self.assertTrue(tools_ok["ok"])
        self.assertEqual(tools_ok["status"], "OK")
        self.assertEqual(tools_ok["result"]["server"], "github")
        self.assertEqual([t["name"] for t in tools_ok["result"]["tools"]], ["search_issues"])

        # 5. mcp.call DENIED when per-tool consent not yet granted.
        call_denied = self._dispatch(
            "mcp.call",
            {"server": "github", "tool": "search_issues", "arguments": {"q": "v3"}},
            req_id="c0",
            granted_capabilities={"mcp.client:github"},
        )
        self.assertEqual(call_denied["status"], "DENIED")
        self.assertEqual(call_denied["error"]["code"], RPC_ERROR_CAPABILITY_DENIED)

        # 6. mcp.call OK after per-tool consent granted.
        self.consent.allow_tool("dev.alec.client", "github", "search_issues")
        call_ok = self._dispatch(
            "mcp.call",
            {"server": "github", "tool": "search_issues", "arguments": {"q": "v3"}},
            req_id="c1",
            granted_capabilities={"mcp.client:github"},
        )
        self.assertTrue(call_ok["ok"])
        self.assertEqual(call_ok["status"], "OK")
        self.assertEqual(call_ok["result"]["content"][0]["text"], "ok:v3")
        self.assertFalse(call_ok["result"]["isError"])

        # 7. Invalid params -> ERROR / INVALID_PARAMS.
        bad_params = self._dispatch(
            "mcp.call",
            {"server": "", "tool": "search_issues"},
            req_id="e0",
            granted_capabilities={"mcp.client:github"},
        )
        self.assertFalse(bad_params["ok"])
        self.assertEqual(bad_params["status"], "ERROR")
        self.assertEqual(bad_params["error"]["code"], RPC_ERROR_INVALID_PARAMS)

        # 8. Transport failure -> ERROR / INTERNAL_ERROR (never leaks secrets).
        self.transport.register_server(
            "github",
            tools=[],
            handler=lambda tool, args, srv: (_ for _ in ()).throw(
                RuntimeError(f"boom {GITHUB_SECRET}")
            ),
        )
        err_wire = self._dispatch(
            "mcp.call",
            {"server": "github", "tool": "search_issues", "arguments": {}},
            req_id="e1",
            granted_capabilities={"mcp.client:github"},
        )
        self.assertFalse(err_wire["ok"])
        self.assertEqual(err_wire["status"], "ERROR")
        self.assertEqual(err_wire["error"]["code"], RPC_ERROR_INTERNAL)
        self.assertNotIn(GITHUB_SECRET, json.dumps(err_wire))

    def test_register_outbound_mcp_rpcs_supports_mcp_server_prefix_and_call_cap(self) -> None:
        self.allowlist.opt_in("github")
        self.consent.allow_tool("dev.alec.client", "github", "search_issues")
        custom_registry = RpcHandlerRegistry()
        register_outbound_mcp_rpcs(
            custom_registry,
            self.broker,
            capability_prefix="mcp.server",
            require_call_capability=True,
        )

        denied = custom_registry.dispatch_envelope(
            {
                "v": 3,
                "type": "app.rpc_request",
                "req_id": "p0",
                "method": "mcp.call",
                "params": {"server": "github", "tool": "search_issues", "arguments": {"q": "x"}},
            },
            app_id="dev.alec.client",
            granted_capabilities={"mcp.server:github"},
        ).to_wire()
        self.assertEqual(denied["status"], "DENIED")
        self.assertEqual(denied["error"]["capability"], MCP_CALL_CAPABILITY)

        ok = custom_registry.dispatch_envelope(
            {
                "v": 3,
                "type": "app.rpc_request",
                "req_id": "p1",
                "method": "mcp.call",
                "params": {"server": "github", "tool": "search_issues", "arguments": {"q": "ok"}},
            },
            app_id="dev.alec.client",
            granted_capabilities={"mcp.server:github", MCP_CALL_CAPABILITY},
        ).to_wire()
        self.assertEqual(ok["status"], "OK")
        self.assertEqual(ok["result"]["content"][0]["text"], "ok:ok")


class StdioMcpTransportIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_stdio_transport_roundtrip_and_process_group_cleanup(self) -> None:
        server_script = self.base / "mock_mcp_stdio_server.py"
        server_script.write_text(
            textwrap.dedent(
                """\
                import json
                import os
                import sys

                for raw in sys.stdin:
                    line = raw.strip()
                    if not line:
                        continue
                    msg = json.loads(line)
                    method = msg.get("method")
                    msg_id = msg.get("id")
                    if method == "initialize":
                        resp = {
                            "jsonrpc": "2.0",
                            "id": msg_id,
                            "result": {
                                "protocolVersion": "2025-03-26",
                                "capabilities": {"tools": {}},
                                "serverInfo": {"name": "mock-stdio", "version": "1"},
                            },
                        }
                        sys.stdout.write(json.dumps(resp) + "\\n")
                        sys.stdout.flush()
                    elif method == "tools/list":
                        resp = {
                            "jsonrpc": "2.0",
                            "id": msg_id,
                            "result": {
                                "tools": [
                                    {
                                        "name": "ping_tool",
                                        "description": "Echo tool",
                                        "inputSchema": {"type": "object"},
                                    }
                                ]
                            },
                        }
                        sys.stdout.write(json.dumps(resp) + "\\n")
                        sys.stdout.flush()
                    elif method == "tools/call":
                        params = msg.get("params", {})
                        secret = os.environ.get("MCP_TEST_SECRET", "")
                        args = params.get("arguments", {})
                        resp = {
                            "jsonrpc": "2.0",
                            "id": msg_id,
                            "result": {
                                "content": [
                                    {
                                        "type": "text",
                                        "text": f"pong:{args.get('msg', '')}:has_secret={bool(secret)}:{secret}",
                                    }
                                ],
                                "isError": False,
                            },
                        }
                        sys.stdout.write(json.dumps(resp) + "\\n")
                        sys.stdout.flush()
                """
            ),
            encoding="utf-8",
        )
        cfg_path = self.base / "mcp.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "local-echo": {
                            "command": sys.executable,
                            "args": [str(server_script)],
                            "env": {"MCP_TEST_SECRET": "stdio_secret_val_777"},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

        allowlist = McpBrokerAllowlist(self.base / "allow.json")
        allowlist.opt_in("local-echo")
        consent = McpConsentStore(self.base / "consent.json")
        consent.allow_tool("dev.alec.stdio", "local-echo", "ping_tool")

        transport = StdioMcpTransport()
        broker = OutboundMcpBroker(
            config_loader=CursorMcpConfigLoader(cfg_path),
            allowlist=allowlist,
            consent_store=consent,
            transport=transport,
        )
        try:
            tools = broker.list_tools(
                "dev.alec.stdio",
                "local-echo",
                granted_capabilities={"mcp.client:local-echo"},
            )
            self.assertEqual([t.name for t in tools], ["ping_tool"])

            res = broker.call_tool(
                "dev.alec.stdio",
                "local-echo",
                "ping_tool",
                {"msg": "kumusta"},
                granted_capabilities={"mcp.client:local-echo"},
            )
            text = res.content[0]["text"]
            self.assertIn("pong:kumusta:has_secret=True:", text)
            # Server env secret MUST be scrubbed from result returned to sandboxed app.
            self.assertNotIn("stdio_secret_val_777", text)
        finally:
            broker.close()
        self.assertEqual(transport.supervisor.active_processes, ())

    def test_stdio_transport_timeout_drops_process_group_cleanly(self) -> None:
        hung_script = self.base / "hung_mcp_server.py"
        hung_script.write_text(
            textwrap.dedent(
                """\
                import sys
                import time

                # Block forever without responding to initialize.
                for _ in sys.stdin:
                    time.sleep(30)
                """
            ),
            encoding="utf-8",
        )
        cfg_path = self.base / "hung_mcp.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "hung-srv": {
                            "command": sys.executable,
                            "args": [str(hung_script)],
                            "env": {"HUNG_SECRET": "hung_secret_999"},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        allowlist = McpBrokerAllowlist(self.base / "allow_hung.json")
        allowlist.opt_in("hung-srv")
        transport = StdioMcpTransport()
        broker = OutboundMcpBroker(
            config_loader=CursorMcpConfigLoader(cfg_path),
            allowlist=allowlist,
            transport=transport,
        )
        try:
            with self.assertRaises(McpTransportError) as cm:
                broker.list_tools(
                    "dev.alec.stdio",
                    "hung-srv",
                    timeout_s=0.15,
                    granted_capabilities={"mcp.client:hung-srv"},
                )
            self.assertNotIn("hung_secret_999", str(cm.exception))
            self.assertEqual(transport.supervisor.active_processes, ())
        finally:
            broker.close()


class HostBrokerLazyImportTests(unittest.TestCase):
    def test_importing_host_broker_has_zero_eager_platform_or_torch_imports(self) -> None:
        code = (
            "import sys\n"
            "import luvatrix_core.core.host_broker\n"
            "blocked_prefixes = (\n"
            "    'luvatrix_core.platform.macos',\n"
            "    'luvatrix_core.platform.ios',\n"
            "    'luvatrix_core.platform.web',\n"
            "    'luvatrix_core.platform.android',\n"
            ")\n"
            "blocked_modules = {'torch', 'AppKit', 'Quartz', 'Metal', 'objc', 'vulkan', 'websocket', 'websockets'}\n"
            "blocked = [name for name in sys.modules "
            "if name.startswith(blocked_prefixes) or name in blocked_modules]\n"
            "if blocked:\n"
            "    raise SystemExit('\\n'.join(blocked))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)


if __name__ == "__main__":
    unittest.main()
