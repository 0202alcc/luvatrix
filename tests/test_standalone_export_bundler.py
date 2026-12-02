from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import stat
import struct
import subprocess
import sys
import zlib

import pytest

from luvatrix_core.install.exporter import (
    STANDALONE_LAUNCHER_SCHEMA_VERSION,
    StandaloneExportError,
    StandaloneExportOptions,
    StandaloneExportResult,
    export_standalone_app,
)
from luvatrix_core.install.lvx_archive import (
    HmacSha256LvxSigner,
    HmacSha256LvxVerifier,
    LvxSignatureError,
    verify_lvx,
)
from luvatrix_core.install.package_sync import (
    RUNTIME_MANIFEST_FILENAME,
    PackageSyncError,
    PrunedRuntimeVerificationError,
    RuntimeManifest,
    StageRuntimeResult,
    detect_host_runtime_source,
    stage_pruned_runtime,
    verify_pruned_runtime,
)
from luvatrix_core.install.snapshot import verify_snapshot_integrity
import main as cli_main

REPO_ROOT = Path(__file__).resolve().parents[1]
HELLO_WORLD_DIR = REPO_ROOT / "examples" / "hello_world"


def _make_png_bytes(size: int = 64) -> bytes:
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    row = b"\x00" + (b"\x10\x20\x30\xff" * size)
    idat = zlib.compress(row * size, level=6)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _write_fixture_app(
    app_dir: Path,
    *,
    app_id: str = "dev.luvatrix.standalone_fixture",
    version: str = "1.2.3",
    display_name: str = "Fixture Standalone",
    with_icon: bool = True,
    with_junk: bool = True,
) -> Path:
    app_dir.mkdir(parents=True, exist_ok=True)
    icon_line = 'icon = "assets/icon.png"\n' if with_icon else ""
    (app_dir / "app.toml").write_text(
        f'app_id = "{app_id}"\n'
        'protocol_version = "3"\n'
        f'version = "{version}"\n'
        'entrypoint = "app_main:create"\n'
        'required_capabilities = ["window.write"]\n'
        "\n"
        "[display]\n"
        f'title = "{display_name}"\n'
        "native_width = 64\n"
        "native_height = 64\n"
        f"{icon_line}\n"
        "[install]\n"
        f'display_name = "{display_name}"\n',
        encoding="utf-8",
    )
    (app_dir / "app_main.py").write_text(
        "class _FixtureApp:\n"
        "    def init(self, ctx):\n"
        "        self.ticks = 0\n"
        "    def loop(self, ctx, dt):\n"
        "        self.ticks += 1\n"
        "    def stop(self, ctx):\n"
        "        pass\n"
        "\n"
        "def create():\n"
        "    return _FixtureApp()\n",
        encoding="utf-8",
    )
    if with_icon:
        assets = app_dir / "assets"
        assets.mkdir(parents=True, exist_ok=True)
        (assets / "icon.png").write_bytes(_make_png_bytes(64))
    if with_junk:
        (app_dir / ".git").mkdir(exist_ok=True)
        (app_dir / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (app_dir / "__pycache__").mkdir(exist_ok=True)
        (app_dir / "__pycache__" / "app_main.cpython-314.pyc").write_bytes(b"\x00\x01")
        (app_dir / ".venv" / "bin").mkdir(parents=True, exist_ok=True)
        (app_dir / ".venv" / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")
    return app_dir


def _build_synthetic_host_repo(repo_dir: Path) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "main.py").write_text("def main():\n    return 0\n", encoding="utf-8")
    (repo_dir / "pyproject.toml").write_text('[project]\nname = "luvatrix"\nversion = "0.2.11"\n', encoding="utf-8")

    # Legitimate runtime packages
    (repo_dir / "luvatrix").mkdir()
    (repo_dir / "luvatrix" / "__init__.py").write_text("", encoding="utf-8")
    (repo_dir / "luvatrix" / "app.py").write_text("PUBLIC_API = True\n", encoding="utf-8")

    (repo_dir / "luvatrix_core" / "core").mkdir(parents=True)
    (repo_dir / "luvatrix_core" / "__init__.py").write_text("", encoding="utf-8")
    (repo_dir / "luvatrix_core" / "core" / "runtime.py").write_text("CORE = True\n", encoding="utf-8")
    (repo_dir / "luvatrix_core" / "platform" / "macos").mkdir(parents=True)
    (repo_dir / "luvatrix_core" / "platform" / "macos" / "window.py").write_text("MACOS = True\n", encoding="utf-8")

    (repo_dir / "luvatrix_ui").mkdir()
    (repo_dir / "luvatrix_ui" / "__init__.py").write_text("UI = True\n", encoding="utf-8")

    (repo_dir / "luvatrix_plot").mkdir()
    (repo_dir / "luvatrix_plot" / "__init__.py").write_text("PLOT = True\n", encoding="utf-8")

    # Forbidden bloat directories & files
    bloat_files = [
        "torch/__init__.py",
        "torch/nn/functional.py",
        "torchvision/__init__.py",
        "torchaudio/__init__.py",
        "tests/test_sample.py",
        "examples/hello_world/app.toml",
        ".git/HEAD",
        ".venv/lib/python3.14/site-packages/torch/__init__.py",
        "docs/spec.md",
        "tools/perf/harness.py",
        "luvatrix_core/__pycache__/mod.cpython-314.pyc",
        "luvatrix_core/stale.pyc",
        "luvatrix_core/platform/ios/runner.py",
        "luvatrix_core/platform/android/runner.py",
        "luvatrix_core/templates/native/ios/AppDelegate.swift",
        "luvatrix_core/templates/native/android/MainActivity.kt",
        "luvatrix_core/torch/leak.py",
    ]
    for rel in bloat_files:
        p = repo_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("# bloat\n", encoding="utf-8")
    return repo_dir


def _run_cli_inproc(argv: list[str]) -> tuple[int, str, str]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    exit_code = 0
    with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
        try:
            cli_main.main(argv)
        except SystemExit as exc:
            if exc.code is None:
                exit_code = 0
            elif isinstance(exc.code, int):
                exit_code = exc.code
            else:
                stderr_buf.write(str(exc.code) + "\n")
                exit_code = 1
    return exit_code, stdout_buf.getvalue(), stderr_buf.getvalue()


def _run_cli_subprocess(args: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "main.py"), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        env=merged_env,
    )


# ---------------------------------------------------------------------------
# 1. Pruned runtime assembly & verification (package_sync.py)
# ---------------------------------------------------------------------------


def test_stage_pruned_runtime_excludes_all_bloat_and_writes_manifest(tmp_path: Path) -> None:
    fake_repo = _build_synthetic_host_repo(tmp_path / "repo")
    target_runtime = tmp_path / "staged" / "runtime"

    result = stage_pruned_runtime(target_runtime, source_root=fake_repo)
    assert isinstance(result, StageRuntimeResult)
    assert result.runtime_dir == target_runtime
    assert result.manifest_path == target_runtime / RUNTIME_MANIFEST_FILENAME
    assert result.manifest_path.is_file()
    assert isinstance(result.manifest, RuntimeManifest)
    assert result.manifest.torch_free is True

    # Core payload files present
    for expected in (
        "main.py",
        "pyproject.toml",
        "luvatrix/app.py",
        "luvatrix_core/core/runtime.py",
        "luvatrix_core/platform/macos/window.py",
        "luvatrix_ui/__init__.py",
        "luvatrix_plot/__init__.py",
    ):
        assert (target_runtime / expected).is_file(), f"missing expected runtime file {expected}"
        assert expected in result.manifest.files

    # Forbidden bloat completely excluded
    for forbidden in (
        "torch",
        "torchvision",
        "torchaudio",
        "tests",
        "examples",
        ".git",
        ".venv",
        "docs",
        "tools",
        "luvatrix_core/__pycache__",
        "luvatrix_core/stale.pyc",
        "luvatrix_core/platform/ios",
        "luvatrix_core/platform/android",
        "luvatrix_core/templates/native/ios",
        "luvatrix_core/templates/native/android",
        "luvatrix_core/torch",
    ):
        assert not (target_runtime / forbidden).exists(), f"forbidden bloat leaked into runtime: {forbidden}"

    # Verify runtime-manifest.json schema, sorting, hashes, and total_bytes
    raw_manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    assert raw_manifest["torch_free"] is True
    assert list(raw_manifest["files"].keys()) == sorted(raw_manifest["files"].keys())
    assert raw_manifest["file_count"] == len(raw_manifest["files"])
    assert RUNTIME_MANIFEST_FILENAME not in raw_manifest["files"]

    recomputed_total = 0
    for rel, digest in raw_manifest["files"].items():
        data = (target_runtime / rel).read_bytes()
        recomputed_total += len(data)
        assert digest == hashlib.sha256(data).hexdigest()
    assert raw_manifest["total_bytes"] == recomputed_total


@pytest.mark.parametrize(
    "bloat_relpath",
    [
        "torch/__init__.py",
        "torchvision/transforms.py",
        "torchaudio/load.py",
        "tests/test_unit.py",
        "examples/demo/app.toml",
        ".git/config",
        ".venv/pyvenv.cfg",
        "luvatrix_core/__pycache__/x.pyc",
        "luvatrix_core/orphan.pyc",
        "luvatrix_core/platform/ios/runner.py",
        "luvatrix_core/platform/android/runner.py",
        "docs/architecture.md",
        "tools/build.py",
    ],
)
def test_verify_pruned_runtime_rejects_forbidden_bloat(tmp_path: Path, bloat_relpath: str) -> None:
    runtime_dir = tmp_path / "runtime"
    (runtime_dir / "luvatrix_core").mkdir(parents=True)
    (runtime_dir / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (runtime_dir / "luvatrix_core" / "__init__.py").write_text("", encoding="utf-8")

    bad_path = runtime_dir / bloat_relpath
    bad_path.parent.mkdir(parents=True, exist_ok=True)
    bad_path.write_text("forbidden\n", encoding="utf-8")

    with pytest.raises(PrunedRuntimeVerificationError):
        verify_pruned_runtime(runtime_dir)


def test_verify_pruned_runtime_is_deterministic_and_rejects_symlink_escape(tmp_path: Path) -> None:
    runtime_dir = tmp_path / "runtime"
    (runtime_dir / "luvatrix").mkdir(parents=True)
    (runtime_dir / "main.py").write_text("x = 1\n", encoding="utf-8")
    (runtime_dir / "luvatrix" / "__init__.py").write_text("y = 2\n", encoding="utf-8")

    m1 = verify_pruned_runtime(runtime_dir, write_manifest=True)
    bytes_1 = (runtime_dir / RUNTIME_MANIFEST_FILENAME).read_bytes()
    m2 = verify_pruned_runtime(runtime_dir, write_manifest=True)
    bytes_2 = (runtime_dir / RUNTIME_MANIFEST_FILENAME).read_bytes()

    assert bytes_1 == bytes_2
    assert m1.files == m2.files
    assert m1.total_bytes == m2.total_bytes

    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (runtime_dir / "escape.py").symlink_to(outside)
    with pytest.raises(PackageSyncError):
        verify_pruned_runtime(runtime_dir, write_manifest=False)


def test_stage_pruned_runtime_from_real_host_repo(tmp_path: Path) -> None:
    detected = detect_host_runtime_source()
    assert (detected / "main.py").is_file()
    assert (detected / "luvatrix_core").is_dir()

    target = tmp_path / "real_runtime"
    result = stage_pruned_runtime(target)
    assert result.manifest.torch_free is True
    assert result.manifest.file_count > 10
    assert result.manifest.total_bytes > 0
    assert (target / "main.py").is_file()
    assert (target / "luvatrix" / "app.py").is_file()
    assert (target / "luvatrix_core" / "core" / "app_runtime.py").is_file()
    assert not (target / "luvatrix_core" / "platform" / "ios").exists()
    assert not (target / "luvatrix_core" / "platform" / "android").exists()
    assert not (target / "tests").exists()
    assert not (target / "examples").exists()
    assert not (target / ".git").exists()
    assert not (target / ".venv").exists()
    assert not (target / "torch").exists()


# ---------------------------------------------------------------------------
# 2. Standalone .app export, relocatability, and live relocated execution
# ---------------------------------------------------------------------------


def test_export_standalone_app_hello_world_bundle_structure(tmp_path: Path) -> None:
    export_dir = tmp_path / "export_out"
    bundle_out = export_dir / "Hello World App.app"

    result = export_standalone_app(HELLO_WORLD_DIR, bundle_out, format="app")
    assert isinstance(result, StandaloneExportResult)
    assert result.format == "app"
    assert result.standalone is True
    assert result.output_path == bundle_out
    assert result.app_id == "examples.hello_world"
    assert result.bundle_path == bundle_out
    assert result.runtime_manifest is not None
    assert result.runtime_manifest.torch_free is True

    # Info.plist & PkgInfo
    plist_path = bundle_out / "Contents" / "Info.plist"
    assert plist_path.is_file()
    plist = plistlib.loads(plist_path.read_bytes())
    assert plist["CFBundleDisplayName"] == "Hello World App"
    assert plist["CFBundlePackageType"] == "APPL"
    assert plist["LuvatrixAppID"] == "examples.hello_world"
    assert plist["LuvatrixStandalone"] is True
    assert plist["LuvatrixAppContentHash"] == result.snapshot_sha256
    assert (bundle_out / "Contents" / "PkgInfo").read_bytes() == b"APPL????"

    # Icon
    icon_path = bundle_out / "Contents" / "Resources" / plist["CFBundleIconFile"]
    assert icon_path.is_file()
    assert icon_path.read_bytes()[:4] == b"icns"

    # Pinned app snapshot integrity
    bundled_app = bundle_out / "Contents" / "Resources" / "app"
    assert bundled_app.is_dir()
    snap_check = verify_snapshot_integrity(bundled_app, result.snapshot_sha256, require_provenance=False)
    assert snap_check.ok, snap_check.reason

    # Pruned runtime integrity
    bundled_runtime = bundle_out / "Contents" / "Resources" / "runtime"
    assert bundled_runtime.is_dir()
    rt_manifest = verify_pruned_runtime(bundled_runtime, write_manifest=False)
    assert rt_manifest.torch_free is True
    assert (bundled_runtime / RUNTIME_MANIFEST_FILENAME).is_file()

    # Relocatable luvatrix-app.json (strictly relative paths, zero host absolute paths)
    cfg_path = bundle_out / "Contents" / "Resources" / "luvatrix-app.json"
    assert cfg_path.is_file()
    cfg_text = cfg_path.read_text(encoding="utf-8")
    cfg = json.loads(cfg_text)
    assert cfg["schema_version"] == STANDALONE_LAUNCHER_SCHEMA_VERSION
    assert cfg["standalone"] is True
    assert cfg["app_relpath"] == "app"
    assert cfg["runtime_relpath"] == "runtime"
    assert cfg["snapshot_sha256"] == result.snapshot_sha256
    assert cfg["sandbox_required"] is True
    assert str(tmp_path) not in cfg_text
    assert str(REPO_ROOT) not in cfg_text
    assert str(HELLO_WORLD_DIR) not in cfg_text

    # Executable launcher mode 0o755 and zero hardcoded host paths
    exec_path = bundle_out / "Contents" / "MacOS" / plist["CFBundleExecutable"]
    assert exec_path.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(exec_path.stat().st_mode) == 0o755
    launcher_text = exec_path.read_text(encoding="utf-8")
    assert str(tmp_path) not in launcher_text
    assert str(REPO_ROOT) not in launcher_text
    assert str(HELLO_WORLD_DIR) not in launcher_text


def test_export_standalone_app_fixture_strips_junk_and_respects_options(tmp_path: Path) -> None:
    fixture = _write_fixture_app(tmp_path / "src_app", with_icon=True, with_junk=True)
    out_dir = tmp_path / "dist"
    options = StandaloneExportOptions(
        display_name="Custom Exported",
        bundle_identifier="dev.alec.custom-exported",
        version="2.0.0",
        overwrite=False,
    )

    result = export_standalone_app(fixture, out_dir, format="app", options=options)
    expected_bundle = out_dir / "Custom Exported.app"
    assert result.output_path == expected_bundle
    assert expected_bundle.is_dir()

    plist = plistlib.loads((expected_bundle / "Contents" / "Info.plist").read_bytes())
    assert plist["CFBundleIdentifier"] == "dev.alec.custom-exported"
    assert plist["CFBundleVersion"] == "2.0.0"

    bundled_app = expected_bundle / "Contents" / "Resources" / "app"
    assert (bundled_app / "app.toml").is_file()
    assert (bundled_app / "app_main.py").is_file()
    assert not (bundled_app / ".git").exists()
    assert not (bundled_app / "__pycache__").exists()
    assert not (bundled_app / ".venv").exists()
    assert not (bundled_app / ".luvatrix").exists()

    # overwrite=False must fail cleanly when bundle already exists
    with pytest.raises(StandaloneExportError):
        export_standalone_app(fixture, out_dir, format="app", options=options)


def test_export_standalone_app_defaults_render_to_macos_metal_and_allows_override(
    tmp_path: Path,
) -> None:
    # Default standalone .app bundle writes --render macos-metal for LaunchServices double-click.
    default_bundle = tmp_path / "Default Standalone.app"
    export_standalone_app(HELLO_WORLD_DIR, default_bundle, format="app")
    default_cfg = json.loads(
        (default_bundle / "Contents" / "Resources" / "luvatrix-app.json").read_text(encoding="utf-8")
    )
    assert default_cfg["extra_args"] == ["--render", "macos-metal"]

    # Extra args without --render keep --render macos-metal prepended.
    fps_bundle = tmp_path / "Fps Standalone.app"
    export_standalone_app(
        HELLO_WORLD_DIR,
        fps_bundle,
        format="app",
        options=StandaloneExportOptions(extra_args=("--fps", "60")),
    )
    fps_cfg = json.loads(
        (fps_bundle / "Contents" / "Resources" / "luvatrix-app.json").read_text(encoding="utf-8")
    )
    assert fps_cfg["extra_args"] == ["--render", "macos-metal", "--fps", "60"]

    # Explicit --render override (split or equals form) is preserved as-is.
    headless_bundle = tmp_path / "Headless Standalone.app"
    export_standalone_app(
        HELLO_WORLD_DIR,
        headless_bundle,
        format="app",
        options=StandaloneExportOptions(extra_args=("--render", "headless")),
    )
    headless_cfg = json.loads(
        (headless_bundle / "Contents" / "Resources" / "luvatrix-app.json").read_text(encoding="utf-8")
    )
    assert headless_cfg["extra_args"] == ["--render", "headless"]

    eq_bundle = tmp_path / "Eq Standalone.app"
    export_standalone_app(
        HELLO_WORLD_DIR,
        eq_bundle,
        format="app",
        options=StandaloneExportOptions(extra_args=("--render=macos-scene",)),
    )
    eq_cfg = json.loads(
        (eq_bundle / "Contents" / "Resources" / "luvatrix-app.json").read_text(encoding="utf-8")
    )
    assert eq_cfg["extra_args"] == ["--render=macos-scene"]



def test_relocated_standalone_bundle_runs_after_deleting_export_parent(tmp_path: Path) -> None:
    export_parent = tmp_path / "ephemeral_export_parent"
    original_bundle = export_parent / "Hello World App.app"

    result = export_standalone_app(HELLO_WORLD_DIR, original_bundle, format="app")
    assert result.bundle_path == original_bundle

    # Relocate the entire .app bundle to a brand-new location and delete the original parent!
    relocated_parent = tmp_path / "completely_new_destination"
    relocated_parent.mkdir(parents=True)
    relocated_bundle = relocated_parent / "Relocated Hello.app"
    shutil.move(str(original_bundle), str(relocated_bundle))
    shutil.rmtree(export_parent)
    assert not export_parent.exists()

    # Verify zero stale build paths in bundle metadata or launcher
    cfg_text = (relocated_bundle / "Contents" / "Resources" / "luvatrix-app.json").read_text(encoding="utf-8")
    plist_text = (relocated_bundle / "Contents" / "Info.plist").read_text(encoding="utf-8")
    plist = plistlib.loads((relocated_bundle / "Contents" / "Info.plist").read_bytes())
    launcher_path = relocated_bundle / "Contents" / "MacOS" / plist["CFBundleExecutable"]
    launcher_text = launcher_path.read_text(encoding="utf-8")

    for text in (cfg_text, plist_text, launcher_text):
        assert str(export_parent) not in text
        assert str(REPO_ROOT) not in text

    # Execute relocated launcher from an unrelated working directory with clean PYTHONPATH
    unrelated_cwd = tmp_path / "unrelated_cwd"
    unrelated_cwd.mkdir()
    clean_env = {
        "PATH": f"{Path(sys.executable).parent}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": str(tmp_path / "home"),
        "LUVATRIX_PYTHON": sys.executable,
    }
    Path(clean_env["HOME"]).mkdir()

    proc = subprocess.run(
        [
            str(launcher_path),
            "--render",
            "headless",
            "--ticks",
            "1",
            "--energy-safety",
            "off",
        ],
        cwd=str(unrelated_cwd),
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"relocated launcher failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
    assert "run complete: ticks=1" in proc.stdout

    # Also verify a relocated fixture app imports luvatrix_core directly from Contents/Resources/runtime
    probe_src = _write_fixture_app(tmp_path / "probe_app", with_junk=False)
    (probe_src / "app_main.py").write_text(
        "import luvatrix_core\n"
        "class _ProbeApp:\n"
        "    def init(self, ctx):\n"
        "        print('BUNDLED_CORE=' + str(luvatrix_core.__file__), flush=True)\n"
        "    def loop(self, ctx, dt):\n"
        "        pass\n"
        "    def stop(self, ctx):\n"
        "        pass\n"
        "def create():\n"
        "    return _ProbeApp()\n",
        encoding="utf-8",
    )
    probe_export_parent = tmp_path / "probe_export_parent"
    probe_orig = probe_export_parent / "Probe.app"
    export_standalone_app(probe_src, probe_orig, format="app")
    probe_moved = relocated_parent / "Probe Moved.app"
    shutil.move(str(probe_orig), str(probe_moved))
    shutil.rmtree(probe_export_parent)

    probe_launcher = probe_moved / "Contents" / "MacOS" / "luvatrix-launcher"
    probe_proc = subprocess.run(
        [str(probe_launcher), "--render", "headless", "--ticks", "1", "--energy-safety", "off"],
        cwd=str(unrelated_cwd),
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe_proc.returncode == 0, probe_proc.stderr
    expected_rt_prefix = str((probe_moved / "Contents" / "Resources" / "runtime" / "luvatrix_core").resolve())
    assert f"BUNDLED_CORE={expected_rt_prefix}" in probe_proc.stdout


def test_export_standalone_app_codesign_and_post_export_hooks(tmp_path: Path) -> None:
    fixture = _write_fixture_app(tmp_path / "hook_app", with_junk=False)
    out_bundle = tmp_path / "Hooked.app"
    events: list[tuple[str, Path]] = []

    def _codesign_hook(staged_bundle: Path, metadata: dict[str, object]) -> dict[str, object]:
        assert staged_bundle.is_dir()
        assert (staged_bundle / "Contents" / "Info.plist").is_file()
        assert metadata["standalone"] is True
        events.append(("codesign", staged_bundle))
        (staged_bundle / "Contents" / "_CodeSignature").mkdir(exist_ok=True)
        (staged_bundle / "Contents" / "_CodeSignature" / "CodeResources").write_text("signed\n", encoding="utf-8")
        return {"signed": True, "identity": "test-identity"}

    def _post_export_hook(export_result: StandaloneExportResult) -> dict[str, object]:
        assert export_result.output_path == out_bundle
        assert (export_result.output_path / "Contents" / "_CodeSignature" / "CodeResources").is_file()
        events.append(("post_export", export_result.output_path))
        return {"verified": True}

    result = export_standalone_app(
        fixture,
        out_bundle,
        format="app",
        options=StandaloneExportOptions(
            codesign_hook=_codesign_hook,
            post_export_hook=_post_export_hook,
        ),
    )
    assert [name for name, _ in events] == ["codesign", "post_export"]
    assert events[0][1] != out_bundle  # ran on temp work dir prior to atomic promotion
    assert events[1][1] == out_bundle
    assert result.codesign_metadata == {"signed": True, "identity": "test-identity"}
    assert result.post_export_metadata == {"verified": True}
    assert (out_bundle / "Contents" / "_CodeSignature" / "CodeResources").is_file()

    # Failing codesign_hook aborts cleanly without leaving a partial bundle at destination
    bad_out = tmp_path / "FailedSign.app"

    def _failing_sign(_staged: Path, _meta: dict[str, object]) -> None:
        raise RuntimeError("codesign rejected bundle")

    with pytest.raises(RuntimeError, match="codesign rejected bundle"):
        export_standalone_app(
            fixture,
            bad_out,
            format="app",
            options=StandaloneExportOptions(codesign_hook=_failing_sign),
        )
    assert not bad_out.exists()


def test_export_standalone_app_rejects_invalid_format_and_symlink_target(tmp_path: Path) -> None:
    fixture = _write_fixture_app(tmp_path / "bad_fmt_app", with_junk=False)
    with pytest.raises(StandaloneExportError):
        export_standalone_app(fixture, tmp_path / "out.dmg", format="dmg")  # type: ignore[arg-type]

    real_dir = tmp_path / "real_target"
    real_dir.mkdir()
    symlink_bundle = tmp_path / "Evil.app"
    symlink_bundle.symlink_to(real_dir)
    with pytest.raises(StandaloneExportError):
        export_standalone_app(fixture, symlink_bundle, format="app")


# ---------------------------------------------------------------------------
# 3. --format lvx delegation (P5-PR7)
# ---------------------------------------------------------------------------


def test_export_standalone_app_format_lvx_signed_and_unsigned(tmp_path: Path) -> None:
    fixture = _write_fixture_app(tmp_path / "lvx_app", with_junk=True)
    signed_out = tmp_path / "signed.lvx"
    signer = HmacSha256LvxSigner("test-key-1", b"super-secret-key")
    verifier = HmacSha256LvxVerifier.from_key("test-key-1", b"super-secret-key")

    res_signed = export_standalone_app(fixture, signed_out, format="lvx", signer=signer)
    assert res_signed.format == "lvx"
    assert res_signed.standalone is False
    assert res_signed.output_path == signed_out
    assert res_signed.lvx_result is not None
    verified = verify_lvx(signed_out, verifier=verifier, require_signature=True)
    assert verified.signature_verified is True
    assert verified.manifest.app_id == "dev.luvatrix.standalone_fixture"

    # Unsigned fails closed by default
    unsigned_out = tmp_path / "unsigned.lvx"
    with pytest.raises(LvxSignatureError):
        export_standalone_app(fixture, unsigned_out, format="lvx")
    assert not unsigned_out.exists()

    # Explicitly allowing unsigned succeeds
    res_unsigned = export_standalone_app(
        fixture,
        unsigned_out,
        format="lvx",
        allow_unsigned_lvx=True,
    )
    assert res_unsigned.output_path == unsigned_out
    verified_u = verify_lvx(unsigned_out, require_signature=False)
    assert verified_u.signature_verified is False


# ---------------------------------------------------------------------------
# 4. Auto-discovered export-app CLI plugin
# ---------------------------------------------------------------------------


def test_cli_export_app_help_and_invocation(tmp_path: Path) -> None:
    help_proc = _run_cli_subprocess(["export-app", "--help"])
    assert help_proc.returncode == 0, help_proc.stderr
    for flag in ("--standalone", "--format", "--out", "--allow-unsigned-lvx", "--json"):
        assert flag in help_proc.stdout

    # Standalone .app export via CLI with --json
    out_bundle = tmp_path / "cli_out" / "Hello World App.app"
    code, out, err = _run_cli_inproc(
        [
            "export-app",
            str(HELLO_WORLD_DIR),
            "--standalone",
            "--format",
            "app",
            "--out",
            str(out_bundle),
            "--json",
        ]
    )
    assert code == 0, err
    payload = json.loads(out)
    assert payload["format"] == "app"
    assert payload["standalone"] is True
    assert payload["app_id"] == "examples.hello_world"
    assert Path(payload["output_path"]) == out_bundle
    assert (out_bundle / "Contents" / "Resources" / "luvatrix-app.json").is_file()

    # --format lvx without --allow-unsigned-lvx fails closed (exit 2)
    lvx_out = tmp_path / "cli_out" / "app.lvx"
    code_fail, _out_fail, err_fail = _run_cli_inproc(
        ["export-app", str(HELLO_WORLD_DIR), "--format", "lvx", "--out", str(lvx_out)]
    )
    assert code_fail == 2
    assert "error:" in err_fail.lower()
    assert not lvx_out.exists()

    # --format lvx with --allow-unsigned-lvx succeeds
    code_lvx, out_lvx, err_lvx = _run_cli_inproc(
        [
            "export-app",
            str(HELLO_WORLD_DIR),
            "--format",
            "lvx",
            "--out",
            str(lvx_out),
            "--allow-unsigned-lvx",
            "--json",
        ]
    )
    assert code_lvx == 0, err_lvx
    lvx_payload = json.loads(out_lvx)
    assert lvx_payload["format"] == "lvx"
    assert Path(lvx_payload["output_path"]) == lvx_out
    assert lvx_out.is_file()

    # --standalone with --format lvx is rejected cleanly
    code_conflict, _out_c, err_c = _run_cli_inproc(
        [
            "export-app",
            str(HELLO_WORLD_DIR),
            "--standalone",
            "--format",
            "lvx",
            "--out",
            str(tmp_path / "conflict.lvx"),
            "--allow-unsigned-lvx",
        ]
    )
    assert code_conflict == 2
    assert "standalone" in err_c.lower()


# ---------------------------------------------------------------------------
# 5. Lazy / torch-free import isolation
# ---------------------------------------------------------------------------


def test_export_modules_import_without_torch_or_platform_modules() -> None:
    probe = (
        "import json, sys\n"
        "import luvatrix_core.install.package_sync\n"
        "import luvatrix_core.install.exporter\n"
        "import luvatrix_core.cli.commands.export\n"
        "import main\n"
        "main.build_parser()\n"
        "forbidden = [\n"
        "    'torch', 'AppKit', 'Quartz', 'Metal',\n"
        "    'luvatrix_core.platform.macos',\n"
        "    'luvatrix_core.platform.ios',\n"
        "    'luvatrix_core.platform.android',\n"
        "    'luvatrix_core.platform.web',\n"
        "]\n"
        "loaded = [m for m in forbidden if m in sys.modules]\n"
        "print(json.dumps(loaded))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == []
