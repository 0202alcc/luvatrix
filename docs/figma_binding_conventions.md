# Figma Engine Data Binding Conventions

This document defines how the Figma-document-to-luvatrix rendering engine binds live data into a frozen Figma document at render time. The engine modules live in `luvatrix_core/core/`:

- `figma_document` — typed parse of the Figma REST document (nodes, paints, typography).
- `figma_tokens` — variable token theme registry (`FigmaTheme`), bound by token name at render time (hex comparisons are case-insensitive).
- `figma_components` — instance → component set → variant resolution (`ComponentLibrary`).
- `figma_binding` — the repeat-template and data-binding conventions described here.
- `figma_scene` — doc model → `SceneFrame` primitives mapping (`map_figma_frame_to_scene`).

## Repeat templates

A frame or slot node whose **children are all instances resolving to the same component set** is a live-data list region. The frozen Assistant dumps show exactly this shape: task and artifact list rows appear as homogeneous instance sequences.

- The **first row** is the template. The vertical **pitch** between rows derives from the first two dump rows' `y` delta (row height when only one row exists).
- `figma_binding.find_repeat_templates(root, library)` discovers these regions; mixed frames (instances plus other children) are not templates.
- At render time, pass `repeat_bindings` to `map_figma_frame_to_scene` keyed by the **region node id**:

```python
mapping = map_figma_frame_to_scene(
    root,
    component_library=library,
    repeat_bindings={
        "<region-node-id>": [
            {"properties": {"State": "Hover"}, "data": {"title": "Review the stack"}},
            {"title": "Ship the parity gate"},  # flat record == data-only
        ],
    },
)
```

## Record shape

Each record is a mapping:

| Key | Meaning |
| --- | --- |
| `"properties"` | Optional variant selection, a subset match through `ComponentLibrary.select_variant` (`State=Default/Hover/Click`, `Type=Document/Drawing/Table`, any combination). No match falls back to the referenced variant then `State=Default`. |
| `"data"` | Text bindings (see below). |
| any other key | Text binding when `"data"` is absent — a flat record is pure text data. |

## Text-by-name binding

Inside an expanded row, a `TEXT` node binds a record field when its **node name equals the field key**. `figma_binding.apply_text_bindings` returns a new subtree (the parsed document is never mutated); unknown keys are ignored. Name rows' primary labels `title`, `name`, and similar stable keys in the component masters.

## Slots as live-data regions

Slot nodes (the Assistant page's `Tree`, `Actions slot`) are regions the app can fill with live content. They follow the same conventions: key `repeat_bindings` (or future single-content bindings) by the slot node id; a slot whose children are a homogeneous instance sequence is a repeat region like any frame.

## Fallbacks and edge cases

- An **unbound region** keeps its template rows expanded through the component library (figma-4 behavior).
- An **empty record list** renders no rows — the region is cleared, which is correct for empty live data.
- A region **without instance rows** ignores the binding and renders normally.
- `repeat_bindings` **requires** `component_library`; the mapping raises `ValueError` otherwise.
- Instances that already carry children in the document are never expanded from the library — dump-provided content wins.
- Per-instance variant state outside repeat regions uses `variant_overrides` (figma-4), keyed by instance node id.

## Parity tooling

`tools/figma_parity_gate.py` renders a frame from a document JSON through the mapping and the CPU rasterizer and reports numeric pixel-diff metrics (MAE, tolerance-bounded mismatch rates split by mapped text boxes, max diff). The parity floor: structure pixels match (~0 non-text mismatch) and residual differences are confined to text glyph anti-aliasing edges. No image artifacts are produced or inspected by the gate.
