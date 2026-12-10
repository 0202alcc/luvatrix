"""Generated screen builders (compiler output — regenerate, do not edit).

Paints the compiled Figma frame through the core SceneFrame surface
in the shared visit order (`figma_scene.plan_figma_frame`); component
subtrees live in `components` and every paint carries a node-id anchor.
`variant_choices` is the D7 interaction seam: hand code passes
instance-id -> variant-key selections gathered from
`interactions.VARIANT_FLIPS`.
"""

from . import assets, components, tokens

LOGICAL_SIZE = (390, 844)
CLEAR_COLOR = tokens.CLEAR_COLOR


def build_screen(frame, *, variant_choices=None):
    """Screen for Figma frame `6492:42089` (Assistant (mobile))."""
    if variant_choices is None:
        variant_choices = {}

    # figma `6492:42100` (top bar)
    frame.rect(
        x=0.0,
        y=0.0,
        width=390.0,
        height=56.0,
        color=tokens.COLOR_FFFFFF,
    )

    # figma `6492:42101` (title)
    family, weight, size, line_height_px, letter_spacing_px = tokens.FONT_SWITZER_600_16
    frame.text(
        'Assistant',
        x=24.0,
        y=16.0,
        font_size_px=size,
        color=tokens.COLOR_262B27,
        max_width_px=None,
        line_height_px=line_height_px,
        letter_spacing_px=letter_spacing_px,
        font_weight=weight,
        align_horizontal='LEFT',
        align_vertical='CENTER',
        box_width_px=342.0,
        box_height_px=24.0,
        font_family=family,
    )

    # figma `6492:42110` (greeting)
    family, weight, size, line_height_px, letter_spacing_px = tokens.FONT_SWITZER_600_18
    frame.text(
        'Good evening, Alec',
        x=24.0,
        y=84.0,
        font_size_px=size,
        color=tokens.COLOR_262B27,
        max_width_px=None,
        line_height_px=line_height_px,
        letter_spacing_px=letter_spacing_px,
        font_weight=weight,
        align_horizontal='CENTER',
        align_vertical='CENTER',
        box_width_px=342.0,
        box_height_px=24.0,
        font_family=family,
    )

    # figma `6492:42120` (AI form container)
    frame.shadow(
        16.0,
        736.0,
        358.0,
        64.0,
        8.0,
        tokens.COLOR_0000000D,
        offset_x=0.0,
        offset_y=4.0,
        blur_radius=6.0,
        spread=-4.0,
    )

    frame.shadow(
        16.0,
        736.0,
        358.0,
        64.0,
        8.0,
        tokens.COLOR_0000000D,
        offset_x=0.0,
        offset_y=10.0,
        blur_radius=15.0,
        spread=-3.0,
    )

    frame.rounded_rect(
        x=16.0,
        y=736.0,
        width=358.0,
        height=64.0,
        radius=8.0,
        color=tokens.COLOR_FFFFFF,
        stroke=tokens.COLOR_00000000,
        stroke_width=0.0,
    )

    # figma `6492:42121` (Ask anything)
    family, weight, size, line_height_px, letter_spacing_px = tokens.FONT_SWITZER_500_12
    frame.text(
        'Ask anything, or type @ for tools',
        x=32.0,
        y=752.0,
        font_size_px=size,
        color=tokens.COLOR_2E343099,
        max_width_px=300.0,
        line_height_px=line_height_px,
        letter_spacing_px=letter_spacing_px,
        font_weight=weight,
        align_horizontal='LEFT',
        align_vertical='CENTER',
        box_width_px=300.0,
        box_height_px=20.0,
        font_family=family,
    )

    # figma `6492:42122` (composer action)
    components.build_composer_action__6492_42122(frame, variant_choices.get('6492:42122'))

    # figma `6492:42130` (badge)
    frame.rounded_rect(
        x=328.0,
        y=20.0,
        width=48.0,
        height=24.0,
        radius=12.0,
        color=tokens.COLOR_CA8A04,
        stroke=tokens.COLOR_262B27,
        stroke_width=1.5,
    )

    # figma `6492:42131` (dot)
    frame.circle(
        cx=28.0,
        cy=134.0,
        radius=4.0,
        fill=tokens.COLOR_48816D,
        stroke=tokens.COLOR_00000000,
        stroke_width=0.0,
    )

    # figma `6492:42132` (glass blur)
    frame.image(
        assets.ASSET_FOR['6492:42132'],
        x=16.0,
        y=700.0,
        width=358.0,
        height=32.0,
        opacity=1.0,
    )

    # figma `6492:42140` (list-checks)
    frame.image(
        assets.ASSET_FOR['6492:42140'],
        x=24.0,
        y=160.0,
        width=16.0,
        height=16.0,
        opacity=1.0,
    )

    # figma `6492:42160` (row 1)
    components.build_row_1__6492_42160(frame)

    # figma `6492:42161` (row 2)
    components.build_row_2__6492_42161(frame)

    # figma `6492:42162` (row 3)
    components.build_row_3__6492_42162(frame)

    # figma `6492:42170` (press chip)
    frame.rect(
        x=24.0,
        y=520.0,
        width=100.0,
        height=32.0,
        color=tokens.COLOR_EBECEB,
    )

    # figma `6492:42180` (url chip)
    frame.rect(
        x=24.0,
        y=568.0,
        width=100.0,
        height=32.0,
        color=tokens.COLOR_BEC0BF,
    )

    # figma `6492:42196` (action one)
    frame.rect(
        x=36.0,
        y=636.0,
        width=318.0,
        height=28.0,
        color=tokens.COLOR_F1F1EA,
    )

    # figma `6492:42197` (action two)
    frame.rect(
        x=36.0,
        y=672.0,
        width=318.0,
        height=28.0,
        color=tokens.COLOR_EBECEB,
    )

    # figma `6492:42190` (unmanifested logo)
    frame.image(
        assets.ASSET_FOR['6492:42190'],
        x=300.0,
        y=160.0,
        width=40.0,
        height=40.0,
        opacity=1.0,
    )



SCREENS = {'6492:42089': build_screen}
SCREEN_NODE_IDS = {"build_screen": '6492:42089'}
