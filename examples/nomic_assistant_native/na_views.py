"""Scene chrome primitives for sidebar + transcript + composer (headless-testable)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import na_config
import na_store

COMPOSER_HEIGHT = na_config.COMPOSER_HEIGHT
SIDEBAR_WIDTH = na_config.SIDEBAR_WIDTH


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True)
class Layout:
    sidebar: Rect
    transcript: Rect
    composer: Rect
    header: Rect


# Below this remaining main-column width, phone portrait stacks list + composer
# full-bleed instead of squeezing a ~100pt side strip (broken UITextField).
_PHONE_MAIN_MIN_WIDTH = 180.0


def compute_layout(
    *,
    width: float,
    height: float,
    sidebar_width: float = SIDEBAR_WIDTH,
    safe_top: float | None = None,
    safe_bottom: float | None = None,
) -> Layout:
    w = float(width)
    h = float(height)
    top = float(na_config.SAFE_AREA_TOP_PX if safe_top is None else safe_top)
    bottom = float(na_config.SAFE_AREA_BOTTOM_PX if safe_bottom is None else safe_bottom)
    side_w = max(52.0, min(float(sidebar_width), w * 0.7))
    composer_h = float(COMPOSER_HEIGHT)
    header_h = float(na_config.HEADER_HEIGHT)
    content_bottom = max(top + header_h + composer_h, h - bottom)
    composer_y = content_bottom - composer_h
    # Phone / narrow: full-width session list above a full-width composer bar.
    if (w - side_w) < _PHONE_MAIN_MIN_WIDTH:
        return Layout(
            sidebar=Rect(0.0, top, w, max(0.0, composer_y - top)),
            header=Rect(0.0, top, w, 0.0),
            transcript=Rect(0.0, top, 0.0, 0.0),
            composer=Rect(0.0, composer_y, w, composer_h),
        )
    main_x = side_w
    main_w = max(0.0, w - side_w)
    header_y = top
    transcript_y = header_y + header_h
    transcript_h = max(0.0, composer_y - transcript_y)
    return Layout(
        sidebar=Rect(0.0, top, side_w, max(0.0, content_bottom - top)),
        header=Rect(main_x, header_y, main_w, header_h),
        transcript=Rect(main_x, transcript_y, main_w, transcript_h),
        composer=Rect(main_x, composer_y, main_w, composer_h),
    )


def build_scene_primitives(
    state: na_store.AssistantStore,
    *,
    width: float,
    height: float,
    sidebar_width: float = SIDEBAR_WIDTH,
    include_composer_label: bool = True,
) -> list[dict[str, Any]]:
    """Return a flat list of draw commands (not a live Metal scene).

    Unit tests assert on this structure. ``app_main`` maps the same geometry
    onto ``frame.rect`` / ``frame.text`` when a real target is present.

    When a native ``UITextField`` owns the composer, pass
    ``include_composer_label=False`` so the scene placeholder does not draw
    under / beside the field (truncated double-text).
    """
    layout = compute_layout(width=width, height=height, sidebar_width=sidebar_width)
    out: list[dict[str, Any]] = []

    def _rect(
        *,
        role: str,
        rect: Rect,
        color: tuple[int, int, int, int],
    ) -> None:
        # Scene graph rejects width/height <= 0; phone stacked layout collapses
        # transcript/header to empty rects — skip them instead of crashing the frame.
        if rect.width <= 0.0 or rect.height <= 0.0:
            return
        out.append(
            {
                "kind": "rect",
                "role": role,
                "x": rect.x,
                "y": rect.y,
                "width": rect.width,
                "height": rect.height,
                "color": color,
            }
        )

    _rect(role="sidebar", rect=layout.sidebar, color=na_config.COLOR_SIDEBAR)
    _rect(role="transcript", rect=layout.transcript, color=na_config.COLOR_BG)
    _rect(role="composer", rect=layout.composer, color=na_config.COLOR_SURFACE)

    def _text(
        *,
        role: str,
        x: float,
        y: float,
        text: str,
        color: tuple[int, int, int, int],
        font_size_px: float = na_config.FONT_SIZE_UI_PX,
        **extra: Any,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "kind": "text",
            "role": role,
            "x": x,
            "y": y,
            "text": text,
            "color": color,
            "font_family": na_config.FONT_FAMILY,
            "font_size_px": float(font_size_px),
        }
        payload.update(extra)
        return payload

    out.append(
        _text(
            role="sidebar",
            x=layout.sidebar.x + 16,
            y=layout.sidebar.y + 18,
            text="Nomic",
            color=na_config.COLOR_FG,
            font_size_px=na_config.FONT_SIZE_BRAND_PX,
        )
    )

    def _status_anchor() -> tuple[float, float]:
        # Wide layout: status lives in the main-column header.
        # Phone stack collapses the header — keep status under "New Session"
        # so it never paints through the brand wordmark.
        if layout.header.height > 0.0 and layout.transcript.width > 0.0:
            return layout.transcript.x + 24.0, layout.header.y + 18.0
        return layout.sidebar.x + 16.0, layout.sidebar.y + 78.0

    if state.needs_login:
        sx, sy = _status_anchor()
        out.append(
            _text(
                role="header",
                x=sx,
                y=sy,
                text=state.status_message or "Sign in to continue",
                color=na_config.COLOR_MUTED,
                font_size_px=na_config.FONT_SIZE_MUTED_PX,
            )
        )
    elif state.status_message:
        sx, sy = _status_anchor()
        out.append(
            _text(
                role="header",
                x=sx,
                y=sy,
                text=state.status_message,
                color=na_config.COLOR_MUTED,
                font_size_px=na_config.FONT_SIZE_MUTED_PX,
            )
        )
    out.append(
        _text(
            role="sidebar",
            x=layout.sidebar.x + 16,
            y=layout.sidebar.y + 56,
            text="New Session",
            color=na_config.COLOR_PRIMARY,
        )
    )

    scroll_y = float(getattr(state, "sidebar_scroll_y", 0.0) or 0.0)
    row_y = layout.sidebar.y + 96.0 - scroll_y
    sidebar_bottom = layout.sidebar.y + layout.sidebar.height
    for session in state.sessions:
        if row_y + 28.0 < layout.sidebar.y + 84.0:
            row_y += 28.0
            continue
        if row_y > sidebar_bottom:
            break
        out.append(
            _text(
                role="sidebar",
                x=layout.sidebar.x + 16,
                y=row_y,
                text=session.title or "New session",
                color=na_config.COLOR_FG,
                session_id=session.id,
            )
        )
        row_y += 28.0

    msg_scroll = float(getattr(state, "transcript_scroll_y", 0.0) or 0.0)
    msg_y = layout.transcript.y + 20.0 - msg_scroll
    transcript_bottom = layout.transcript.y + layout.transcript.height
    for message in state.messages:
        if msg_y + 36.0 < layout.transcript.y:
            msg_y += 36.0
            continue
        if msg_y > transcript_bottom:
            break
        out.append(
            _text(
                role="transcript",
                x=layout.transcript.x + 24,
                y=msg_y,
                text=message.text,
                color=na_config.COLOR_FG,
                message_id=message.id,
                message_role=message.role,
            )
        )
        msg_y += 36.0

    # Composer label stays as a fallback when native UITextField is unavailable.
    if include_composer_label:
        composer_label = state.composer_text.strip() or na_config.DEFAULT_PLACEHOLDER
        out.append(
            _text(
                role="composer",
                x=layout.composer.x + 24,
                y=layout.composer.y + 28,
                text=composer_label,
                color=na_config.COLOR_MUTED
                if not state.composer_text.strip()
                else na_config.COLOR_FG,
            )
        )
    return out
