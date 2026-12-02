from __future__ import annotations

from pathlib import Path
import sys
import pytest

import luvatrix.app as luvatrix_app_api
from luvatrix.app import check_app_install, load_app_manifest, validate_app_install
from luvatrix_core.core.app_runtime import AppRuntime
from luvatrix_core.core.hdi_thread import HDIEvent, HDIThread
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.core.window_matrix import WindowMatrix


class _NoopHDISource:
    def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
        return []


def _make_runtime(*, host_os: str = "macos", host_arch: str = "arm64") -> AppRuntime:
    return AppRuntime(
        matrix=WindowMatrix(1, 1),
        hdi=HDIThread(source=_NoopHDISource()),
        sensor_manager=SensorManagerThread(providers={}),
        host_os=host_os,
        host_arch=host_arch,
    )


def _write_manifest(app_dir: Path, toml_body: str) -> Path:
    app_dir.mkdir(parents=True, exist_ok=True)
    (app_dir / "app.toml").write_text(toml_body, encoding="utf-8")
    return app_dir


# ---------------------------------------------------------------------------
# 1. Optional entrypoint for process apps vs required for in-process apps
# ---------------------------------------------------------------------------


def test_process_app_manifest_allows_omitted_entrypoint(tmp_path: Path) -> None:
    app_dir = _write_manifest(
        tmp_path / "rust_app",
        "\n".join(
            [
                'app_id = "dev.luvatrix.json_inspector"',
                'protocol_version = "3"',
                'platform_support = ["macos", "linux"]',
                'required_capabilities = ["window.write"]',
                "",
                "[runtime]",
                'kind = "process"',
                'transport = "stdio_jsonl"',
                'command = ["./bin/json-inspector"]',
            ]
        ),
    )

    runtime = _make_runtime(host_os="macos", host_arch="arm64")
    manifest = runtime.load_manifest(app_dir)

    assert manifest.runtime_kind == "process"
    assert manifest.entrypoint is None
    assert manifest.process_command == ["./bin/json-inspector"]

    resolved = runtime.resolve_variant(app_dir, manifest)
    assert resolved.variant_id == "default"
    assert resolved.entrypoint is None
    assert resolved.command == ["./bin/json-inspector"]

    validation = validate_app_install(app_dir, render="headless", host_os="macos", host_arch="arm64")
    assert validation.ok
    assert validation.manifest.entrypoint is None
    assert validation.resolved_variant.command == ["./bin/json-inspector"]


def test_process_app_with_valid_entrypoint_still_preserves_it(tmp_path: Path) -> None:
    app_dir = _write_manifest(
        tmp_path / "hybrid_app",
        "\n".join(
            [
                'app_id = "dev.luvatrix.hybrid"',
                'protocol_version = "3"',
                'entrypoint = "app_main:create"',
                "",
                "[runtime]",
                'kind = "process"',
                'command = ["python3", "-u", "worker.py"]',
            ]
        ),
    )

    manifest = _make_runtime().load_manifest(app_dir)
    assert manifest.entrypoint == "app_main:create"
    assert manifest.runtime_kind == "process"


def test_process_app_rejects_malformed_entrypoint_when_present(tmp_path: Path) -> None:
    app_dir = _write_manifest(
        tmp_path / "bad_ep",
        "\n".join(
            [
                'app_id = "dev.luvatrix.bad_ep"',
                'protocol_version = "3"',
                'entrypoint = "missing_colon"',
                "",
                "[runtime]",
                'kind = "process"',
                'command = ["./bin/app"]',
            ]
        ),
    )

    with pytest.raises(ValueError, match="entrypoint"):
        _make_runtime().load_manifest(app_dir)


@pytest.mark.parametrize(
    "runtime_block",
    [
        "",
        '[runtime]\nkind = "python_inproc"\n',
    ],
)
def test_in_process_app_still_requires_entrypoint(tmp_path: Path, runtime_block: str) -> None:
    app_dir = _write_manifest(
        tmp_path / "py_app",
        "\n".join(
            [
                'app_id = "dev.luvatrix.py_app"',
                'protocol_version = "3"',
                'required_capabilities = ["window.write"]',
                runtime_block,
            ]
        ),
    )

    with pytest.raises(ValueError, match="entrypoint"):
        _make_runtime().load_manifest(app_dir)


def test_app_runtime_run_rejects_process_app_without_entrypoint(tmp_path: Path) -> None:
    app_dir = _write_manifest(
        tmp_path / "proc_no_ep",
        "\n".join(
            [
                'app_id = "dev.luvatrix.proc_no_ep"',
                'protocol_version = "3"',
                "[runtime]",
                'kind = "process"',
                'command = ["./bin/app"]',
            ]
        ),
    )

    with pytest.raises(ValueError, match="entrypoint"):
        _make_runtime().run(app_dir, max_ticks=1)


# ---------------------------------------------------------------------------
# 2. [install] table parsing, defaults, and validation
# ---------------------------------------------------------------------------


def test_install_config_defaults_when_section_absent(tmp_path: Path) -> None:
    app_dir = _write_manifest(
        tmp_path / "defaults_app",
        "\n".join(
            [
                'app_id = "dev.luvatrix.defaults"',
                'protocol_version = "3"',
                'entrypoint = "app_main:create"',
                "",
                "[display]",
                'title = "Fallback Title"',
                'icon = "assets/icon.png"',
            ]
        ),
    )

    manifest = load_app_manifest(app_dir, host_os="macos", host_arch="arm64")
    assert manifest.install.display_name == "Fallback Title"
    assert manifest.install.bundle_id is None
    assert manifest.install.icon == "assets/icon.png"
    assert manifest.install.categories == ()
    assert manifest.install.url_schemes == ()
    assert manifest.install.background_agent is False
    assert manifest.install.background_mode is False
    assert manifest.install.titlebar_style == "default"
    assert manifest.install.editable is False
    assert manifest.install.assets == ()


@pytest.mark.parametrize("titlebar_style", ["default", "hidden_inset", "hidden"])
def test_install_config_parses_all_fields_and_titlebar_styles(
    tmp_path: Path, titlebar_style: str
) -> None:
    app_dir = _write_manifest(
        tmp_path / f"install_{titlebar_style}",
        "\n".join(
            [
                'app_id = "dev.luvatrix.inspector"',
                'protocol_version = "3"',
                "",
                "[runtime]",
                'kind = "process"',
                'command = ["./bin/inspector"]',
                "",
                "[install]",
                'display_name = "JSON Inspector"',
                'bundle_id = "dev.luvatrix.app.json-inspector"',
                'icon = "assets/app_icon.png"',
                'categories = ["Developer Tools", "Utilities"]',
                'url_schemes = ["Lvx-JSON", "json.inspector"]',
                "background_agent = true",
                f'titlebar_style = "{titlebar_style}"',
                "editable = true",
                'assets = ["assets/splash.png", "docs/notice.txt"]',
            ]
        ),
    )

    manifest = load_app_manifest(app_dir, host_os="macos", host_arch="arm64")
    assert manifest.install.display_name == "JSON Inspector"
    assert manifest.install.bundle_id == "dev.luvatrix.app.json-inspector"
    assert manifest.install.icon == "assets/app_icon.png"
    assert manifest.install.categories == ("Developer Tools", "Utilities")
    assert manifest.install.url_schemes == ("lvx-json", "json.inspector")
    assert manifest.install.background_agent is True
    assert manifest.install.background_mode is True
    assert manifest.install.titlebar_style == titlebar_style
    assert manifest.install.editable is True
    assert manifest.install.assets == ("assets/splash.png", "docs/notice.txt")


def test_install_config_accepts_spec_aliases_category_and_background_mode(tmp_path: Path) -> None:
    app_dir = _write_manifest(
        tmp_path / "aliases_app",
        "\n".join(
            [
                'app_id = "dev.luvatrix.aliases"',
                'protocol_version = "3"',
                'entrypoint = "app_main:create"',
                "",
                "[install]",
                'category = "Developer Tools"',
                "background_mode = true",
            ]
        ),
    )

    manifest = load_app_manifest(app_dir, host_os="macos", host_arch="arm64")
    assert manifest.install.categories == ("Developer Tools",)
    assert manifest.install.background_agent is True
    assert manifest.install.background_mode is True


@pytest.mark.parametrize(
    "bad_install_toml,match",
    [
        ('install = "not-a-table"', "install"),
        ('[install]\ntitlebar_style = "frameless"', "titlebar_style"),
        ('[install]\ntitlebar_style = "transparent"', "titlebar_style"),
        ("[install]\ntitlebar_style = 1", "titlebar_style"),
        ('[install]\nbundle_id = "singleword"', "bundle_id"),
        ('[install]\nbundle_id = ".com.example.app"', "bundle_id"),
        ('[install]\nbundle_id = "com.example.app."', "bundle_id"),
        ('[install]\nbundle_id = "com..example"', "bundle_id"),
        ('[install]\nbundle_id = "com.example.bad app"', "bundle_id"),
        ('[install]\nbundle_id = "com.example/app"', "bundle_id"),
        ('[install]\nbundle_id = ""', "bundle_id"),
        ("[install]\nbundle_id = 42", "bundle_id"),
        ('[install]\nicon = "../outside.png"', "icon"),
        ('[install]\nicon = "assets/../../secret.png"', "icon"),
        ('[install]\nicon = "assets\\\\..\\\\outside.png"', "icon"),
        ('[install]\nicon = "/etc/passwd"', "icon"),
        ('[install]\nicon = "C:\\\\Windows\\\\icon.png"', "icon"),
        ('[install]\nicon = "~/icon.png"', "icon"),
        ('[install]\nicon = "."', "icon"),
        ('[install]\nicon = ""', "icon"),
        ('[install]\nassets = ["../escape.png"]', "assets"),
        ('[install]\nassets = ["/abs/path.png"]', "assets"),
        ('[install]\nassets = ["~/escape.png"]', "assets"),
        ('[install]\nassets = "not-a-list"', "assets"),
        ('[install]\ncategories = "Developer Tools"', "categories"),
        ('[install]\ncategories = [""]', "categories"),
        ('[install]\nurl_schemes = ["https://bad"]', "url_schemes"),
        ('[install]\nurl_schemes = ["1invalid"]', "url_schemes"),
        ('[install]\nbackground_agent = "yes"', "background_agent"),
        ("[install]\neditable = 1", "editable"),
        ('[install]\ndisplay_name = ""', "display_name"),
        ('[install]\ncategory = "A"\ncategories = ["B"]', "categories"),
        ("[install]\nbackground_agent = true\nbackground_mode = false", "background_agent"),
    ],
)
def test_install_config_rejects_invalid_values_and_path_escapes(
    tmp_path: Path, bad_install_toml: str, match: str
) -> None:
    app_dir = _write_manifest(
        tmp_path / "bad_install",
        "\n".join(
            [
                'app_id = "dev.luvatrix.bad_install"',
                'protocol_version = "3"',
                'entrypoint = "app_main:create"',
                "",
                bad_install_toml,
            ]
        ),
    )

    with pytest.raises(ValueError, match=match):
        _make_runtime().load_manifest(app_dir)


# ---------------------------------------------------------------------------
# 3. [runtime.sandbox] parsing, defaults, and validation
# ---------------------------------------------------------------------------


def test_runtime_sandbox_defaults_enabled_strict_when_omitted(tmp_path: Path) -> None:
    app_dir = _write_manifest(
        tmp_path / "default_sandbox",
        "\n".join(
            [
                'app_id = "dev.luvatrix.default_sandbox"',
                'protocol_version = "3"',
                "",
                "[runtime]",
                'kind = "process"',
                'command = ["./bin/app"]',
            ]
        ),
    )

    manifest = load_app_manifest(app_dir, host_os="macos", host_arch="arm64")
    assert manifest.sandbox.enabled is True
    assert manifest.sandbox.profile == "strict"
    assert manifest.sandbox.allow_read == ()
    assert manifest.sandbox.allow_write == ()
    assert manifest.sandbox.allow_env == ()
    assert manifest.sandbox.allow_network is False
    assert manifest.sandbox.allow_subprocess_exec is False
    assert manifest.runtime_sandbox == manifest.sandbox


def test_runtime_sandbox_parses_explicit_configuration(tmp_path: Path) -> None:
    app_dir = _write_manifest(
        tmp_path / "custom_sandbox",
        "\n".join(
            [
                'app_id = "dev.luvatrix.custom_sandbox"',
                'protocol_version = "3"',
                "",
                "[runtime]",
                'kind = "process"',
                'command = ["./bin/app"]',
                "",
                "[runtime.sandbox]",
                "enabled = true",
                'profile = "standard"',
                'allow_read = ["assets", "data/config.json", "."]',
                'allow_write = ["cache", "tmp/output"]',
                'allow_env = ["NO_COLOR", "RUST_LOG"]',
                "allow_network = true",
                "allow_subprocess_exec = true",
            ]
        ),
    )

    manifest = load_app_manifest(app_dir, host_os="macos", host_arch="arm64")
    assert manifest.sandbox.enabled is True
    assert manifest.sandbox.profile == "standard"
    assert manifest.sandbox.allow_read == ("assets", "data/config.json", ".")
    assert manifest.sandbox.allow_write == ("cache", "tmp/output")
    assert manifest.sandbox.allow_env == ("NO_COLOR", "RUST_LOG")
    assert manifest.sandbox.allow_network is True
    assert manifest.sandbox.allow_subprocess_exec is True


def test_runtime_sandbox_allows_explicit_disable(tmp_path: Path) -> None:
    app_dir = _write_manifest(
        tmp_path / "disabled_sandbox",
        "\n".join(
            [
                'app_id = "dev.luvatrix.disabled_sandbox"',
                'protocol_version = "3"',
                "",
                "[runtime]",
                'kind = "process"',
                'command = ["./bin/app"]',
                "",
                "[runtime.sandbox]",
                "enabled = false",
            ]
        ),
    )

    manifest = load_app_manifest(app_dir, host_os="macos", host_arch="arm64")
    assert manifest.sandbox.enabled is False


@pytest.mark.parametrize(
    "bad_sandbox_toml,match",
    [
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\nsandbox = "strict"', "sandbox"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nenabled = "true"', "enabled"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nenabled = 1', "enabled"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nprofile = "permissive"', "profile"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nallow_read = ["../secret"]', "allow_read"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nallow_read = ["a/../../etc/passwd"]', "allow_read"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nallow_read = ["/etc/passwd"]', "allow_read"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nallow_read = ["C:\\\\Windows"]', "allow_read"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nallow_read = ["~/.ssh"]', "allow_read"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nallow_read = "assets"', "allow_read"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nallow_write = ["../outside"]', "allow_write"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nallow_write = ["/tmp/evil"]', "allow_write"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nallow_write = [123]', "allow_write"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nallow_env = ["BAD=VAR"]', "allow_env"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nallow_env = ["OPENAI_API_KEY"]', "allow_env"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nallow_env = ["HOME"]', "allow_env"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nallow_env = "NO_COLOR"', "allow_env"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nallow_network = "true"', "allow_network"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nallow_network = ["example.com"]', "allow_network"),
        ('[runtime]\nkind = "process"\ncommand = ["./bin/app"]\n[runtime.sandbox]\nallow_subprocess_exec = 1', "allow_subprocess_exec"),
    ],
)
def test_runtime_sandbox_rejects_path_escapes_and_invalid_types(
    tmp_path: Path, bad_sandbox_toml: str, match: str
) -> None:
    app_dir = _write_manifest(
        tmp_path / "bad_sandbox",
        "\n".join(
            [
                'app_id = "dev.luvatrix.bad_sandbox"',
                'protocol_version = "3"',
                "",
                bad_sandbox_toml,
            ]
        ),
    )

    with pytest.raises(ValueError, match=match):
        _make_runtime().load_manifest(app_dir)


# ---------------------------------------------------------------------------
# 4. Per-variant command resolution & path-escape rejection
# ---------------------------------------------------------------------------


def test_polyglot_process_app_resolves_variant_command_by_os_and_arch(tmp_path: Path) -> None:
    app_dir = _write_manifest(
        tmp_path / "polyglot_app",
        "\n".join(
            [
                'app_id = "dev.luvatrix.polyglot"',
                'protocol_version = "3"',
                'platform_support = ["macos", "linux", "windows"]',
                'required_capabilities = ["window.write"]',
                "",
                "[runtime]",
                'kind = "process"',
                'transport = "stdio_jsonl"',
                "",
                "[[variants]]",
                'id = "macos-arm64"',
                'os = ["macos"]',
                'arch = ["arm64"]',
                'command = ["./bin/macos-arm64/app", "--metal"]',
                "",
                "[[variants]]",
                'id = "macos-any"',
                'os = ["macos"]',
                'command = ["./bin/macos-universal/app"]',
                "",
                "[[variants]]",
                'id = "linux-x86_64"',
                'os = ["linux"]',
                'arch = ["x86_64"]',
                'command = ["./bin/linux-x86_64/app"]',
                "",
                "[[variants]]",
                'id = "windows-x86_64"',
                'os = ["windows"]',
                'arch = ["x86_64"]',
                'command = ["./bin/windows-x86_64/app.exe"]',
            ]
        ),
    )

    mac_arm = _make_runtime(host_os="macos", host_arch="arm64")
    manifest = mac_arm.load_manifest(app_dir)
    assert manifest.entrypoint is None
    assert manifest.process_command == []

    res_mac_arm = mac_arm.resolve_variant(app_dir, manifest)
    assert res_mac_arm.variant_id == "macos-arm64"
    assert res_mac_arm.command == ["./bin/macos-arm64/app", "--metal"]

    res_mac_x64 = _make_runtime(host_os="macos", host_arch="x86_64").resolve_variant(app_dir, manifest)
    assert res_mac_x64.variant_id == "macos-any"
    assert res_mac_x64.command == ["./bin/macos-universal/app"]

    res_linux = _make_runtime(host_os="linux", host_arch="x86_64").resolve_variant(app_dir, manifest)
    assert res_linux.variant_id == "linux-x86_64"
    assert res_linux.command == ["./bin/linux-x86_64/app"]

    res_win = _make_runtime(host_os="windows", host_arch="x86_64").resolve_variant(app_dir, manifest)
    assert res_win.variant_id == "windows-x86_64"
    assert res_win.command == ["./bin/windows-x86_64/app.exe"]


def test_variant_without_command_inherits_top_level_runtime_command(tmp_path: Path) -> None:
    app_dir = _write_manifest(
        tmp_path / "fallback_cmd_app",
        "\n".join(
            [
                'app_id = "dev.luvatrix.fallback_cmd"',
                'protocol_version = "3"',
                'platform_support = ["macos", "linux"]',
                "",
                "[runtime]",
                'kind = "process"',
                'command = ["python3", "-u", "worker.py"]',
                "",
                "[[variants]]",
                'id = "macos-native"',
                'os = ["macos"]',
                'arch = ["arm64"]',
                'command = ["./bin/macos-arm64/worker"]',
                "",
                "[[variants]]",
                'id = "linux-script"',
                'os = ["linux"]',
            ]
        ),
    )

    manifest = load_app_manifest(app_dir, host_os="linux", host_arch="x86_64")
    res_mac = _make_runtime(host_os="macos", host_arch="arm64").resolve_variant(app_dir, manifest)
    res_linux = _make_runtime(host_os="linux", host_arch="x86_64").resolve_variant(app_dir, manifest)

    assert res_mac.command == ["./bin/macos-arm64/worker"]
    assert res_linux.command == ["python3", "-u", "worker.py"]


def test_process_app_without_top_level_command_rejects_variant_missing_command(tmp_path: Path) -> None:
    app_dir = _write_manifest(
        tmp_path / "missing_variant_cmd",
        "\n".join(
            [
                'app_id = "dev.luvatrix.missing_variant_cmd"',
                'protocol_version = "3"',
                "",
                "[runtime]",
                'kind = "process"',
                "",
                "[[variants]]",
                'id = "macos-arm64"',
                'os = ["macos"]',
                'command = ["./bin/app"]',
                "",
                "[[variants]]",
                'id = "linux-x86_64"',
                'os = ["linux"]',
            ]
        ),
    )

    with pytest.raises(ValueError, match="command"):
        _make_runtime().load_manifest(app_dir)


@pytest.mark.parametrize(
    "bad_command_toml",
    [
        "command = []",
        'command = "./bin/app"',
        'command = ["./bin/app", 123]',
        'command = ["./bin/app", "   "]',
        'command = ["../outside/bin"]',
        'command = ["./bin/../../evil"]',
        'command = ["bin\\\\..\\\\..\\\\evil.exe"]',
        'command = ["~/bin/evil"]',
        'command = ["."]',
        'command = ["./"]',
        'command = ["/usr/bin/../../etc/passwd"]',
    ],
)
def test_variant_command_rejects_invalid_and_escaping_paths(
    tmp_path: Path, bad_command_toml: str
) -> None:
    app_dir = _write_manifest(
        tmp_path / "bad_variant_cmd",
        "\n".join(
            [
                'app_id = "dev.luvatrix.bad_variant_cmd"',
                'protocol_version = "3"',
                "",
                "[runtime]",
                'kind = "process"',
                'command = ["python3", "worker.py"]',
                "",
                "[[variants]]",
                'id = "macos-arm64"',
                'os = ["macos"]',
                bad_command_toml,
            ]
        ),
    )

    with pytest.raises(ValueError, match="command"):
        _make_runtime().load_manifest(app_dir)


@pytest.mark.parametrize(
    "bad_command_toml",
    [
        'command = ["../outside/bin"]',
        'command = ["./bin/../../evil"]',
        'command = ["~/bin/evil"]',
        'command = ["."]',
        'command = ["/usr/bin/../../etc/passwd"]',
    ],
)
def test_runtime_command_rejects_path_escapes(tmp_path: Path, bad_command_toml: str) -> None:
    app_dir = _write_manifest(
        tmp_path / "bad_runtime_cmd",
        "\n".join(
            [
                'app_id = "dev.luvatrix.bad_runtime_cmd"',
                'protocol_version = "3"',
                "",
                "[runtime]",
                'kind = "process"',
                bad_command_toml,
            ]
        ),
    )

    with pytest.raises(ValueError, match="command"):
        _make_runtime().load_manifest(app_dir)


def test_runtime_command_preserves_absolute_interpreter_path_compatibility(tmp_path: Path) -> None:
    escaped_exe = sys.executable.replace("\\", "\\\\")
    app_dir = _write_manifest(
        tmp_path / "abs_python",
        "\n".join(
            [
                'app_id = "dev.luvatrix.abs_python"',
                'protocol_version = "3"',
                "",
                "[runtime]",
                'kind = "process"',
                f'command = ["{escaped_exe}", "-u", "worker.py"]',
            ]
        ),
    )

    manifest = _make_runtime().load_manifest(app_dir)
    assert manifest.process_command == [sys.executable, "-u", "worker.py"]


def test_resolve_variant_rejects_symlink_command_escaping_app_dir(tmp_path: Path) -> None:
    outside = tmp_path / "outside_bin"
    outside.write_text("#!/bin/sh\n", encoding="utf-8")

    app_dir = _write_manifest(
        tmp_path / "symlink_escape",
        "\n".join(
            [
                'app_id = "dev.luvatrix.symlink_escape"',
                'protocol_version = "3"',
                "",
                "[runtime]",
                'kind = "process"',
                "",
                "[[variants]]",
                'id = "linux-x86_64"',
                'os = ["linux"]',
                'command = ["./bin/linked"]',
            ]
        ),
    )
    (app_dir / "bin").mkdir()
    (app_dir / "bin" / "linked").symlink_to(outside)

    runtime = _make_runtime(host_os="linux", host_arch="x86_64")
    manifest = runtime.load_manifest(app_dir)
    with pytest.raises(ValueError, match="escapes app directory"):
        runtime.resolve_variant(app_dir, manifest)


# ---------------------------------------------------------------------------
# 5. Public API lazy exports & PWA config coexistence
# ---------------------------------------------------------------------------


def test_public_app_api_exports_install_and_sandbox_config_types() -> None:
    for name in ("AppInstallConfig", "AppSandboxConfig"):
        assert name in luvatrix_app_api.__all__
        cls = getattr(luvatrix_app_api, name)
        assert cls is not None


def test_manifest_preserves_web_pwa_fields_alongside_install_and_sandbox(tmp_path: Path) -> None:
    app_dir = _write_manifest(
        tmp_path / "full_manifest",
        "\n".join(
            [
                'app_id = "dev.luvatrix.full"',
                'protocol_version = "3"',
                'platform_support = ["macos", "web"]',
                "",
                "[runtime]",
                'kind = "process"',
                'command = ["./bin/full"]',
                "",
                "[runtime.sandbox]",
                "enabled = true",
                'profile = "strict"',
                'allow_read = ["assets"]',
                "",
                "[install]",
                'display_name = "Full App"',
                'bundle_id = "dev.luvatrix.app.full"',
                'titlebar_style = "hidden_inset"',
                "",
                "[web]",
                'short_name = "FullApp"',
                'theme_color = "#0f172a"',
                'background_color = "#1e293b"',
            ]
        ),
    )

    validation = check_app_install(app_dir, render="headless", host_os="macos", host_arch="arm64")
    assert validation.ok
    assert validation.manifest.web.short_name == "FullApp"
    assert validation.manifest.web.theme_color == "#0f172a"
    assert validation.manifest.web.background_color == "#1e293b"
    assert validation.manifest.install.display_name == "Full App"
    assert validation.manifest.install.titlebar_style == "hidden_inset"
    assert validation.manifest.sandbox.allow_read == ("assets",)
