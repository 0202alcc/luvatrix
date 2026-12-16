# Projects sidebar + list capture spec

This is the spec Alec executes in Figma to produce the re-compiled frame(s) that the
one-app shell (`rust/shells/web`, the nomic-web shell) needs for the Projects area's
last design-blocked surfaces. It was written without Figma access, from the in-repo
compiled constants, the mapped desktop fixture, the compiled asset manifest, and the
React sources on drive-next `dev-alec`.

## The two asks

There are two asks, and only the first one is a capture.

**Ask 1, the capture (the only truly capture-blocked item):** re-compile the v3
Assistant desktop "Main page" frame `2388:41817` with the Sidebar component carrying
React's fourth nav row ("Projects", Phosphor Stack icon, the same 28px row at the 29px
pitch, band y=139..167) and with everything under the nav shifted down by exactly one
pitch (29px). Sections 5 and 6.1 have the arithmetic and the exact deltas. Optionally,
also capture a new desktop "Projects — list" frame for the table surfaces (section 6.2).

**Ask 2, a layout ruling (no capture needed):** project pins in the sidebar are **not
capture-blocked**. The compiled Pinned section already carries React's
`PinnedProjectRow` shape: the "Pinned" label at **y=156**, measured pinned rows at
title **y=185** and **y=214** (a 13×14 Stack icon at x=19.5, the name at x=40), and
**five Phosphor Stack icon instances** in `assets/figma/nomic-assistant/manifest.json`
(`I6387:10178;10544:15401;10544:14888..14892;10540:11716;8399:55`). What project pins
need from Alec is a ruling on two layout questions (section 9):

1. **Where project pins sit relative to session pins** in that compiled Pinned
   section. React has one section with projects first, then sessions; the shell paints
   session pins as a second "Pinned" block inside the Past-sessions region today.
2. **Whether the sidebar's nav gains the fourth row** (Ask 1). That decides whether the
   Pinned section the pins weave into sits at y=156/185/214 (today's compile) or at
   y=185/214/243 (after Ask 1).

One more finding narrows what PR #446 and PR #458 reported as blocked: **the pin/unpin
write on project list rows is not capture-blocked.** React's context-menu path
(right-click → Pin/Unpin) needs no compiled chrome. It lands with this spec's PR through
the shell's existing long-press row-menu idiom. Only React's *trailing pin button* (the
Actions column) needs the list frame.

## 1. Sources

### 1.1 The compiled snapshot (the shell's donor source)

| Fact | Value | Where it is verifiable in-repo |
| --- | --- | --- |
| Document | Nomic Platform v3, Assistant canvas `2388:41815` | `tests/test_figma_scene.py` (`_figma_frame_document`) |
| Desktop frame | "Main page" `2388:41817`, 1920×1080 | same; `tests/test_figma_document.py` header |
| Mobile frame | `6492:42089`, 390×844 (no sidebar; the hamburger menu) | same |
| Sidebar | INSTANCE `6387:10178` of component `6387:10162` (set `6387:10161` "Sidebar"), 256×1080 at (0,0) | `tests/test_figma_scene.py` |
| Sidebar assets | 30 vector/raster icons under `I6387:10178;…` | `assets/figma/nomic-assistant/manifest.json` + `icons/` |
| Mapped desktop scene | the shell's measured fixture of the mapped frame | `mapped_desktop_base()` in `rust/shells/web/tests/app_interactions.rs` (also `examples/render_projects_surfaces.rs`) |
| Frozen goldens | `goldens-desktop` / mobile bundles (document + manifest + rasters) | store-based via `LUVATRIX_PARITY_GOLDENS_DIR`; **not in the repo** |

The goldens are not in the repo, so every geometry fact below comes from the shell's
constants, the mapped fixture (a measured subset of the mapped scene), or the asset
manifest. Where a fact is inferred rather than measured, the table says so.

### 1.2 The React target (drive-next `dev-alec`, blob SHAs at time of writing)

| File (under `packages/components/src/`) | Blob |
| --- | --- |
| `sidebar/app-sidebar.tsx` | `a6dd2b6c` |
| `sidebar/sidebar-nav-items.tsx` | `3176e963` |
| `sidebar/sidebar-nav-item.tsx` | `e2c512c8` |
| `sidebar/sidebar-section.tsx` | `4c280b01` |
| `sidebar/sidebar-session-row.tsx` | `98e1fc91` |
| `sidebar/sidebar-list-pagination.tsx` | `ad2ba1c0` |
| `pins/pinned-section.tsx` | `60f4993f` |
| `pins/pin-item-icon.tsx` | `8a6637df` |
| `pins/pin-types.ts` | `ea4d5208` |
| `pins/pin-menu-item.tsx` | `f55a23a8` |
| `pins/pins-provider.tsx` | `bc7620e7` |
| `projects/projects-data-table.tsx` | `1ee4ed7f` |
| `projects/projects-filter-drawer.tsx` | `f597fc05` |
| `projects/member-avatar-stack.tsx` | `8c4c02e7` |
| `projects/sidebar-recent-projects.tsx` | `e0543574` |
| `projects/sidebar-projects-list.tsx` | `e4c3a6d1` |
| `projects/sidebar-project-client.tsx` | `2462ca58` |
| `projects/project-page-client.tsx` | `a01924d8` |
| `projects/project-details-sidebar.tsx` | `7398965d` |

The served invoker (`apps/drive-next/public/nomic-server-actions.js` on `dev-alec`)
was byte-compared against the workers' reference copy and is identical.

## 2. What React renders

### 2.1 The desktop sidebar (`AppSidebar` → `SidebarNavItems`)

Top to bottom:

1. **Header** (`SidebarHeaderClient`): the wordmark, search, and collapse controls.
2. **Fixed nav rows**: four `SidebarNavItem`s, each a `SidebarMenuButton size="sm"`
   (h-7, so 28px) with a 16px Phosphor icon and the title:

   | # | Title | Icon | Route | Match |
   | --- | --- | --- | --- | --- |
   | 1 | New Session | `PlusIcon` | `/assistant` | exact |
   | 2 | Drive | `FolderSimpleIcon` | `/drive` | prefix |
   | 3 | Workflows | `BezierCurveIcon` | `/workflows` | prefix |
   | 4 | **Projects** | **`StackIcon`** | `/projects` | exact |

3. **The scrollable region**:
   - **Pinned** (`HomePinnedSection`, when the pins flag is on): a `SidebarSection`
     titled "Pinned" (h-7 header, `text-xs font-medium tracking-wider`, a caret).
     Rows are **pinned projects first**, then pinned sessions, newest activity first
     within each group (`comparePrioritizedFirstByRecency`, projects prioritized).
     Five per page (`PINS_PAGE_SIZE`) with React's one-row Show more / Show less
     footer. The section hides when there are no pins, except during a drag
     ("Drop here").
     - A **pinned project row** (`PinnedProjectRow`) is `PinItemIcon itemType="project"`
       (`StackIcon`, 16px) plus the project name, with a hover-only row-menu trigger
       (`PinMenuItem` → Unpin).
     - A **pinned session row** is `SidebarSessionRow`: **no leading icon**, the title,
       and the status/stamp edge, with a hover-only `DotsThree` trigger.
   - With the pins flag off, `SidebarRecentProjects` renders instead: a "Projects"
     section header with "View all" (more than five projects), and up to five projects
     (`StackIcon` + name, each expandable to its three recent chats).
   - **Past sessions** (`SidebarHistory`).
4. **Footer**: `GettingStartedSidebarCallout`, `SandboxCreditBalance`, `SidebarUserMenu`.

### 2.2 The `/projects` list (`ProjectsDataTable`)

- **Toolbar**: the search input (`MagnifyingGlassIcon`, "Search projects...",
  `max-w-sm`, `pl-9`) and the outline Filters button (`FunnelIcon` + "Filters" + a
  primary dot while a filter is active).
- **Pin hint banner** (pins on, hint unseen, no pinned project): dashed border,
  `PushPinIcon`, "Pin the projects you use most", the body copy, and a dismiss X.
- **Table**: column widths 40% / 20% (md+) / 20% (lg+) / 20% (sm+) / `w-12`.
  - **Header row**: **Name** (sortable: a click toggles asc/desc; `CaretUpIcon` shows
    only while sorted and rotates 180° for desc), Members, Integration,
    Last updated, and an sr-only Actions header.
  - **Row**:
    - Name cell: a 36×36 thumbnail (the `imageUrl`, or the initial on a `bg-muted`
      tile), the name, "No. {projectNumber}" (`text-xs` muted), and the description
      (`text-sm` muted, truncated).
    - Members: `MemberAvatarStack` (28px circles with `ring-2`, at most 3 visible, a
      "+N" overflow circle, "—" when there are no members).
    - Integration: an outline `Badge` with the 12px integration logo and its title, or
      "Nomic" with `/integrations/nomic-upload.svg`.
    - Last updated: `formatRelativeTime`.
    - Actions: `PinToggleButton` (32×32; visible when pinned, hover-reveal otherwise),
      plus a **context menu** carrying `PinMenuItem`.
  - **Sort**: pinned first. Within pinned rows, newest `updatedAt` first. The name sort
    applies inside each partition.
  - **Empty filter**: "No projects found." The empty-projects hero has the Stack tile,
    "Projects", the copy, and "New project".

### 2.3 The project Overview (context for the other capture-dependent surfaces)

`ProjectPageClient`:

- `AppProjectHeader` "Overview": the pool top-up CTA, `ProjectPinButton` (outline,
  size-8), a settings gear link, and the details-sidebar toggle.
- `ProjectAssistantInput`.
- `ActivityFeed`: tabs "All Sessions" (only when `projectSharingEnabled`) and
  "My Sessions", plus a search icon. Each card has the title ("Untitled conversation"
  fallback), the user avatar + "You"/name (All tab only), clock + relative time,
  visibility icon + label, and the workflow/assistant badge.
- `ProjectDetailsSidebar` (375px wide): Status (Active badge), Files attached,
  Sessions, Creation date (MM/dd/yyyy), Project number ("—" fallback), Members
  (avatar stack from `getProjectMembers`), Description, and the ACC / Fieldwire /
  Bentley info cards.

## 3. What the shell renders today (projects area)

- The Projects entry rides the home-pill menu (`HOME_OPTIONS` → `screen: "projects"`).
- The list paints **in the sidebar rows region** through the compiled Past-sessions row
  donors: the label weaves "Projects", and each row is name (title slot) plus relative
  stamp (stamp slot). The search input and the Filters trigger paint in the main
  column. The compact row has exactly one right-edge slot.
- The detail paints the same way: the label weaves the project name; rows are session
  title plus stamp.
- Once compose has captured the donors, list and detail taps target the row that
  painted under the pointer (first title y=372, pitch 29). A long-press on a painted
  project row opens React's context menu (Pin, or Unpin once pinned), and the bridge
  writes `pinItem` / `unpinItem` with `{itemType: 'project', itemId, projectId: null}`.
  Both land with this spec's PR.
- Pins: `listPins` (Home scope) adopts at attach. Session pins paint as a "Pinned" block
  *inside the Past-sessions region*. Project pins only drive the list's pinned-first
  sort (`pinnedProjectIds`).
- **The compiled Pinned section (label y=156 and its rows) stays static compiled
  content at all times.** The demo names "Chestnut Hill Reservoir" / "test project"
  stay painted even when real pins exist (section 9).

## 4. The compiled desktop frame: measured geometry

### 4.1 Sidebar column (x 0..256)

| Element | Geometry | Style | Source |
| --- | --- | --- | --- |
| Sidebar fill | (0,0) 256×1080 | rgba(245,245,240) | fixture |
| Search control | (186,12) 28×28 | — | `DESKTOP_CONTROLS` `sidebar-search` |
| Collapse control | (216,12) 28×28 | — | `DESKTOP_CONTROLS` `collapse` |
| Nav row 1 (New Session) | band (12,52) 232×28 | icon `I6387:10178;10543:12687;10540:11716;8126:8961` (Plus, 12×12) | `DESKTOP_CONTROLS` `new-session`; manifest |
| Nav row 2 (Drive) | band (12,81) 232×28 | icon `…10543:12693;10540:11716;8125:2828` (FolderSimple, 13×11) | `drive`; manifest |
| Nav row 3 (Workflows) | band (12,110) 232×28 | icon `…10543:12701;10540:11716;8125:2834` (BezierCurve, 16×11) | `workflows`; manifest |
| Nav pitch | **29** (52 → 81 → 110), 1px gap between 28px bands | — | controls |
| "Pinned" label | text at **(18,156)**, line box 156..174 | Switzer 12/500, rgba(46,52,48,153), lh 18 | fixture |
| Pinned row 1 | Stack icon (19.5,188) 13×14; title "Chestnut Hill Reservoir" (40,185) | Switzer 13/400, rgba(38,43,39,255), lh 20 | fixture |
| Pinned row 2 | Stack icon (19.5,217) 13×14; title "test project" (40,214) | same | fixture |
| Pinned rows 3–5 | **inferred** at title y 243 / 272 / 301 (pitch 29) | same | the fixture's z-index gap 7..12 (exactly three icon+title pairs) and the manifest's five Stack instances (section 4.3); not measurable without the goldens |
| "Past sessions" label | text at **(18,343)** | Switzer 12/500, rgba(46,52,48,153), lh 18 | fixture |
| First past row | title (18,**372**), pitch **29** | Switzer 13/400, rgba(38,43,39,255) | fixture; `painted_rows_grid()` |
| Row status dot | (226.67, row+6.67) 6.67×6.67 | — | fixture |
| Row stamp ("1m") | (219, row) box 19×16, right-aligned | 13/400, rgba(46,52,48,153) | fixture |
| Rows control (taps) | (0,**333**) 256×715, `Kind::Rows(29)` — one label band above the paint | — | `DESKTOP_CONTROLS` `past-rows` |
| Onboarding callout slot | (8,910) **240×110** (shell-painted from the onboarding frame `1801:23501`'s callout instance) | — | `ONBOARDING_CALLOUT` |
| Profile strip | (0,1028) 256×52; avatar (16,1044) 20×20; name (44,1044); chevron (136.5,1051.5); bell (224,1047.5); presence dot (235,1049) r3 | — | fixture; `profile` control (12,1040) 232×28 |

### 4.2 The main column (x 256..1920): for the acceptance criteria only

Header band (256,0) 1664×52. Home pill (276,10) 111×32. Welcome text (844,424) 24/600.
Composer card (790,488) 596×92 r16. None of this may move (section 7.1).

### 4.3 The compiled Pinned section is already a pinned-projects region

The asset manifest names the Pinned rows' icons as one homogeneous instance sequence:

```text
I6387:10178;10544:15401;10544:14888;10540:11716;8399:55
I6387:10178;10544:15401;10544:14889;10540:11716;8399:55
I6387:10178;10544:15401;10544:14890;10540:11716;8399:55
I6387:10178;10544:15401;10544:14891;10540:11716;8399:55
I6387:10178;10544:15401;10544:14892;10540:11716;8399:55
```

- Region `10544:15401` holds five instances (`10544:14888..14892`). That is a repeat
  template in the sense of `docs/figma_binding_conventions.md`, with exactly
  `PINS_PAGE_SIZE` rows.
- Every row's icon is glyph `8399:55`. Its raster
  (`icons/icon-I6387-10178-10544-15401-10544-14888-10540-11716-8399-55.png`) is the
  Phosphor **Stack** glyph, React's project icon (`PinItemIcon` "project" →
  `StackIcon`).
- React's pinned *session* rows carry no leading icon (`SidebarSessionRow`).
- The nav rows' icon paths go through the same inner node (`10540:11716`) as the pin
  rows' icons. That indicates the nav rows and the Pinned rows are instances of the same
  menu-row component, differing only in the icon glyph.

So the compiled Pinned section is the shape of React's pinned-project rows: a 16px Stack
icon column at x≈19.5 and the name at x=40, measured at y=185 and y=214 under the label
at y=156. Projecting real project pins into it needs no new art, only the ruling in
section 9.

## 5. Why a fourth nav row cannot fit: the conflict arithmetic

- Rows sit at pitch 29 with 28px bands: 52..80, 81..109, 110..138.
- A fourth row at the same pitch takes the band **139..167**.
- The "Pinned" label's line box is **156..174** (y=156, lh 18). The overlap is
  156..167, **11px**, so the row's label and icon would paint through "Pinned".
- The free space between nav row 3's bottom (138) and the Pinned label's top (156) is
  **18px**, less than one 28px band. No row height or icon size that keeps React's
  `size="sm"` (28px) row fits.
- Keeping the compiled rhythm (the section label sits 18px under the last nav band:
  138 → 156) puts the label at 167 + 18 = **185 = 156 + 29**. Everything below the nav
  therefore moves down by exactly one pitch.

The shell cannot do this shift itself without breaking the at-rest rule (section 10).
The mapped fixture carries no nav-row text nodes (the nav icons exist in the asset
manifest; whether the real compile carries the nav label text is unverifiable in-repo).
The shell cannot invent the Stack nav icon instance or its label either.

## 6. The capture ask

### 6.1 Frame A (required): re-compiled "Main page" `2388:41817`

Make the change in the **Sidebar main component `6387:10162`** so every frame that
instances it picks it up. Then re-export "Main page" `2388:41817`.

| # | Delta | Exact target |
| --- | --- | --- |
| A1 | Add React's fourth nav row "Projects" after Workflows: a new instance of the same menu-row component the three nav rows use (icon wrapper `10540:11716`), icon = **Stack** (`8399:55`, the glyph the Pinned rows already use), label "Projects" in the nav rows' own text style | band **(12,139) 232×28**; pitch 29 continues (52/81/110/**139**) |
| A2 | Shift everything under the nav down by **29px** | "Pinned" label 156 → **185**; Pinned rows 185/214/243/272/301 → **214/243/272/301/330**; "Past sessions" label 343 → **372**; first past row 372 → **401** |
| A3 | Keep the bottom-anchored footer where it is | profile strip stays at (0,1028) 256×52; the callout slot (8,910) 240×110 is unchanged. The Past-sessions region loses one row of capacity. |
| A4 | Keep the Pinned rows a homogeneous instance sequence and **name each row's TEXT layer `name`** (text-by-name binding) | region `10544:15401` stays the repeat region; rows stay instances of one component |
| A5 | *(recommended)* after the five project rows, add one **pinned-session** variant row (no leading icon, title at x=18, right-edge stamp/dot exactly like a Past-sessions row) | gives the shell a donor for React's mixed section (projects first, then sessions) |
| A6 | Keep the literal anchor texts "Pinned" and "Past sessions" | the shell's donor capture anchors on these literals and on the profile strip |
| A7 | No change outside the sidebar column (x ≥ 256 stays pixel-identical) | the main column's gates and proofs stay valid |

Deliverables that ride the re-export:

- The refreshed **goldens-desktop bundle** in the store (document.json + manifest.json
  + rasters).
- The refreshed **in-repo asset manifest** (`assets/figma/nomic-assistant/manifest.json`
  + `icons/`). It gains the new nav row's Stack icon instance path
  (`I6387:10178;<new-nav-row-id>;10540:11716;8399:55`). Its rasters come from the
  compile and are never hand-made.

The mobile frame `6492:42089` needs no delta for this ask (it has no sidebar column; the
Projects entry rides the home-pill menu there).

### 6.2 Frame B (optional, recommended): new "Projects — list" desktop frame (1920×1080)

This unlocks the table surfaces the compact sidebar row cannot carry. Compose it from
the same Sidebar instance (with Frame A's delta, the Projects nav row in its active
state) plus a main column holding React's `ProjectsDataTable` at desktop width
(section 2.2):

| # | Element | Requirement |
| --- | --- | --- |
| B1 | Page header | "Projects" title + the "New project" button |
| B2 | Toolbar | search input (Magnifying glass, "Search projects...") + Filters outline button (Funnel + "Filters" + the active dot as a variant) |
| B3 | Pin hint banner | React's copy verbatim; PushPin glyph; dismiss X |
| B4 | Header row | **Name** with the sorted variants (asc caret / desc caret / unsorted), Members, Integration, Last updated |
| B5 | Project rows | ≥ 2 rows as instances of ONE "Project row" component. TEXT layers named `name`, `projectNumber` (rendered "No. 1042"), `description`, `updatedStamp`; a 36×36 thumbnail slot with the initial-tile variant; row height and pitch as React lays them out |
| B6 | Member avatar stack | a component with variants for 0 ("—"), 1, 2, 3, and 3 + "+N" circles (28px, ring-2) |
| B7 | Integration badge | a component with one variant per integration slug the data can carry, at least **Nomic** (no integration) and **autodesk**, each with its 12px logo raster |
| B8 | Pin toggle | 32×32, pinned (visible) and unpinned (hover) variants; PushPin glyph |
| B9 | Glyphs | Funnel, PushPin, CaretUp, X raster/vector exports (the icon lane lacks Funnel today) |

### 6.3 Frames for the remaining capture-dependent surfaces (later passes)

These are not needed for this ask. They are listed so the inventory is complete:

| Frame | Unlocks |
| --- | --- |
| Project Overview (desktop) | the All/My tabs, the full session-card fields (user, visibility, workflow badge), the header switcher crumb, the pin button, the details-sidebar toggle |
| Project details sidebar (375px panel) | Status / Files attached / Sessions / Creation date / Project number / Members / Description |
| Project settings, members, usage | the settings form, the member roster + role selects, the usage view |
| Create wizard (all steps) | the fields beyond the name (description, project number, instructions, files step) |
| Mobile hero | the mobile empty-state CTA (the compiled mobile welcome band 316..356 has no room) |

## 7. Acceptance criteria for the capture

### 7.1 The at-rest invariant

The shell's at-rest rule is relative: with no surfaced state, `compose(base) == base`
byte-for-byte, for whatever base it is handed. Swapping in a re-compiled base does not
violate the rule. What the capture must hold:

1. **Only the sidebar column changes** (A7). Main-column pixels stay byte-identical to
   the current golden.
2. **Inside the sidebar, only the listed deltas change** (A1–A6). The style tokens of
   every moved node (font, size, weight, ink, line height) stay identical; only y moves
   by +29.
3. **The goldens gate passes on the new bundle**: the wasm-lane differential stays
   within `GATE_WASM_GOLDENS_DIFFERENTIAL_MAE_MAX = 2.75`
   (`tests/test_web_scene_runtime.py::test_frozen_golden_desktop_frame_through_the_wasm_lane`).
4. **The in-repo mapped fixtures are re-measured** from the new mapped scene
   (`mapped_desktop_base()` in the tests and in `examples/render_projects_surfaces.rs`),
   and the shell's at-rest tests pass against them unchanged in logic.

**Exception path:** if the base cannot be swapped, deliver Frame A as a second frame
beside `2388:41817`. Leave the old frame as the at-rest golden and decide explicitly
which one the shell composes over. Swapping is preferred: two live sidebars drift.

### 7.2 Donor slots the shell consumes

| Donor | Must be | Used for |
| --- | --- | --- |
| Nav row 4 | one icon IMAGE node (Stack) + one TEXT node "Projects" inside (12,139) 232×28, same style as nav rows 1–3 | the sidebar Projects entry |
| "Pinned" label | TEXT "Pinned", 12/500, rgba(46,52,48,153) | the section header (repaint / weave) |
| Pinned project row | Stack IMAGE at the icon column (x≈19.5) + TEXT `name` at x=40, 13/400, rgba(38,43,39,255); five rows at pitch 29 | the project pins (name weave, icon reuse) |
| Pinned session row (A5) | TEXT title at x=18 + the stamp/dot edge, Past-sessions row style | the session pins inside the same section |
| "Past sessions" label + rows | unchanged anchors and styles, shifted +29 | the existing sessions/projects/tags/drive region weaves (donor capture adapts automatically) |

### 7.3 Tap targets

- Nav row 4's band **(12,139) 232×28** becomes the shell's `projects` nav control
  (`Kind::Item`), opening the same projects screen the home-pill option opens.
- Pin rows answer on their painted 29px bands (x 12..244).
- The rows control (`past-rows`) moves from y=333 to **y=362** (h 715 → 686). The
  painted grid (first title y 401) is donor-derived and adapts automatically.

### 7.4 No invented art

Every icon in the new frame comes from the compile: the manifest entries and their
rasters. The shell never draws a glyph it was not given; it clones compiled image nodes
at most.

### 7.5 Which shell surface each donor unlocks, and the state that already publishes

| Donor | Shell surface | State already published (`ui_state`) |
| --- | --- | --- |
| Nav row 4 | sidebar Projects entry | `screen: "projects"` (the destination exists) |
| Pinned project rows | project pins in the sidebar | `pinnedProjectIds` (the pin read at attach); the pin payload's `name` / `updatedAt` are dropped at adopt today (section 8) |
| Frame B header | sortable Name header | none yet (sort state is pure UI state; no data needed) |
| Frame B avatar stack | Members column | `projects[].memberCount` |
| Frame B integration badge | Integration column | `projects[].integration` (null = Nomic) |
| Frame B row | thumbnail, "No." line, description | `projects[].projectNumber`, `projects[].description` (thumbnail: `imageUrl` dropped at adopt) |
| Frame B pin toggle | trailing pin button | `projects[].pinned` (the write lane exists after this PR) |

## 8. Data the shell already carries, per surface

| Surface | Already carried | Missing on the data side (small adopt extensions) |
| --- | --- | --- |
| Sidebar Projects entry | the destination + screen chain | nothing |
| Project pins in the sidebar | `listPins` Home scope adopted at attach (`apply_pins`); the write lane (this PR) | `apply_pins` keeps only project **ids**. `PinnedProject` carries `name` + `updatedAt`; keep them for the weave and the recency order. |
| List: name, stamp, number, description, integration, member count, pinned, visible | all published | `imageUrl` (thumbnail) and member identities (`name`/`email`/`image` for the 3 circles) are dropped at adopt |
| Sortable Name header | n/a (UI state) | nothing |
| Detail All/My tabs | `getProjectSessions` returns `{allSessions, sessions}`; `getInstanceCapabilities` carries `projectSharingEnabled` | the detail adopt keeps one list (all preferred); the bridge reads only `selfServeMode` from capabilities |
| Session-card fields | title + stamp | `user`, `sharingPreset`, `workflowName` / `assistant` dropped at adopt |
| Details sidebar | `createdAt`, `projectNumber`, `description`, session count | `getProjectMembers` is served by the invoker but not bridged; files-attached count has no direct action (`getProjectLinkedFileIds` is the nearest) |
| Settings / members / usage | — | `updateProject`, `getProjectInstructions`, `addMemberToProject` / `updateMemberPermission` / `removeMemberFromProject` are served but not bridged |
| Create wizard beyond the name | `createProject` + the files step | the shell sends `name` only; the action accepts `description`, `projectNumber`, `instructions` |

Data-blocked, with no served read today:

- The pins feature flag (`isSidebarPinsAndSectionsEnabled`, a Statsig gate). The shell
  treats pins as enabled.
- The pin-hint banner's seen state (`STATIC_ANNOUNCEMENTS.projectsPinHint`).

## 9. Ask 2: the Pinned-section layout ruling (no capture)

### 9.1 Why project pins need no capture

The compiled Pinned section is already the region React's pinned projects render into:

| Measured in the compile | Value |
| --- | --- |
| "Pinned" label | text at (18,**156**), Switzer 12/500, rgba(46,52,48,153) |
| Pinned row 1 | Stack icon (19.5,188) 13×14; name at (40,**185**), Switzer 13/400, rgba(38,43,39,255) |
| Pinned row 2 | Stack icon (19.5,217) 13×14; name at (40,**214**) |
| Pinned rows 3–5 | inferred at 243 / 272 / 301 (section 4.1) |
| Stack instances | **five**: `I6387:10178;10544:15401;10544:14888..14892;10540:11716;8399:55` in `assets/figma/nomic-assistant/manifest.json` |

Weaving real project pins into it uses only compiled donors. Each pin's name goes into a
row's name text node, the row's own Stack image node stays, and the "Pinned" label
stays. Nothing is drawn that the compile did not supply.

### 9.2 Question 1: where do project pins sit relative to session pins?

React renders **one** Pinned section: project pins first (newest activity first), then
session pins (newest first), five per page with Show more / Show less across the
combined list. The shell today paints session pins as a second "Pinned" block inside
the Past-sessions region, and leaves the compiled Pinned section as static demo
content.

- **Option P1 (React-faithful, recommended):** one section at the compiled position.
  Project pins fill the Stack rows in order. Session pins follow in the same section in
  the Past-sessions row style (title at x=18 with the stamp/dot edge), or through the A5
  donor if captured. Pagination counts both kinds, and the "Past sessions" label and
  rows shift below the section's last band (the existing `pinned_shift` mechanism,
  re-anchored to the compiled Pinned section). Cost: this restructures the
  round-8/10/11 pinned layout and the combined painted-row hit testing (`painted_row_y`,
  `row_index_at`, `combined_row_id`).
- **Option P2 (incremental):** only project pins weave into the compiled Stack rows.
  Session pins stay in their current block inside the Past-sessions region. Smaller,
  but React's single section stays split under two "Pinned" headers.

Two sub-questions apply to either option:

- With more than five project pins, does the compiled section page (React's Show more
  across the combined list) or grow?
- With pins loaded but no project pins, does the compiled section collapse? React hides
  the section only when there are no pins at all. With only session pins, P1 shows them
  in it and P2 hides it.

### 9.3 Question 2: does the nav gain the fourth row?

- **Yes (Ask 1 lands):** the section the pins weave into sits at label y=185, rows
  214 / 243 / 272 / 301 / 330. A pins slice can still land before the capture: anchor
  its donor capture on the literal "Pinned" text and it adapts when the new base lands.
  Only literal test geometry moves (section 11).
- **No (exception E2, the status quo):** the section stays at label y=156, rows 185..301,
  and the pins slice ships on today's compile unchanged.

### 9.4 Independent of the ruling

- Whenever pins have been adopted, the compiled demo names ("Chestnut Hill Reservoir",
  "test project") must yield. Today they paint over real data, which is a parity defect
  independent of the capture.
- `apply_pins` must keep each project pin's `name` and `updatedAt` (today it keeps only
  the ids).
- A tap on a pinned project opens `/projects/{id}`. The shell's
  `open_project_detail(id)` fails closed for ids missing from the scanned list, so the
  bridge must scan the projects (or open by id) before the detail opens from the chat
  screen.
- Unpin from the sidebar rides the same long-press row-menu idiom this PR adds to the
  list rows (React's `PinnedProjectRow` menu carries `PinMenuItem`).

## 10. The minimal alternative: an at-rest-rule exception instead of a re-compile

If a re-compile is too heavy, Alec can approve this exception instead.

**Exception E1, a shell-painted fourth nav row.** On every desktop compose, including
at rest, the shell:

1. paints a "Projects" row at (12,139) 232×28: the icon is a clone of the compiled
   Pinned row's Stack image node, re-positioned to the nav icon column; the label is a
   clone of a nav-row label TEXT node if the real compile carries one, else the Pinned
   row title donor; and
2. masks every compiled sidebar node from y=139 down to the footer and repaints it 29px
   lower (the Pinned label and rows, the Past-sessions label, and the rows).

The trade-off:

| Gains | Costs |
| --- | --- |
| No Figma work; React's nav entry immediately | **The at-rest frame stops being byte-identical to the golden** in the sidebar band y ≥ 139. The at-rest tests must compare against a shell-composed reference instead of the base. |
| | The wasm goldens differential for the sidebar now measures a frame the design never approved (the floor degrades from "the design" to "the shell's own drawing"). |
| | Every compiled sidebar node below the nav becomes shell-laid-out. Future design changes to the sidebar stop flowing through the compile and drift silently. |
| | If the real compile has no nav label text node, the label's typography is borrowed from a different row style and can miss the nav rows' exact style. |
| | The bottom of the rows region loses one band at rest, as a shell decision rather than a design decision. |

**Exception E2, the status quo.** Keep the Projects entry on the home-pill menu (the
compiled-supported path) and record the nav-row gap as a known parity delta. Zero
risk, no sidebar entry.

Recommendation: Frame A. E1 trades the strongest guarantee the shell has (the compile is
the layout) for one row.

## 11. Post-capture checklist (the shell slice that consumes Frame A)

1. Refresh the goldens bundle (store) and the in-repo asset manifest + icons.
2. Re-measure `mapped_desktop_base()` (tests + `examples/render_projects_surfaces.rs`).
3. `DESKTOP_CONTROLS`: add `projects` (12,139) 232×28 `Kind::Item`; move `past-rows` to
   (0,362) 256×686.
4. Update the literal row-geometry helpers in the tests (`painted_row_point`,
   `painted_projects_point`: 372 → 401) and any hard-coded 333 grid taps.
5. Test-first: the nav row's tap opens the projects screen; at rest the composed frame
   equals the new base; the donor capture finds the shifted anchors.
6. If Alec picks P1 or P2: capture the Pinned donors anchored on the literal "Pinned",
   then weave the project pins.
7. Gates: `RUSTUP_TOOLCHAIN=1.95.0 cargo test -p luvatrix-web`, `cargo fmt -p luvatrix-web -- --check`,
   clippy native + `--target wasm32-unknown-unknown --features webgl`,
   `uv run --extra desktop --with pytest pytest tests/test_web_scene_runtime.py`,
   and the goldens lanes with `LUVATRIX_PARITY_GOLDENS_DIR` pointed at the new bundle.
