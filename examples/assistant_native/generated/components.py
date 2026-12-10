"""Generated component builders (compiler output — regenerate, do not edit).

One builder per collapsed Figma instance, keyed to its node id
(`BUILDER_NODE_IDS`); flip-capable instances carry one builder per
referenced variant (#408 literal selections) plus a dispatch driven by
the D7 flip seam. Coordinates are baked-absolute (decision D5).
"""

from . import tokens

BUILDER_NODE_IDS = {
    'build_composer_action__6492_42122': '6492:42122',
    'build_composer_action__6492_42122__state_default': '6492:42122',
    'build_composer_action__6492_42122__state_active': '6492:42122',
    'build_composer_action__6492_42122__state_hover': '6492:42122',
    'build_row_1__6492_42160': '6492:42160',
    'build_row_2__6492_42161': '6492:42161',
    'build_row_3__6492_42162': '6492:42162',
}


def build_composer_action__6492_42122(frame, variant=None):
    """Variant dispatch for Figma instance `6492:42122` (composer action) — D7 hover/click flips."""
    if variant is None:
        variant = 'State=Default'
    builder = VARIANT_BUILDERS['6492:42122'].get(variant)
    if builder is None:
        raise ValueError('unknown variant ' + repr(variant) + ' for Figma instance 6492:42122')
    builder(frame)

def build_composer_action__6492_42122__state_default(frame):
    """`State=Default` variant of Figma instance `6492:42122` (composer action)."""

    # figma `6492:42122` (State=Default)
    frame.rounded_rect(
        x=326.0,
        y=750.0,
        width=36.0,
        height=36.0,
        radius=18.0,
        color=tokens.COLOR_FFFFFF,
        stroke=tokens.COLOR_00000000,
        stroke_width=0.0,
    )

    # figma `6492:5013` (icon glyph)
    frame.rect(
        x=338.0,
        y=762.0,
        width=12.0,
        height=12.0,
        color=tokens.COLOR_262B27,
    )


def build_composer_action__6492_42122__state_active(frame):
    """`State=Active` variant of Figma instance `6492:42122` (composer action)."""

    # figma `6492:42122` (State=Active)
    frame.rounded_rect(
        x=326.0,
        y=750.0,
        width=36.0,
        height=36.0,
        radius=18.0,
        color=tokens.COLOR_EBECEB,
        stroke=tokens.COLOR_00000000,
        stroke_width=0.0,
    )

    # figma `6492:5015` (icon glyph)
    frame.rect(
        x=338.0,
        y=762.0,
        width=12.0,
        height=12.0,
        color=tokens.COLOR_262B27,
    )


def build_composer_action__6492_42122__state_hover(frame):
    """`State=Hover` variant of Figma instance `6492:42122` (composer action)."""

    # figma `6492:42122` (State=Hover)
    frame.rounded_rect(
        x=326.0,
        y=750.0,
        width=36.0,
        height=36.0,
        radius=18.0,
        color=tokens.COLOR_F1F1EA,
        stroke=tokens.COLOR_00000000,
        stroke_width=0.0,
    )

    # figma `6492:5014` (icon glyph)
    frame.rect(
        x=338.0,
        y=762.0,
        width=12.0,
        height=12.0,
        color=tokens.COLOR_262B27,
    )


def build_row_1__6492_42160(frame):
    """Component builder for Figma instance `6492:42160` (row 1)."""

    # figma `6492:42160` (Type=Message, State=Default)
    frame.rounded_rect(
        x=12.0,
        y=300.0,
        width=366.0,
        height=56.0,
        radius=8.0,
        color=tokens.COLOR_FFFFFF,
        stroke=tokens.COLOR_00000000,
        stroke_width=0.0,
    )

    # figma `6492:6011` (title)
    family, weight, size, line_height_px, letter_spacing_px = tokens.FONT_SWITZER_500_12
    frame.text(
        'Design review notes',
        x=24.0,
        y=310.0,
        font_size_px=size,
        color=tokens.COLOR_262B27,
        max_width_px=320.0,
        line_height_px=line_height_px,
        letter_spacing_px=letter_spacing_px,
        font_weight=weight,
        align_horizontal='LEFT',
        align_vertical='CENTER',
        box_width_px=320.0,
        box_height_px=20.0,
        font_family=family,
    )

    # figma `6492:6012` (meta)
    family, weight, size, line_height_px, letter_spacing_px = tokens.FONT_SWITZER_400_10
    frame.text(
        '2m ago',
        x=24.0,
        y=330.0,
        font_size_px=size,
        color=tokens.COLOR_2E343099,
        max_width_px=320.0,
        line_height_px=line_height_px,
        letter_spacing_px=letter_spacing_px,
        font_weight=weight,
        align_horizontal='LEFT',
        align_vertical='CENTER',
        box_width_px=320.0,
        box_height_px=16.0,
        font_family=family,
    )


def build_row_2__6492_42161(frame):
    """Component builder for Figma instance `6492:42161` (row 2)."""

    # figma `6492:42161` (Type=Message, State=Default)
    frame.rounded_rect(
        x=12.0,
        y=364.0,
        width=366.0,
        height=56.0,
        radius=8.0,
        color=tokens.COLOR_FFFFFF,
        stroke=tokens.COLOR_00000000,
        stroke_width=0.0,
    )

    # figma `6492:6011` (title)
    family, weight, size, line_height_px, letter_spacing_px = tokens.FONT_SWITZER_500_12
    frame.text(
        'Design review notes',
        x=24.0,
        y=374.0,
        font_size_px=size,
        color=tokens.COLOR_262B27,
        max_width_px=320.0,
        line_height_px=line_height_px,
        letter_spacing_px=letter_spacing_px,
        font_weight=weight,
        align_horizontal='LEFT',
        align_vertical='CENTER',
        box_width_px=320.0,
        box_height_px=20.0,
        font_family=family,
    )

    # figma `6492:6012` (meta)
    family, weight, size, line_height_px, letter_spacing_px = tokens.FONT_SWITZER_400_10
    frame.text(
        '2m ago',
        x=24.0,
        y=394.0,
        font_size_px=size,
        color=tokens.COLOR_2E343099,
        max_width_px=320.0,
        line_height_px=line_height_px,
        letter_spacing_px=letter_spacing_px,
        font_weight=weight,
        align_horizontal='LEFT',
        align_vertical='CENTER',
        box_width_px=320.0,
        box_height_px=16.0,
        font_family=family,
    )


def build_row_3__6492_42162(frame):
    """Component builder for Figma instance `6492:42162` (row 3)."""

    # figma `6492:42162` (Type=Message, State=Default)
    frame.rounded_rect(
        x=12.0,
        y=428.0,
        width=366.0,
        height=56.0,
        radius=8.0,
        color=tokens.COLOR_FFFFFF,
        stroke=tokens.COLOR_00000000,
        stroke_width=0.0,
    )

    # figma `6492:6011` (title)
    family, weight, size, line_height_px, letter_spacing_px = tokens.FONT_SWITZER_500_12
    frame.text(
        'Design review notes',
        x=24.0,
        y=438.0,
        font_size_px=size,
        color=tokens.COLOR_262B27,
        max_width_px=320.0,
        line_height_px=line_height_px,
        letter_spacing_px=letter_spacing_px,
        font_weight=weight,
        align_horizontal='LEFT',
        align_vertical='CENTER',
        box_width_px=320.0,
        box_height_px=20.0,
        font_family=family,
    )

    # figma `6492:6012` (meta)
    family, weight, size, line_height_px, letter_spacing_px = tokens.FONT_SWITZER_400_10
    frame.text(
        '2m ago',
        x=24.0,
        y=458.0,
        font_size_px=size,
        color=tokens.COLOR_2E343099,
        max_width_px=320.0,
        line_height_px=line_height_px,
        letter_spacing_px=letter_spacing_px,
        font_weight=weight,
        align_horizontal='LEFT',
        align_vertical='CENTER',
        box_width_px=320.0,
        box_height_px=16.0,
        font_family=family,
    )



VARIANT_BUILDERS = {
    '6492:42122': {
        'State=Default': build_composer_action__6492_42122__state_default,
        'State=Active': build_composer_action__6492_42122__state_active,
        'State=Hover': build_composer_action__6492_42122__state_hover,
    },
}
