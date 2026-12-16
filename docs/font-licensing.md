# Font licensing: Switzer, the Figma design's typeface

Status (2026-12-16): **blocked on licensing.** The repository ships no Switzer
font files and must not. The typeface's license (the ITF Free Font License)
forbids distributing the font files through a public repository or a package
index. It does allow each developer to download Switzer from Fontshare and use
it locally. Section 5 documents that download-at-setup flow end to end.
Section 7 lists what would unblock shipping the font.

## 1. What the design needs

The compiled Figma snapshot uses one text family, **Switzer**, in three
upright weights:

| Weight | Fontshare face | Tokens (`examples/assistant_native/generated/tokens.py`) | Used by |
| --- | --- | --- | --- |
| 400 | Switzer Regular | `FONT_SWITZER_400_10` (10/16 px) | timestamps ("2m ago") |
| 500 | Switzer Medium | `FONT_SWITZER_500_12` (12/20 px) | list titles, composer placeholder |
| 600 | Switzer Semibold | `FONT_SWITZER_600_16` (16/24 px, -0.32 px tracking), `FONT_SWITZER_600_18` (18/24 px, -0.36 px tracking) | header, greeting |

- Every text node in `examples/assistant_native/generated/scene.json` (9 nodes)
  and `prototype.json` (12 nodes) uses `"font_family": "Switzer"`. No other
  family appears in the snapshot. The token theme parser
  (`luvatrix_core/core/figma_tokens.py`) also only sees Switzer `Font(...)`
  tokens.
- No italics or other weights are referenced.
- `Comic Mono` and `DejaVu Sans` appear only in test fixtures
  (`rust/luvatrix-scene/tests/fixtures/all_nodes.json`,
  `rust/shells/ios/tests/fixtures/scene-bundle/`), not in the design.
- Icons use the Phosphor icon font. It is MIT-licensed and already ships in
  `assets/fonts/` with its license, so this document does not cover it.
- The React source app (`nomic-ai/drive-next`) also loads **Geist Mono**. That
  font is SIL OFL 1.1 (Vercel), so it could ship if a future snapshot uses it.
  The current snapshot does not.

## 2. License facts

Switzer is a "Closed Source" font. Indian Type Foundry (ITF) publishes it only
through Fontshare under the ITF Free Font License (FFL). The Switzer family page
says: "License Closed Source / ITF Free Font License", family version 1.2.

Sources (all accessed 2026-12-16):

- ITF Free Font License (FFL), **Version 2.0, 17 Aug 2026**:
  <https://www.fontshare.com/licenses/itf-ffl>. The same text ships inside the
  download kit as `Switzer_Complete/License/FFL.txt`.
- Fontshare FAQ: <https://www.fontshare.com/faq>.
- Switzer family page: <https://www.fontshare.com/fonts/switzer>.

### (a) Committing the font files to a public repository: not permitted

FFL v2.0, section 02 (Limitations of Usage):

> The Font Software may not, beyond the permitted copies and uses defined
> herein, be distributed, duplicated, loaned, resold, sublicensed, transferred,
> donated, given away or otherwise made available to any other person or
> entity, whether for free or for a fee. This includes distributing the Font
> Software through another font website, font library, marketplace,
> **repository**, download service, application or platform, or by email,
> removable media, **publicly accessible servers**, file-sharing services,
> peer-to-peer networks or any other means.

Also section 02:

> Any third party wishing to use the Font Software must obtain their own copy
> directly from Fontshare and be independently bound by this License.

The Fontshare FAQ says the same thing ("Can I download and redistribute these
fonts through my website or blog that I run for free?"):

> Closed Source fonts: No, this is strictly prohibited. You cannot redistribute
> these fonts or share them publicly. [...] Closed Source fonts must always be
> downloaded directly from Fontshare.

`0202alcc/luvatrix` is a **public** GitHub repository. Pushes to `main` also
publish the package to **PyPI** (`.github/workflows/publish-pypi.yml`). Either
channel would make the font files available to anyone, so committing Switzer
under `assets/fonts/`, `luvatrix_core/platform/web/runtime_assets/fonts/`, or
anywhere else in this repository is out.

### (b) Serving the fonts from the app's own origin: permitted for the licensee's own apps

FFL v2.0, section 01 (Grant of License):

> You may self-host the Font Software on your own servers or infrastructure for
> use on your own websites and applications, including through standard
> webfont technologies such as CSS @font-face.

The limit is in section 02:

> You may not host, serve, embed or otherwise make the Font Software available
> for use by third parties through any website, application, online service,
> SaaS platform, design tool, template editor or similar service. This includes
> making the Font Software available as a selectable font for third-party users
> to create, edit, customize or generate their own content [...]

So a developer who downloaded Switzer may serve it from the origin of their own
deployed app. Luvatrix is a framework that third parties build apps with, so it
must not ship Switzer as a default font for those apps.

### (c) Embedding the fonts in app builds: permitted for the licensee's own apps

FFL v2.0, section 01:

> You may embed the Font Software in mobile or desktop applications and digital
> documents for the uses permitted under this License.

Each developer or organization embeds its own downloaded copy at build time.
Luvatrix cannot hand the copy over.

### (d) Modifying or converting the files: not permitted

FFL v2.0, section 02:

> This includes modifying or replacing glyphs, subsetting, format conversion,
> or altering font names, copyright information, ownership information or
> other metadata.

The Fontshare FAQ adds:

> You also cannot convert the fonts using any third-party font format
> converters. You must use only the official font files supplied by Fontshare
> [...] exactly as they are provided.

So use the kit's OTF or TTF files unchanged. Do not convert WOFF2 to TTF, do not
subset, and do not pin an instance of the variable font.

### (e) Sharing inside an organization: permitted

FFL v2.0, section 01:

> Where the Licensee is an organization, the Font Software may be installed,
> stored, copied and shared internally among its employees for the Licensee's
> own permitted uses under this License. Such internal sharing does not
> constitute redistribution under this License.

## 3. What drive-next does, and why luvatrix cannot copy it

Checked on `nomic-ai/drive-next` at `refs/heads/dev-alec`. The repository is
**private** (GitHub API `"visibility": "private"`).

- `apps/drive-next/public/fonts/switzer/Switzer-Variable.woff2` and
  `Switzer-VariableItalic.woff2` are committed. Both are byte-identical to the
  official kit's `Switzer_Complete/Fonts/WEB/fonts/` files (git blob
  `91f868af41…` and `8cc3f746c2…`).
- Next to them, `apps/drive-next/public/fonts/switzer/License/FFL.txt` carries
  the older text: "Fontshare EULA / Free Font - End User License Agreement (FF
  EULA)", "Last Updated on 22 March 2021". Section 02 of that version also
  forbids "uploading them in a public server".
- `apps/drive-next/src/app/layout.tsx` loads the variable font with
  `next/font/local` (`--font-switzer`, weights `100 900`). Next serves it from
  drive-next's own origin, which is self-hosting under section 01.
- `apps/drive-next/src/lib/link-preview/brand-fonts.ts` reads
  `apps/drive-next/src/lib/link-preview/assets/Switzer-400.ttf` and
  `Switzer-500.ttf` for `next/og` images. These two files do not byte-match any
  file in the current kit (family version 1.2). Their provenance was not
  established here.
- `apps/drive-next/Dockerfile` runs `woff2_decompress` on the two variable WOFF2
  files to install TTFs for librsvg. That is a format conversion, which FFL
  v2.0 section 02 and the FAQ prohibit. The kit already ships the same variable
  font as a TTF (`Switzer_Complete/Fonts/TTF/Switzer-Variable.ttf`), so copying
  that file would avoid the conversion. This note is for drive-next's owners;
  nothing in luvatrix depends on it.

drive-next's setup works because it is a private repository inside one
organization: section 01 treats sharing among employees as not being
redistribution. Luvatrix is a public repository and a public PyPI package, so
section 02 applies.

## 4. Decision

No Switzer bytes are committed. The repository's existing font boundary stays
as it is:

- Font bytes come only from explicit sources: `LUVATRIX_FONT_DIRS`, the
  `scene-png --font-dir` flag, or files an app embeds at build time.
- The Rust lanes never scan system or repository directories. The
  `no_vendored_font_bytes_under_rust` test in
  `rust/luvatrix-runtime/tests/text_probes.rs` keeps font files out of `rust/`.
- `luvatrix_core/platform/web/build.py` (`_ship_scene_fonts`) ships no fonts
  when `LUVATRIX_FONT_DIRS` is unset.

## 5. Developer flow: render with the real Switzer

Each developer, or each organization sharing internally (section 2(e)),
downloads the kit directly from Fontshare. **Downloading it means accepting the
ITF FFL.**

### 5.1 Download and stage the three faces outside the repository

```sh
# The same zip the "Download family" button on
# https://www.fontshare.com/fonts/switzer serves.
curl -fL -o /tmp/switzer.zip https://api.fontshare.com/v2/fonts/download/switzer

# Keep the faces OUTSIDE the repository: .gitignore does not cover them.
FONT_DIR="$HOME/.local/share/luvatrix/fonts/switzer"
mkdir -p "$FONT_DIR"
unzip -j -o /tmp/switzer.zip \
  'Switzer_Complete/Fonts/OTF/Switzer-Regular.otf' \
  'Switzer_Complete/Fonts/OTF/Switzer-Medium.otf' \
  'Switzer_Complete/Fonts/OTF/Switzer-Semibold.otf' \
  'Switzer_Complete/License/FFL.txt' \
  -d "$FONT_DIR"

export LUVATRIX_FONT_DIRS="$FONT_DIR"   # os.pathsep-separated; add more dirs with ':'
```

Why these three files:

- The resolver matches fonts by file name: the family stem (`switzer`) plus a
  weight hint (400 = `regular`, 500 = `medium`, 600 = `semibold`). See
  `ui_frame_renderer._resolve_system_font_path` and its Rust mirror in
  `rust/luvatrix-runtime/src/text/font.rs`.
- Do not use `Switzer-Variable.*`. Its name has no weight token, and the runtime
  does not set the `wght` axis.
- Do not use `.woff`/`.woff2`. The runtime loads only `.ttf`, `.otf`, and
  `.ttc`, and converting the files is forbidden (section 2(d)).
- Stage only the faces the design needs. The web build copies every `.ttf` and
  `.otf` it finds in each `LUVATRIX_FONT_DIRS` entry. `FFL.txt` is not copied.

The kit downloaded on 2026-12-16 (family version 1.2) produced these SHA-256
hashes. Compare `sha256sum "$FONT_DIR"/Switzer-*.otf` against them to confirm
your faces match the version the 2026-12-16 proof renders used:

```text
6208450253b06898c2b58b38d8dab5f6a35059b3fd9b25ab98c5f25cfeeebee7  Switzer-Regular.otf
dc1000a1cfd8e9269bd4c26630966e67f9bbb3abe6689aac3d913e99927c6825  Switzer-Medium.otf
0b1652d8384fcd5038dc19317ab0e0c4f4b7317e6a9729d8ef38fba375b01921  Switzer-Semibold.otf
```

Fontshare updates fonts without notice (FAQ, "Self hosting vs Fontshare API?"),
so a later kit may hash differently.

### 5.2 Check that the resolver picks the right faces

```sh
uv run python -c 'from luvatrix_core.core.ui_frame_renderer import _resolve_system_font_path as r; print([r("Switzer", w) for w in (400, 500, 600)])'
# -> [".../Switzer-Regular.otf", ".../Switzer-Medium.otf", ".../Switzer-Semibold.otf"]
```

### 5.3 How each lane picks the fonts up

| Lane | Font source | Without Switzer |
| --- | --- | --- |
| Python CPU / scene rasterizer (`run-app`, the CPU lane of `tools/figma_parity_gate.py`) | `LUVATRIX_FONT_DIRS`, scanned before bundled and system dirs | Silently falls back to the sans patterns (Helvetica, Arial, Liberation Sans, DejaVu Sans, ...) |
| Rust bridge (`RustSceneTarget`, the Rust lane of the parity gate) | `SceneRenderer.configure_fonts_from_env()` reads `LUVATRIX_FONT_DIRS` | Picks a sans pattern, or else the first font, from the configured dirs; errors only when no font source is configured |
| `scene-png` proof bin | `--font-dir <dir>` (repeatable); it does not read the environment | `text nodes need font sources; call set_font_library before presenting text nodes` |
| Web build (`build-web --rust-runtime`, `serve-web --rust-runtime`) | `_ship_scene_fonts` copies the `.ttf`/`.otf` files from `LUVATRIX_FONT_DIRS` into `dist/fonts/` and writes `dist/fonts/fonts.json`; the page registers them by file name | No `fonts/` dir is shipped |
| Web scene gate (`tools/web_scene_gate.py`) | `LUVATRIX_FONT_DIRS`, served same-origin | Same as the web build |
| iOS scene shell | The bundle's `scenes/<name>/fonts/` dir, staged at app-build time (see `ios/scene-shell/Resources/scenes/README.md`), plus explicit dirs | CI stages the runner's system Arial/Helvetica |
| Android | `.ttf`/`.otf` files at the root of the app's own `assets/`, registered by `LuvatrixRuntimeView.loadFontsFromAssets()` | No embedded font |

### 5.4 Reproduce the Switzer proof render

```sh
cd rust
RUSTUP_TOOLCHAIN=1.95.0 cargo run -p luvatrix-runtime --release --bin scene-png -- \
  --document ../examples/assistant_native/generated/scene.json \
  --out /tmp/assistant-switzer.png \
  --font-dir "$HOME/.local/share/luvatrix/fonts/switzer" \
  --image-fallback-rect 235,236,235,255
```

On Linux the headless renderer needs a Vulkan ICD:
`sudo apt-get install -y mesa-vulkan-drivers libvulkan1` (lavapipe, the same
driver CI uses). Sharing the resulting PNG is fine: section 01 permits creating
images with the font, and the Derivative Work definition excludes such images.

For the browser lane, run
`uv run python main.py build-web examples/assistant_native --rust-runtime --out /tmp/assistant-web`
with `LUVATRIX_FONT_DIRS` exported. If `rust/target/wasm-bundle` is missing, the
build fails, and its error includes the command that builds the wasm bundle.

### 5.5 Rules for anything built with the font

- Never `git add` the font directory or a copy of it.
- Do not commit or publish build outputs that contain the font bytes:
  - web `dist/` bundles (`dist/` is gitignored; other `--out` paths are not),
  - iOS `Resources/scenes/*/fonts/`,
  - Android `assets/*.otf`,
  - CI artifacts from this repository. Artifacts on a public repository are
    downloadable by any GitHub user.
- Deploying your own built app to your own origin is self-hosting under section
  01, and that is fine.
- Contributors and forks download their own copy. Sharing the files with
  anyone outside your organization is redistribution.

## 6. Compliant alternatives and their trade-offs

1. **Download at setup** (section 5, the current model). Compliant today.
   - It is a manual step on every machine.
   - Without it, the Python lane silently substitutes another face, and the
     Rust lanes substitute or fail closed.
   - CI keeps rendering with DejaVu Sans (`LUVATRIX_FONT_DIRS:
     /usr/share/fonts/truetype/dejavu` in `rust-runtime.yml`), so no CI gate
     ever sees Switzer.
   - A small script could wrap section 5.1. That would be new tooling, so it
     needs its own test-first change; it is not part of this document.
   - A CI job could download from Fontshare at job time, as the repository
     owner's own use, but it must never upload font-bearing artifacts. That
     needs Alec's acceptance (section 7).
2. **Fontshare CSS API** (`https://api.fontshare.com/v2/css?...`). This only
   helps browser-rendered HTML text. Luvatrix rasterizes text itself (PIL on
   CPU, cosmic-text in the Rust and wasm lanes) and needs the font bytes, so the
   CSS API cannot feed the runtime. Section 06 also says the API can be changed
   or withdrawn without notice and is "not part of the rights granted". Not
   recommended.
3. **Custom license from ITF.** Section 09 says: "If a Licensee requires
   additional rights or permissions, exceptions to any restrictions under this
   License [...] they may contact Indian Type Foundry to discuss a separate
   custom license or arrangement." Contacts: `info@indiantypefoundry.com` and
   `fontshare@indiantypefoundry.com`. Switzer is exclusive to Fontshare and is
   not sold as a commercial retail license anywhere, so this is a negotiation,
   not a checkout. Cost and timeline are unknown. This is the only path to
   committing Switzer to this repository.
4. **Ship an open (SIL OFL 1.1) substitute.** OFL permits shipping in a public
   repository and on PyPI as long as the license file ships with the font. No
   open font is metric-compatible with Switzer, and no open clone of it exists.
   The table shows advance-width drift against Switzer for the snapshot's own
   strings (PIL at 4x, tracking applied, 2026-12-16):

   | Sample (weight/size) | Public Sans | Inter 4.1 | Liberation Sans | DejaVu Sans (CI today) |
   | --- | --- | --- | --- | --- |
   | "Assistant" 600/16 | +2.0% | +4.2% | +3.6% (Bold) | +21.4% (Bold) |
   | "Good evening, Alec" 600/18 | +2.2% | +6.7% | +5.5% (Bold) | +24.0% (Bold) |
   | "Ask anything, or type @ for tools" 500/12 | +3.9% | +7.6% | -0.5% (Regular) | +13.3% |
   | "Design review notes" 500/12 | +1.0% | +4.6% | -2.7% (Regular) | +9.9% |
   | "2m ago" 400/10 | +1.9% | +5.3% | -0.9% | +12.6% |
   | Pangram, 400/500/600 at 16 px | +3.6/+3.5/+3.2% | +6.4/+6.5/+6.4% | -0.6/-1.4/+3.7% | +13.2/+12.2/+24.3% |

   Natural line height is 1.32 em for Switzer, against 1.175 (Public Sans), 1.21
   (Inter), 1.15 (Liberation Sans), and 1.16 (DejaVu Sans). Under the
   half-leading placement model (`font_fallback.half_leading_baseline`), the
   first baseline moves down by up to 0.8 px at 18/24 px (Public Sans +0.77 px,
   Inter +0.79 px).

   What breaks visually:
   - letterforms (Switzer's neo-grotesk details);
   - run widths, which move truncation and wrap points and shift centered
     labels by half the width change;
   - baseline position, by a fraction of a pixel;
   - pixel parity against every Switzer reference: the Figma frames, drive-next
     screenshots, and the PR proof panels.

   Liberation Sans has no 500 or 600 cut, so Medium renders as Regular and
   Semibold as Bold. **Public Sans** is the closest candidate. It has all three
   weights, is OFL 1.1 (USWDS), and is listed on Fontshare as Open Source.
   Using it by default would need a family alias that maps `Switzer` to the
   substitute in both resolvers. That is a behavior change that needs
   test-first work and is not done here. Renaming substitute files to
   `Switzer-*` is not acceptable.

## 7. Unblock ask (Alec)

One of these decisions unblocks the font work:

1. **Accept download at setup as the permanent model** (section 5), in
   writing. Font files never enter the repository, and renders without the
   fonts use another face. Optionally also approve a CI job that downloads
   Switzer from Fontshare at job time for proof renders and never uploads
   font-bearing artifacts.
2. **Get a written custom license from ITF** (section 09) that explicitly
   permits:
   - committing `Switzer-Regular`, `Switzer-Medium`, and `Switzer-Semibold` to
     the public `0202alcc/luvatrix` repository;
   - including them in the PyPI distributions;
   - embedding them in apps that third parties build with luvatrix.

   With that license in hand, the faces can ship under `assets/fonts/` with the
   license file, and `build.py` can ship them by default while keeping the
   `LUVATRIX_FONT_DIRS` override.
3. **Approve an OFL substitute** (Public Sans is recommended) as the shipped
   default behind a `Switzer` alias, accepting the drift measured in
   alternative 4 of section 6. The real Switzer would still load through
   `LUVATRIX_FONT_DIRS`.
