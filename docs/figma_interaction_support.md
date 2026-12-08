# Figma Prototype Interaction Support Matrix

How the engine parses and executes Figma REST prototype data (`interactions` and
legacy `reactions`) — see `luvatrix_core/core/figma_document.py` (typed parse)
and `luvatrix_core/core/figma_interactions.py` (`InteractionEngine` runtime).
State is observable (`current_frame_id`, `back_stack`, `overlays`,
`instance_variants`, `variables`, `content_offset`) and `render()` maps the
current screen plus overlays through the figma-5 mapping.

## Triggers

| REST trigger | Parses | Runtime | Notes |
| --- | --- | --- | --- |
| `ON_CLICK` | yes | yes | pointer down + up on the same interactive node |
| `ON_HOVER` | yes | yes | fires on pointer-move enter; hover-driven `CHANGE_TO` reverts on leave |
| `MOUSE_ENTER` | yes | yes | same dispatch point as `ON_HOVER` |
| `MOUSE_LEAVE` | yes | yes | fires on pointer-move off the node; clears hover variant state |
| `ON_PRESS` | yes | yes | pointer down on the node |
| `ON_DRAG` | yes | yes | first pointer move while pressed (no continuous drag events v1) |
| `ON_KEY_DOWN` | yes | yes | `keyCodes` matched against the event key; fires on all matching interactive nodes of the current screen |
| `AFTER_TIMEOUT` | yes | yes | a `timeout` event fires all `AFTER_TIMEOUT` interactions of the current screen |
| anything else | kept raw + doc warning | never fires | unknown triggers parse tolerantly and no-op |

## Actions

| REST action | Parses | Runtime | Notes |
| --- | --- | --- | --- |
| `NODE` + `NAVIGATE` | yes | yes | swaps the current screen, pushes the previous onto the back stack, clears overlays and scroll offset |
| `NODE` + `BACK` | yes | yes | pops the back stack; no-op when empty |
| `NODE` + `SWAP` | yes | yes | replaces the current screen without history |
| `NODE` + `OVERLAY` | yes | yes | pushes the overlay frame; overlays paint at their canvas position with an intercepting hit test |
| `NODE` + `CLOSE_OVERLAY` (and `CLOSE`) | yes | yes | pops the topmost overlay; no-op when none is open |
| `NODE` + `SCROLL_TO` | yes | yes | sets the frame content offset to the destination node's position |
| `NODE` + `CHANGE_TO` | yes | yes | swaps the containing instance's variant through the figma-4 `ComponentLibrary`; hover-driven swaps are transient, other triggers persist |
| `SET_VARIABLE` | yes | yes | writes the raw `VariableID:<hash>/<local-id>` into the variable store |
| `CONDITIONAL` | yes | yes | boolean truthiness of the expression variable against the store, then/else branches dispatched (branch actions parse recursively) |
| `URL` / legacy `OPEN_URL` | yes (alias warning for `OPEN_URL`) | warn once, no-op | the renderer never opens external URLs |
| anything else | skipped + doc warning | never executes | unknown action kinds parse-drop with a warning |

Multiple actions per trigger execute in order. Transitions (`DISSOLVE`,
easing, duration) parse into `NodeAction.transition_type`/`duration` but play
instantly — transition animation is out of scope for v1.

## Variables — blocked on snapshot refresh

`SET_VARIABLE` and `CONDITIONAL` run against a store keyed by the raw
`VariableID:<collection-hash>/<local-id>` strings from the document. Resolving
those ids to names/values needs a variables snapshot that carries ids,
collections, and modes. The REST variables API is Enterprise-only (403 for
this file), and the frozen snapshot
(`internal/figma/variables-main-page.json`, name → resolved value only) has no
ids — so id-based resolution cannot run today. The Assistant Main page
document references 81 distinct variable ids (full list in
`internal/figma/referenced-variable-ids.json`). Until the snapshot refresh
lands, the engine treats variable ids as opaque strings: callers pre-seed
`engine.variables` or actions set them at runtime; no theme binding happens by
id.

## Real-data coverage (Nomic Platform v3, Assistant page)

The Assistant Main page frame carries 65 interactive nodes: 57 `ON_HOVER`,
9 `ON_CLICK`, 2 `AFTER_TIMEOUT`, 1 `ON_PRESS`; 68 `CHANGE_TO` variant swaps
(hover/click component destinations) and 1 `NAVIGATE`. No `SET_VARIABLE`,
`CONDITIONAL`, `URL`, overlays, or scroll-to actions exist in this file — those
paths are exercised by synthetic fixtures in `tests/test_figma_interactions.py`.
