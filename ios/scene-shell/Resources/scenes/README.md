# Scene bundles (app resources)

This folder reference rides the app bundle as `scenes/`. App-build
assembly copies scene bundles here; the Rust shell resolves its bundle
dir relative to the executable (`scenes/<name>`, or the first
directory under `scenes/` when launched without argv).

Bundle layout (RUST-10):

- `scene.json` — required, scene v0 document
- `prototype.json` — optional, interaction tables
- `scene-assets.json` — optional, asset manifest (ids only)
- `payloads/<fnv1a64(asset_id) hex>.rgba` + `.json` sidecar — optional
  pre-rasterized payloads (smoke lanes may substitute with evidence)
- `fonts/` — optional app-embedded fonts (FFL: fonts are app-embedded
  at build time, never repo-vendored — nothing font-shaped is committed
  here)

The repo carries no bundle bytes in this folder; CI stages the
`rust/shells/ios/tests/fixtures/scene-bundle` fixture and the emitted
`examples/assistant_native/generated` tree before building.
