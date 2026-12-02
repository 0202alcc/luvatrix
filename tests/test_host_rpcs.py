from __future__ import annotations

import base64
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from luvatrix_core.core.audit import JsonlAuditSink, SQLiteAuditSink
from luvatrix_core.core.host_rpcs import (
    FilesystemPathEscapeError,
    FilesystemSizeLimitError,
    HOST_RPC_METHODS,
    HostCapabilityDeniedError,
    HostHttpProxy,
    HostRpcContext,
    HttpTransportRequest,
    HttpTransportResponse,
    NetworkPolicyError,
    NetworkTransportError,
    ScopedFilesystemService,
    make_host_capability_checker,
    redact_headers_for_audit,
    register_host_rpcs,
    sanitize_url_for_audit,
)
from luvatrix_core.core.process_ipc import IPC_PROTOCOL_V3, validate_envelope
from luvatrix_core.core.rpc_registry import (
    RPC_ERROR_CAPABILITY_DENIED,
    RPC_ERROR_INVALID_PARAMS,
    RpcHandlerRegistry,
)


class ScopedFilesystemRpcTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.scope_dir = self.base / "workspace"
        self.scope_dir.mkdir()
        self.outside_dir = self.base / "outside"
        self.outside_dir.mkdir()
        self.outside_secret = self.outside_dir / "secret.txt"
        self.outside_secret.write_text("TOP_SECRET_DATA", encoding="utf-8")
        # Sibling directory with matching string prefix for prefix-confusion tests.
        self.prefix_sibling = self.base / "workspace_evil"
        self.prefix_sibling.mkdir()
        (self.prefix_sibling / "leak.txt").write_text("SIBLING_SECRET", encoding="utf-8")

        self.audit_events: list[dict[str, object]] = []
        self.registry = RpcHandlerRegistry()
        self.fs_service, self.http_proxy = register_host_rpcs(
            self.registry,
            audit_logger=self.audit_events.append,
            fs_max_read_bytes=1024,
            fs_max_write_bytes=1024,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _dispatch(
        self,
        method: str,
        params: dict[str, object],
        *,
        req_id: str | int = 1,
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
            app_id="dev.test.fsapp",
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )
        wire = resp.to_wire()
        validate_envelope(wire, expected_version=IPC_PROTOCOL_V3, direction="host_to_app")
        return wire

    def test_allowed_scoped_write_read_list_and_stat(self) -> None:
        scope = str(self.scope_dir)
        write_cap = f"fs.write:{scope}"
        read_cap = f"fs.read:{scope}"

        write_wire = self._dispatch(
            "fs.write_file",
            {"scope": scope, "path": "notes/hello.txt", "content": "kumusta world"},
            req_id="w1",
            granted_capabilities={write_cap},
        )
        self.assertTrue(write_wire["ok"])
        self.assertEqual(write_wire["status"], "OK")
        self.assertEqual(write_wire["result"]["bytes_written"], len(b"kumusta world"))
        self.assertEqual(write_wire["result"]["path"], "notes/hello.txt")

        # Atomic overwrite leaves no leftover temp files.
        overwrite_wire = self._dispatch(
            "fs.write_file",
            {"scope": scope, "path": "notes/hello.txt", "content": "updated content"},
            req_id="w2",
            granted_capabilities={write_cap},
        )
        self.assertEqual(overwrite_wire["status"], "OK")
        self.assertEqual(
            [p.name for p in (self.scope_dir / "notes").iterdir()],
            ["hello.txt"],
        )

        # Binary base64 write & read roundtrip.
        raw_bytes = b"\x00\x01\x02\xffbinary"
        bin_write = self._dispatch(
            "fs.write_file",
            {
                "scope": scope,
                "path": "bin/data.bin",
                "content": base64.b64encode(raw_bytes).decode("ascii"),
                "encoding": "base64",
            },
            req_id="w3",
            granted_capabilities={write_cap},
        )
        self.assertEqual(bin_write["status"], "OK")
        self.assertEqual(bin_write["result"]["bytes_written"], len(raw_bytes))

        read_wire = self._dispatch(
            "fs.read_file",
            {"scope": scope, "path": "notes/hello.txt"},
            req_id="r1",
            granted_capabilities={read_cap},
        )
        self.assertEqual(read_wire["status"], "OK")
        self.assertEqual(read_wire["result"]["content"], "updated content")
        self.assertEqual(read_wire["result"]["size"], len(b"updated content"))

        bin_read = self._dispatch(
            "fs.read_file",
            {"scope": scope, "path": "bin/data.bin", "encoding": "base64"},
            req_id="r2",
            granted_capabilities={read_cap},
        )
        self.assertEqual(bin_read["status"], "OK")
        self.assertEqual(base64.b64decode(bin_read["result"]["content"]), raw_bytes)

        list_root = self._dispatch(
            "fs.list_dir",
            {"scope": scope},
            req_id="l1",
            granted_capabilities={read_cap},
        )
        self.assertEqual(list_root["status"], "OK")
        names = [entry["name"] for entry in list_root["result"]["entries"]]
        self.assertEqual(names, ["bin", "notes"])
        self.assertTrue(all(entry["type"] == "dir" for entry in list_root["result"]["entries"]))

        list_sub = self._dispatch(
            "fs.list_dir",
            {"scope": scope, "path": "notes"},
            req_id="l2",
            granted_capabilities={read_cap},
        )
        self.assertEqual(list_sub["status"], "OK")
        self.assertEqual(len(list_sub["result"]["entries"]), 1)
        self.assertEqual(list_sub["result"]["entries"][0]["name"], "hello.txt")
        self.assertEqual(list_sub["result"]["entries"][0]["type"], "file")

        stat_file = self._dispatch(
            "fs.stat",
            {"scope": scope, "path": "notes/hello.txt"},
            req_id="s1",
            granted_capabilities={read_cap},
        )
        self.assertEqual(stat_file["status"], "OK")
        self.assertTrue(stat_file["result"]["exists"])
        self.assertEqual(stat_file["result"]["type"], "file")
        self.assertEqual(stat_file["result"]["size"], len(b"updated content"))

        stat_missing = self._dispatch(
            "fs.stat",
            {"scope": scope, "path": "notes/missing.txt"},
            req_id="s2",
            granted_capabilities={read_cap},
        )
        self.assertEqual(stat_missing["status"], "OK")
        self.assertFalse(stat_missing["result"]["exists"])

        # Audit entries were emitted and never leak file contents.
        self.assertGreaterEqual(len(self.audit_events), 8)
        serialized_audit = json.dumps(self.audit_events)
        self.assertNotIn("kumusta world", serialized_audit)
        self.assertNotIn("updated content", serialized_audit)

    def test_denied_fs_write_when_only_fs_read_granted_and_fail_closed(self) -> None:
        scope = str(self.scope_dir)
        read_cap = f"fs.read:{scope}"
        write_cap = f"fs.write:{scope}"

        denied_write = self._dispatch(
            "fs.write_file",
            {"scope": scope, "path": "blocked.txt", "content": "nope"},
            req_id=10,
            granted_capabilities={read_cap},
        )
        self.assertFalse(denied_write["ok"])
        self.assertEqual(denied_write["status"], "DENIED")
        self.assertEqual(denied_write["error"]["code"], RPC_ERROR_CAPABILITY_DENIED)
        self.assertEqual(denied_write["error"]["capability"], write_cap)
        self.assertFalse((self.scope_dir / "blocked.txt").exists())

        # Writing granted does not imply reading.
        denied_read = self._dispatch(
            "fs.read_file",
            {"scope": scope, "path": "blocked.txt"},
            req_id=11,
            granted_capabilities={write_cap},
        )
        self.assertEqual(denied_read["status"], "DENIED")
        self.assertEqual(denied_read["error"]["capability"], read_cap)

        # Fail closed when neither granted_capabilities nor capability_checker is supplied.
        fail_closed = self._dispatch(
            "fs.list_dir",
            {"scope": scope},
            req_id=12,
        )
        self.assertEqual(fail_closed["status"], "DENIED")
        self.assertEqual(fail_closed["error"]["code"], RPC_ERROR_CAPABILITY_DENIED)

    def test_dotdot_traversal_nul_byte_and_absolute_escape_rejected(self) -> None:
        scope = str(self.scope_dir)
        caps = {f"fs.read:{scope}", f"fs.write:{scope}"}

        bad_paths = [
            "../outside/secret.txt",
            "sub/../../outside/secret.txt",
            "..",
            "../workspace_evil/leak.txt",
            str(self.outside_secret),
            str(self.prefix_sibling / "leak.txt"),
            "notes\x00.txt",
            "sub\\file.txt",
        ]
        for idx, bad_path in enumerate(bad_paths):
            with self.subTest(path=bad_path):
                read_res = self._dispatch(
                    "fs.read_file",
                    {"scope": scope, "path": bad_path},
                    req_id=f"tr-r-{idx}",
                    granted_capabilities=caps,
                )
                self.assertFalse(read_res["ok"])
                self.assertEqual(read_res["status"], "ERROR")
                self.assertEqual(read_res["error"]["code"], RPC_ERROR_INVALID_PARAMS)

                write_res = self._dispatch(
                    "fs.write_file",
                    {"scope": scope, "path": bad_path, "content": "pwn"},
                    req_id=f"tr-w-{idx}",
                    granted_capabilities=caps,
                )
                self.assertEqual(write_res["status"], "ERROR")
                self.assertEqual(write_res["error"]["code"], RPC_ERROR_INVALID_PARAMS)

        # NUL byte in scope itself must also be rejected.
        bad_scope = self._dispatch(
            "fs.read_file",
            {"scope": f"{scope}\x00evil", "path": "a.txt"},
            req_id="bad-scope",
            granted_capabilities=caps,
        )
        self.assertEqual(bad_scope["status"], "ERROR")
        self.assertEqual(bad_scope["error"]["code"], RPC_ERROR_INVALID_PARAMS)

    def test_symlink_escape_rejected_for_file_dir_dangling_and_sibling_prefix(self) -> None:
        scope = str(self.scope_dir)
        caps = {f"fs.read:{scope}", f"fs.write:{scope}"}

        file_link = self.scope_dir / "escape_file.txt"
        file_link.symlink_to(self.outside_secret)

        dir_link = self.scope_dir / "escape_dir"
        dir_link.symlink_to(self.outside_dir)

        sibling_link = self.scope_dir / "sibling_link.txt"
        sibling_link.symlink_to(self.prefix_sibling / "leak.txt")

        dangling_outside = self.scope_dir / "dangling_out.txt"
        dangling_outside.symlink_to(self.outside_dir / "created_outside.txt")

        for method, target in [
            ("fs.read_file", "escape_file.txt"),
            ("fs.read_file", "escape_dir/secret.txt"),
            ("fs.read_file", "sibling_link.txt"),
            ("fs.stat", "escape_file.txt"),
            ("fs.stat", "escape_dir/secret.txt"),
            ("fs.list_dir", "escape_dir"),
        ]:
            with self.subTest(method=method, target=target):
                res = self._dispatch(
                    method,
                    {"scope": scope, "path": target},
                    req_id=f"sym-{method}-{target}",
                    granted_capabilities=caps,
                )
                self.assertFalse(res["ok"])
                self.assertEqual(res["status"], "ERROR")
                self.assertEqual(res["error"]["code"], RPC_ERROR_INVALID_PARAMS)

        for target in ("escape_file.txt", "escape_dir/pwn.txt", "dangling_out.txt"):
            with self.subTest(write_target=target):
                res = self._dispatch(
                    "fs.write_file",
                    {"scope": scope, "path": target, "content": "evil"},
                    req_id=f"sym-w-{target}",
                    granted_capabilities=caps,
                )
                self.assertEqual(res["status"], "ERROR")
                self.assertEqual(res["error"]["code"], RPC_ERROR_INVALID_PARAMS)

        # Outside files were never modified or created.
        self.assertEqual(self.outside_secret.read_text(encoding="utf-8"), "TOP_SECRET_DATA")
        self.assertFalse((self.outside_dir / "pwn.txt").exists())
        self.assertFalse((self.outside_dir / "created_outside.txt").exists())

        # list_dir on scope root does not expose symlinks escaping scope.
        (self.scope_dir / "safe.txt").write_text("ok", encoding="utf-8")
        listed = self._dispatch(
            "fs.list_dir",
            {"scope": scope},
            req_id="sym-list",
            granted_capabilities=caps,
        )
        self.assertEqual(listed["status"], "OK")
        listed_names = [e["name"] for e in listed["result"]["entries"]]
        self.assertEqual(listed_names, ["safe.txt"])

        # Symlink loop inside scope is rejected cleanly.
        loop_link = self.scope_dir / "loop_link"
        loop_link.symlink_to(loop_link)
        loop_res = self._dispatch(
            "fs.read_file",
            {"scope": scope, "path": "loop_link"},
            req_id="sym-loop",
            granted_capabilities=caps,
        )
        self.assertEqual(loop_res["status"], "ERROR")
        self.assertEqual(loop_res["error"]["code"], RPC_ERROR_INVALID_PARAMS)

    def test_fs_size_limits_and_direct_service_enforcement(self) -> None:
        scope = str(self.scope_dir)
        caps = {f"fs.read:{scope}", f"fs.write:{scope}"}

        oversized_write = self._dispatch(
            "fs.write_file",
            {"scope": scope, "path": "big.txt", "content": "x" * 2048},
            req_id="sz-w",
            granted_capabilities=caps,
        )
        self.assertEqual(oversized_write["status"], "ERROR")
        self.assertEqual(oversized_write["error"]["code"], RPC_ERROR_INVALID_PARAMS)
        self.assertFalse((self.scope_dir / "big.txt").exists())

        (self.scope_dir / "too_big.txt").write_bytes(b"a" * 2048)
        oversized_read = self._dispatch(
            "fs.read_file",
            {"scope": scope, "path": "too_big.txt"},
            req_id="sz-r",
            granted_capabilities=caps,
        )
        self.assertEqual(oversized_read["status"], "ERROR")
        self.assertEqual(oversized_read["error"]["code"], RPC_ERROR_INVALID_PARAMS)

        # Direct service calls also enforce capability + size + path escape.
        with self.assertRaises(HostCapabilityDeniedError):
            self.fs_service.read_file(scope, "too_big.txt")
        with self.assertRaises(FilesystemSizeLimitError):
            self.fs_service.read_file(scope, "too_big.txt", granted_capabilities=caps)
        with self.assertRaises(FilesystemPathEscapeError):
            self.fs_service.read_file(scope, "../outside/secret.txt", granted_capabilities=caps)

    def test_parent_scope_and_host_fs_full_capability_checker(self) -> None:
        child = self.scope_dir / "nested"
        child.mkdir()
        (child / "item.txt").write_text("nested-ok", encoding="utf-8")

        parent_checker = make_host_capability_checker({f"fs.read:{self.scope_dir}"})
        ok_nested = self._dispatch(
            "fs.read_file",
            {"scope": str(child), "path": "item.txt"},
            req_id="p-ok",
            capability_checker=parent_checker,
        )
        self.assertEqual(ok_nested["status"], "OK")
        self.assertEqual(ok_nested["result"]["content"], "nested-ok")

        # Sibling prefix must NOT match parent scope.
        denied_sibling = self._dispatch(
            "fs.read_file",
            {"scope": str(self.prefix_sibling), "path": "leak.txt"},
            req_id="p-deny",
            capability_checker=parent_checker,
        )
        self.assertEqual(denied_sibling["status"], "DENIED")

        full_checker = make_host_capability_checker({"host.fs.full"})
        ok_full = self._dispatch(
            "fs.write_file",
            {"scope": str(child), "path": "written.txt", "content": "full-ok"},
            req_id="full-ok",
            capability_checker=full_checker,
        )
        self.assertEqual(ok_full["status"], "OK")


class HostHttpProxyRpcTests(unittest.TestCase):
    def setUp(self) -> None:
        self.audit_events: list[dict[str, object]] = []
        self.transport_calls: list[HttpTransportRequest] = []
        self.responses_by_url: dict[str, HttpTransportResponse] = {}

        def _fake_transport(req: HttpTransportRequest) -> HttpTransportResponse:
            self.transport_calls.append(req)
            resp = self.responses_by_url.get(req.url)
            if resp is None:
                return HttpTransportResponse(
                    status_code=404,
                    headers={"Content-Type": "text/plain"},
                    body=b"not found",
                    url=req.url,
                )
            return resp

        self.registry = RpcHandlerRegistry()
        self.fs_service, self.http_proxy = register_host_rpcs(
            self.registry,
            audit_logger=self.audit_events.append,
            transport=_fake_transport,
            http_timeout_s=5.0,
            http_max_response_bytes=1024,
            http_max_redirects=3,
        )

    def _dispatch(
        self,
        method: str,
        params: dict[str, object],
        *,
        req_id: str | int = 1,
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
            app_id="dev.test.netapp",
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )
        wire = resp.to_wire()
        validate_envelope(wire, expected_version=IPC_PROTOCOL_V3, direction="host_to_app")
        return wire

    def test_allowed_network_host_via_both_rpc_aliases(self) -> None:
        self.responses_by_url["https://api.example.com/v1/status"] = HttpTransportResponse(
            status_code=200,
            headers={"Content-Type": "application/json"},
            body=b'{"healthy":true}',
            url="https://api.example.com/v1/status",
        )

        for idx, rpc_method in enumerate(("net.http_request", "network.fetch")):
            wire = self._dispatch(
                rpc_method,
                {"url": "https://API.Example.com/v1/status", "method": "GET"},
                req_id=f"ok-{idx}",
                granted_capabilities={"network.hosts:api.example.com"},
            )
            self.assertTrue(wire["ok"])
            self.assertEqual(wire["status"], "OK")
            self.assertEqual(wire["result"]["status_code"], 200)
            self.assertEqual(wire["result"]["body"], '{"healthy":true}')
            self.assertEqual(wire["result"]["redirect_count"], 0)

        self.assertEqual(len(self.transport_calls), 2)

    def test_denied_unapproved_domain_never_invokes_transport(self) -> None:
        wire = self._dispatch(
            "net.http_request",
            {"url": "https://evil.example.org/exfil"},
            req_id="deny-1",
            granted_capabilities={"network.hosts:api.example.com"},
        )
        self.assertFalse(wire["ok"])
        self.assertEqual(wire["status"], "DENIED")
        self.assertEqual(wire["error"]["code"], RPC_ERROR_CAPABILITY_DENIED)
        self.assertEqual(wire["error"]["capability"], "network.hosts:evil.example.org")
        self.assertEqual(self.transport_calls, [])

        # Fail closed when no capabilities provided at all.
        fail_closed = self._dispatch(
            "network.fetch",
            {"url": "https://api.example.com/v1/status"},
            req_id="deny-2",
        )
        self.assertEqual(fail_closed["status"], "DENIED")
        self.assertEqual(self.transport_calls, [])

    def test_wildcard_subdomain_and_network_any_and_port_matching(self) -> None:
        self.responses_by_url["https://sub.api.example.com/data"] = HttpTransportResponse(
            status_code=200,
            headers={},
            body=b"sub-ok",
            url="https://sub.api.example.com/data",
        )
        self.responses_by_url["https://api.example.com:8443/custom"] = HttpTransportResponse(
            status_code=200,
            headers={},
            body=b"port-ok",
            url="https://api.example.com:8443/custom",
        )
        self.responses_by_url["https://anywhere.other.net/ping"] = HttpTransportResponse(
            status_code=200,
            headers={},
            body=b"any-ok",
            url="https://anywhere.other.net/ping",
        )

        wildcard_checker = make_host_capability_checker({"network.hosts:*.example.com"})
        ok_sub = self._dispatch(
            "net.http_request",
            {"url": "https://sub.api.example.com/data"},
            req_id="wc-1",
            capability_checker=wildcard_checker,
        )
        self.assertEqual(ok_sub["status"], "OK")
        self.assertEqual(ok_sub["result"]["body"], "sub-ok")

        # Apex domain and suffix-trick domain must NOT match *.example.com.
        for bad_url in ("https://example.com/", "https://evil-example.com/"):
            denied = self._dispatch(
                "net.http_request",
                {"url": bad_url},
                req_id=f"wc-bad-{bad_url}",
                capability_checker=wildcard_checker,
            )
            self.assertEqual(denied["status"], "DENIED")

        # Non-default port requires explicit port grant.
        denied_port = self._dispatch(
            "net.http_request",
            {"url": "https://api.example.com:8443/custom"},
            req_id="port-deny",
            granted_capabilities={"network.hosts:api.example.com"},
        )
        self.assertEqual(denied_port["status"], "DENIED")
        self.assertEqual(denied_port["error"]["capability"], "network.hosts:api.example.com:8443")

        ok_port = self._dispatch(
            "net.http_request",
            {"url": "https://api.example.com:8443/custom"},
            req_id="port-ok",
            granted_capabilities={"network.hosts:api.example.com:8443"},
        )
        self.assertEqual(ok_port["status"], "OK")
        self.assertEqual(ok_port["result"]["body"], "port-ok")

        # network.any authorizes arbitrary valid http/https hosts.
        any_checker = make_host_capability_checker({"network.any"})
        ok_any = self._dispatch(
            "net.http_request",
            {"url": "https://anywhere.other.net/ping"},
            req_id="any-1",
            capability_checker=any_checker,
        )
        self.assertEqual(ok_any["status"], "OK")
        self.assertEqual(ok_any["result"]["body"], "any-ok")

    def test_redirect_to_unapproved_host_ssrf_rejected_before_second_hop(self) -> None:
        self.responses_by_url["https://api.example.com/redir"] = HttpTransportResponse(
            status_code=302,
            headers={"Location": "http://169.254.169.254/latest/meta-data/"},
            body=b"",
            url="https://api.example.com/redir",
        )
        self.responses_by_url["http://169.254.169.254/latest/meta-data/"] = HttpTransportResponse(
            status_code=200,
            headers={},
            body=b"IMDS_CREDS",
            url="http://169.254.169.254/latest/meta-data/",
        )

        wire = self._dispatch(
            "net.http_request",
            {"url": "https://api.example.com/redir"},
            req_id="ssrf-1",
            granted_capabilities={"network.hosts:api.example.com"},
        )
        self.assertFalse(wire["ok"])
        self.assertEqual(wire["status"], "DENIED")
        self.assertEqual(wire["error"]["code"], RPC_ERROR_CAPABILITY_DENIED)
        self.assertEqual(wire["error"]["capability"], "network.hosts:169.254.169.254")
        # Transport was called ONLY for the first approved host, never for the SSRF target!
        self.assertEqual(len(self.transport_calls), 1)
        self.assertEqual(self.transport_calls[0].url, "https://api.example.com/redir")

        # Protocol-relative redirect to unapproved host is also denied.
        self.responses_by_url["https://api.example.com/proto-rel"] = HttpTransportResponse(
            status_code=302,
            headers={"Location": "//evil.example.org/steal"},
            body=b"",
            url="https://api.example.com/proto-rel",
        )
        proto_rel = self._dispatch(
            "net.http_request",
            {"url": "https://api.example.com/proto-rel"},
            req_id="ssrf-proto-rel",
            granted_capabilities={"network.hosts:api.example.com"},
        )
        self.assertEqual(proto_rel["status"], "DENIED")
        self.assertEqual(proto_rel["error"]["capability"], "network.hosts:evil.example.org")

        # follow_redirects=False returns 302 directly without calling transport again.
        no_follow = self._dispatch(
            "net.http_request",
            {"url": "https://api.example.com/proto-rel", "follow_redirects": False},
            req_id="no-follow",
            granted_capabilities={"network.hosts:api.example.com"},
        )
        self.assertEqual(no_follow["status"], "OK")
        self.assertEqual(no_follow["result"]["status_code"], 302)
        self.assertEqual(no_follow["result"]["redirect_count"], 0)

    def test_redirect_to_forbidden_scheme_rejected(self) -> None:
        self.responses_by_url["https://api.example.com/bad-redir"] = HttpTransportResponse(
            status_code=302,
            headers={"Location": "file:///etc/passwd"},
            body=b"",
            url="https://api.example.com/bad-redir",
        )

        wire = self._dispatch(
            "net.http_request",
            {"url": "https://api.example.com/bad-redir"},
            req_id="ssrf-scheme",
            granted_capabilities={"network.hosts:api.example.com"},
        )
        self.assertEqual(wire["status"], "ERROR")
        self.assertEqual(wire["error"]["code"], RPC_ERROR_INVALID_PARAMS)
        self.assertEqual(len(self.transport_calls), 1)

    def test_approved_cross_host_redirect_strips_sensitive_headers_and_limits_hops(self) -> None:
        self.responses_by_url["https://api.example.com/download"] = HttpTransportResponse(
            status_code=302,
            headers={"Location": "https://cdn.example.com/file.txt"},
            body=b"",
            url="https://api.example.com/download",
        )
        self.responses_by_url["https://cdn.example.com/file.txt"] = HttpTransportResponse(
            status_code=200,
            headers={"Content-Type": "text/plain"},
            body=b"downloaded",
            url="https://cdn.example.com/file.txt",
        )

        grants = {"network.hosts:api.example.com", "network.hosts:cdn.example.com"}
        ctx = HostRpcContext(app_id="dev.test.netapp", granted_capabilities=frozenset(grants))
        wire = self._dispatch(
            "net.http_request",
            {
                "url": "https://api.example.com/download",
                "headers": {
                    "Authorization": "Bearer secret-token",
                    "Cookie": "sid=abc",
                    "Accept": "text/plain",
                },
            },
            req_id="redir-ok",
            granted_capabilities=grants,
            context=ctx,
        )
        self.assertEqual(wire["status"], "OK")
        self.assertEqual(wire["result"]["body"], "downloaded")
        self.assertEqual(wire["result"]["redirect_count"], 1)
        self.assertEqual(len(self.transport_calls), 2)
        second_headers = {k.lower(): v for k, v in self.transport_calls[1].headers.items()}
        self.assertNotIn("authorization", second_headers)
        self.assertNotIn("cookie", second_headers)
        self.assertEqual(second_headers.get("accept"), "text/plain")

        # Redirect loop exceeding max_redirects is rejected.
        self.responses_by_url["https://api.example.com/loop"] = HttpTransportResponse(
            status_code=302,
            headers={"Location": "/loop"},
            body=b"",
            url="https://api.example.com/loop",
        )
        loop_wire = self._dispatch(
            "net.http_request",
            {"url": "https://api.example.com/loop"},
            req_id="redir-loop",
            granted_capabilities={"network.hosts:api.example.com"},
        )
        self.assertEqual(loop_wire["status"], "ERROR")
        self.assertEqual(loop_wire["error"]["code"], RPC_ERROR_INVALID_PARAMS)

    def test_forbidden_schemes_userinfo_header_injection_and_response_size_limit(self) -> None:
        any_checker = make_host_capability_checker({"network.any"})
        for idx, bad_url in enumerate(
            (
                "file:///etc/passwd",
                "gopher://127.0.0.1:6379/_INFO",
                "ftp://api.example.com/file",
                "javascript:alert(1)",
                "https://user:pass@api.example.com/secret",
                "https://*.example.com/wildcard-bypass",
                "https://api.example.com/\r\nX-Injected: 1",
            )
        ):
            with self.subTest(url=bad_url):
                wire = self._dispatch(
                    "net.http_request",
                    {"url": bad_url},
                    req_id=f"scheme-{idx}",
                    capability_checker=any_checker,
                )
                self.assertFalse(wire["ok"])
                self.assertEqual(wire["status"], "ERROR")
                self.assertEqual(wire["error"]["code"], RPC_ERROR_INVALID_PARAMS)
        self.assertEqual(self.transport_calls, [])

        # Header CRLF injection rejected.
        bad_header = self._dispatch(
            "net.http_request",
            {"url": "https://api.example.com/v1", "headers": {"X-Test": "ok\r\nEvil: 1"}},
            req_id="bad-hdr",
            granted_capabilities={"network.hosts:api.example.com"},
        )
        self.assertEqual(bad_header["status"], "ERROR")
        self.assertEqual(bad_header["error"]["code"], RPC_ERROR_INVALID_PARAMS)

        # Oversized response rejected.
        self.responses_by_url["https://api.example.com/huge"] = HttpTransportResponse(
            status_code=200,
            headers={},
            body=b"z" * 4096,
            url="https://api.example.com/huge",
        )
        huge_wire = self._dispatch(
            "net.http_request",
            {"url": "https://api.example.com/huge"},
            req_id="huge-1",
            granted_capabilities={"network.hosts:api.example.com"},
        )
        self.assertEqual(huge_wire["status"], "ERROR")
        self.assertEqual(huge_wire["error"]["code"], RPC_ERROR_INVALID_PARAMS)

        # Invalid timeout rejected.
        bad_timeout = self._dispatch(
            "net.http_request",
            {"url": "https://api.example.com/v1", "timeout_s": -1},
            req_id="bad-to",
            granted_capabilities={"network.hosts:api.example.com"},
        )
        self.assertEqual(bad_timeout["status"], "ERROR")
        self.assertEqual(bad_timeout["error"]["code"], RPC_ERROR_INVALID_PARAMS)

    def test_audit_logs_redact_sensitive_headers_and_query_secrets(self) -> None:
        self.responses_by_url["https://api.example.com/me?api_key=query-secret-999&page=1"] = HttpTransportResponse(
            status_code=200,
            headers={
                "Content-Type": "application/json",
                "Set-Cookie": "session_id=resp-cookie-secret; HttpOnly",
            },
            body=b'{"user":"alec"}',
            url="https://api.example.com/me?api_key=query-secret-999&page=1",
        )

        wire = self._dispatch(
            "net.http_request",
            {
                "url": "https://api.example.com/me?api_key=query-secret-999&page=1",
                "headers": {
                    "Authorization": "Bearer super-secret-jwt-123",
                    "Cookie": "auth_cookie=req-cookie-secret",
                    "X-API-Key": "sk-live-secret-456",
                    "Accept": "application/json",
                },
            },
            req_id="redact-1",
            granted_capabilities={"network.hosts:api.example.com"},
        )
        self.assertEqual(wire["status"], "OK")
        self.assertTrue(self.audit_events)

        serialized = json.dumps(self.audit_events)
        for secret in (
            "super-secret-jwt-123",
            "req-cookie-secret",
            "sk-live-secret-456",
            "resp-cookie-secret",
            "query-secret-999",
        ):
            self.assertNotIn(secret, serialized)

        last_event = self.audit_events[-1]
        self.assertEqual(last_event["request_headers"]["Authorization"], "[REDACTED]")
        self.assertEqual(last_event["request_headers"]["Cookie"], "[REDACTED]")
        self.assertEqual(last_event["request_headers"]["X-API-Key"], "[REDACTED]")
        self.assertEqual(last_event["request_headers"]["Accept"], "application/json")
        self.assertEqual(last_event["response_headers"]["Set-Cookie"], "[REDACTED]")
        self.assertIn("page=1", str(last_event["url"]))

        # Helper direct tests.
        redacted = redact_headers_for_audit({"Proxy-Authorization": "Basic abc", "User-Agent": "luvatrix"})
        self.assertEqual(redacted["Proxy-Authorization"], "[REDACTED]")
        self.assertEqual(redacted["User-Agent"], "luvatrix")
        self.assertNotIn("secretval", sanitize_url_for_audit("https://api.example.com/x?token=secretval&ok=1"))

    def test_audit_sink_compatibility_with_sqlite_and_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            jsonl_sink = JsonlAuditSink(Path(tmpdir) / "audit.jsonl")
            sqlite_sink = SQLiteAuditSink(Path(tmpdir) / "audit.sqlite3")
            try:
                proxy = HostHttpProxy(
                    transport=lambda req: HttpTransportResponse(200, {}, b"ok", req.url),
                    audit_logger=lambda entry: (jsonl_sink.log(entry), sqlite_sink.log(entry)),
                )
                proxy.request(
                    "https://api.example.com/ping",
                    app_id="dev.test.audit",
                    granted_capabilities={"network.hosts:api.example.com"},
                )
                self.assertEqual(jsonl_sink.summarize()["total"], 1)
                self.assertEqual(sqlite_sink.summarize()["total"], 1)
            finally:
                sqlite_sink.close()

    def test_direct_proxy_error_types(self) -> None:
        def _boom(req: HttpTransportRequest) -> HttpTransportResponse:
            raise NetworkTransportError("simulated timeout")

        proxy = HostHttpProxy(transport=_boom)
        with self.assertRaises(HostCapabilityDeniedError):
            proxy.request("https://api.example.com/ping")
        with self.assertRaises(NetworkPolicyError):
            proxy.request("file:///etc/passwd", granted_capabilities={"network.any"})
        with self.assertRaises(NetworkTransportError):
            proxy.request("https://api.example.com/ping", granted_capabilities={"network.hosts:api.example.com"})


class HostRpcRegistrationAndIsolationTests(unittest.TestCase):
    def test_register_host_rpcs_registers_all_expected_methods_with_resolvers(self) -> None:
        registry = RpcHandlerRegistry()
        register_host_rpcs(registry)
        self.assertEqual(set(registry.method_names()), set(HOST_RPC_METHODS))
        for method in HOST_RPC_METHODS:
            spec = registry.get(method)
            self.assertIsNotNone(spec)
            assert spec is not None
            self.assertIsNotNone(spec.capability_resolver)

    def test_importing_host_rpcs_is_stdlib_only_and_torch_free(self) -> None:
        code = (
            "import sys\n"
            "import luvatrix_core.core.host_rpcs\n"
            "blocked_prefixes = (\n"
            "    'luvatrix_core.platform.macos',\n"
            "    'luvatrix_core.platform.ios',\n"
            "    'luvatrix_core.platform.web',\n"
            "    'luvatrix_core.platform.android',\n"
            ")\n"
            "blocked_modules = {'torch', 'numpy', 'AppKit', 'Quartz', 'Metal', 'objc', 'vulkan', 'requests', 'httpx'}\n"
            "blocked = [name for name in sys.modules "
            "if name.startswith(blocked_prefixes) or name in blocked_modules]\n"
            "if blocked:\n"
            "    raise SystemExit('\\n'.join(blocked))\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)


if __name__ == "__main__":
    unittest.main()
