"""Generated asset references (compiler output — regenerate, do not edit).

The #411 icon-manifest references: Figma node id -> asset id
(ASSET_REFS) plus the NATIVE-04 baked fallbacks (BAKE_ASSETS):
every vector the paint surface cannot express that the manifest
does not already carry, assigned deterministically by
`compute_bake_assets`. Builders resolve draws through the merged
ASSET_FOR lookup. Image paints stay geometry-only; hand code
resolves asset ids to HxWx4 uint8 rgba payloads at runtime
(targets skip unloaded assets). Payloads are never inlined and
never committed (D3 keeps fonts and binaries out of the repo).
"""

ASSET_REFS = {
    '6492:42140': 'assets/icons/list-checks.svg',
}

BAKE_ASSETS = {
    '6492:42132': 'assets/baked/glass_blur-6492_42132.svg',
    '6492:42190': 'assets/baked/unmanifested_logo-6492_42190.svg',
}

ASSET_FOR = {
    '6492:42132': 'assets/baked/glass_blur-6492_42132.svg',
    '6492:42140': 'assets/icons/list-checks.svg',
    '6492:42190': 'assets/baked/unmanifested_logo-6492_42190.svg',
}

ASSET_IDS = ('assets/baked/glass_blur-6492_42132.svg', 'assets/baked/unmanifested_logo-6492_42190.svg', 'assets/icons/list-checks.svg')
