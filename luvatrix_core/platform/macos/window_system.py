from __future__ import annotations

import contextlib
import copy
from dataclasses import dataclass
import math
from pathlib import Path
import sys
import threading
from typing import Callable, Literal, Protocol

from ..frame_pipeline import PresentationMode, normalize_presentation_mode


def _autorelease_pool():
    """Return a PyObjC autorelease pool context manager when objc is available.

    Lazily imports ``objc`` so non-macOS hosts and headless/torch-free import
    paths never pull in PyObjC at module import time.
    """
    try:
        import objc  # type: ignore
    except Exception:  # noqa: BLE001
        return contextlib.nullcontext()
    pool_factory = getattr(objc, "autorelease_pool", None)
    if callable(pool_factory):
        return pool_factory()
    return contextlib.nullcontext()


# pyobjc-framework-Metal==12.1 omits `already_retained: True` on Metal `new*`
# selectors, leaving retainCount==2 on wrapped objects and permanently leaking
# IOAccelerator GPU memory when Python drops or evicts textures/buffers.
# Selectors with C-pointer or NSError** out-parameters carry their argument
# metadata so registering on `b"NSObject"` preserves tuple unpacking and bytes
# marshaling.
_METAL_OWNED_SELECTOR_METADATA: tuple[tuple[bytes, dict[str, object]], ...] = (
    (b"newTextureWithDescriptor:", {"retval": {"already_retained": True}}),
    (b"newTextureViewWithPixelFormat:", {"retval": {"already_retained": True}}),
    (
        b"newTextureViewWithPixelFormat:textureType:levels:slices:",
        {"retval": {"already_retained": True}},
    ),
    (b"newBufferWithLength:options:", {"retval": {"already_retained": True}}),
    (
        b"newBufferWithBytes:length:options:",
        {
            "retval": {"already_retained": True},
            "arguments": {
                2: {"type_modifier": b"n", "c_array_length_in_arg": 3},
            },
        },
    ),
    (
        b"newBufferWithBytesNoCopy:length:options:deallocator:",
        {
            "retval": {"already_retained": True},
            "arguments": {
                2: {"type_modifier": b"N", "c_array_length_in_arg": 3},
                5: {
                    "null_accepted": True,
                    "callable": {
                        "retval": {"type": b"v"},
                        "arguments": {
                            0: {"type": b"^v"},
                            1: {"type": b"^v"},
                            2: {"type": b"Q"},
                        },
                    },
                },
            },
        },
    ),
    (b"newCommandQueue", {"retval": {"already_retained": True}}),
    (b"newCommandQueueWithMaxCommandBufferCount:", {"retval": {"already_retained": True}}),
    (b"newSamplerStateWithDescriptor:", {"retval": {"already_retained": True}}),
    (b"newDepthStencilStateWithDescriptor:", {"retval": {"already_retained": True}}),
    (
        b"newLibraryWithSource:options:error:",
        {
            "retval": {"already_retained": True},
            "arguments": {
                4: {"type_modifier": b"o", "null_accepted": True},
            },
        },
    ),
    (b"newDefaultLibrary", {"retval": {"already_retained": True}}),
    (
        b"newRenderPipelineStateWithDescriptor:error:",
        {
            "retval": {"already_retained": True},
            "arguments": {
                3: {"type_modifier": b"o", "null_accepted": True},
            },
        },
    ),
    (
        b"newComputePipelineStateWithFunction:error:",
        {
            "retval": {"already_retained": True},
            "arguments": {
                3: {"type_modifier": b"o", "null_accepted": True},
            },
        },
    ),
    (b"newFunctionWithName:", {"retval": {"already_retained": True}}),
)

_METAL_OWNERSHIP_LOCK = threading.Lock()
_METAL_OWNERSHIP_REGISTERED_KEY: tuple[int, int] | None = None


def ensure_metal_ownership_metadata() -> bool:
    """Register ``already_retained: True`` on Metal ``new*`` selectors in PyObjC.

    Idempotent per ``(objc, Metal)`` module identity pair, thread-safe, and a
    graceful no-op returning ``False`` when ``objc`` or
    ``objc.registerMetaDataForSelector`` is unavailable.
    """
    global _METAL_OWNERSHIP_REGISTERED_KEY
    try:
        import objc  # type: ignore
    except Exception:  # noqa: BLE001
        return False
    register = getattr(objc, "registerMetaDataForSelector", None)
    if not callable(register):
        return False
    key = (id(objc), id(sys.modules.get("Metal")))
    with _METAL_OWNERSHIP_LOCK:
        if _METAL_OWNERSHIP_REGISTERED_KEY == key:
            return True
        for selector, metadata in _METAL_OWNED_SELECTOR_METADATA:
            register(b"NSObject", selector, copy.deepcopy(metadata))
        _METAL_OWNERSHIP_REGISTERED_KEY = key
    return True


TitlebarStyle = Literal["default", "hidden_inset", "hidden"]
VALID_TITLEBAR_STYLES: tuple[str, ...] = ("default", "hidden_inset", "hidden")
DEFAULT_TRAFFIC_LIGHT_INSET: tuple[float, float] = (14.0, 14.0)

_DEFAULT_FULL_SIZE_CONTENT_VIEW_MASK = 1 << 15
_DEFAULT_TITLE_VISIBLE = 0
_DEFAULT_TITLE_HIDDEN = 1
_DEFAULT_CLOSE_BUTTON = 0
_DEFAULT_MINIATURIZE_BUTTON = 1
_DEFAULT_ZOOM_BUTTON = 2
_DEFAULT_TRAFFIC_LIGHT_SPACING = 20.0


def normalize_titlebar_style(style: str | None) -> TitlebarStyle:
    """Validate and normalize a macOS ``titlebar_style`` setting."""
    if style is None:
        return "default"
    if not isinstance(style, str):
        raise ValueError(
            f"invalid titlebar_style {style!r}; expected one of {VALID_TITLEBAR_STYLES}"
        )
    normalized = style.strip().lower()
    if normalized not in VALID_TITLEBAR_STYLES:
        raise ValueError(
            f"invalid titlebar_style {style!r}; expected one of {VALID_TITLEBAR_STYLES}"
        )
    return normalized  # type: ignore[return-value]


def _normalize_traffic_light_inset(
    inset: tuple[float, float] | None,
) -> tuple[float, float] | None:
    if inset is None:
        return None
    if not isinstance(inset, (tuple, list)) or len(inset) != 2:
        raise ValueError("traffic_light_inset must be a (x, y) 2-tuple of non-negative numbers")
    out: list[float] = []
    for coord in inset:
        if isinstance(coord, bool) or not isinstance(coord, (int, float)):
            raise ValueError("traffic_light_inset coordinates must be finite non-negative numbers")
        val = float(coord)
        if not math.isfinite(val) or val < 0.0:
            raise ValueError("traffic_light_inset coordinates must be finite non-negative numbers")
        out.append(val)
    return (out[0], out[1])


@dataclass
class MacOSWindowHandle:
    window: object
    layer: object


@dataclass(frozen=True)
class MacOSDebugMenuAction:
    action_id: str
    label: str
    enabled: bool


@dataclass(frozen=True)
class MacOSMenuConfig:
    app_title: str
    debug_actions: tuple[MacOSDebugMenuAction, ...]
    on_debug_action: Callable[[str], None]


# Standard Edit-menu entries: (title, action selector, key equivalent). Items
# keep a nil target so AppKit dispatches the action down the responder chain —
# a focused NSTextField then receives cut:/copy:/paste:/selectAll:. Without
# real key equivalents here, menu traversal swallows ⌘V/⌘X/⌘C/⌘A before the
# first responder ever sees them.
_STANDARD_EDIT_MENU_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("Cut", "cut:", "x"),
    ("Copy", "copy:", "c"),
    ("Paste", "paste:", "v"),
    ("Select All", "selectAll:", "a"),
)

# Standard View-menu navigation items: nil target dispatches down the responder
# chain so focused WKWebView controls handle Cmd+R (reload), Cmd+[ (back), and
# Cmd+] (forward) natively.
_STANDARD_VIEW_MENU_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("Reload", "reload:", "r"),
    ("Back", "goBack:", "["),
    ("Forward", "goForward:", "]"),
)


class MacOSWindowSystem(Protocol):
    def create_window(
        self,
        width: int,
        height: int,
        title: str,
        use_metal_layer: bool = True,
        presentation_mode: PresentationMode | str = PresentationMode.STRETCH,
        lock_window_size: bool = False,
        menu_config: MacOSMenuConfig | None = None,
        bar_color_rgba: tuple[int, int, int, int] | None = None,
        icon_path: str | Path | None = None,
        titlebar_style: TitlebarStyle | str = "default",
        traffic_light_inset: tuple[float, float] | None = None,
    ) -> MacOSWindowHandle:
        ...

    def destroy_window(self, handle: MacOSWindowHandle) -> None:
        ...

    def pump_events(self) -> None:
        ...

    def is_window_open(self, handle: MacOSWindowHandle) -> bool:
        ...


class AppKitWindowSystem:
    """Best-effort AppKit/CAMetalLayer bootstrap for macOS."""

    def __init__(self) -> None:
        self._menu_targets: list[object] = []
        self._window_delegates: dict[int, object] = {}
        self._window_titlebar_meta: dict[int, tuple[TitlebarStyle, tuple[float, float] | None]] = {}

    def _imports(self):
        try:
            import AppKit  # type: ignore

            NSApp = AppKit.NSApp
            NSApplication = AppKit.NSApplication
            NSApplicationActivationPolicyRegular = AppKit.NSApplicationActivationPolicyRegular
            NSBackingStoreBuffered = AppKit.NSBackingStoreBuffered
            NSBezierPath = AppKit.NSBezierPath
            NSColor = AppKit.NSColor
            NSImage = AppKit.NSImage
            NSMakeRect = AppKit.NSMakeRect
            NSWindow = AppKit.NSWindow
            NSWindowStyleMaskClosable = AppKit.NSWindowStyleMaskClosable
            NSWindowStyleMaskMiniaturizable = AppKit.NSWindowStyleMaskMiniaturizable
            NSWindowStyleMaskResizable = AppKit.NSWindowStyleMaskResizable
            NSWindowStyleMaskTitled = AppKit.NSWindowStyleMaskTitled
            try:
                # Preferred PyObjC import path.
                from Quartz import CALayer, CAMetalLayer  # type: ignore
            except Exception:
                # Fallback for environments exposing QuartzCore directly.
                from QuartzCore import CALayer, CAMetalLayer  # type: ignore
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                "AppKit window bootstrap unavailable. Install PyObjC packages "
                "(pyobjc-core, pyobjc-framework-Cocoa, pyobjc-framework-Quartz)."
            ) from exc

        return {
            "NSApp": NSApp,
            "NSApplication": NSApplication,
            "NSApplicationActivationPolicyRegular": NSApplicationActivationPolicyRegular,
            "NSBackingStoreBuffered": NSBackingStoreBuffered,
            "NSBezierPath": NSBezierPath,
            "NSColor": NSColor,
            "NSImage": NSImage,
            "NSMakeRect": NSMakeRect,
            "NSWindow": NSWindow,
            "NSWindowStyleMaskClosable": NSWindowStyleMaskClosable,
            "NSWindowStyleMaskMiniaturizable": NSWindowStyleMaskMiniaturizable,
            "NSWindowStyleMaskResizable": NSWindowStyleMaskResizable,
            "NSWindowStyleMaskTitled": NSWindowStyleMaskTitled,
            "NSWindowStyleMaskFullSizeContentView": int(
                getattr(
                    AppKit,
                    "NSWindowStyleMaskFullSizeContentView",
                    _DEFAULT_FULL_SIZE_CONTENT_VIEW_MASK,
                )
            ),
            "NSWindowTitleVisible": int(
                getattr(AppKit, "NSWindowTitleVisible", _DEFAULT_TITLE_VISIBLE)
            ),
            "NSWindowTitleHidden": int(
                getattr(AppKit, "NSWindowTitleHidden", _DEFAULT_TITLE_HIDDEN)
            ),
            "NSWindowCloseButton": int(
                getattr(AppKit, "NSWindowCloseButton", _DEFAULT_CLOSE_BUTTON)
            ),
            "NSWindowMiniaturizeButton": int(
                getattr(AppKit, "NSWindowMiniaturizeButton", _DEFAULT_MINIATURIZE_BUTTON)
            ),
            "NSWindowZoomButton": int(
                getattr(AppKit, "NSWindowZoomButton", _DEFAULT_ZOOM_BUTTON)
            ),
            "CAMetalLayer": CAMetalLayer,
            "CALayer": CALayer,
        }

    def _load_titlebar_constants(self) -> dict[str, int]:
        try:
            import AppKit  # type: ignore
        except Exception:  # noqa: BLE001
            AppKit = None
        return {
            "NSWindowStyleMaskFullSizeContentView": int(
                getattr(
                    AppKit,
                    "NSWindowStyleMaskFullSizeContentView",
                    _DEFAULT_FULL_SIZE_CONTENT_VIEW_MASK,
                )
            ),
            "NSWindowTitleVisible": int(
                getattr(AppKit, "NSWindowTitleVisible", _DEFAULT_TITLE_VISIBLE)
            ),
            "NSWindowTitleHidden": int(
                getattr(AppKit, "NSWindowTitleHidden", _DEFAULT_TITLE_HIDDEN)
            ),
            "NSWindowCloseButton": int(
                getattr(AppKit, "NSWindowCloseButton", _DEFAULT_CLOSE_BUTTON)
            ),
            "NSWindowMiniaturizeButton": int(
                getattr(AppKit, "NSWindowMiniaturizeButton", _DEFAULT_MINIATURIZE_BUTTON)
            ),
            "NSWindowZoomButton": int(
                getattr(AppKit, "NSWindowZoomButton", _DEFAULT_ZOOM_BUTTON)
            ),
        }

    def create_window(
        self,
        width: int,
        height: int,
        title: str,
        use_metal_layer: bool = True,
        presentation_mode: PresentationMode | str = PresentationMode.STRETCH,
        lock_window_size: bool = False,
        menu_config: MacOSMenuConfig | None = None,
        bar_color_rgba: tuple[int, int, int, int] | None = None,
        icon_path: str | Path | None = None,
        titlebar_style: TitlebarStyle | str = "default",
        traffic_light_inset: tuple[float, float] | None = None,
    ) -> MacOSWindowHandle:
        normalized_titlebar = normalize_titlebar_style(titlebar_style)
        normalized_inset = _normalize_traffic_light_inset(traffic_light_inset)
        mode = normalize_presentation_mode(presentation_mode)
        ns = self._imports()
        app = ns["NSApp"]() or ns["NSApplication"].sharedApplication()
        app.setActivationPolicy_(ns["NSApplicationActivationPolicyRegular"])
        self._set_application_icon(app, ns, bar_color_rgba, icon_path=icon_path)
        style = (
            ns["NSWindowStyleMaskTitled"]
            | ns["NSWindowStyleMaskClosable"]
            | ns["NSWindowStyleMaskMiniaturizable"]
        )
        if not lock_window_size:
            style |= ns["NSWindowStyleMaskResizable"]
        if normalized_titlebar in ("hidden_inset", "hidden"):
            style |= int(ns["NSWindowStyleMaskFullSizeContentView"])
        frame = ns["NSMakeRect"](0.0, 0.0, float(width), float(height))
        window = ns["NSWindow"].alloc().initWithContentRect_styleMask_backing_defer_(
            frame, style, ns["NSBackingStoreBuffered"], False
        )
        window.setTitle_(title)
        self._window_titlebar_meta[id(window)] = (normalized_titlebar, normalized_inset)
        self.apply_titlebar_style(
            window,
            normalized_titlebar,
            traffic_light_inset=normalized_inset,
            ns=ns,
        )
        layer_cls = ns["CAMetalLayer"] if use_metal_layer else ns["CALayer"]
        layer = layer_cls.layer()
        if mode != PresentationMode.STRETCH:
            layer.setContentsGravity_("resizeAspect")
            try:
                import Quartz  # type: ignore

                layer.setBackgroundColor_(Quartz.CGColorCreateGenericRGB(0.0, 0.0, 0.0, 1.0))
            except Exception:
                pass
        else:
            layer.setContentsGravity_("resize")
        content_view = window.contentView()
        content_view.setWantsLayer_(True)
        content_view.setLayer_(layer)
        if lock_window_size:
            try:
                window.setContentMinSize_(frame.size)
                window.setContentMaxSize_(frame.size)
            except Exception:
                pass
        window.makeKeyAndOrderFront_(None)
        self._install_main_menu(app=app, menu_config=menu_config)
        app.activateIgnoringOtherApps_(True)
        return MacOSWindowHandle(window=window, layer=layer)

    def apply_titlebar_style(
        self,
        window: object,
        titlebar_style: TitlebarStyle | str = "default",
        *,
        traffic_light_inset: tuple[float, float] | None = None,
        ns: dict[str, object] | None = None,
    ) -> TitlebarStyle:
        """Configure macOS titlebar chrome safely on an ``NSWindow`` instance."""
        normalized_style = normalize_titlebar_style(titlebar_style)
        normalized_inset = _normalize_traffic_light_inset(traffic_light_inset)
        constants = ns if ns is not None else self._load_titlebar_constants()
        full_size_mask = int(
            constants.get("NSWindowStyleMaskFullSizeContentView", _DEFAULT_FULL_SIZE_CONTENT_VIEW_MASK)
        )
        title_visible = int(constants.get("NSWindowTitleVisible", _DEFAULT_TITLE_VISIBLE))
        title_hidden = int(constants.get("NSWindowTitleHidden", _DEFAULT_TITLE_HIDDEN))

        if hasattr(window, "styleMask") and hasattr(window, "setStyleMask_"):
            try:
                current_mask = int(window.styleMask())  # type: ignore[attr-defined]
                if normalized_style in ("hidden_inset", "hidden"):
                    target_mask = current_mask | full_size_mask
                else:
                    target_mask = current_mask & ~full_size_mask
                if target_mask != current_mask:
                    window.setStyleMask_(target_mask)  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass

        is_transparent = normalized_style in ("hidden_inset", "hidden")
        if hasattr(window, "setTitlebarAppearsTransparent_"):
            try:
                window.setTitlebarAppearsTransparent_(is_transparent)  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
        if hasattr(window, "setTitleVisibility_"):
            try:
                window.setTitleVisibility_(  # type: ignore[attr-defined]
                    title_hidden if is_transparent else title_visible
                )
            except Exception:  # noqa: BLE001
                pass
        if hasattr(window, "setMovableByWindowBackground_"):
            try:
                window.setMovableByWindowBackground_(is_transparent)  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass

        self._apply_traffic_light_buttons(
            window,
            normalized_style,
            constants=constants,
            inset=normalized_inset,
        )
        return normalized_style

    def _apply_traffic_light_buttons(
        self,
        window: object,
        style: TitlebarStyle,
        *,
        constants: dict[str, object],
        inset: tuple[float, float] | None,
    ) -> None:
        if not hasattr(window, "standardWindowButton_"):
            return
        button_ids = (
            int(constants.get("NSWindowCloseButton", _DEFAULT_CLOSE_BUTTON)),
            int(constants.get("NSWindowMiniaturizeButton", _DEFAULT_MINIATURIZE_BUTTON)),
            int(constants.get("NSWindowZoomButton", _DEFAULT_ZOOM_BUTTON)),
        )
        buttons: list[object] = []
        for btn_id in button_ids:
            try:
                btn = window.standardWindowButton_(btn_id)  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                btn = None
            if btn is not None:
                buttons.append(btn)

        hide_buttons = style == "hidden"
        for btn in buttons:
            if hasattr(btn, "setHidden_"):
                try:
                    btn.setHidden_(hide_buttons)  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001
                    pass

        if style != "hidden_inset" or not buttons:
            return

        inset_x, inset_y = inset if inset is not None else DEFAULT_TRAFFIC_LIGHT_INSET
        spacing = _DEFAULT_TRAFFIC_LIGHT_SPACING
        if len(buttons) >= 2:
            try:
                f0 = buttons[0].frame()  # type: ignore[attr-defined]
                f1 = buttons[1].frame()  # type: ignore[attr-defined]
                delta = float(f1.origin.x) - float(f0.origin.x)
                if delta > 0.0:
                    spacing = delta
            except Exception:  # noqa: BLE001
                pass

        for idx, btn in enumerate(buttons):
            if not hasattr(btn, "setFrameOrigin_"):
                continue
            try:
                y_pos = inset_y
                if hasattr(btn, "superview") and hasattr(btn, "frame"):
                    sv = btn.superview()  # type: ignore[attr-defined]
                    bf = btn.frame()  # type: ignore[attr-defined]
                    if sv is not None and hasattr(sv, "frame"):
                        sv_h = float(sv.frame().size.height)
                        btn_h = float(bf.size.height)
                        if sv_h > 0.0:
                            y_pos = max(0.0, sv_h - inset_y - btn_h)
                btn.setFrameOrigin_((float(inset_x) + idx * spacing, float(y_pos)))  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                continue

    def _set_application_icon(
        self,
        app: object,
        ns: dict[str, object],
        color_rgba: tuple[int, int, int, int] | None = None,
        icon_path: str | Path | None = None,
    ) -> None:
        try:
            if icon_path is not None:
                image = self._load_image_from_path(ns, Path(icon_path))
                if image is not None:
                    app.setApplicationIconImage_(image)
                    return
            default_icon = Path(__file__).resolve().parents[3] / "assets" / "icon.png"
            if default_icon.exists():
                image = self._load_image_from_path(ns, default_icon)
                if image is not None:
                    app.setApplicationIconImage_(image)
                    return
            if color_rgba is None:
                return
            r, g, b, a = color_rgba
            image = ns["NSImage"].alloc().initWithSize_((64.0, 64.0))
            image.lockFocus()
            ns["NSColor"].colorWithRed_green_blue_alpha_(
                max(0.0, min(1.0, float(r) / 255.0)),
                max(0.0, min(1.0, float(g) / 255.0)),
                max(0.0, min(1.0, float(b) / 255.0)),
                max(0.0, min(1.0, float(a) / 255.0)),
            ).setFill()
            ns["NSBezierPath"].fillRect_(ns["NSMakeRect"](0.0, 0.0, 64.0, 64.0))
            image.unlockFocus()
            app.setApplicationIconImage_(image)
        except Exception:
            return

    def _load_image_from_path(self, ns: dict[str, object], path: Path) -> object | None:
        try:
            image = ns["NSImage"].alloc().initWithContentsOfFile_(str(path))
            if image is None:
                return None
            size = image.size()
            if size is None or size.width == 0 or size.height == 0:
                return None
            return image
        except Exception:
            return None

    def attach_resize_callback(
        self,
        handle: MacOSWindowHandle,
        callback: Callable[[float, float], None] | None,
    ) -> None:
        """Attach or detach an NSWindowDelegate that fires on live window resize."""
        window = handle.window
        win_key = id(window)
        if callback is None:
            prev = self._window_delegates.pop(win_key, None)
            if prev is not None and hasattr(window, "setDelegate_"):
                try:
                    window.setDelegate_(None)
                except Exception:  # noqa: BLE001
                    pass
            return

        meta = self._window_titlebar_meta.get(win_key)

        def _reapply_titlebar(win: object) -> None:
            if meta is None:
                return
            style, inset = meta
            if style == "hidden_inset":
                self._apply_traffic_light_buttons(
                    win,
                    style,
                    constants=self._load_titlebar_constants(),
                    inset=inset,
                )

        delegate = _WindowResizeDelegate.alloc().initWithCallback_titlebarReapply_(
            callback,
            _reapply_titlebar,
        )
        self._window_delegates[win_key] = delegate
        if hasattr(window, "setDelegate_"):
            try:
                window.setDelegate_(delegate)
            except Exception:  # noqa: BLE001
                pass

    def destroy_window(self, handle: MacOSWindowHandle) -> None:
        window = handle.window
        win_key = id(window)
        self._window_titlebar_meta.pop(win_key, None)
        if win_key in self._window_delegates:
            self._window_delegates.pop(win_key, None)
            if hasattr(window, "setDelegate_"):
                try:
                    window.setDelegate_(None)
                except Exception:  # noqa: BLE001
                    pass
        try:
            window.orderOut_(None)
            window.close()
        except Exception:  # noqa: BLE001
            # shutdown path should be best-effort
            return

    def pump_events(self) -> None:
        with _autorelease_pool():
            ns = self._imports()
            app = ns["NSApp"]()
            if app is None:
                return
            from AppKit import NSDefaultRunLoopMode, NSEventMaskAny  # type: ignore
            from Foundation import NSDate  # type: ignore

            while True:
                event = app.nextEventMatchingMask_untilDate_inMode_dequeue_(
                    NSEventMaskAny,
                    NSDate.dateWithTimeIntervalSinceNow_(0.0),
                    NSDefaultRunLoopMode,
                    True,
                )
                if event is None:
                    break
                app.sendEvent_(event)
            app.updateWindows()

    def is_window_open(self, handle: MacOSWindowHandle) -> bool:
        window = handle.window
        try:
            return bool(window.isVisible())
        except Exception:  # noqa: BLE001
            return False

    def _install_main_menu(self, *, app, menu_config: MacOSMenuConfig | None) -> None:
        try:
            from AppKit import NSMenu, NSMenuItem  # type: ignore
        except Exception:
            return
        app_name = menu_config.app_title if menu_config is not None else "Luvatrix"
        main_menu = NSMenu.alloc().initWithTitle_(app_name)
        top_sections = ("Luvatrix", "File", "Edit", "View", "Debug", "Window", "Help")
        self._menu_targets = []
        for section in top_sections:
            section_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(section, None, "")
            section_menu = NSMenu.alloc().initWithTitle_(section)
            if section == "Debug":
                self._populate_debug_section(section_menu=section_menu, menu_config=menu_config)
            elif section == "Edit":
                for title, action, key_equivalent in _STANDARD_EDIT_MENU_ITEMS:
                    item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                        title, action, key_equivalent
                    )
                    section_menu.addItem_(item)
            elif section == "View":
                for title, action, key_equivalent in _STANDARD_VIEW_MENU_ITEMS:
                    item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                        title, action, key_equivalent
                    )
                    section_menu.addItem_(item)
            else:
                placeholder = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("No Action", None, "")
                placeholder.setEnabled_(False)
                section_menu.addItem_(placeholder)
            main_menu.addItem_(section_item)
            main_menu.setSubmenu_forItem_(section_menu, section_item)
        app.setMainMenu_(main_menu)

    def _populate_debug_section(self, *, section_menu, menu_config: MacOSMenuConfig | None) -> None:
        from AppKit import NSMenuItem  # type: ignore

        if menu_config is None or not menu_config.debug_actions:
            placeholder = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Debug Menu Unavailable", None, "")
            placeholder.setEnabled_(False)
            section_menu.addItem_(placeholder)
            return
        callback = menu_config.on_debug_action
        for idx, action in enumerate(menu_config.debug_actions):
            target = _MenuActionTarget.alloc().initWithCallback_actionId_(callback, action.action_id)
            self._menu_targets.append(target)
            item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(action.label, "onMenuAction:", "")
            item.setTarget_(target)
            item.setTag_(idx)
            item.setEnabled_(bool(action.enabled))
            section_menu.addItem_(item)


_MENU_ACTION_TARGET_CLASS_NAME = "_LuvatrixDebugMenuTarget"
_MENU_ACTION_TARGET_CLASS: type[object] | None = None


def _resolve_menu_action_target_class() -> type[object] | None:
    global _MENU_ACTION_TARGET_CLASS
    if _MENU_ACTION_TARGET_CLASS is not None:
        return _MENU_ACTION_TARGET_CLASS
    try:
        from Foundation import NSObject  # type: ignore
    except Exception:
        return None
    try:
        import objc  # type: ignore

        existing = objc.lookUpClass(_MENU_ACTION_TARGET_CLASS_NAME)
        if existing is not None:
            _MENU_ACTION_TARGET_CLASS = existing
            return existing
    except Exception:
        pass
    dynamic = type(
        _MENU_ACTION_TARGET_CLASS_NAME,
        (NSObject,),
        {
            "initWithCallback_actionId_": _MenuActionTarget.initWithCallback_actionId_,
            "onMenuAction_": _MenuActionTarget.onMenuAction_,
        },
    )
    _MENU_ACTION_TARGET_CLASS = dynamic
    return dynamic


class _MenuActionTarget:
    @classmethod
    def alloc(cls):
        target_cls = _resolve_menu_action_target_class()
        if target_cls is None:
            return cls()
        return target_cls.alloc()

    def initWithCallback_actionId_(self, callback, action_id):
        self._callback = callback
        self._action_id = action_id
        return self

    def onMenuAction_(self, _sender):
        try:
            self._callback(str(self._action_id))
        except Exception:
            return


_WINDOW_RESIZE_DELEGATE_CLASS_NAME = "_LuvatrixWindowResizeDelegate"
_WINDOW_RESIZE_DELEGATE_CLASS: type[object] | None = None


def _resolve_window_resize_delegate_class() -> type[object] | None:
    global _WINDOW_RESIZE_DELEGATE_CLASS
    if _WINDOW_RESIZE_DELEGATE_CLASS is not None:
        return _WINDOW_RESIZE_DELEGATE_CLASS
    try:
        from Foundation import NSObject  # type: ignore
    except Exception:
        return None
    try:
        import objc  # type: ignore

        existing = objc.lookUpClass(_WINDOW_RESIZE_DELEGATE_CLASS_NAME)
        if existing is not None:
            _WINDOW_RESIZE_DELEGATE_CLASS = existing
            return existing
    except Exception:
        pass
    dynamic = type(
        _WINDOW_RESIZE_DELEGATE_CLASS_NAME,
        (NSObject,),
        {
            "initWithCallback_titlebarReapply_": _WindowResizeDelegate.initWithCallback_titlebarReapply_,
            "windowDidResize_": _WindowResizeDelegate.windowDidResize_,
        },
    )
    _WINDOW_RESIZE_DELEGATE_CLASS = dynamic
    return dynamic


class _WindowResizeDelegate:
    @classmethod
    def alloc(cls):
        target_cls = _resolve_window_resize_delegate_class()
        if target_cls is None:
            return cls()
        return target_cls.alloc()

    def initWithCallback_titlebarReapply_(self, callback, titlebar_reapply):
        self._callback = callback
        self._titlebar_reapply = titlebar_reapply
        return self

    def windowDidResize_(self, notification) -> None:
        try:
            window = notification.object() if hasattr(notification, "object") else None
            if window is None:
                return
            if callable(self._titlebar_reapply):
                self._titlebar_reapply(window)
            content_view = window.contentView() if hasattr(window, "contentView") else None
            if content_view is None:
                return
            rect = content_view.bounds() if hasattr(content_view, "bounds") else content_view.frame()
            w = float(rect.size.width)
            h = float(rect.size.height)
            if w > 0.0 and h > 0.0 and math.isfinite(w) and math.isfinite(h):
                self._callback(w, h)
        except Exception:  # noqa: BLE001
            return
