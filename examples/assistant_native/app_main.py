"""Assistant Native — hand-written seam over the generated component tree.

This file is HAND-WRITTEN and outside the compiler's write set:
`luvatrix_core.core.figma_codegen` writes only `generated/` plus
`app.toml` (the output allowlist), so state, data binding, interaction
wiring, and theming hook here and survive regeneration byte-identically.

The `generated/` tree is compiler output for the frozen Figma fixture
(the hand-derived mobile slice of frame 6492:42089 in
`tests/test_figma_codegen.py`); regenerate it with
`compile_figma_app` + `write_generated_app`. NATIVE-05 regenerates it
from the live document snapshot (store-side inputs, never committed).

Seams this app demonstrates:

- Rendering: a retained scene (`App.frame(..., retained=True)`) painted
  by `generated.screens.build_screen` in render-on-invalidation mode.
  Headless smoke: `uv run python main.py run-app examples/assistant_native
  --render headless --render-mode scene --ticks 2 --energy-safety off`
  (the generated builders target the scene paint surface; the UI frame
  pipeline has no extended-text/image/shadow params).
- Data binding (NATIVE-05): `generated.bindings.REPEAT_REGIONS` carries
  the #409 repeat-region record shapes (region id, pitch, template,
  field names); wire runtime records to rebind the frozen list rows.
- Interactions (D7, NATIVE-05): `generated.interactions.VARIANT_FLIPS`
  carries the compiled hover/click variant flips and
  `FLIP_TARGET_BOXES` the baked hit boxes; wire pointer events to
  `variant_choices` on `build_screen`. The equivalent #412
  `InteractionEngine` construction is the doc-backed alternative.
- Assets (NATIVE-04/05): `generated.assets.ASSET_FOR` resolves every
  image draw — #411 manifest refs plus the NATIVE-04 baked fallbacks
  (`BAKE_ASSETS`) — to HxWx4 rgba payloads at runtime; image paints
  stay geometry-only and targets skip them until a payload loader is
  wired. Fonts may be embedded at runtime but are never committed
  (decision D3).
"""

from __future__ import annotations

import sys
from pathlib import Path

# The runtime loads this module via spec_from_file_location without putting
# the app folder on sys.path; sibling modules import flat, so register the
# folder before importing the generated package (same pattern as the other
# multi-module examples).
APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from luvatrix.app import App

from generated import screens


class AssistantNativeApp(App):
    """Render-on-invalidation retained scene over the generated tree."""

    def setup(self) -> None:
        self.set_continuous_render(False)
        self._variant_choices: dict[str, str] = {}

    def render(self) -> None:
        with self.frame(clear=screens.CLEAR_COLOR, retained=True) as frame:
            screens.build_screen(frame, variant_choices=self._variant_choices)


def create() -> AssistantNativeApp:
    return AssistantNativeApp()