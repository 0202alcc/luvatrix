"""Generated asset references (compiler output — regenerate, do not edit).

The #411 icon-manifest references: Figma node id -> asset id.
Image paints stay geometry-only; hand code resolves asset ids to
HxWx4 uint8 rgba payloads at runtime (targets skip unloaded
assets). Payloads are never inlined and never committed (D3 keeps
fonts and binaries out of the repo).
"""

ASSET_REFS = {
    '6492:42140': 'assets/icons/list-checks.svg',
}

ASSET_IDS = ('assets/icons/list-checks.svg',)
