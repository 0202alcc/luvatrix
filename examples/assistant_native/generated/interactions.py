"""Generated interaction seam (compiler output — regenerate, do not edit).

The compiled form of the D7 interaction scope: hover and click
`CHANGE_TO` variant flips only. `VARIANT_FLIPS` maps the Figma
instance id to trigger -> variant key; `FLIP_TARGET_BOXES` carries
each flip target's baked-absolute hit box in frame coordinates so
hand code can hit-test pointer events without the document.

The equivalent #412 runtime is a hand-written seam: construct
`figma_interactions.InteractionEngine` against the live parsed
document when running with doc access, or wire pointer events to
these tables for the compiled app (NATIVE-05 does the latter for
the demo). Other prototype actions (navigation, variables, URLs)
stay out of v1 native scope.
"""

VARIANT_FLIPS = {
    '6492:42122': {
        'ON_CLICK': 'State=Active',
        'ON_HOVER': 'State=Hover',
    },
}

FLIP_TARGET_BOXES = {
    '6492:42122': (326.0, 750.0, 36.0, 36.0),
}
