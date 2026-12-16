# Admin page data: the drive-next invoker handoff

The Luvatrix one-app shell (`rust/shells/web`) paints the `(admin)` route group's
MeasuredSuspense pages from their server-rendered data. Each page has a bridge lane
in `rust/shells/web/js/luvatrix-nomic-data.js` that calls one dial on drive-next's
same-origin invoker (`apps/drive-next/public/nomic-server-actions.js`) and passes the
result to the wasm state's `apply_admin_<page>_data`. Until a dial exists the lane
skips (`stats().adminPageSkipped`) and the page keeps painting React's own
while-streaming skeleton, so the dials can land on `dev-alec` one at a time.

This document specifies those dials. For each page it lists the route, the client
props React's server render serializes into the flight stream, the exact output
shape the shell parses, and a sketch of the extractor. The sketches follow the
existing `extractAdminOverviewPageData` / `extractNomicUsagePage` pattern: fetch the
page, decode the flight stream, and read the props the page's own client
components receive. The page is the endpoint; there is no API route.

| Nav slug | Route | Invoker dial | Shell adopter |
| --- | --- | --- | --- |
| `members` | `/admin/members` | `getAdminMembersPageData(query?)` | `apply_admin_members_data(json)` |
| `action-requests` | `/admin/action-requests` | `getAdminActionRequestsPageData()` | `apply_admin_action_requests_data(json)` |
| `budgets` | `/admin/budgets` | `getAdminBudgetsPageData()` | `apply_admin_budgets_data(json)` |
| `workflows` | `/admin/workflows` | `getAdminWorkflowsPageData(params?)` | `apply_admin_workflows_data(json, nowMs)` |
| `projects` | `/admin/projects` | `getAdminProjectsPageData(params?)` | `apply_admin_projects_data(json, nowMs)` |
| `analytics` | `/admin/analytics` | `getAdminAnalyticsPageData(params?)` | `apply_admin_analytics_data(json, nowMs)` |
| `usage` | `/admin/usage` | `getAdminUsagePageData(params?)` | `apply_admin_usage_data(json, nowMs)` |
| `parsing` | `/admin/parsing` | `getAdminParsingPageData(params?)` | `apply_admin_parsing_data(json)` |
| `forecast` | `/admin/forecast` | `getAdminForecastPageData()` | `apply_admin_forecast_data(json)` |
| `implementation` | `/admin/implementation` | `getAdminImplementationPageData()` | `apply_admin_implementation_data(json, nowMs)` |
| `analytics/outcomes` | `/admin/analytics/outcomes` | `getAdminOutcomesPageData()` | `apply_admin_outcomes_data(json)` |

The shell calls each dial with no arguments, so it reads the bare URL's defaults
(React's own default query). The optional `params` exist so later shell slices can
drive the filters; they become the route's query string exactly as React's own
`router.replace` builds it.

None of the four existing admin-adjacent dials serve these pages.
`getAdminOverviewPageData` reads only `/admin`. `getNomicUsagePage`,
`getNomicIntegrationsPage`, and `getNomicMcpCatalog` read the personal `/settings/*`
pages, which have different components and data.

## Shell contract

- Every dial resolves to a plain JSON object. The shell rejects a non-object, and it
  rejects an object missing the page's required fields (listed per page). A
  rejected envelope adopts nothing: the previous landing, or the skeleton, stays.
- Optional fields may be absent or `null`. Unknown fields are ignored.
- Dates arrive as the ISO strings `decodeFlightValue` already produces from `$D…`
  sentinels. The shell formats them in UTC, matching an en-US browser.
- A dial throws when the page carries none of its props (a non-admin's
  `notFound()`, a redirect). The bridge catches the error and keeps the skeleton.
- The pages that stream independent boundaries (the workflows stats and the
  analytics leaderboard) may leave that block out. The shell paints React's
  skeleton for the missing block and the data for the rest.

## Shared helpers

`extractFlightProp(stream, key)` returns the first `"key":` in the whole stream. That
is unsafe on admin pages, because the layout's `AdminSidebarClient` and the shared
chrome serialize props too: `users`, `query`, `requests`, and `data` all collide.
Each extractor therefore anchors on a prop that only its component carries, and
reads the sibling props from that component's element.

```js
/// The props of the innermost client element whose serialized span
/// covers the first `"key":` — the component that received the prop,
/// whether `key` is one of its props or sits inside one (a row field).
/// Large props (fifty member rows) defeat enclosingPropsObject's
/// eight-brace walk; the `["$","$L…"` element marker does not.
export function clientPropsWith(stream, key, limit = 64) {
  let at = stream.indexOf(`"${key}":`);
  while (at >= 0) {
    let open = at;
    for (let attempt = 0; attempt < limit; attempt++) {
      open = stream.lastIndexOf('["$","$L', open - 1);
      if (open < 0) break;
      const json = readBalancedBraces(stream, open);
      // An element that closes before the key is a sibling, not the owner.
      if (!json || open + json.length <= at) continue;
      try {
        const props = JSON.parse(json)?.[3];
        if (props && typeof props === 'object') return decodeFlightValue(props);
      } catch {
        // A malformed candidate: try the next occurrence.
      }
      break;
    }
    at = stream.indexOf(`"${key}":`, at + 1);
  }
  return null;
}

/// Every flight row's JSON value (the `N:<json>` lines), for the server
/// components whose output is rendered elements rather than client props.
export function flightRows(stream) {
  const rows = [];
  for (const line of stream.split('\n')) {
    const colon = line.indexOf(':');
    if (colon < 0) continue;
    try {
      rows.push(JSON.parse(line.slice(colon + 1)));
    } catch {
      // Hint rows (HL, I) and partial chunks are skips.
    }
  }
  return rows;
}

/// Depth-first walk over rendered elements (`["$", type, key, props]`).
export function* elements(node) {
  if (Array.isArray(node)) {
    if (node[0] === '$' && node.length === 4) {
      yield node;
      yield* elements(node[3]?.children);
    } else {
      for (const child of node) yield* elements(child);
    }
  } else if (node && typeof node === 'object' && 'children' in node) {
    yield* elements(node.children);
  }
}

/// The text of an element subtree (strings and numbers, `$` refs skipped).
export function elementText(node) {
  if (typeof node === 'string') return node.startsWith('$') ? '' : node;
  if (typeof node === 'number') return String(node);
  if (Array.isArray(node)) {
    if (node[0] === '$' && node.length === 4) return elementText(node[3]?.children);
    return node.map(elementText).join('');
  }
  return '';
}
```

The invoker method for each page follows `getAdminOverviewPageData`:

```js
async function getAdminMembersPageData(query = {}) {
  stats.calls++;
  const params = new URLSearchParams(
    Object.entries(query).filter(([, value]) => value != null && value !== ''),
  );
  const route = params.size ? `/admin/members?${params}` : '/admin/members';
  const html = await fetchText(route);
  const page = extractAdminMembersPageData(html);
  if (!page) {
    stats.errors++;
    throw new Error(`nomic-server-actions: no members page on ${route}`);
  }
  return page;
}
```

Add every method to the `invoker` object next to `getAdminOverviewPageData`.

---

## `/admin/members`

`app/(admin)/admin/members/page.tsx` → `MembersPageServer`
(`components/admin/members-page-server.tsx`) renders two client components:

- `SeatsPanel` (`seats-panel.tsx`): `usedSeats`, `seatLimit`, `unlimitedSeats`,
  `isOverLimit`, `spendLimitsEnabled`, `defaultLimitCents`, `defaultPeriod`,
  `suggestedLimitCents`, `seatControl`. Anchor: `suggestedLimitCents`.
- `MembersManagementCard` (`members-management-card.tsx`): `query`, `list`,
  `membershipsSynced`, `isAtOrOverLimit`, `isOverLimit`, `spendLimitsConfig`,
  `seatControl`. Anchor: `membershipsSynced`.

Output (the shell requires `seats.usedSeats` and a `list` whose `kind` is
`members` with a `users` array or `invites` with an `invites` array):

```json
{
  "seats": {
    "usedSeats": 14, "seatLimit": 12, "unlimitedSeats": false, "isOverLimit": true,
    "spendLimitsEnabled": true, "defaultLimitCents": 5000, "defaultPeriod": "MONTHLY",
    "seatControl": {"kind": "contact_nomic"}
  },
  "query": {"tab": "all", "role": "all", "q": "", "spend": "all", "sort": "name", "page": 1},
  "list": {"kind": "members", "total": 3, "users": [
    {"id": "…", "kind": "member", "membershipId": "…", "email": "…", "name": "…", "roleSlug": "admin",
     "disabled": false, "seat": "seated", "directoryManaged": false,
     "createdAt": "2026-03-04T10:00:00.000Z", "lastActiveAt": "2026-12-13T15:30:00.000Z"}
  ]},
  "membershipsSynced": true,
  "isAtOrOverLimit": true,
  "isOverLimit": true,
  "spendLimitsConfig": {"enabled": true, "projectBudgetsEnabled": false, "defaultLimitCents": 5000,
    "defaultPeriod": "MONTHLY", "users": [
      {"id": "…", "email": "…", "name": "…", "currentSpendCents": 4200, "customLimitCents": null, "effectiveLimitCents": 5000}
    ]}
}
```

The invited tab's `list` is `{"kind": "invites", "total": n, "invites": [{"membershipId",
"invitationId", "email", "name", "roleSlug", "status": "pending" | "expired" | "active",
"invitedAt"}]}` (`PendingInvite`).

```js
export function extractAdminMembersPageData(html) {
  const stream = decodeFlightStream(html);
  const seats = clientPropsWith(stream, 'suggestedLimitCents');
  const card = clientPropsWith(stream, 'membershipsSynced');
  if (!seats || !card || !card.list) return null;
  const { suggestedLimitCents: _suggested, ...seatProps } = seats;
  return {
    seats: seatProps,
    query: card.query ?? null,
    list: card.list,
    membershipsSynced: card.membershipsSynced === true,
    isAtOrOverLimit: card.isAtOrOverLimit === true,
    isOverLimit: card.isOverLimit === true,
    spendLimitsConfig: card.spendLimitsConfig ?? null,
  };
}
```

## `/admin/action-requests`

`ActionRequestsPageServer` → `ActionRequestsManagementCard`
(`action-requests-management-card.tsx`): `requests` (`AdminActionRequest[]` from
`action-requests-data.ts`) and `isAtOrOverLimit`. Anchor: `isAtOrOverLimit` together
with `requests` (the layout's banner serializes only `count`).

Output (required: the `requests` array):

```json
{
  "requests": [
    {"id": "…", "kind": "SPEND_LIMIT", "status": "PENDING", "requesterEmail": "…", "requesterName": "…",
     "deciderEmail": null, "canReview": true, "reviewerLabel": "…", "amountBeforeCents": 5000,
     "amountAfterCents": 10000, "poolName": null, "reason": "…",
     "createdAt": "2026-12-10T09:00:00.000Z", "decidedAt": null}
  ],
  "isAtOrOverLimit": true
}
```

```js
export function extractAdminActionRequestsPageData(html) {
  const props = clientPropsWith(decodeFlightStream(html), 'isAtOrOverLimit');
  if (!props || !Array.isArray(props.requests)) return null;
  return { requests: props.requests, isAtOrOverLimit: props.isAtOrOverLimit === true };
}
```

## `/admin/budgets`

`BudgetsPageServer` (`budgets-page-server.tsx`) renders:

- `BudgetPoolsPanel`: `overview` (`OrgBudgetOverview`: `enabled`,
  `globalAllocationExhausted`, `orgPool`, `projectPools`, `pools`,
  `unpooledProjects`, `totalGrantedCents`, `totalSpentCents`,
  `totalRemainingCents`). Anchor: `totalGrantedCents` (inside `overview`). Read the
  `overview` object from the element's props.
- `BudgetTopUpRequestsPanel` (only when `overview.enabled` and requests exist):
  `requests` (`{id, poolName, requestedByEmail, amountCents, note}`). Anchor:
  `requestedByEmail`.
- `ProjectBudgetsPanel`: `enabled`, `orgPool`, `projectPools`, `unpooledProjects`,
  `activityByPool`. Anchor: `activityByPool`.

Output (required: `overview` with a boolean `enabled`):

```json
{
  "overview": {"enabled": true, "orgPool": {"subAllocatedCents": 300000, "remainingCents": 450000, "…": "PoolSummary"},
    "projectPools": [{"id": "…", "name": "…", "projectId": "…", "projectNumber": "BP-001",
      "overagePolicy": "FALLBACK_TO_PARENT", "grantedCents": 200000, "spentCents": 50000, "remainingCents": 150000}],
    "pools": [], "unpooledProjects": [{"id": "…", "name": "…", "projectNumber": null}],
    "totalGrantedCents": 1000000, "totalSpentCents": 250000, "totalRemainingCents": 750000},
  "topUpRequests": [{"id": "…", "poolName": "…", "requestedByEmail": "…", "amountCents": 50000, "note": null}],
  "activityByPool": {}
}
```

```js
export function extractAdminBudgetsPageData(html) {
  const stream = decodeFlightStream(html);
  const pools = clientPropsWith(stream, 'overview');
  if (!pools?.overview || typeof pools.overview.enabled !== 'boolean') return null;
  const topUps = clientPropsWith(stream, 'requestedByEmail');
  const projects = clientPropsWith(stream, 'activityByPool');
  return {
    overview: pools.overview,
    topUpRequests: Array.isArray(topUps?.requests) ? topUps.requests : [],
    activityByPool: projects?.activityByPool ?? {},
  };
}
```

(`requestedByEmail` and `totalGrantedCents` sit inside a prop; `clientPropsWith`
returns the props of the element that owns them.)

## `/admin/workflows`

The page streams two boundaries:

- `WorkflowsStatsServer` (`workflows-admin-server.tsx`) is a server component.
  Its three numbers are rendered text, not props: each
  `<span className="text-xs text-muted-foreground">{label}</span>` is followed by
  `<span className="text-2xl font-semibold">{value}</span>` for the labels
  `Total Workflows`, `Total Runs` (rendered with `toLocaleString()`), and `Active`.
- `WorkflowsAdminCard` (client): `workflows` (`WorkflowWithStats[]`),
  `totalFiltered`, `currentPage`, `pageSize`, `currentSearch`, `currentSort`,
  `currentPeriod`. Anchor: `totalFiltered`.

Output (required: the `workflows` array; `stats` is optional because it is its own
boundary — the shell paints React's stats skeleton without it):

```json
{
  "stats": {"total": 12, "totalRuns": 1234, "active": 5},
  "workflows": [
    {"id": "…", "name": "…", "description": "…", "workflowClass": "assistant", "createdAt": "…",
     "runCount": 1204, "lastRunAt": "2026-12-13T22:00:00.000Z", "avgSpendUsd": 0.42,
     "isNomic": false, "isOrganizationWide": true, "placements": [], "hiddenPlacementCount": 0,
     "collaborators": [{"id": "…", "name": "…", "email": "…", "image": null, "permission": "OWNER"}]}
  ],
  "totalFiltered": 30, "currentPage": 1, "pageSize": 25,
  "currentSearch": null, "currentSort": null, "currentPeriod": null
}
```

```js
function statAfterLabel(rows, label) {
  for (const row of rows) {
    const list = [...elements(row)];
    const at = list.findIndex(
      (el) =>
        el[1] === 'span' &&
        el[3]?.className === 'text-xs text-muted-foreground' &&
        elementText(el) === label,
    );
    if (at < 0) continue;
    const value = list
      .slice(at + 1)
      .find((el) => el[1] === 'span' && /text-2xl/.test(el[3]?.className ?? ''));
    if (!value) return null;
    const number = Number(elementText(value).replace(/,/g, ''));
    return Number.isFinite(number) ? number : null;
  }
  return null;
}

export function extractAdminWorkflowsPageData(html) {
  const stream = decodeFlightStream(html);
  const card = clientPropsWith(stream, 'totalFiltered');
  if (!card || !Array.isArray(card.workflows)) return null;
  const rows = flightRows(stream);
  const total = statAfterLabel(rows, 'Total Workflows');
  const totalRuns = statAfterLabel(rows, 'Total Runs');
  const active = statAfterLabel(rows, 'Active');
  return {
    stats: total !== null && totalRuns !== null && active !== null ? { total, totalRuns, active } : null,
    ...card,
  };
}
```

## `/admin/projects`

`ProjectsAnalyticsTable` (server) → `ProjectsAnalyticsCard`
(`projects-analytics-card.tsx`): `projects` (`ProjectRow[]`), `currentSearch`,
`currentSort`, `currentPeriod`. Anchor: `ai_session_spend_usd` (inside the rows), or
`currentPeriod` when the list is empty.

Output (required: the `projects` array):

```json
{
  "projects": [
    {"id": "…", "name": "…", "project_number": "BP-001", "created_at": "2026-02-03T12:00:00.000Z",
     "members": [{"id": "…", "name": "…", "email": "…", "image": null, "permission": "OWNER"}],
     "attached_file_count": 1204, "workflow_count": 3, "workflow_run_count": 15400,
     "assistant_session_count": 820, "ai_session_spend_usd": 1234.5, "last_used_at": "2026-12-12T03:20:00.000Z"}
  ],
  "currentSearch": null, "currentSort": null, "currentPeriod": "30d"
}
```

```js
export function extractAdminProjectsPageData(html) {
  const stream = decodeFlightStream(html);
  const props = clientPropsWith(stream, 'ai_session_spend_usd') ?? clientPropsWith(stream, 'currentPeriod');
  if (!props || !Array.isArray(props.projects)) return null;
  return {
    projects: props.projects,
    currentSearch: props.currentSearch ?? null,
    currentSort: props.currentSort ?? null,
    currentPeriod: props.currentPeriod ?? null,
  };
}
```

## `/admin/analytics`

Two boundaries:

- `AnalyticsPageServer` → `AnalyticsPageClient` (`analytics-page-client.tsx`):
  `dateRange` (`{from, to}`), `users`, `selectedUserId`, `timezone`,
  `includeWeekends`, `quickSelect`, `activeUsersData`, `activeUserTotals`,
  `activityHeatmapData`. Anchor: `activityHeatmapData`.
- `UsageLeaderboardServer` → `UsageLeaderboard`: `users` (`LeaderboardUser[]`:
  `id, email, name, sessionCount, messageCount, fileCount, favoriteModel`). Anchor:
  `favoriteModel` (inside the rows). An empty leaderboard has no rows, so also try
  the element whose only prop is `users`.

Output (required: `dateRange.from`, `dateRange.to`, `activeUsersData`,
`activeUserTotals`; `leaderboard` is optional — the shell paints the leaderboard
skeleton without it):

```json
{
  "dateRange": {"from": "2026-11-14T00:00:00.000Z", "to": "2026-12-14T00:00:00.000Z"},
  "users": [{"id": "…", "name": "…", "email": "…"}],
  "selectedUserId": null, "timezone": "local", "includeWeekends": true, "quickSelect": "30d",
  "activeUsersData": [{"date": "2026-12-10", "category": "all", "count": 7}],
  "activeUserTotals": {"period": 9, "last24h": 3, "last7d": 6, "last30d": 9},
  "activityHeatmapData": [{"date": "2026-12-10", "sessions": 5, "workflows": 2}],
  "leaderboard": [{"id": "…", "email": "…", "name": "…", "sessionCount": 12, "messageCount": 340, "fileCount": 4, "favoriteModel": "…"}]
}
```

```js
export function extractAdminAnalyticsPageData(html) {
  const stream = decodeFlightStream(html);
  const page = clientPropsWith(stream, 'activityHeatmapData');
  if (!page?.dateRange || !Array.isArray(page.activeUsersData)) return null;
  const board = clientPropsWith(stream, 'favoriteModel');
  const { users, ...rest } = page;
  return {
    ...rest,
    users: users ?? [],
    leaderboard: Array.isArray(board?.users) ? board.users : null,
  };
}
```

## `/admin/usage`

`UsagePageServer` (`usage-page-server.tsx`) renders, in order:

- `{organizationName}` — a bare string child of the `space-y-6` div (server text).
- `UsageSummaryCards`: `data` (`UsageSummaryData`: `userUsage`, `orgUsage`,
  `billingFrequency`, `periodStart`, `periodEnd`, `periodBoundary`, `resetDate`).
  Anchor: `billingFrequency`.
- `UsageRangeControls`: `dateRange`. Anchor: the element whose only prop is
  `dateRange`.
- `DailyUsageChart`: `data` (`DailyUsageDataPoint[]`: `date, model, vendor, cost,
  tokens, usageType`), `periodStart`, `periodEnd`. Anchor: `usageType` (inside the
  points), or the element with `data` + `periodStart` + `periodEnd` when empty.
- `UsageByUserCard` (only when `businessPlanAvailable()`): `usageByUser`
  (`{userEmail, cost}[]`), `periodStart`, `periodEnd` (`yyyy-MM-dd`). Anchor:
  `usageByUser`.
- `UsageEventsTable`: `initialEvents` (`UsageEvent[]`), `initialNextCursor`,
  `dateRange`. Anchor: `initialEvents`.

Output (required: `summary.orgUsage`):

```json
{
  "organizationName": "Acme Builders",
  "summary": {"orgUsage": {"used": 1480.5, "includedAmount": 5000}, "billingFrequency": "Annual",
    "periodStart": "2026-01-01T00:00:00.000Z", "periodEnd": "2027-01-01T00:00:00.000Z",
    "periodBoundary": "utc_day", "resetDate": "2027-01-01T00:00:00.000Z"},
  "dateRange": {"from": "…", "to": "…"},
  "daily": {"data": [{"date": "2026-12-10", "model": "…", "vendor": "anthropic", "cost": 12.5, "tokens": 100000, "usageType": "litellm"}],
    "periodStart": "…", "periodEnd": "…"},
  "usageByUser": {"rows": [{"userEmail": "…", "cost": 800.25}], "periodStart": "2026-11-14", "periodEnd": "2026-12-14"},
  "events": {"initialEvents": [{"transaction_id": "…", "usage_type": "litellm", "timestamp": "…", "user_email": "…",
    "model": "…", "pages": null, "tokens": 15400, "prompt_tokens": 15000, "completion_tokens": 400,
    "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "cost": 0.123}], "initialNextCursor": null}
}
```

`usageByUser` is `null` when the card is not rendered (the business-plan gate).

```js
export function extractAdminUsagePageData(html) {
  const stream = decodeFlightStream(html);
  const summary = clientPropsWith(stream, 'billingFrequency');
  if (!summary?.data?.orgUsage) return null;
  const events = clientPropsWith(stream, 'initialEvents');
  const chart = clientPropsWith(stream, 'usageType');
  const byUser = clientPropsWith(stream, 'usageByUser');
  return {
    organizationName: usageOrganizationName(stream),
    summary: summary.data,
    dateRange: events?.dateRange ?? null,
    daily: chart ? { data: chart.data, periodStart: chart.periodStart, periodEnd: chart.periodEnd } : { data: [] },
    usageByUser: byUser
      ? { rows: byUser.usageByUser, periodStart: byUser.periodStart, periodEnd: byUser.periodEnd }
      : null,
    events: { initialEvents: events?.initialEvents ?? [], initialNextCursor: events?.initialNextCursor ?? null },
  };
}

/// The bare organization name: the first string child of the server
/// component's `space-y-6` div, the summary element's preceding sibling.
function usageOrganizationName(stream) {
  for (const row of flightRows(stream)) {
    for (const el of elements(row)) {
      const children = el[3]?.children;
      if (el[1] !== 'div' || el[3]?.className !== 'space-y-6' || !Array.isArray(children)) continue;
      if (typeof children[0] === 'string' && !children[0].startsWith('$')) return children[0];
    }
  }
  return null;
}
```

## `/admin/parsing`

`IndexingSpendAnalytics` (`indexing-spend-analytics.tsx`) is a server component:

- `IndexingSpendPeriodFilter` (client): `currentDateRange` (`{from, to}` or
  `null` for All time), `currentPeriod`. Anchor: `currentDateRange`.
- The Parse Spend Events table is server-rendered: one `TableRow` per event (key =
  the event id). Each row has the `FormattedDate` client element (`date` prop = the
  event's `createdAt`), the user cell (the label span, plus the email span under a
  name), the file span, the pages cell (`formatTokensDetailed`), and the cost cell
  (`formatUsd`).
- The footer: `{n} event(s) total` and `{page} / {pages}`.

Output (required: the `events` array and `totalEventCount`):

```json
{
  "currentDateRange": {"from": "…", "to": "…"}, "currentPeriod": "30d",
  "totalEventCount": 27, "currentEventsPage": 1, "totalEventPages": 2,
  "events": [{"id": "…", "createdAt": "2026-12-10T09:05:00.000Z", "userName": "…", "userEmail": "…",
    "fileName": "…", "pages": 1204, "costUsd": 12.04}]
}
```

`userName`/`userEmail`/`fileName` are `null` where React prints `Unknown` /
`Unknown file` (the shell supplies those fallbacks).

```js
export function extractAdminParsingPageData(html) {
  const stream = decodeFlightStream(html);
  const filter = clientPropsWith(stream, 'currentDateRange');
  if (!filter) return null;
  const events = [];
  let footer = null;
  for (const row of flightRows(stream)) {
    for (const el of elements(row)) {
      // TableRow renders a <tr> keyed by the event id; its first cell
      // carries the FormattedDate client element's `date`.
      if (el[1] !== 'tr' || !el[2]) continue;
      const cells = [...elements(el[3]?.children)].filter((c) => c[1] === 'td');
      if (cells.length !== 5) continue;
      const date = [...elements(cells[0])].find((c) => c[3]?.date)?.[3]?.date ?? null;
      const userSpans = [...elements(cells[1])].filter((c) => c[1] === 'span');
      const soleUser = userSpans.length === 1 ? elementText(userSpans[0]) : null;
      events.push({
        id: el[2],
        createdAt: typeof date === 'string' ? date.replace(/^\$D/, '') : null,
        userName: userSpans.length > 1 ? elementText(userSpans[0]) : null,
        userEmail: userSpans.length > 1
          ? elementText(userSpans[1])
          : soleUser && soleUser !== 'Unknown' ? soleUser : null,
        fileName: elementText(cells[2]) === 'Unknown file' ? null : elementText(cells[2]),
        pages: Number(elementText(cells[3]).replace(/,/g, '')) || 0,
        costUsd: Number(elementText(cells[4]).replace(/[$,<]/g, '')) || 0,
      });
    }
  }
  const text = stream.match(/"children":\["?([\d,]+)"?," event",/);
  const pager = stream.match(/"children":\[(\d+)," \/ ",(\d+)\]/);
  return {
    currentDateRange: filter.currentDateRange ?? null,
    currentPeriod: filter.currentPeriod ?? null,
    totalEventCount: text ? Number(text[1].replace(/,/g, '')) : events.length,
    currentEventsPage: pager ? Number(pager[1]) : 1,
    totalEventPages: pager ? Number(pager[2]) : 1,
    events,
  };
}
```

`TableRow` is assumed to render a plain keyed `<tr>`; if the ui kit's row is a
client component, match its `["$","$L…",key,props]` element instead. When there
are no events the table renders the colspan empty row and no footer, so
`totalEventCount` falls back to `0`. A single user cell span reads as the email
when no name rendered; the shell shows the email (or `Unknown`) in that case,
matching React's `userName ?? email ?? 'Unknown'`.

## `/admin/forecast`

`ForecastPageServer` (`forecast-page-server.tsx`) renders:

- `ForecastUsageDistribution` (client): `distribution` (`UsageDistribution`:
  `cadences`, `monthlySamples`, `activeUsers`, `windowLabel`) and `fitted`
  (`FittedForecastModel`; the shell reads `fitted.intensity.{lowUsd, highUsd,
  source}`). Anchor: `monthlySamples`.
- `ForecastSimulator` only behind `canUseAdminForecastingTool` (statsig). The shell
  does not paint it yet; the dial can omit it.

Output (required: `distribution.cadences` as an array):

```json
{
  "distribution": {"cadences": [{"cadence": "monthly", "low": {"totalUsd": 4.2, "components": {"assistantUsd": 3, "workflowUsd": 1, "parseUsd": 0.2}},
      "typical": {"…": "…"}, "high": {"…": "…"}, "mean": {"…": "…"}, "sampleCount": 6}],
    "monthlySamples": [{"totalUsd": 4.2, "components": {"assistantUsd": 3, "workflowUsd": 1, "parseUsd": 0.2}}],
    "activeUsers": 18, "windowLabel": "last 90 days"},
  "fitted": {"intensity": {"lowUsd": 2, "highUsd": 9, "source": "history"}}
}
```

The shell bins `monthlySamples` itself with a port of `binUsageSamples` at React's
defaults (log scale, √n bins clamped to 6–16, dominant-driver stacks), so ship the
samples unbinned.

```js
export function extractAdminForecastPageData(html) {
  const props = clientPropsWith(decodeFlightStream(html), 'monthlySamples');
  if (!props?.distribution || !Array.isArray(props.distribution.cadences)) return null;
  return {
    distribution: props.distribution,
    fitted: props.fitted?.intensity ? { intensity: props.fitted.intensity } : null,
  };
}
```

## `/admin/implementation`

`ImplementationOverviewServer`
(`components/admin/implementation/implementation-overview-server.tsx`) renders the
empty state when the plan has no document; otherwise:

- `TemplateUpdateBanner` (client): `additions` (`{key, title}[]`),
  `templateVersion`. Anchor: `templateVersion`.
- `ImplementationTargetCard` (client): `targetDate`, `daysLeft`, `done`, `total`.
  Anchor: `daysLeft`.
- `ImplementationHealthCard` (client): `health` (`GREEN | YELLOW | RED`),
  `overridden`, `note`, `overdueCount`, `blockedCount`, `dueSoonCount`. Anchor:
  `dueSoonCount`.
- `ImplementationTimeline` → `ImplementationCalendarChart` (client): `ticks`
  (`{day, label, fraction}[]`), `today`, `todayFraction`, `targetFraction`, and
  `rows` (elements). Each row is a `CalendarRow` client element (`label`, `end`)
  wrapping a `CalendarBar` (`left`, `width`, `fill`, `tone`, `label`). Anchor:
  `todayFraction`.
- The server-rendered OverviewCards (rendered text, not props):
  - "Needs attention": one `TableRow` per task: the task title link
    (`href="/admin/implementation/plan"`), an optional `Blocked` badge, the owner
    cell (the first owner's name or email next to a `UserAvatar` client element with
    `name` + `email` props, or the muted fallback span), the due cell (a
    `FormatDay` client element's `day`, with the warning icon when overdue, or
    `—`), and the stage `Badge` (`GATE_LABELS`).
  - "Stages": per gate, the label span and the `{done} / {total}` span.
  - "Wins": `count`, the hours saved, the `~{annualized}` figure, and the first three
    wins' person / summary / `(~N hours a year at scale)`.
  - "Cohorts at risk": per cohort row, the name cell and its risk badges.
- `ImplementationEmptyState` (client, no plan): `organizationName`. Its template
  count is rendered client-side (`TASK_TEMPLATES.length`); read it from the SSR HTML
  text `"{n} suggested tasks across four stages."`.

Output (required: either `empty`, or both `target.targetDate` and `health`):

```json
{
  "target": {"targetDate": "2027-03-31", "daysLeft": 107, "done": 12, "total": 40},
  "health": {"health": "YELLOW", "overridden": false, "note": "…", "overdueCount": 2, "blockedCount": 1, "dueSoonCount": 5},
  "templateUpdate": {"additions": [{"key": "k1", "title": "…"}], "templateVersion": 7},
  "timeline": {"rows": [{"label": "Kickoff", "end": "4/4", "left": 0, "width": 20, "fill": 100, "tone": "success"}],
    "ticks": [{"day": "2026-11-01", "label": "Nov", "fraction": 0.1}], "todayFraction": 0.45, "targetFraction": 0.9},
  "attention": [{"title": "…", "blocked": true, "owner": {"name": "…", "email": "…"}, "ownerFallback": null,
    "dueDate": "2026-12-01", "overdue": true, "stage": "Connect"}],
  "stages": [{"label": "Kickoff", "done": 4, "total": 4}],
  "wins": {"count": 3, "hoursSaved": 120.4, "annualizedHoursSaved": 2400,
    "items": [{"person": "…", "summary": "…", "annualizedHours": 800}]},
  "cohortsAtRisk": [{"name": "…", "risks": ["No champion", "Quiet for 3 weeks"]}],
  "cohortCount": 4
}
```

The empty plan is `{"empty": {"organizationName": "Acme Builders", "suggestedTaskCount": 32}}`.
`cohortCount` only decides between React's two empty copies ("No cohorts defined yet."
vs "Every cohort has a champion, a backup and a recent session."); send `0` when the
card printed the first. `overdue` is the warning-icon state of the due cell.

```js
export function extractAdminImplementationPageData(html) {
  const stream = decodeFlightStream(html);
  const empty = clientPropsWith(stream, 'organizationName');
  const target = clientPropsWith(stream, 'daysLeft');
  if (!target) {
    if (!empty) return null;
    const count = html.match(/(\d+) suggested tasks across four stages/);
    return { empty: { organizationName: empty.organizationName, suggestedTaskCount: count ? Number(count[1]) : null } };
  }
  const health = clientPropsWith(stream, 'dueSoonCount');
  const banner = clientPropsWith(stream, 'templateVersion');
  const chart = clientPropsWith(stream, 'todayFraction');
  const rows = flightRows(stream);
  return {
    target,
    health,
    templateUpdate: banner ? { additions: banner.additions ?? [], templateVersion: banner.templateVersion } : null,
    timeline: chart ? calendarTimeline(chart) : null,
    ...overviewCards(rows),
  };
}

function calendarTimeline(chart) {
  const timelineRows = [];
  for (const el of elements(chart.rows)) {
    const props = el[3] ?? {};
    if ('end' in props && 'label' in props) {
      const bar = [...elements(props.children)].find((c) => 'fill' in (c[3] ?? {}))?.[3];
      if (bar) {
        timelineRows.push({ label: props.label, end: props.end, left: bar.left, width: bar.width, fill: bar.fill, tone: bar.tone ?? 'default' });
      }
    }
  }
  return { rows: timelineRows, ticks: chart.ticks ?? [], todayFraction: chart.todayFraction, targetFraction: chart.targetFraction ?? null };
}
```

`overviewCards(rows)` walks the four OverviewCards by their `CardTitle` text
("Needs attention", "Stages", "Wins", "Cohorts at risk") and reads the cells listed
above with `elements` / `elementText`. The four cards keep React's order, so a
title-anchored walk is stable.

## `/admin/analytics/outcomes`

The route calls `notFound()` unless `canAccessAdminOutcomesPanel` passes; the shell
only shows the nav row when the overview's `enabledGates` carries
`admin_outcomes_panel`.

- `OutcomesPanel` (client, `outcomes-panel.tsx`): `views` (`OutcomesViews`:
  `period {start, end}`, `overview`, `maturity`, `explorer`, `insights`,
  `nextSteps`). Anchor: `nextSteps`. The shell reads `period`,
  `overview.topWorkflows`, `overview.projects`, `overview.projectRows.mostRuns`, and
  `maturity` (`active`, `levels`, `movedUp`, `resultsMix`).
- `MetricExplorer`'s headline tabs are computed client-side from `views.explorer`
  (`formatHeadline`, `METRIC_COPY`, `Change`). Read them from the SSR HTML's
  `role="tab"` buttons instead of porting that code: for each tab, the label div,
  the `StatValue` figure, and the `Change` text with its direction (the success ink
  means up) and its period span. The chart's title is the `<p class="text-sm
  text-muted-foreground">` beside the split control.

Output (required: `views` with `period.start`, `period.end`, `overview`, and
`maturity`):

```json
{
  "views": {"period": {"start": "2026-09-14T00:00:00.000Z", "end": "2026-12-13T00:00:00.000Z"},
    "overview": {"topWorkflows": [{"workflow": {"id": "…", "name": "…"}, "creator": {"id": "…", "name": "…", "email": "…", "image": null}, "runs": 120, "people": 14}],
      "projects": {"current": 3, "total": 9},
      "projectRows": {"mostRuns": [{"project": {"id": "…", "name": "…", "number": "BP-001"}, "members": 12,
        "activity": {"share": 0.42, "previousShare": 0.3}, "runs": 88, "runsByWeek": [2, 4], "deliverables": 31,
        "mainWorkflow": {"workflow": {"id": "…", "name": "…"}, "others": 2}, "daysSinceActive": 1}], "widestUse": []}},
    "maturity": {"active": 20, "levels": [{"level": "active", "reached": 20, "arrived": 4}], "movedUp": 7,
      "resultsMix": {"reviewed": 5, "both": 3, "created": 2}, "reusingByWeek": []},
    "explorer": {}, "insights": [], "nextSteps": {}},
  "headlines": [{"label": "Weekly users", "value": "18", "change": "20%", "up": true, "period": "vs the previous 13 weeks"}],
  "chartTitle": "Weekly users, each week"
}
```

```js
export function extractAdminOutcomesPageData(html) {
  const props = clientPropsWith(decodeFlightStream(html), 'nextSteps');
  if (!props?.views?.period || !props.views.overview || !props.views.maturity) return null;
  return {
    views: props.views,
    headlines: outcomesHeadlines(html),
    chartTitle: outcomesChartTitle(html),
  };
}
```

`outcomesHeadlines(html)` reads the SSR markup of the `role="tab"` buttons inside
`aria-label="Headline figures"`; `outcomesChartTitle(html)` reads the first
`text-sm text-muted-foreground` paragraph after that tab list. Both return `[]` /
`null` when the markup is absent, and the shell then leaves those parts out.

---

## Verifying a dial

1. Land the extractor and the invoker method on `dev-alec`, next to
   `extractAdminOverviewPageData`.
2. Serve the one-app (`/assistant-web/`), open Admin, and open the page. The bridge
   counts `stats().adminPageFetches` instead of `adminPageSkipped`, and the page
   paints its data instead of the skeleton.
3. A thrown dial (`stats().errors`) keeps the skeleton. Check the extractor's
   anchor against the page's flight stream (`decodeFlightStream(await (await
   fetch('/admin/members')).text())`).

The shell side of each contract is pinned by `rust/shells/web/tests/app_interactions.rs`
(each page's envelope fixture, the malformed-envelope rejections, and the at-rest
invariant) and by `tests/test_web_scene_runtime.py::test_data_bridge_carries_the_admin_page_data_lanes`.
