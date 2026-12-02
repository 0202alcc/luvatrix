from __future__ import annotations

import base64
import os
from pathlib import Path
import pytest

from luvatrix_core.core.app_storage import (
    STORAGE_CAPABILITY,
    AppScopedStorage,
    AppStorageService,
    InvalidAppIdError,
    StoragePathEscapeError,
    StoragePermissionDeniedError,
    StorageResult,
    default_storage_base_dir,
    sanitize_app_id,
)
from luvatrix_core.core.audit import JsonlAuditSink, SQLiteAuditSink


def _allow_storage(_app_id: str, capability: str) -> bool:
    return capability == STORAGE_CAPABILITY


def _deny_all(_app_id: str, _capability: str) -> bool:
    return False


class TestDefaultStorageBaseDir:
    def test_macos_default_directory(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        resolved = default_storage_base_dir(platform_name="darwin", env={}, home=home)
        assert resolved == home / "Library" / "Application Support" / "Luvatrix" / "apps"

    def test_linux_respects_absolute_xdg_data_home(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        xdg = tmp_path / "xdg_data"
        resolved = default_storage_base_dir(
            platform_name="linux",
            env={"XDG_DATA_HOME": str(xdg)},
            home=home,
        )
        assert resolved == xdg / "luvatrix" / "apps"

    def test_linux_ignores_relative_xdg_and_falls_back_to_local_share(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        resolved = default_storage_base_dir(
            platform_name="linux",
            env={"XDG_DATA_HOME": "relative/path"},
            home=home,
        )
        assert resolved == home / ".local" / "share" / "luvatrix" / "apps"

    def test_windows_uses_localappdata_then_appdata_then_home(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        local_app = str(tmp_path / "LocalAppData")
        roaming_app = str(tmp_path / "RoamingAppData")

        assert default_storage_base_dir(
            platform_name="win32",
            env={"LOCALAPPDATA": local_app, "APPDATA": roaming_app},
            home=home,
        ) == Path(local_app) / "Luvatrix" / "apps"
        assert default_storage_base_dir(
            platform_name="win32",
            env={"APPDATA": roaming_app},
            home=home,
        ) == Path(roaming_app) / "Luvatrix" / "apps"
        assert default_storage_base_dir(
            platform_name="win32",
            env={},
            home=home,
        ) == home / "AppData" / "Local" / "Luvatrix" / "apps"


class TestAppIdSanitizationAndIsolation:
    @pytest.mark.parametrize(
        "valid_id",
        [
            "examples.spotify_light",
            "dev.alec.json-inspector",
            "x",
            "luvatrix_three_d_cube",
            "App123.v2-beta_1",
        ],
    )
    def test_valid_app_ids_accepted(self, valid_id: str) -> None:
        assert sanitize_app_id(valid_id) == valid_id

    @pytest.mark.parametrize(
        "invalid_id",
        [
            "",
            "   ",
            " dev.app",
            "dev.app ",
            ".hidden",
            "trailing.",
            "-leading",
            "trailing-",
            "..",
            ".",
            "a..b",
            "../escape",
            "a/b",
            "a\\b",
            "app\x00id",
            "app\nid",
            "app;rm -rf /",
            "app$HOME",
            "CON",
            "nul",
            "COM1",
            "a" * 129,
        ],
    )
    def test_invalid_app_ids_rejected(self, invalid_id: str) -> None:
        with pytest.raises(InvalidAppIdError):
            sanitize_app_id(invalid_id)

    def test_case_distinct_app_ids_get_isolated_roots(self, tmp_path: Path) -> None:
        service = AppStorageService(base_dir=tmp_path, capability_gate=_allow_storage)
        try:
            root_upper = service.app_root("com.example.App")
            root_lower = service.app_root("com.example.app")
            assert root_upper != root_lower
            assert root_upper.is_relative_to(tmp_path.resolve())
            assert root_lower.is_relative_to(tmp_path.resolve())
        finally:
            service.close()

    def test_per_app_kv_and_file_isolation(self, tmp_path: Path) -> None:
        service = AppStorageService(base_dir=tmp_path, capability_gate=_allow_storage)
        try:
            service.set("com.example.alpha", "secret", "alpha-only")
            service.write_file("com.example.alpha", "notes/hello.txt", b"from-alpha")

            assert service.get("com.example.beta", "secret") is None
            assert service.list_keys("com.example.beta") == []
            assert service.list_files("com.example.beta") == []
            with pytest.raises(FileNotFoundError):
                service.read_file("com.example.beta", "notes/hello.txt")

            service.set("com.example.beta", "secret", "beta-only")
            service.write_file("com.example.beta", "notes/hello.txt", b"from-beta")

            assert service.get("com.example.alpha", "secret") == "alpha-only"
            assert service.get("com.example.beta", "secret") == "beta-only"
            assert service.read_file("com.example.alpha", "notes/hello.txt") == b"from-alpha"
            assert service.read_file("com.example.beta", "notes/hello.txt") == b"from-beta"

            service.clear_app_data("com.example.alpha")
            assert service.get("com.example.alpha", "secret") is None
            assert service.list_files("com.example.alpha") == []
            assert service.get("com.example.beta", "secret") == "beta-only"
            assert service.read_file("com.example.beta", "notes/hello.txt") == b"from-beta"
        finally:
            service.close()


class TestAtomicKVStore:
    def test_kv_crud_types_prefix_and_reload_persistence(self, tmp_path: Path) -> None:
        app_id = "dev.alec.kv_demo"
        with AppStorageService(base_dir=tmp_path, capability_gate=_allow_storage) as service:
            service.set(app_id, "str", "hello")
            service.set(app_id, "int", 42)
            service.set(app_id, "float", 3.14)
            service.set(app_id, "bool", True)
            service.set(app_id, "null", None)
            service.set(app_id, "obj", {"nested": [1, 2, {"ok": True}]})
            service.set(app_id, "pref_100%/a", "exact")
            service.set(app_id, "prefX100X/b", "not-matching")

            assert service.exists(app_id, "null") is True
            assert service.get(app_id, "null", default="missing") is None
            assert service.exists(app_id, "does-not-exist") is False
            assert service.get(app_id, "does-not-exist", default="fallback") == "fallback"

            assert service.list_keys(app_id, prefix="pref_100%/") == ["pref_100%/a"]
            assert service.delete(app_id, "int") is True
            assert service.delete(app_id, "int") is False

            # Update existing value atomically
            service.set(app_id, "str", "updated")

            # Live reload from a second service instance before closing the first
            with AppStorageService(base_dir=tmp_path, capability_gate=_allow_storage) as live_reloaded:
                assert live_reloaded.get(app_id, "str") == "updated"
                assert live_reloaded.get(app_id, "obj") == {"nested": [1, 2, {"ok": True}]}
                assert live_reloaded.exists(app_id, "int") is False

        # Reload after full close
        with AppStorageService(base_dir=tmp_path, capability_gate=_allow_storage) as reloaded:
            assert reloaded.get(app_id, "str") == "updated"
            assert reloaded.get(app_id, "float") == 3.14
            assert reloaded.get(app_id, "bool") is True
            assert reloaded.exists(app_id, "null") is True
            assert reloaded.get(app_id, "null", default="missing") is None
            assert reloaded.get(app_id, "obj") == {"nested": [1, 2, {"ok": True}]}
            assert reloaded.list_keys(app_id) == [
                "bool",
                "float",
                "null",
                "obj",
                "prefX100X/b",
                "pref_100%/a",
                "str",
            ]

    def test_kv_rejects_unserializable_values_without_corrupting_existing(self, tmp_path: Path) -> None:
        app_id = "dev.alec.kv_atomic"
        with AppStorageService(base_dir=tmp_path, capability_gate=_allow_storage) as service:
            service.set(app_id, "config", {"v": 1})
            with pytest.raises((TypeError, ValueError)):
                service.set(app_id, "config", object())
            with pytest.raises(ValueError):
                service.set(app_id, "config", float("nan"))
            assert service.get(app_id, "config") == {"v": 1}

    @pytest.mark.parametrize("bad_key", ["", "key\x00bad", "k" * 1025])
    def test_kv_rejects_invalid_keys(self, tmp_path: Path, bad_key: str) -> None:
        with AppStorageService(base_dir=tmp_path, capability_gate=_allow_storage) as service:
            with pytest.raises(ValueError):
                service.set("dev.alec.kv_keys", bad_key, "x")


class TestScopedFilesAndPathTraversal:
    def test_file_crud_nested_and_listing(self, tmp_path: Path) -> None:
        app_id = "dev.alec.files"
        with AppStorageService(base_dir=tmp_path, capability_gate=_allow_storage) as service:
            written = service.write_file(app_id, "docs/sub/a.bin", b"\x00\x01\x02")
            assert written == 3
            service.write_text(app_id, "docs/readme.txt", "hello world")
            service.write_text(app_id, "cache/item.json", "{}")

            assert service.read_file(app_id, "docs/sub/a.bin") == b"\x00\x01\x02"
            assert service.read_text(app_id, "docs/readme.txt") == "hello world"
            assert service.list_files(app_id) == [
                "cache/item.json",
                "docs/readme.txt",
                "docs/sub/a.bin",
            ]
            assert service.list_files(app_id, prefix="docs") == [
                "docs/readme.txt",
                "docs/sub/a.bin",
            ]
            assert service.list_files(app_id, prefix="nonexistent") == []

            # Atomic overwrite
            service.write_text(app_id, "docs/readme.txt", "replaced")
            assert service.read_text(app_id, "docs/readme.txt") == "replaced"

            assert service.delete_file(app_id, "docs/readme.txt") is True
            assert service.delete_file(app_id, "docs/readme.txt") is False
            assert service.list_files(app_id, prefix="docs") == ["docs/sub/a.bin"]

    @pytest.mark.parametrize(
        "bad_path",
        [
            "",
            ".",
            "./",
            "..",
            "../outside.txt",
            "a/../../outside.txt",
            "a/../b.txt",
            "/etc/passwd",
            "//server/share/file.txt",
            "C:\\Windows\\win.ini",
            "C:/Windows/win.ini",
            "nested\\..\\..\\secret.txt",
            "bad\x00name.txt",
        ],
    )
    def test_dotdot_and_malformed_paths_rejected(self, tmp_path: Path, bad_path: str) -> None:
        app_id = "dev.alec.traversal"
        with AppStorageService(base_dir=tmp_path, capability_gate=_allow_storage) as service:
            with pytest.raises(StoragePathEscapeError):
                service.write_file(app_id, bad_path, b"nope")
            with pytest.raises(StoragePathEscapeError):
                service.read_file(app_id, bad_path)
            with pytest.raises(StoragePathEscapeError):
                service.delete_file(app_id, bad_path)

    def test_symlink_file_escape_rejected_for_read_write_delete(self, tmp_path: Path) -> None:
        app_id = "dev.alec.symfile"
        outside_file = tmp_path / "outside_secret.txt"
        outside_file.write_text("top-secret", encoding="utf-8")

        with AppStorageService(base_dir=tmp_path, capability_gate=_allow_storage) as service:
            # Ensure files root exists
            service.write_text(app_id, "legit.txt", "ok")
            files_root = service.app_root(app_id) / "files"
            escape_link = files_root / "escape.txt"
            os.symlink(outside_file, escape_link)

            # Symlink pointing to sibling kv.sqlite3 inside app_root must also be rejected
            kv_link = files_root / "kv_escape.sqlite3"
            os.symlink(service.app_root(app_id) / "kv.sqlite3", kv_link)

            for name in ("escape.txt", "kv_escape.sqlite3"):
                with pytest.raises(StoragePathEscapeError):
                    service.read_file(app_id, name)
                with pytest.raises(StoragePathEscapeError):
                    service.write_file(app_id, name, b"pwned")
                with pytest.raises(StoragePathEscapeError):
                    service.delete_file(app_id, name)

            assert outside_file.read_text(encoding="utf-8") == "top-secret"
            assert service.list_files(app_id) == ["legit.txt"]

    def test_dangling_symlink_escape_does_not_create_external_file(self, tmp_path: Path) -> None:
        app_id = "dev.alec.dangling"
        outside_target = tmp_path / "should_never_exist.txt"

        with AppStorageService(base_dir=tmp_path, capability_gate=_allow_storage) as service:
            service.write_text(app_id, "seed.txt", "ok")
            files_root = service.app_root(app_id) / "files"
            os.symlink(outside_target, files_root / "dangling.txt")

            with pytest.raises(StoragePathEscapeError):
                service.write_file(app_id, "dangling.txt", b"created-outside")

            assert not outside_target.exists()

    def test_symlink_directory_escape_rejected_and_not_listed(self, tmp_path: Path) -> None:
        app_id = "dev.alec.symdir"
        outside_dir = tmp_path / "outside_dir"
        outside_dir.mkdir()
        (outside_dir / "secret.txt").write_text("host-data", encoding="utf-8")

        with AppStorageService(base_dir=tmp_path, capability_gate=_allow_storage) as service:
            service.write_text(app_id, "safe/ok.txt", "safe")
            files_root = service.app_root(app_id) / "files"
            os.symlink(outside_dir, files_root / "escaped_dir")

            with pytest.raises(StoragePathEscapeError):
                service.read_file(app_id, "escaped_dir/secret.txt")
            with pytest.raises(StoragePathEscapeError):
                service.write_file(app_id, "escaped_dir/new.txt", b"pwn")
            with pytest.raises(StoragePathEscapeError):
                service.delete_file(app_id, "escaped_dir/secret.txt")
            with pytest.raises(StoragePathEscapeError):
                service.list_files(app_id, prefix="escaped_dir")

            assert not (outside_dir / "new.txt").exists()
            assert (outside_dir / "secret.txt").read_text(encoding="utf-8") == "host-data"
            assert service.list_files(app_id) == ["safe/ok.txt"]

    def test_cross_app_symlink_and_symlink_loop_rejected(self, tmp_path: Path) -> None:
        with AppStorageService(base_dir=tmp_path, capability_gate=_allow_storage) as service:
            service.write_text("com.example.alpha", "seed.txt", "a")
            service.write_text("com.example.beta", "secret.txt", "beta-secret")

            alpha_files = service.app_root("com.example.alpha") / "files"
            beta_secret = service.app_root("com.example.beta") / "files" / "secret.txt"
            os.symlink(beta_secret, alpha_files / "steal.txt")
            os.symlink(alpha_files / "loop.txt", alpha_files / "loop.txt")

            with pytest.raises(StoragePathEscapeError):
                service.read_file("com.example.alpha", "steal.txt")
            with pytest.raises(StoragePathEscapeError):
                service.write_file("com.example.alpha", "steal.txt", b"tamper")
            with pytest.raises(StoragePathEscapeError):
                service.read_file("com.example.alpha", "loop.txt")
            with pytest.raises(StoragePathEscapeError):
                service.write_file("com.example.alpha", "loop.txt", b"tamper")

            assert service.read_text("com.example.beta", "secret.txt") == "beta-secret"

    def test_concurrent_kv_and_file_writes_are_atomic(self, tmp_path: Path) -> None:
        from concurrent.futures import ThreadPoolExecutor

        app_id = "dev.alec.concurrent"
        with AppStorageService(base_dir=tmp_path, capability_gate=_allow_storage) as service:
            def worker(idx: int) -> None:
                service.set(app_id, f"k/{idx}", {"idx": idx})
                service.write_text(app_id, f"f/{idx}.txt", f"payload-{idx}")

            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(worker, range(32)))

            assert len(service.list_keys(app_id, prefix="k/")) == 32
            assert len(service.list_files(app_id, prefix="f")) == 32
            for idx in range(32):
                assert service.get(app_id, f"k/{idx}") == {"idx": idx}
                assert service.read_text(app_id, f"f/{idx}.txt") == f"payload-{idx}"


class TestCapabilityGatingAuditAndDispatch:
    def test_fail_closed_when_no_gate_and_no_grants(self, tmp_path: Path) -> None:
        with AppStorageService(base_dir=tmp_path) as service:
            with pytest.raises(StoragePermissionDeniedError) as exc_info:
                service.set("dev.alec.ungranted", "k", "v")
            err = exc_info.value
            assert isinstance(err, PermissionError)
            assert err.status == "DENIED"
            assert err.capability == STORAGE_CAPABILITY
            assert err.to_result().status == "DENIED"
            assert not service.app_root("dev.alec.ungranted").exists()

    def test_capability_gate_denial_blocks_all_operations_without_side_effects(
        self, tmp_path: Path
    ) -> None:
        audit_events: list[dict[str, object]] = []
        with AppStorageService(
            base_dir=tmp_path,
            capability_gate=_deny_all,
            audit_logger=audit_events.append,
        ) as service:
            app_id = "dev.alec.denied"
            ops = [
                lambda: service.get(app_id, "k"),
                lambda: service.set(app_id, "k", "v"),
                lambda: service.delete(app_id, "k"),
                lambda: service.list_keys(app_id),
                lambda: service.read_file(app_id, "a.txt"),
                lambda: service.write_file(app_id, "a.txt", b"v"),
                lambda: service.delete_file(app_id, "a.txt"),
                lambda: service.list_files(app_id),
            ]
            for fn in ops:
                with pytest.raises(StoragePermissionDeniedError):
                    fn()

            assert not service.app_root(app_id).exists()
            assert len(audit_events) == len(ops)
            assert all(ev["status"] == "DENIED" for ev in audit_events)
            assert all(ev["capability"] == STORAGE_CAPABILITY for ev in audit_events)
            assert all(ev["app_id"] == app_id for ev in audit_events)

    def test_defense_in_depth_requires_both_grants_and_gate(self, tmp_path: Path) -> None:
        revoked = False

        def dynamic_gate(_app_id: str, cap: str) -> bool:
            return cap == STORAGE_CAPABILITY and not revoked

        with AppStorageService(base_dir=tmp_path, capability_gate=dynamic_gate) as service:
            app_id = "dev.alec.dynamic"
            # Missing from granted_capabilities -> denied even if gate allows
            with pytest.raises(StoragePermissionDeniedError):
                service.set(app_id, "k", "v", granted_capabilities={"window.write"})

            # Granted in both -> allowed
            service.set(app_id, "k", "v", granted_capabilities={STORAGE_CAPABILITY})
            assert service.get(app_id, "k", granted_capabilities={STORAGE_CAPABILITY}) == "v"

            # Gate revoked -> denied even if stale granted_capabilities still has it
            revoked = True
            with pytest.raises(StoragePermissionDeniedError):
                service.get(app_id, "k", granted_capabilities={STORAGE_CAPABILITY})

    def test_dispatch_returns_structured_denied_and_handles_rpc_ops(self, tmp_path: Path) -> None:
        app_id = "dev.alec.rpc"
        with AppStorageService(base_dir=tmp_path) as service:
            denied = service.dispatch(
                app_id,
                "storage.get",
                {"key": "token"},
                granted_capabilities={"window.write"},
            )
            assert isinstance(denied, StorageResult)
            assert denied.status == "DENIED"
            assert denied.capability == STORAGE_CAPABILITY
            assert denied.value is None
            assert denied.to_dict()["status"] == "DENIED"

            # Capability check precedes parameter validation on denied RPCs
            denied_set = service.dispatch(
                app_id,
                "storage.set",
                {"key": "token"},
                granted_capabilities=set(),
            )
            assert denied_set.status == "DENIED"

            denied_write = service.dispatch(
                app_id,
                "storage.file_write",
                {"path": "a.txt", "data": "!!!not-base64!!!", "encoding": "base64"},
                granted_capabilities=set(),
            )
            assert denied_write.status == "DENIED"

            grants = {STORAGE_CAPABILITY}
            missing = service.dispatch(app_id, "storage.get", {"key": "token"}, granted_capabilities=grants)
            assert missing.status == "NOT_FOUND"

            set_res = service.dispatch(
                app_id,
                "storage.set",
                {"key": "token", "value": {"a": 1}},
                granted_capabilities=grants,
            )
            assert set_res.status == "OK"

            get_res = service.dispatch(app_id, "storage.get", {"key": "token"}, granted_capabilities=grants)
            assert get_res.status == "OK"
            assert get_res.value == {"a": 1}

            list_res = service.dispatch(app_id, "storage.list", {}, granted_capabilities=grants)
            assert list_res.status == "OK"
            assert list_res.value == {"keys": ["token"]}

            del_res = service.dispatch(app_id, "storage.delete", {"key": "token"}, granted_capabilities=grants)
            assert del_res.status == "OK"
            assert del_res.value == {"deleted": True}

            # Binary file round-trip over base64
            payload = b"\x89PNG\r\n\x1a\n"
            w_res = service.dispatch(
                app_id,
                "storage.file_write",
                {"path": "img/logo.png", "data": base64.b64encode(payload).decode("ascii"), "encoding": "base64"},
                granted_capabilities=grants,
            )
            assert w_res.status == "OK"
            assert w_res.value == {"path": "img/logo.png", "bytes_written": len(payload)}

            r_res = service.dispatch(
                app_id,
                "storage.file_read",
                {"path": "img/logo.png", "encoding": "base64"},
                granted_capabilities=grants,
            )
            assert r_res.status == "OK"
            assert base64.b64decode(r_res.value["data"]) == payload

            flist = service.dispatch(app_id, "storage.file_list", {}, granted_capabilities=grants)
            assert flist.status == "OK"
            assert flist.value == {"files": ["img/logo.png"]}

            # Traversal over RPC returns structured ERROR
            bad = service.dispatch(
                app_id,
                "storage.file_read",
                {"path": "../kv.sqlite3"},
                granted_capabilities=grants,
            )
            assert bad.status == "ERROR"
            assert bad.error is not None

            fdel = service.dispatch(
                app_id,
                "storage.file_delete",
                {"path": "img/logo.png"},
                granted_capabilities=grants,
            )
            assert fdel.status == "OK"
            assert fdel.value == {"deleted": True}

            fmissing = service.dispatch(
                app_id,
                "storage.file_read",
                {"path": "img/logo.png"},
                granted_capabilities=grants,
            )
            assert fmissing.status == "NOT_FOUND"

    def test_audit_logger_integrates_with_sqlite_and_jsonl_sinks_without_leaking_values(
        self, tmp_path: Path
    ) -> None:
        sqlite_sink = SQLiteAuditSink(tmp_path / "audit.db")
        jsonl_sink = JsonlAuditSink(tmp_path / "audit.jsonl")
        entries: list[dict[str, object]] = []

        def combined_audit(entry: dict[str, object]) -> None:
            entries.append(entry)
            sqlite_sink.log(entry)
            jsonl_sink.log(entry)

        try:
            with AppStorageService(
                base_dir=tmp_path / "storage",
                capability_gate=_allow_storage,
                audit_logger=combined_audit,
            ) as service:
                service.set("dev.alec.audit", "api_key", "super-secret-value-123")
                service.write_text("dev.alec.audit", "secret.txt", "another-secret-456")

            assert sqlite_sink.summarize()["total"] == 2
            assert jsonl_sink.summarize()["total"] == 2
            raw_jsonl = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
            assert "super-secret-value-123" not in raw_jsonl
            assert "another-secret-456" not in raw_jsonl
            assert entries[0]["action"] == "storage.set"
            assert entries[0]["target"] == "api_key"
            assert entries[1]["action"] == "storage.file_write"
            assert entries[1]["target"] == "secret.txt"
        finally:
            sqlite_sink.close()

    def test_app_scoped_storage_handle(self, tmp_path: Path) -> None:
        with AppStorageService(base_dir=tmp_path) as service:
            scoped = service.for_app("dev.alec.scoped", granted_capabilities={STORAGE_CAPABILITY})
            assert isinstance(scoped, AppScopedStorage)
            scoped.set("theme", "dark")
            assert scoped.get("theme") == "dark"
            assert scoped.list_keys() == ["theme"]
            scoped.write_text("prefs.json", '{"v":1}')
            assert scoped.read_text("prefs.json") == '{"v":1}'
            assert scoped.list_files() == ["prefs.json"]
            assert scoped.delete("theme") is True
            assert scoped.delete_file("prefs.json") is True

            denied_scoped = service.for_app("dev.alec.scoped", granted_capabilities=set())
            with pytest.raises(StoragePermissionDeniedError):
                denied_scoped.get("theme")
