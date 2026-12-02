from __future__ import annotations

import types
import unittest
import unittest.mock

import torch

from luvatrix_core.perf.copy_telemetry import begin_copy_telemetry_frame, snapshot_copy_telemetry
from luvatrix_core.platform.macos.metal_backend import MacOSMetalBackend, _MetalState, _upload_buffer
from luvatrix_core.targets.metal_target import MetalContext


class MacOSMetalBackendUploadTests(unittest.TestCase):
    def test_upload_buffer_reuses_contiguous_cpu_tensor_storage(self) -> None:
        rgba = torch.zeros((2, 2, 4), dtype=torch.uint8)
        begin_copy_telemetry_frame()
        owner, upload = _upload_buffer(rgba)
        telemetry = snapshot_copy_telemetry()

        rgba[0, 0, 0] = 123
        self.assertIs(owner, upload)
        self.assertEqual(int(owner[0, 0, 0]), 123)
        self.assertEqual(telemetry["upload_pack_ns"], 0)

    def test_upload_buffer_packs_non_contiguous_tensor(self) -> None:
        rgba = torch.zeros((4, 2, 4), dtype=torch.uint8)[::2]
        self.assertFalse(rgba.is_contiguous())
        begin_copy_telemetry_frame()
        owner, upload = _upload_buffer(rgba)
        telemetry = snapshot_copy_telemetry()

        self.assertIs(owner, upload)
        self.assertEqual(owner.shape, (2, 2, 4))
        self.assertGreaterEqual(telemetry["upload_pack_ns"], 0)
        self.assertTrue(owner.flags.c_contiguous)


class _BackendPoolTracker:
    def __init__(self) -> None:
        self.enters = 0
        self.exits = 0
        self.depth = 0

    def autorelease_pool(self):
        tracker = self

        class _Ctx:
            def __enter__(self_ctx):
                tracker.enters += 1
                tracker.depth += 1
                return self_ctx

            def __exit__(self_ctx, exc_type, exc, tb):
                tracker.depth -= 1
                tracker.exits += 1
                return False

        return _Ctx()


class MacOSMetalBackendAutoreleasePoolTests(unittest.TestCase):
    """MacOSMetalBackend.present() must drain PyObjC autoreleased objects on
    every frame, including early-return and exception paths."""

    def _make_backend(
        self,
        tracker: _BackendPoolTracker,
        *,
        drawable_none: bool = False,
        cmd_none: bool = False,
        fail_on_encode: bool = False,
    ):
        call_depths: list[tuple[str, int]] = []

        class _Tex:
            def width(self) -> int:
                return 4

            def height(self) -> int:
                return 4

            def replaceRegion_mipmapLevel_withBytes_bytesPerRow_(self, *_args) -> None:
                call_depths.append(("replaceRegion", tracker.depth))

        class _Drawable:
            def texture(self):
                return _Tex()

        class _ColorAttach:
            def setTexture_(self, _t) -> None:
                pass

            def setLoadAction_(self, _a) -> None:
                pass

            def setStoreAction_(self, _a) -> None:
                pass

            def setClearColor_(self, _c) -> None:
                pass

        class _Attachments:
            def objectAtIndexedSubscript_(self, _i):
                return _ColorAttach()

        class _PassDesc:
            @classmethod
            def renderPassDescriptor(cls):
                call_depths.append(("renderPassDescriptor", tracker.depth))
                return cls()

            def colorAttachments(self):
                return _Attachments()

        class _Encoder:
            def setRenderPipelineState_(self, _p) -> None:
                pass

            def setViewport_(self, _v) -> None:
                pass

            def setFragmentTexture_atIndex_(self, _t, _i) -> None:
                pass

            def setFragmentSamplerState_atIndex_(self, _s, _i) -> None:
                pass

            def drawPrimitives_vertexStart_vertexCount_(self, *_args) -> None:
                if fail_on_encode:
                    raise RuntimeError("backend encode boom")

            def endEncoding(self) -> None:
                call_depths.append(("endEncoding", tracker.depth))

        class _Cmd:
            def __init__(self) -> None:
                self.committed = False

            def renderCommandEncoderWithDescriptor_(self, _desc):
                call_depths.append(("renderCommandEncoder", tracker.depth))
                return _Encoder()

            def presentDrawable_(self, _d) -> None:
                call_depths.append(("presentDrawable", tracker.depth))

            def commit(self) -> None:
                self.committed = True
                call_depths.append(("commit", tracker.depth))

        class _Queue:
            def __init__(self) -> None:
                self.cmds: list[_Cmd] = []

            def commandBuffer(self):
                call_depths.append(("commandBuffer", tracker.depth))
                if cmd_none:
                    return None
                c = _Cmd()
                self.cmds.append(c)
                return c

        class _Layer:
            def setContentsScale_(self, _s) -> None:
                pass

            def setDrawableSize_(self, _sz) -> None:
                pass

            def nextDrawable(self):
                call_depths.append(("nextDrawable", tracker.depth))
                return None if drawable_none else _Drawable()

        class _Window:
            def backingScaleFactor(self) -> float:
                return 1.0

        backend = MacOSMetalBackend(window_system=types.SimpleNamespace())
        queue = _Queue()
        backend._state = _MetalState(
            device=object(),
            command_queue=queue,
            pipeline_state="pso",
            sampler_state="smp",
            window_handle=types.SimpleNamespace(window=_Window(), layer=_Layer()),
            window_system=backend.window_system,
            src_texture=_Tex(),
            src_texture_width=4,
            src_texture_height=4,
        )
        fake_metal = types.SimpleNamespace(
            MTLRenderPassDescriptor=_PassDesc,
            MTLClearColorMake=lambda r, g, b, a: (r, g, b, a),
        )
        fake_objc = types.SimpleNamespace(autorelease_pool=tracker.autorelease_pool)
        return backend, queue, fake_metal, fake_objc, call_depths

    def test_present_enters_and_exits_autorelease_pool_every_frame(self) -> None:
        tracker = _BackendPoolTracker()
        backend, queue, fake_metal, fake_objc, call_depths = self._make_backend(tracker)
        rgba = torch.zeros((4, 4, 4), dtype=torch.uint8)
        ctx = MetalContext(width=4, height=4, title="t")

        with unittest.mock.patch.dict("sys.modules", {"Metal": fake_metal, "objc": fake_objc}):
            backend.present(ctx, rgba, 1)
            backend.present(ctx, rgba, 2)

        self.assertEqual(tracker.enters, 2)
        self.assertEqual(tracker.exits, 2)
        self.assertEqual(tracker.depth, 0)
        self.assertEqual(len(queue.cmds), 2)
        for name, depth in call_depths:
            self.assertGreaterEqual(depth, 1, f"{name} ran outside autorelease pool")

    def test_present_exits_autorelease_pool_on_early_returns(self) -> None:
        rgba = torch.zeros((4, 4, 4), dtype=torch.uint8)
        ctx = MetalContext(width=4, height=4, title="t")

        for kwargs in ({"drawable_none": True}, {"cmd_none": True}):
            tracker = _BackendPoolTracker()
            backend, _queue, fake_metal, fake_objc, _depths = self._make_backend(tracker, **kwargs)
            with unittest.mock.patch.dict("sys.modules", {"Metal": fake_metal, "objc": fake_objc}):
                backend.present(ctx, rgba, 1)
            self.assertEqual(tracker.enters, 1)
            self.assertEqual(tracker.exits, 1)
            self.assertEqual(tracker.depth, 0)

    def test_present_exits_autorelease_pool_on_exception(self) -> None:
        tracker = _BackendPoolTracker()
        backend, _queue, fake_metal, fake_objc, _depths = self._make_backend(tracker, fail_on_encode=True)
        rgba = torch.zeros((4, 4, 4), dtype=torch.uint8)
        ctx = MetalContext(width=4, height=4, title="t")

        with unittest.mock.patch.dict("sys.modules", {"Metal": fake_metal, "objc": fake_objc}):
            with self.assertRaisesRegex(RuntimeError, "backend encode boom"):
                backend.present(ctx, rgba, 1)

        self.assertEqual(tracker.enters, 1)
        self.assertEqual(tracker.exits, 1)
        self.assertEqual(tracker.depth, 0)

    def test_present_falls_back_cleanly_without_objc(self) -> None:
        tracker = _BackendPoolTracker()
        backend, queue, fake_metal, _fake_objc, _depths = self._make_backend(tracker)
        rgba = torch.zeros((4, 4, 4), dtype=torch.uint8)
        ctx = MetalContext(width=4, height=4, title="t")

        with unittest.mock.patch.dict("sys.modules", {"Metal": fake_metal, "objc": None}):
            backend.present(ctx, rgba, 1)

        self.assertEqual(len(queue.cmds), 1)
        self.assertTrue(queue.cmds[0].committed)

    def test_initialize_registers_metal_ownership_metadata_before_device_creation(self) -> None:
        import contextlib
        from luvatrix_core.platform.macos import metal_backend as mb

        events: list[str] = []

        class _InitLayer:
            def setDevice_(self, _d) -> None:
                pass

            def setPixelFormat_(self, _fmt) -> None:
                pass

            def setFramebufferOnly_(self, _flag) -> None:
                pass

            def setAllowsNextDrawableTimeout_(self, _flag) -> None:
                pass

            def setContentsScale_(self, _s) -> None:
                pass

            def setDrawableSize_(self, _sz) -> None:
                pass

            def pixelFormat(self) -> int:
                return 80

        class _InitWindow:
            def backingScaleFactor(self) -> float:
                return 2.0

        class _InitWindowSystem:
            def create_window(self, *_args, **_kwargs):
                return types.SimpleNamespace(window=_InitWindow(), layer=_InitLayer())

        class _InitDevice:
            def newCommandQueue(self):
                events.append("newCommandQueue")
                return object()

        def fake_create_device():
            events.append("MTLCreateSystemDefaultDevice")
            return _InitDevice()

        def fake_register(_cls: bytes, selector: bytes, _meta: dict) -> None:
            if selector == b"newTextureWithDescriptor:":
                events.append("registerMetaDataForSelector:newTextureWithDescriptor:")

        fake_metal = types.SimpleNamespace(MTLCreateSystemDefaultDevice=fake_create_device)
        fake_objc = types.SimpleNamespace(
            registerMetaDataForSelector=fake_register,
            autorelease_pool=lambda: contextlib.nullcontext(),
        )
        backend = MacOSMetalBackend(window_system=_InitWindowSystem())

        with (
            unittest.mock.patch.dict("sys.modules", {"Metal": fake_metal, "objc": fake_objc, "Quartz": None}),
            unittest.mock.patch.object(mb, "_compile_pipeline", return_value="pso"),
            unittest.mock.patch.object(mb, "_create_sampler", return_value="smp"),
        ):
            backend.initialize(320, 200, "test")

        self.assertIn("registerMetaDataForSelector:newTextureWithDescriptor:", events)
        self.assertIn("MTLCreateSystemDefaultDevice", events)
        self.assertLess(
            events.index("registerMetaDataForSelector:newTextureWithDescriptor:"),
            events.index("MTLCreateSystemDefaultDevice"),
            "ownership metadata must be registered before creating Metal device/resources",
        )


if __name__ == "__main__":
    unittest.main()
