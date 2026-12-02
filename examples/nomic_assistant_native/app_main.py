"""Native Luvatrix iOS Nomic Assistant scaffold (sidebar + transcript + composer).

drive-next was not available on this Linux VM, so the Option A app lives under
``examples/nomic_assistant_native/`` until it can be mirrored into
``apps/nomic-assistant-native/`` on a drive-next checkout. Auth cookie harvest
and HTTP client stubs are unit-tested with fakes; Simulator wiring waits for Mac.
"""
from __future__ import annotations

import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from luvatrix.app import App

import na_auth
import na_config
import na_store
import na_views


class _MemorySessionStore:
    def __init__(self, value: str | None = None) -> None:
        self._value = value

    def load(self) -> str | None:
        return self._value

    def save(self, value: str) -> None:
        self._value = value

    def clear(self) -> None:
        self._value = None


class NomicAssistantNativeApp(App):
    def setup(self) -> None:
        self.store = na_store.AssistantStore()
        self.auth = na_auth.AuthSession(store=_MemorySessionStore())
        self.set_continuous_render(False)

    def __init__(self) -> None:
        # Headless unit tests call layout/render helpers before runtime ``init``.
        self.store = na_store.AssistantStore()
        self.auth = na_auth.AuthSession(store=_MemorySessionStore())
        self._continuous_render = False
        self._render_requested = True

    def layout_snapshot(self, *, width: float, height: float) -> dict:
        layout = na_views.compute_layout(width=width, height=height)
        return {
            "sidebar": {
                "x": layout.sidebar.x,
                "y": layout.sidebar.y,
                "width": layout.sidebar.width,
                "height": layout.sidebar.height,
            },
            "transcript": {
                "x": layout.transcript.x,
                "y": layout.transcript.y,
                "width": layout.transcript.width,
                "height": layout.transcript.height,
            },
            "composer": {
                "x": layout.composer.x,
                "y": layout.composer.y,
                "width": layout.composer.width,
                "height": layout.composer.height,
            },
        }

    def render(self) -> None:
        width = float(self.display.width_px)
        height = float(self.display.height_px)
        primitives = na_views.build_scene_primitives(
            self.store,
            width=width,
            height=height,
        )
        with self.frame(clear=na_config.COLOR_BG) as frame:
            for prim in primitives:
                if prim["kind"] == "rect":
                    frame.rect(
                        x=float(prim["x"]),
                        y=float(prim["y"]),
                        width=float(prim["width"]),
                        height=float(prim["height"]),
                        color=tuple(prim["color"]),
                    )
                elif prim["kind"] == "text":
                    frame.text(
                        str(prim["text"]),
                        x=float(prim["x"]),
                        y=float(prim["y"]),
                        color=tuple(prim["color"]),
                    )


def create() -> NomicAssistantNativeApp:
    return NomicAssistantNativeApp()
