"""Lazy-imported macOS 14+ main-runloop CADisplayLink VSync pipe bridge.

Uses ``NSWindow.displayLinkWithTarget:selector:`` scheduled on
``NSRunLoop.mainRunLoop()`` rather than raw ``CVDisplayLink`` C callbacks so
Python callbacks execute exclusively on the AppKit main thread (safe under
Python 3.14 free-threaded + PyObjC).
"""
from __future__ import annotations

import os
import struct
import threading

from luvatrix_core.core.scene_display_runtime import create_vsync_pipe, destroy_vsync_pipe


_DISPLAY_LINK_TARGET_CLASS_NAME = "_LuvatrixDisplayLinkTarget"
_DISPLAY_LINK_TARGET_LOCK = threading.Lock()
_DISPLAY_LINK_TARGET_CLASS: type[object] | None = None
_DISPLAY_LINK_TARGET_FOUNDATION_ID: int | None = None


def _on_display_link_selector(self, link) -> None:
    cb = getattr(self, "_callback", None)
    if cb is not None:
        try:
            cb(link)
        except Exception:  # noqa: BLE001
            return


def _resolve_display_link_target_class() -> type[object] | None:
    global _DISPLAY_LINK_TARGET_CLASS, _DISPLAY_LINK_TARGET_FOUNDATION_ID
    try:
        import Foundation  # type: ignore

        ns_object = Foundation.NSObject
    except Exception:  # noqa: BLE001
        return None
    foundation_id = id(ns_object)
    with _DISPLAY_LINK_TARGET_LOCK:
        if _DISPLAY_LINK_TARGET_CLASS is not None and _DISPLAY_LINK_TARGET_FOUNDATION_ID == foundation_id:
            return _DISPLAY_LINK_TARGET_CLASS
        try:
            import objc  # type: ignore

            existing = objc.lookUpClass(_DISPLAY_LINK_TARGET_CLASS_NAME)
            if existing is not None:
                _DISPLAY_LINK_TARGET_CLASS = existing
                _DISPLAY_LINK_TARGET_FOUNDATION_ID = foundation_id
                return existing
        except Exception:  # noqa: BLE001
            pass
        dynamic = type(
            _DISPLAY_LINK_TARGET_CLASS_NAME,
            (ns_object,),
            {"onDisplayLink_": _on_display_link_selector},
        )
        _DISPLAY_LINK_TARGET_CLASS = dynamic
        _DISPLAY_LINK_TARGET_FOUNDATION_ID = foundation_id
        return dynamic


def _apply_preferred_fps(display_link: object, preferred_fps: int) -> None:
    fps = max(1, int(preferred_fps))
    range_setter = getattr(display_link, "setPreferredFrameRateRange_", None)
    if callable(range_setter):
        min_fps = float(min(60, fps))
        try:
            range_setter((min_fps, float(fps), float(fps)))
            return
        except Exception:  # noqa: BLE001
            pass
        try:
            import Quartz  # type: ignore

            make_range = getattr(Quartz, "CAFrameRateRangeMake", None)
            if callable(make_range):
                range_setter(make_range(min_fps, float(fps), float(fps)))
                return
        except Exception:  # noqa: BLE001
            pass
    legacy_setter = getattr(display_link, "setPreferredFramesPerSecond_", None)
    if callable(legacy_setter):
        try:
            legacy_setter(fps)
        except Exception:  # noqa: BLE001
            pass


class MacOSDisplayLinkVsync:
    """Streams ``CADisplayLink.targetTimestamp`` 8-byte packets into a VSync pipe."""

    def __init__(self) -> None:
        self._display_link: object | None = None
        self._target: object | None = None
        self._read_fd: int | None = None
        self._write_fd: int | None = None

    @property
    def read_fd(self) -> int | None:
        return self._read_fd

    @property
    def active(self) -> bool:
        return self._display_link is not None and self._read_fd is not None

    def start(self, window: object, *, preferred_fps: int = 120) -> bool:
        if self.active:
            self.set_preferred_fps(preferred_fps)
            return True
        factory = getattr(window, "displayLinkWithTarget_selector_", None)
        if not callable(factory):
            return False
        target_cls = _resolve_display_link_target_class()
        if target_cls is None:
            return False
        pipe_fds = create_vsync_pipe()
        if pipe_fds is None:
            return False
        read_fd, write_fd = pipe_fds
        link: object | None = None
        target: object | None = None
        try:
            from Foundation import NSRunLoop  # type: ignore

            try:
                from Foundation import NSRunLoopCommonModes  # type: ignore

                mode = NSRunLoopCommonModes
            except Exception:  # noqa: BLE001
                mode = "kCFRunLoopCommonModes"

            target = target_cls.alloc().init()
            target._callback = self._on_display_link_tick
            self._read_fd = read_fd
            self._write_fd = write_fd
            link = factory(target, "onDisplayLink:")
            if link is None:
                self._cleanup_failed_start(link=None, target=target, read_fd=read_fd, write_fd=write_fd)
                return False
            _apply_preferred_fps(link, preferred_fps)
            link.addToRunLoop_forMode_(NSRunLoop.mainRunLoop(), mode)
            self._target = target
            self._display_link = link
            return True
        except Exception:  # noqa: BLE001
            self._cleanup_failed_start(link=link, target=target, read_fd=read_fd, write_fd=write_fd)
            return False

    def set_preferred_fps(self, preferred_fps: int) -> None:
        link = self._display_link
        if link is not None:
            _apply_preferred_fps(link, preferred_fps)

    def stop(self) -> None:
        link = self._display_link
        target = self._target
        read_fd = self._read_fd
        write_fd = self._write_fd
        self._display_link = None
        self._target = None
        self._read_fd = None
        self._write_fd = None
        if target is not None:
            try:
                target._callback = None
            except Exception:  # noqa: BLE001
                pass
        if link is not None:
            try:
                link.invalidate()
            except Exception:  # noqa: BLE001
                pass
        if read_fd is not None and write_fd is not None:
            destroy_vsync_pipe(read_fd, write_fd)

    def _cleanup_failed_start(
        self,
        *,
        link: object | None,
        target: object | None,
        read_fd: int,
        write_fd: int,
    ) -> None:
        self._display_link = None
        self._target = None
        self._read_fd = None
        self._write_fd = None
        if target is not None:
            try:
                target._callback = None
            except Exception:  # noqa: BLE001
                pass
        if link is not None:
            try:
                link.invalidate()
            except Exception:  # noqa: BLE001
                pass
        destroy_vsync_pipe(read_fd, write_fd)

    def _on_display_link_tick(self, link: object) -> None:
        write_fd = self._write_fd
        if write_fd is None:
            return
        target_ts = 0.0
        getter = getattr(link, "targetTimestamp", None)
        if callable(getter):
            try:
                target_ts = float(getter())
            except Exception:  # noqa: BLE001
                target_ts = 0.0
        elif isinstance(getter, (int, float)):
            target_ts = float(getter)
        try:
            os.write(write_fd, struct.pack("<d", target_ts))
        except (BlockingIOError, OSError):
            pass
