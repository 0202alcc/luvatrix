# Parity remaining gaps — lane PG-02 checkpoint

Lane: **PG-02** (Luvatrix parity, managed). Checkpoint taken at the PM's order;
append-only; no rebase; no force-push; nothing merged; every PR draft-only.

- Base: `main` @ `3c8e2cc2` (post-#463).
- The reference app: `nomic-ai/drive-next`, branch `dev-alec` (read-only from this
  VM through the run owner's GitHub connection; the VM's git token cannot carry
  that owner, so no drive-next commits are possible from this lane).
- Excluded by instruction: billing, the PDF viewer, the CAD viewers, the misc
  pages (`/welcome/[step]`, MCP OAuth popups, AutoCAD/Revit panes, sign-out,
  Outlook add-in — another worker's lane).

## What the lane runs

Nine independent fix lanes, one branch and one draft PR per area, all cut off
`main` @ `3c8e2cc2`, none stacked. Branches live under `feature/*-ec90`
(the lane's branch template); this checkpoint branch carries the lane state
itself.

| Area (gap source) | Branch | State at checkpoint |
| --- | --- | --- |
| Admin data lanes (#460) | `feature/parity-admin-data-lanes-ec90` | red→green slices landed: members, action-requests, budgets; workflows red in; bridge gate red in; usage/forecast/analytics(+tabs)/projects/implementation + the drive-next invoker spec doc pending |
| Assistant completion 2 (#444) | `feature/assistant-capabilities-mcp-pickers-ec90` | red committed (capabilities + MCP pickers, React's CapabilitiesSelector contract); implementation pending |
| Phosphor icons (cross-area) | `feature/phosphor-icons-ec90` | inventory under way; first red committed (Projects funnel/field/stack glyphs); new SVGs staged |
| Tags detail (#443) | `feature/tags-detail-2-ec90` | per-file links red→green landed; index-request card red→green landed; proofs/PR body pending |
| Search folder upload (#450) | `feature/search-folder-upload-ec90` | red committed (FileUploadDropdown's second item + FolderUploadDialog); implementation pending |
| Codes external links (#455) | `feature/codes-external-links-ec90` | duplicate `Tags` row fix red→green landed; open-external lane red committed; green pending |
| Onboarding gallery (#462) | `feature/onboarding-gallery-assets-ec90` | full slice landed: the five React renders shipped + build wiring + the bridge's shipped-asset fallback (red→green); real-data proof pending |
| Projects capture spec (#446/#458) | `feature/projects-capture-spec-ec90` | capture-independent tap-target fixes landed test-first (rows answer taps where they paint, empty-slot inertness, pin-toggle menu red in); the `docs/projects-sidebar-capture-spec.md` deliverable pending |
| Fonts (#463) | `feature/figma-fonts-ec90` | licensing report + `LUVATRIX_FONT_DIRS` setup doc landed; AGENTS rule against committing redistribution-restricted font bytes |

## Determinations the lane made

- **`rust-ios-simulator` red on main (3c8e2cc2): not a repo defect.** The failing
  step is step 9, "Run the shell-only smoke on the simulator (option G, Alec's
  approval)" — the step that is supposed to pass while the wgpu #7057
  expected-red step stays red. Evidence: (1) the smoke's inputs are byte-identical
  to the last five passing runs (`git diff d5e27470..3c8e2cc2` over `ios/`,
  `rust/shells/ios`, its fixtures, and `examples/assistant_native/generated` is
  empty; the only rust delta between those commits is `rust/shells/web`, which
  the iOS shell does not depend on — `shells/ios` deps are `luvatrix-scene`,
  `luvatrix-runtime`, `serde_json`, `winit`); (2) on the same failing run the
  ubuntu `rust-ios-shell` job passes the same smoke invocations (fixture
  checksum two-shot + assistant replay/substitution) and the iOS sim target
  cross-check; (3) the failing launch produced no app output at all before
  exiting (~2m20s), the signature of a runner-side console/PTY variance, not a
  code failure — the same class the repo already handles with transparent
  re-triggers. Remedy: re-run the failed job (the agent's token is not permitted
  to re-run main's workflow; Alec can re-run, or the next main push clears it).
  The expected-red wgpu #7057 step is red as designed and was not touched.
- **Figma frame-unverified comparisons (Codes, Drive `/search`): blocked this
  run.** The Figma MCP reaches the design files (Nomic Platform v3
  `m1yknwVYuQ3ICs0PPxIdRt`, Design system v1.1 `gmPt5Ccf01kbBtsrGjxFby`) but the
  View-seat tool-call limit is exhausted — the same blocker the merged lanes
  verified live. The in-repo compiled snapshot carries only the Assistant-area
  frames, so no local comparison exists either. The surfaces stay marked
  frame-unverified; the per-screen frame inventory from Alec's side is the
  unblock.

## Baseline gates on the base commit (this VM)

- `RUSTUP_TOOLCHAIN=1.95.0 cargo test -p luvatrix-web` → **679 passed, 0 failed**
  (+ 4 `prototype_shell`).
- `uv run --extra desktop --with pytest pytest tests/test_web_scene_runtime.py`
  → 126 passed, 2 skipped (the documented `LUVATRIX_PARITY_GOLDENS_DIR` env
  skips), 5 failed — all five are the documented no-built-bundle class
  (`test_build_web_rust_mode_*`, the shipped-client boot-order gate); they pass
  on CI where the wasm bundle is built.
- Toolchain: rust 1.95.0, wasm-bindgen-cli 0.2.130, python 3.14+freethreaded,
  node, headless Chrome — all installed and exercised on this VM.

## What works / what is incomplete

Works: the lane is fully dispatched and every area has test-first progress
committed on its own branch; the two cross-area determinations above are made
and documented; the environment is verified end to end on the base commit.

Incomplete: lanes 2, 3, 5, 6, 7, 8, 9 are mid-slice (red committed, green
pending); the admin lane's remaining pages and its drive-next invoker spec doc
are pending; the tags and onboarding lanes owe their proof artifacts and PR
bodies; no lane has opened its PR yet at this checkpoint.

## Next planned step (pending the PM)

1. Land each lane's green slices and proofs; each lane pushes once more and
   opens its DRAFT PR against main (never ready, never merged).
2. The admin lane lands `docs/admin-page-data-invoker-spec.md` — the exact
   drive-next `dev-alec` handoff (the invoker functions this VM cannot push) so
   the admin lanes go live.
3. Collect every PR link + CI status and report the lane's final state to the
   PM.

Standing by for the PM's direction; no new lanes will be opened in the
meantime.
