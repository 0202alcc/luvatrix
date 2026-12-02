from __future__ import annotations

import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import stat
import struct
import subprocess
import sys
import zlib

import pytest

from luvatrix.app import load_app_manifest
from luvatrix_core.core.app_runtime import AppInstallConfig, AppManifest
from luvatrix_core.install.macos_bundle import (
    DEFAULT_EXECUTABLE_NAME,
    DEFAULT_ICON_FILENAME,
    LAUNCHER_SOURCE_PATH,
    MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME,
    MAX_COMPILED_LAUNCHER_BYTES,
    BundlePathEscapeError,
    LauncherBuildError,
    MacOSBundleError,
    MacOSBundleResult,
    build_info_plist,
    build_minimal_icns_bytes,
    default_macos_applications_dir,
    generate_macos_app_bundle,
    remove_macos_app_bundle,
    sanitize_bundle_identifier,
    serialize_info_plist,
    write_app_icon_icns,
)
from luvatrix_core.install.registry import InstallRegistry


def _make_minimal_png(width: int = 32, height: int = 32) -> bytes:
    """Create a minimal valid RGBA PNG byte payload using stdlib only."""

    def _chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    row = b"\x00" + (b"\x20\x60\xd0\xff" * width)
    idat = zlib.compress(row * height, level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )


def _write_app(
    app_dir: Path,
    *,
    app_id: str = "dev.luvatrix.sample",
    version: str = "1.2.3",
    display_name: str | None = "Sample App",
    bundle_id: str | None = None,
    icon: str | None = None,
    url_schemes: list[str] | None = None,
    background_agent: bool = False,
    extra_files: dict[str, bytes | str] | None = None,
) -> Path:
    app_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        f'app_id = "{app_id}"',
        'protocol_version = "3"',
        f'version = "{version}"',
        'entrypoint = "app_main:create"',
        'required_capabilities = ["window.write"]',
        "",
        "[install]",
    ]
    if display_name is not None:
        lines.append(f'display_name = "{display_name}"')
    if bundle_id is not None:
        lines.append(f'bundle_id = "{bundle_id}"')
    if icon is not None:
        lines.append(f'icon = "{icon}"')
    if url_schemes:
        lines.append(f"url_schemes = {json.dumps(url_schemes)}")
    if background_agent:
        lines.append("background_agent = true")

    (app_dir / "app.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (app_dir / "app_main.py").write_text("def create():\n    return object()\n", encoding="utf-8")

    for rel, content in (extra_files or {}).items():
        target = app_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")
    return app_dir


def _write_recording_runtime(script_path: Path, capture_file: Path) -> Path:
    """Create a tiny executable stub pretending to be the Luvatrix runtime CLI."""
    script_path.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        f"out = Path({str(capture_file)!r})\n"
        "payload = {\n"
        "    'argv': sys.argv[1:],\n"
        "    'install_root': os.environ.get('LUVATRIX_INSTALL_ROOT'),\n"
        "}\n"
        "out.write_text(json.dumps(payload), encoding='utf-8')\n",
        encoding="utf-8",
    )
    os.chmod(script_path, 0o755)
    return script_path


# ---------------------------------------------------------------------------
# 1. Lazy & torch-free import isolation
# ---------------------------------------------------------------------------


def test_macos_bundle_imports_without_torch_or_macos_platform_modules() -> None:
    code = (
        "import sys; "
        "import luvatrix_core.install.macos_bundle; "
        "assert 'torch' not in sys.modules, 'torch imported eagerly'; "
        "bad = [m for m in sys.modules if m.startswith(('luvatrix_core.platform', 'AppKit', 'Foundation', 'objc', 'Metal'))]; "
        "assert not bad, f'platform modules imported eagerly: {bad}'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


# ---------------------------------------------------------------------------
# 2. Default applications dir & bundle identifier sanitization
# ---------------------------------------------------------------------------


def test_default_macos_applications_dir(tmp_path: Path) -> None:
    home = tmp_path / "home"
    assert (
        default_macos_applications_dir(home=home, env={})
        == home / "Applications" / "Luvatrix Apps"
    )
    custom = tmp_path / "CustomApps"
    assert (
        default_macos_applications_dir(
            home=home,
            env={"LUVATRIX_MACOS_APPS_DIR": str(custom)},
        )
        == custom
    )


@pytest.mark.parametrize(
    ("raw_app_id", "expected"),
    [
        ("hello_world", "com.luvatrix.app.hello-world"),
        ("dev.alec.json_inspector", "com.luvatrix.app.dev.alec.json-inspector"),
        ("My Cool App! 2.0", "com.luvatrix.app.my-cool-app-2.0"),
        ("UPPER_Case--Name", "com.luvatrix.app.upper-case-name"),
        ("..a..b..c..", "com.luvatrix.app.a.b.c"),
    ],
)
def test_sanitize_bundle_identifier_produces_valid_apple_bundle_ids(
    raw_app_id: str,
    expected: str,
) -> None:
    result = sanitize_bundle_identifier(raw_app_id)
    assert result == expected
    assert re.fullmatch(r"com\.luvatrix\.app\.[a-z0-9-]+(?:\.[a-z0-9-]+)*", result)
    assert len(result) <= 255


def test_sanitize_bundle_identifier_truncates_long_ids_without_collision() -> None:
    long_a = "dev." + ("segment" * 45) + ".alpha"
    long_b = "dev." + ("segment" * 45) + ".beta"
    id_a = sanitize_bundle_identifier(long_a)
    id_b = sanitize_bundle_identifier(long_b)

    assert len(id_a) <= 255
    assert len(id_b) <= 255
    assert id_a != id_b
    assert id_a.startswith("com.luvatrix.app.")
    assert re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", id_a)


@pytest.mark.parametrize("bad_id", ["", "   ", "...", "///", "!!!", "bad\x00id"])
def test_sanitize_bundle_identifier_rejects_empty_or_null_inputs(bad_id: str) -> None:
    with pytest.raises(MacOSBundleError):
        sanitize_bundle_identifier(bad_id)


# ---------------------------------------------------------------------------
# 3. Info.plist building & XML validity
# ---------------------------------------------------------------------------


def test_build_info_plist_full_fields_and_xml_roundtrip(tmp_path: Path) -> None:
    src = _write_app(
        tmp_path / "bg_app",
        app_id="dev.luvatrix.tray_tool",
        version="2.4.1",
        display_name="Tray Tool",
        bundle_id=None,
        url_schemes=["lvx-tray", "Lvx.Helper"],
        background_agent=True,
    )
    registry = InstallRegistry(root_dir=tmp_path / "installed")
    record = registry.register_install(src)
    manifest = load_app_manifest(src)

    plist_dict = build_info_plist(manifest, record)
    xml_bytes = serialize_info_plist(plist_dict)
    parsed = plistlib.loads(xml_bytes)

    assert parsed["CFBundleDisplayName"] == "Tray Tool"
    assert parsed["CFBundleName"] == "Tray Tool"
    assert parsed["CFBundleIdentifier"] == "com.luvatrix.app.dev.luvatrix.tray-tool"
    assert parsed["CFBundleVersion"] == "2.4.1"
    assert parsed["CFBundleShortVersionString"] == "2.4.1"
    assert parsed["CFBundleExecutable"] == DEFAULT_EXECUTABLE_NAME
    assert parsed["CFBundlePackageType"] == "APPL"
    assert parsed["NSHighResolutionCapable"] is True
    assert parsed["LSUIElement"] is True
    assert parsed["CFBundleIconFile"] == DEFAULT_ICON_FILENAME
    assert parsed["LuvatrixAppContentHash"] == record.content_hash
    assert parsed["LuvatrixAppID"] == "dev.luvatrix.tray_tool"

    url_types = parsed["CFBundleURLTypes"]
    assert isinstance(url_types, list) and len(url_types) == 1
    assert url_types[0]["CFBundleURLName"] == "com.luvatrix.app.dev.luvatrix.tray-tool"
    assert url_types[0]["CFBundleURLSchemes"] == ["lvx-tray", "lvx.helper"]


def test_build_info_plist_defaults_lsuielement_false_and_honors_custom_bundle_id(
    tmp_path: Path,
) -> None:
    src = _write_app(
        tmp_path / "std_app",
        app_id="dev.luvatrix.editor",
        version="0.9.0",
        display_name="Luvatrix Editor",
        bundle_id="dev.alec.custom_editor",
        background_agent=False,
    )
    manifest = load_app_manifest(src)

    parsed = plistlib.loads(serialize_info_plist(build_info_plist(manifest)))
    assert parsed["CFBundleIdentifier"] == "dev.alec.custom-editor"
    assert parsed["LSUIElement"] is False
    assert "CFBundleURLTypes" not in parsed
    assert parsed["CFBundleVersion"] == "0.0.0"
    assert parsed["CFBundleShortVersionString"] == "0.0.0"


# ---------------------------------------------------------------------------
# 4. Minimal .icns icon generation, copying, & symlink/traversal rejection
# ---------------------------------------------------------------------------


def test_build_minimal_icns_bytes_has_valid_header_and_png_chunk() -> None:
    data = build_minimal_icns_bytes()
    assert data[:4] == b"icns"
    total_len = struct.unpack(">I", data[4:8])[0]
    assert total_len == len(data)
    assert len(data) > 16

    chunk_type = data[8:12]
    chunk_len = struct.unpack(">I", data[12:16])[0]
    assert chunk_type in (b"icp4", b"icp5", b"icp6", b"ic07", b"ic08", b"ic09", b"ic10")
    assert 8 + chunk_len == len(data)
    assert data[16:24] == b"\x89PNG\r\n\x1a\n"


def test_write_app_icon_icns_copies_icns_wraps_png_and_falls_back(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "assets").mkdir(parents=True)

    # 1. Existing valid .icns is copied directly.
    custom_icns = build_minimal_icns_bytes()
    (app_dir / "assets" / "custom.icns").write_bytes(custom_icns)
    out_icns = tmp_path / "out1.icns"
    write_app_icon_icns(out_icns, app_dir=app_dir, icon_rel_path="assets/custom.icns")
    assert out_icns.read_bytes() == custom_icns

    # 2. Valid .png is wrapped inside a valid .icns container.
    png_bytes = _make_minimal_png(32, 32)
    (app_dir / "assets" / "icon.png").write_bytes(png_bytes)
    out_png = tmp_path / "out2.icns"
    write_app_icon_icns(out_png, app_dir=app_dir, icon_rel_path="assets/icon.png")
    wrapped = out_png.read_bytes()
    assert wrapped[:4] == b"icns"
    assert struct.unpack(">I", wrapped[4:8])[0] == len(wrapped)
    assert wrapped[8:12] == b"icp5"
    assert wrapped[16:] == png_bytes

    # 3. Missing relative icon falls back cleanly to minimal valid generated .icns.
    out_fallback = tmp_path / "out3.icns"
    write_app_icon_icns(out_fallback, app_dir=app_dir, icon_rel_path="assets/missing.png")
    fb_bytes = out_fallback.read_bytes()
    assert fb_bytes[:4] == b"icns"
    assert struct.unpack(">I", fb_bytes[4:8])[0] == len(fb_bytes)


@pytest.mark.parametrize(
    "bad_icon_path",
    [
        "../outside.icns",
        "assets/../../outside.png",
        "/etc/passwd",
        "~/secret.png",
        "assets/bad\x00icon.png",
    ],
)
def test_write_app_icon_icns_rejects_path_traversal(
    tmp_path: Path,
    bad_icon_path: str,
) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    with pytest.raises(BundlePathEscapeError):
        write_app_icon_icns(tmp_path / "out.icns", app_dir=app_dir, icon_rel_path=bad_icon_path)


def test_write_app_icon_icns_rejects_symlink_escape(tmp_path: Path) -> None:
    outside_icon = tmp_path / "secret.icns"
    outside_icon.write_bytes(build_minimal_icns_bytes())

    app_dir = tmp_path / "app"
    (app_dir / "assets").mkdir(parents=True)
    (app_dir / "assets" / "leak.icns").symlink_to(outside_icon)

    with pytest.raises(BundlePathEscapeError):
        write_app_icon_icns(tmp_path / "out.icns", app_dir=app_dir, icon_rel_path="assets/leak.icns")

    # Also reject symlinked parent directory escaping app_dir.
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "icon.png").write_bytes(_make_minimal_png(32, 32))
    (app_dir / "linked_assets").symlink_to(outside_dir)

    with pytest.raises(BundlePathEscapeError):
        write_app_icon_icns(
            tmp_path / "out2.icns",
            app_dir=app_dir,
            icon_rel_path="linked_assets/icon.png",
        )


# ---------------------------------------------------------------------------
# 5. Atomic .app bundle generation, overwrite, removal, & path security
# ---------------------------------------------------------------------------


def test_generate_overwrite_and_remove_macos_app_bundle(tmp_path: Path) -> None:
    src = _write_app(
        tmp_path / "src_v1",
        app_id="dev.luvatrix.notes",
        version="1.0.0",
        display_name="Luvatrix Notes",
        icon="assets/icon.png",
        url_schemes=["lvx-notes"],
        extra_files={"assets/icon.png": _make_minimal_png(128, 128)},
    )
    registry = InstallRegistry(root_dir=tmp_path / "installed")
    rec1 = registry.register_install(src)
    manifest1 = load_app_manifest(src)

    apps_dir = tmp_path / "Applications" / "Luvatrix Apps"
    capture_file = tmp_path / "capture.json"
    runtime_exe = _write_recording_runtime(tmp_path / "fake-luvatrix", capture_file)

    res1 = generate_macos_app_bundle(
        manifest1,
        rec1,
        applications_dir=apps_dir,
        runtime_executable=runtime_exe,
        install_root=registry.root_dir,
        compile_launcher=False,
    )
    assert isinstance(res1, MacOSBundleResult)
    assert res1.bundle_path == apps_dir / "Luvatrix Notes.app"
    assert res1.bundle_path.is_dir()
    assert res1.info_plist_path == res1.bundle_path / "Contents" / "Info.plist"
    assert res1.executable_path == res1.bundle_path / "Contents" / "MacOS" / DEFAULT_EXECUTABLE_NAME
    assert (
        res1.launcher_config_path
        == res1.bundle_path / "Contents" / "Resources" / MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME
    )
    assert res1.icon_path == res1.bundle_path / "Contents" / "Resources" / DEFAULT_ICON_FILENAME
    assert res1.pkginfo_path.read_bytes() == b"APPL????"
    assert res1.launcher_kind == "posix_stub"

    # Executable permissions 0o755.
    if os.name == "posix":
        assert stat.S_IMODE(res1.executable_path.stat().st_mode) == 0o755

    # Plist XML is valid and matches v1.
    plist_v1 = plistlib.loads(res1.info_plist_path.read_bytes())
    assert plist_v1["CFBundleVersion"] == "1.0.0"
    assert plist_v1["CFBundleIdentifier"] == "com.luvatrix.app.dev.luvatrix.notes"
    assert plist_v1["CFBundleURLTypes"][0]["CFBundleURLSchemes"] == ["lvx-notes"]

    # Icon has icns header magic.
    icon_bytes = res1.icon_path.read_bytes()
    assert icon_bytes[:4] == b"icns"
    assert struct.unpack(">I", icon_bytes[4:8])[0] == len(icon_bytes)

    # No leftover temp directories in apps_dir.
    assert [p.name for p in apps_dir.iterdir()] == ["Luvatrix Notes.app"]

    # Clean atomic overwrite with v2 replaces contents cleanly.
    src_v2 = _write_app(
        tmp_path / "src_v2",
        app_id="dev.luvatrix.notes",
        version="2.0.0",
        display_name="Luvatrix Notes",
        background_agent=True,
    )
    rec2 = registry.apply_update("dev.luvatrix.notes", src_v2)
    manifest2 = load_app_manifest(src_v2)

    res2 = generate_macos_app_bundle(
        manifest2,
        rec2,
        applications_dir=apps_dir,
        runtime_executable=runtime_exe,
        install_root=registry.root_dir,
        compile_launcher=False,
    )
    assert res2.bundle_path == res1.bundle_path
    plist_v2 = plistlib.loads(res2.info_plist_path.read_bytes())
    assert plist_v2["CFBundleVersion"] == "2.0.0"
    assert plist_v2["LSUIElement"] is True
    assert [p.name for p in apps_dir.iterdir()] == ["Luvatrix Notes.app"]

    # Clean removal deletes bundle and returns True; second removal returns False.
    assert remove_macos_app_bundle(res2.bundle_path, applications_dir=apps_dir) is True
    assert not res2.bundle_path.exists()
    assert remove_macos_app_bundle(res2.bundle_path, applications_dir=apps_dir) is False
    with pytest.raises(FileNotFoundError):
        remove_macos_app_bundle(res2.bundle_path, applications_dir=apps_dir, missing_ok=False)


@pytest.mark.parametrize(
    "bad_name",
    [
        "../Evil",
        "sub/dir",
        "sub\\dir",
        "..",
        ".",
        "",
        "   ",
        "Bad\x00Name",
    ],
)
def test_generate_bundle_rejects_malicious_app_names(tmp_path: Path, bad_name: str) -> None:
    manifest = AppManifest(
        app_id="dev.luvatrix.valid",
        protocol_version="3",
        entrypoint="app_main:create",
        required_capabilities=["window.write"],
        optional_capabilities=[],
        platform_support=["macos"],
        variants=[],
        install=AppInstallConfig(display_name=bad_name),
    )
    with pytest.raises(BundlePathEscapeError):
        generate_macos_app_bundle(
            manifest,
            applications_dir=tmp_path / "Apps",
            runtime_executable=sys.executable,
            compile_launcher=False,
        )


def test_generate_and_remove_reject_symlink_bundle_and_escape(tmp_path: Path) -> None:
    apps_dir = tmp_path / "Apps"
    apps_dir.mkdir()
    outside = tmp_path / "precious_target"
    outside.mkdir()
    (outside / "keep.txt").write_text("important", encoding="utf-8")

    # Symlink placed where the .app bundle would go.
    symlink_bundle = apps_dir / "Hijack App.app"
    symlink_bundle.symlink_to(outside)

    src = _write_app(tmp_path / "src", app_id="dev.luvatrix.hijack", display_name="Hijack App")
    manifest = load_app_manifest(src)

    with pytest.raises(BundlePathEscapeError):
        generate_macos_app_bundle(
            manifest,
            applications_dir=apps_dir,
            runtime_executable=sys.executable,
            compile_launcher=False,
        )

    with pytest.raises(BundlePathEscapeError):
        remove_macos_app_bundle(symlink_bundle, applications_dir=apps_dir)

    # Reject removing path outside applications_dir or non-.app path.
    outside_bundle = tmp_path / "Outside.app"
    outside_bundle.mkdir()
    with pytest.raises(BundlePathEscapeError):
        remove_macos_app_bundle(outside_bundle, applications_dir=apps_dir)

    non_bundle = apps_dir / "not_an_app"
    non_bundle.mkdir()
    with pytest.raises(BundlePathEscapeError):
        remove_macos_app_bundle(non_bundle, applications_dir=apps_dir)

    # Precious directory untouched.
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "important"


# ---------------------------------------------------------------------------
# 6. Launcher stub execution & argument forwarding (shell-injection safe)
# ---------------------------------------------------------------------------


def test_posix_launcher_stub_executes_and_forwards_args_safely(tmp_path: Path) -> None:
    src = _write_app(tmp_path / "app_src", app_id="dev.luvatrix.runner", display_name="Runner")
    manifest = load_app_manifest(src)
    apps_dir = tmp_path / "Apps"
    capture_file = tmp_path / "invoked.json"
    marker_file = tmp_path / "should_not_exist"
    runtime_exe = _write_recording_runtime(tmp_path / "luvatrix-cli", capture_file)
    install_root = tmp_path / "custom_install_root"

    res = generate_macos_app_bundle(
        manifest,
        applications_dir=apps_dir,
        runtime_executable=runtime_exe,
        runtime_args=("--pre-arg",),
        extra_args=("--render", "headless"),
        install_root=install_root,
        compile_launcher=False,
    )

    # Invoke launcher with spaces, shell metacharacters, and macOS -psn_* LaunchServices arg.
    env = dict(os.environ)
    env.pop("LUVATRIX_INSTALL_ROOT", None)
    proc = subprocess.run(
        [
            str(res.executable_path),
            "-psn_0_123456",
            "--open-url",
            "lvx-runner://item/42?q=a b",
            f"safe; touch {marker_file}",
            "$(echo nope)",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert not marker_file.exists()

    recorded = json.loads(capture_file.read_text(encoding="utf-8"))
    assert recorded["argv"] == [
        "--pre-arg",
        "run-app",
        "--installed",
        "dev.luvatrix.runner",
        "--render",
        "headless",
        "--open-url",
        "lvx-runner://item/42?q=a b",
        f"safe; touch {marker_file}",
        "$(echo nope)",
    ]
    assert recorded["install_root"] == str(install_root.resolve())


def test_posix_launcher_stub_rejects_tampered_config(tmp_path: Path) -> None:
    src = _write_app(tmp_path / "app_src", app_id="dev.luvatrix.guard", display_name="Guard")
    manifest = load_app_manifest(src)
    capture_file = tmp_path / "invoked.json"
    runtime_exe = _write_recording_runtime(tmp_path / "luvatrix-cli", capture_file)

    res = generate_macos_app_bundle(
        manifest,
        applications_dir=tmp_path / "Apps",
        runtime_executable=runtime_exe,
        compile_launcher=False,
    )

    # 1. Tamper runtime_executable to a relative path -> rejected.
    cfg = json.loads(res.launcher_config_path.read_text(encoding="utf-8"))
    cfg["runtime_executable"] = "./relative/path"
    res.launcher_config_path.write_text(json.dumps(cfg), encoding="utf-8")
    proc1 = subprocess.run([str(res.executable_path)], capture_output=True, text=True, check=False)
    assert proc1.returncode != 0
    assert not capture_file.exists()

    # 2. Tamper runtime_executable with '..' traversal -> rejected.
    cfg["runtime_executable"] = f"{tmp_path}/../bin/sh"
    res.launcher_config_path.write_text(json.dumps(cfg), encoding="utf-8")
    proc2 = subprocess.run([str(res.executable_path)], capture_output=True, text=True, check=False)
    assert proc2.returncode != 0

    # 3. Tamper app_id with shell/traversal chars -> rejected.
    cfg["runtime_executable"] = str(runtime_exe)
    cfg["app_id"] = "../evil;id"
    res.launcher_config_path.write_text(json.dumps(cfg), encoding="utf-8")
    proc3 = subprocess.run([str(res.executable_path)], capture_output=True, text=True, check=False)
    assert proc3.returncode != 0

    # 4. Replace config with symlink -> rejected.
    outside_cfg = tmp_path / "outside.json"
    cfg["app_id"] = "dev.luvatrix.guard"
    outside_cfg.write_text(json.dumps(cfg), encoding="utf-8")
    res.launcher_config_path.unlink()
    res.launcher_config_path.symlink_to(outside_cfg)
    proc4 = subprocess.run([str(res.executable_path)], capture_output=True, text=True, check=False)
    assert proc4.returncode != 0


# ---------------------------------------------------------------------------
# 7. Native C launcher.c safety, compilation (<100 KB), & execution
# ---------------------------------------------------------------------------


def test_native_c_launcher_source_has_no_shell_apis() -> None:
    assert LAUNCHER_SOURCE_PATH.is_file()
    source = LAUNCHER_SOURCE_PATH.read_text(encoding="utf-8")
    assert "execv(" in source
    assert "system(" not in source
    assert "popen(" not in source
    assert "execvp(" not in source
    assert "execlp(" not in source


def test_compile_launcher_missing_compiler_raises_without_partial_bundle(tmp_path: Path) -> None:
    src = _write_app(tmp_path / "app_src", app_id="dev.luvatrix.failbuild", display_name="FailBuild")
    manifest = load_app_manifest(src)
    apps_dir = tmp_path / "Apps"

    with pytest.raises(LauncherBuildError):
        generate_macos_app_bundle(
            manifest,
            applications_dir=apps_dir,
            runtime_executable=sys.executable,
            compile_launcher=True,
            clang_path="/nonexistent/clang-compiler",
        )
    assert not (apps_dir / "FailBuild.app").exists()
    assert not apps_dir.exists() or list(apps_dir.iterdir()) == []


@pytest.mark.skipif(shutil.which("clang") is None, reason="clang not available in test environment")
def test_native_c_launcher_compiles_under_100kb_and_execs_safely(tmp_path: Path) -> None:
    src = _write_app(tmp_path / "app_src", app_id="dev.luvatrix.native", display_name="Native Launcher")
    manifest = load_app_manifest(src)
    apps_dir = tmp_path / "Apps"
    capture_file = tmp_path / "native_invoked.json"
    marker_file = tmp_path / "native_pwned"
    runtime_exe = _write_recording_runtime(tmp_path / "luvatrix-bin", capture_file)
    install_root = tmp_path / "native_root"

    res = generate_macos_app_bundle(
        manifest,
        applications_dir=apps_dir,
        runtime_executable=runtime_exe,
        runtime_args=("--native-pre",),
        extra_args=("--render", "headless"),
        install_root=install_root,
        compile_launcher=True,
    )
    assert res.launcher_kind == "native"
    assert 0 < res.launcher_size_bytes < MAX_COMPILED_LAUNCHER_BYTES
    # Binary executable, not a #! shell script.
    assert not res.executable_path.read_bytes().startswith(b"#!")

    env = dict(os.environ)
    env.pop("LUVATRIX_INSTALL_ROOT", None)
    proc = subprocess.run(
        [
            str(res.executable_path),
            "-psn_0_999",
            "--url",
            "lvx-native://open?k=v",
            f"arg; touch {marker_file}",
            "$(whoami)",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert not marker_file.exists()

    recorded = json.loads(capture_file.read_text(encoding="utf-8"))
    assert recorded["argv"] == [
        "--native-pre",
        "run-app",
        "--installed",
        "dev.luvatrix.native",
        "--render",
        "headless",
        "--url",
        "lvx-native://open?k=v",
        f"arg; touch {marker_file}",
        "$(whoami)",
    ]
    assert recorded["install_root"] == str(install_root.resolve())

    # Tampered runtime_executable with '..' traversal is rejected by C launcher.
    cfg = json.loads(res.launcher_config_path.read_text(encoding="utf-8"))
    cfg["runtime_executable"] = f"{tmp_path}/../bin/sh"
    res.launcher_config_path.write_text(json.dumps(cfg), encoding="utf-8")
    bad_proc = subprocess.run([str(res.executable_path)], capture_output=True, text=True, check=False)
    assert bad_proc.returncode != 0

    # Tampered app_id is rejected by C launcher.
    cfg["runtime_executable"] = str(runtime_exe)
    cfg["app_id"] = "../evil;id"
    res.launcher_config_path.write_text(json.dumps(cfg), encoding="utf-8")
    bad_id_proc = subprocess.run([str(res.executable_path)], capture_output=True, text=True, check=False)
    assert bad_id_proc.returncode != 0

    # Symlinked luvatrix-app.json is rejected by C launcher (O_NOFOLLOW + lstat).
    outside_cfg = tmp_path / "outside_native.json"
    cfg["app_id"] = "dev.luvatrix.native"
    outside_cfg.write_text(json.dumps(cfg), encoding="utf-8")
    res.launcher_config_path.unlink()
    res.launcher_config_path.symlink_to(outside_cfg)
    symlink_proc = subprocess.run([str(res.executable_path)], capture_output=True, text=True, check=False)
    assert symlink_proc.returncode != 0


def test_darwin_auto_mode_falls_back_to_stub_when_clang_missing_and_rejects_oversized_binary(
    tmp_path: Path,
) -> None:
    src = _write_app(tmp_path / "app_src", app_id="dev.luvatrix.fallback", display_name="Fallback App")
    manifest = load_app_manifest(src)
    apps_dir = tmp_path / "Apps"

    # Auto mode on darwin with unavailable clang falls back cleanly to POSIX stub.
    res = generate_macos_app_bundle(
        manifest,
        applications_dir=apps_dir,
        runtime_executable=sys.executable,
        platform_name="darwin",
        compile_launcher=None,
        clang_path="/nonexistent/clang",
    )
    assert res.launcher_kind == "posix_stub"
    assert res.bundle_path.is_dir()

    # Oversized compiled binary (>= 100 KB) is rejected without clobbering existing bundle.
    fake_clang = tmp_path / "fake-clang"
    fake_clang.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "from pathlib import Path\n"
        "out_idx = sys.argv.index('-o') + 1\n"
        f"Path(sys.argv[out_idx]).write_bytes(b'X' * ({MAX_COMPILED_LAUNCHER_BYTES} + 16))\n",
        encoding="utf-8",
    )
    os.chmod(fake_clang, 0o755)

    v1_plist_before = res.info_plist_path.read_bytes()
    with pytest.raises(LauncherBuildError, match="102400"):
        generate_macos_app_bundle(
            manifest,
            applications_dir=apps_dir,
            runtime_executable=sys.executable,
            version="9.9.9",
            compile_launcher=True,
            clang_path=fake_clang,
        )

    # Existing v1 bundle remains completely intact and no .tmp dirs remain.
    assert res.info_plist_path.read_bytes() == v1_plist_before
    assert [p.name for p in apps_dir.iterdir()] == ["Fallback App.app"]


def test_generate_macos_app_bundle_defaults_render_to_macos_metal_and_allows_override(
    tmp_path: Path,
) -> None:
    import main as cli_main

    src = _write_app(tmp_path / "app_src", app_id="dev.luvatrix.gui", display_name="GUI App")
    manifest = load_app_manifest(src)
    capture_file = tmp_path / "gui_invoked.json"
    runtime_exe = _write_recording_runtime(tmp_path / "luvatrix-cli", capture_file)

    # 1. Default bundle writes --render macos-metal into extra_args.
    res_default = generate_macos_app_bundle(
        manifest,
        applications_dir=tmp_path / "AppsDefault",
        runtime_executable=runtime_exe,
        compile_launcher=False,
    )
    cfg_default = json.loads(res_default.launcher_config_path.read_text(encoding="utf-8"))
    assert cfg_default["extra_args"] == ["--render", "macos-metal"]

    # Launching with no runtime args (LaunchServices double-click / `open *.app`) passes --render macos-metal.
    proc_gui = subprocess.run(
        [str(res_default.executable_path), "-psn_0_4242"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_gui.returncode == 0, proc_gui.stderr
    recorded_gui = json.loads(capture_file.read_text(encoding="utf-8"))
    assert recorded_gui["argv"] == ["run-app", "--installed", "dev.luvatrix.gui", "--render", "macos-metal"]
    parsed_gui = cli_main.build_parser().parse_args(recorded_gui["argv"])
    assert parsed_gui.render == "macos-metal"

    # Runtime --render headless (e.g. `open App.app --args --render headless`) overrides extra_args.
    proc_override = subprocess.run(
        [str(res_default.executable_path), "--render", "headless", "--ticks", "1"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_override.returncode == 0, proc_override.stderr
    recorded_override = json.loads(capture_file.read_text(encoding="utf-8"))
    assert recorded_override["argv"] == [
        "run-app",
        "--installed",
        "dev.luvatrix.gui",
        "--render",
        "macos-metal",
        "--render",
        "headless",
        "--ticks",
        "1",
    ]
    parsed_override = cli_main.build_parser().parse_args(recorded_override["argv"])
    assert parsed_override.render == "headless"
    assert parsed_override.ticks == 1

    # 2. Extra args without --render still receive the macos-metal default.
    res_fps = generate_macos_app_bundle(
        manifest,
        applications_dir=tmp_path / "AppsFps",
        runtime_executable=runtime_exe,
        extra_args=("--fps", "60"),
        compile_launcher=False,
    )
    cfg_fps = json.loads(res_fps.launcher_config_path.read_text(encoding="utf-8"))
    assert cfg_fps["extra_args"] == ["--render", "macos-metal", "--fps", "60"]

    # 3. Explicit --render override (split or equals form) is respected without duplication.
    res_scene = generate_macos_app_bundle(
        manifest,
        applications_dir=tmp_path / "AppsScene",
        runtime_executable=runtime_exe,
        extra_args=("--render", "macos-scene"),
        compile_launcher=False,
    )
    cfg_scene = json.loads(res_scene.launcher_config_path.read_text(encoding="utf-8"))
    assert cfg_scene["extra_args"] == ["--render", "macos-scene"]

    res_eq = generate_macos_app_bundle(
        manifest,
        applications_dir=tmp_path / "AppsEq",
        runtime_executable=runtime_exe,
        extra_args=("--render=headless",),
        compile_launcher=False,
    )
    cfg_eq = json.loads(res_eq.launcher_config_path.read_text(encoding="utf-8"))
    assert cfg_eq["extra_args"] == ["--render=headless"]


