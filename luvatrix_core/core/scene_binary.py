"""Binary scene encoding v1 (resolved D7) — the Python side of the wire format.

The LVXS successor: a strict, deterministic, little-endian byte container
for the same scene-format-v0 documents the JSON emitter produces
(:mod:`luvatrix_core.core.scene_format`). The Android path routes the FULL
scene through it (``AndroidNativeSceneTarget`` hands the presenter the
document payload instead of the lossy 5-primitive JSON/LVXS packet —
rounded rects, images, and shadows ride the wire for the first time), and
the Rust runtime decodes it in ``luvatrix_scene::binary``. The committed
fixture ``rust/luvatrix-scene/tests/fixtures/all_nodes.bin`` pins the two
implementations byte-for-byte so they can never drift.

Layout, field orders, and the strict fail-closed decode rules are specified
in ``rust/luvatrix-scene/src/binary.rs``; this module is the mirror.
Serialization reuses the JSON emitter's validation and canonicalization
(``document_to_dict`` / ``document_from_dict``) so the two encodings can
never disagree about what a valid document is.
"""

from __future__ import annotations

import struct
from typing import Any

from luvatrix_core.core.scene_format import document_from_dict, document_to_dict
from luvatrix_core.core.scene_graph import SceneFrame

MAGIC = b"LUSC"
BINARY_ENCODING_VERSION = 1
HEADER_LEN = 76


def dumps_document_binary(frame: SceneFrame) -> bytes:
    """Serialize a frame to the canonical binary encoding v1 payload."""
    raise NotImplementedError("RUST-11 stage B: binary scene encoding v1")


def loads_document_binary(payload: bytes) -> SceneFrame:
    """Parse and validate a binary v1 payload back into a ``SceneFrame``."""
    raise NotImplementedError("RUST-11 stage B: binary scene encoding v1")