from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_python(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(script)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


class MacOSMetalFastStartupTests(unittest.TestCase):
    def test_imports_and_numpy_accel_do_not_import_torch(self) -> None:
        result = _run_python(
            """
            import sys
            import numpy as np

            import main
            from luvatrix_core import accel
            from luvatrix_core.core import frame_rate_controller, scene_display_runtime, unified_runtime
            from luvatrix_core.platform.macos import metal_scene_target, vsync

            arr = np.zeros((2, 2, 4), dtype=np.uint8)
            out = accel.to_contiguous_numpy(arr)
            assert isinstance(out, np.ndarray)
            assert tuple(out.shape) == (2, 2, 4)
            for forbidden in ("torch", "AppKit", "Foundation", "Quartz", "Metal", "CoreVideo"):
                assert forbidden not in sys.modules, (
                    f"{forbidden} eagerly imported: {sys.modules.get(forbidden)!r}"
                )

            # Text rasterization / font fallback lookup must also stay torch-free.
            from luvatrix_core.core import font_fallback
            chain = font_fallback.get_font_chain("sans", 16.0)
            assert chain.font_for("A") is not None
            assert "torch" not in sys.modules, f"torch imported by font_fallback: {sys.modules.get('torch')!r}"
            """
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_scene_mode_macos_metal_startup_does_not_import_torch_or_eager_window_matrix(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            app_dir = Path(tmpdir)
            (app_dir / "app.toml").write_text(
                textwrap.dedent(
                    """
                    app_id = "tests.fast_metal_scene"
                    protocol_version = "3"
                    entrypoint = "app_main:create"
                    required_capabilities = ["window.write"]
                    optional_capabilities = []
                    platform_support = ["macos"]

                    [render]
                    preferred = "scene"
                    fallbacks = ["scene", "matrix"]
                    """
                ).strip()
                + "\n",
                encoding="utf-8",
            )
            (app_dir / "app_main.py").write_text(
                textwrap.dedent(
                    """
                    class _SceneApp:
                        def init(self, ctx):
                            self._ticks = 0

                        def loop(self, ctx, dt):
                            self._ticks += 1
                            ctx.begin_scene_frame()
                            ctx.clear_scene((12, 16, 20, 255))
                            ctx.draw_rect(x=0, y=0, width=20, height=20, color_rgba=(255, 0, 0, 255))
                            ctx.finalize_scene_frame()

                        def stop(self, ctx):
                            pass


                    def create():
                        return _SceneApp()
                    """
                ).strip()
                + "\n",
                encoding="utf-8",
            )

            result = _run_python(
                f"""
                import sys
                import types
                from pathlib import Path
                from unittest.mock import patch

                import main
                from luvatrix_core.platform.macos import metal_scene_target as mst
                from luvatrix_core.targets.metal_target import MetalContext

                presented = []

                class _FakeBackend:
                    def __init__(self, **kwargs):
                        self.kwargs = kwargs
                        self._window_handle = None
                        self.last_backing_scale = 2.0

                    def initialize(self, width, height, title):
                        return MetalContext(width=width, height=height, title=title)

                    def present_scene(self, context, frame, *, target_present_time=None):
                        presented.append(frame)

                    def shutdown(self, context):
                        pass

                    def pump_events(self):
                        pass

                    def should_close(self):
                        return False

                    def consume_telemetry(self):
                        return {{}}

                    def configure_debug_menu(self, **kwargs):
                        pass

                validation = types.SimpleNamespace(
                    manifest=types.SimpleNamespace(
                        app_id="tests.fast_metal_scene",
                        render_preferred="scene",
                        required_capabilities=["window.write"],
                        optional_capabilities=[],
                    ),
                    target_platform="macos",
                )

                with (
                    patch.object(
                        sys,
                        "argv",
                        [
                            "luvatrix",
                            "run-app",
                            {str(app_dir)!r},
                            "--render",
                            "macos-metal",
                            "--ticks",
                            "1",
                            "--width",
                            "320",
                            "--height",
                            "200",
                        ],
                    ),
                    patch("main.validate_app_install", return_value=validation),
                    patch.object(mst, "MacOSMetalSceneBackend", _FakeBackend),
                ):
                    main.main()

                assert len(presented) >= 1, "expected at least one scene frame presented"
                assert "torch" not in sys.modules, f"torch imported during macos-metal scene run: {{sys.modules.get('torch')!r}}"
                assert "luvatrix_core.core.window_matrix" not in sys.modules, (
                    "WindowMatrix module must not be eagerly imported in macos-metal scene mode"
                )
                """
            )
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_scene_mode_macos_defers_window_matrix_while_matrix_mode_materializes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            app_dir = Path(tmpdir)
            (app_dir / "app.toml").write_text(
                textwrap.dedent(
                    """
                    app_id = "tests.lazy_matrix_switch"
                    protocol_version = "3"
                    entrypoint = "app_main:create"
                    required_capabilities = ["window.write"]
                    optional_capabilities = []
                    platform_support = ["macos"]
                    """
                ).strip()
                + "\n",
                encoding="utf-8",
            )
            (app_dir / "app_main.py").write_text("def create():\n    return object()\n", encoding="utf-8")

            result = _run_python(
                f"""
                import sys
                import types
                from unittest.mock import patch

                import main
                from luvatrix_core.platform.macos import metal_scene_target as mst

                captured = {{}}

                class _FakeRuntime:
                    def __init__(self, **kwargs):
                        captured.update(kwargs)

                    def run_app(self, app_dir, **kwargs):
                        return types.SimpleNamespace(
                            ticks_run=1,
                            frames_presented=1,
                            stopped_by_target_close=False,
                            stopped_by_energy_safety=False,
                        )

                class _FakeBackend:
                    def __init__(self, **kwargs):
                        self._window_handle = None

                validation = types.SimpleNamespace(
                    manifest=types.SimpleNamespace(
                        app_id="tests.lazy_matrix_switch",
                        render_preferred="auto",
                        required_capabilities=["window.write"],
                        optional_capabilities=[],
                    ),
                    target_platform="macos",
                )

                with (
                    patch.object(
                        sys,
                        "argv",
                        [
                            "luvatrix",
                            "run-app",
                            {str(app_dir)!r},
                            "--render",
                            "macos-scene",
                            "--ticks",
                            "1",
                            "--width",
                            "320",
                            "--height",
                            "200",
                        ],
                    ),
                    patch("main.validate_app_install", return_value=validation),
                    patch("main.UnifiedRuntime", _FakeRuntime),
                    patch.object(mst, "MacOSMetalSceneBackend", _FakeBackend),
                ):
                    main.main()

                assert "luvatrix_core.core.window_matrix" not in sys.modules, (
                    "WindowMatrix must not be eagerly imported for --render macos-scene"
                )
                assert "torch" not in sys.modules
                lazy_matrix = captured["matrix"]
                assert lazy_matrix.width == 320 and lazy_matrix.height == 200
                assert not lazy_matrix.is_materialized
                # Calling a matrix operation transparently materializes WindowMatrix on demand.
                snap = lazy_matrix.read_snapshot()
                assert tuple(snap.shape) == (200, 320, 4)
                assert lazy_matrix.is_materialized
                assert "luvatrix_core.core.window_matrix" in sys.modules
                """
            )
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_accel_lazy_torch_preserves_full_torch_compatibility(self) -> None:
        result = _run_python(
            """
            import sys
            import numpy as np

            from luvatrix_core import accel

            # Before torch is imported, accel stays torch-free and handles numpy arrays.
            assert "torch" not in sys.modules
            np_arr = np.zeros((2, 3, 4), dtype=np.uint8)
            np_arr[0, 1] = [10, 20, 30, 255]
            contig = accel.to_contiguous_numpy(np_arr[:, ::2, :])
            assert isinstance(contig, np.ndarray)
            assert contig.flags.c_contiguous
            assert "torch" not in sys.modules

            # Once torch is imported, accel seamlessly handles torch.Tensor and torch backend calls.
            import torch
            assert accel.BACKEND == "torch", accel.BACKEND
            assert accel._torch is torch

            t_zeros = accel.zeros((2, 3, 4))
            assert torch.is_tensor(t_zeros)
            assert t_zeros.dtype == torch.uint8

            t_src = accel.from_sequence([110, 120, 130, 128], (1, 1, 4))
            t_dst = accel.from_sequence([10, 20, 30, 255], (1, 1, 4))
            accel.alpha_blit(t_dst, t_src, x=0, y=0)
            assert t_dst.reshape(-1).tolist() == [60, 70, 80, 255]

            t_np = accel.to_contiguous_numpy(t_dst)
            assert isinstance(t_np, np.ndarray)
            assert t_np.reshape(-1).tolist() == [60, 70, 80, 255]

            coerced = accel.coerce_float32(t_dst, (1, 1, 4), "test")
            assert torch.is_tensor(coerced) and coerced.dtype == torch.float32
            """
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)


if __name__ == "__main__":
    unittest.main()
