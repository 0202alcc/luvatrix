//! Admin data lanes: the `(admin)` route group's MeasuredSuspense pages whose
//! server scans had no shell lane (PR #460's follow-up). Each page adopts its
//! route's server-rendered client props — the drive-next invoker's
//! `getAdmin<Page>PageData()` scan, specified in
//! `docs/admin-page-data-invoker-spec.md` — and paints the structure React
//! renders WITH data. Until a page's scan lands the page keeps painting
//! React's own while-streaming skeleton (the soft-degrade), and a malformed
//! envelope adopts nothing (the previous truth stays).
//!
//! Every layout here is React-derived (the compiled Figma snapshot carries
//! no admin frame); dates render in UTC with the en-US forms React's
//! `toLocaleDateString()` / `toLocaleString()` produce in an en-US browser.

use super::*;

/// The admin pages' adopted scans (None until the page's lane lands).
#[derive(Clone, Debug, Default)]
pub(super) struct AdminPagesData {
    members: Option<MembersPage>,
    action_requests: Option<RequestsPage>,
    budgets: Option<BudgetsPage>,
    workflows: Option<WorkflowsPage>,
    projects: Option<ProjectsPage>,
    analytics: Option<AnalyticsPage>,
    usage: Option<UsagePage>,
    parsing: Option<ParsingPage>,
    forecast: Option<ForecastPage>,
    implementation: Option<ImplementationPage>,
    outcomes: Option<OutcomesPage>,
    /// The requests card's History tab (React's local tab state; a page
    /// navigation remounts it on Pending).
    requests_history: bool,
    /// The page's document scroll (React's admin pages scroll as
    /// documents) and the scanned body's bottom from the last paint (the
    /// wheel's clamp).
    scroll: f64,
    content_bottom: f64,
    /// Bumped on every adopt and remount; the paint records the
    /// generation its bottom measured, so the wheel re-measures a page
    /// whose data changed since (the clamp never reads a stale bottom).
    generation: u64,
    painted_generation: u64,
}

impl AdminPagesData {
    /// A page navigation remounts React's page: its local view state
    /// (tabs, toggles, the document scroll) returns to the defaults.
    pub(super) fn reset_page_state(&mut self) {
        self.requests_history = false;
        self.scroll = 0.0;
        self.generation += 1;
    }

    /// The paint's per-frame reset: only a scanned body records its
    /// bottom (skeleton and fixed pages never scroll).
    pub(super) fn begin_frame(&mut self) {
        self.content_bottom = 0.0;
        self.painted_generation = self.generation;
    }
}

/// The page's own bottom padding under its last block (React's page p-6).
const ADMIN_PAGE_BOTTOM_PAD: f64 = 24.0;

// ── shared formatting (React's admin-format-utils / Intl shapes) ────────────

/// The civil UTC date-time of epoch ms: (year, month 1-12, day, hour,
/// minute, second).
fn utc_civil(epoch_ms: f64) -> (i64, i64, i64, i64, i64, i64) {
    let secs = (epoch_ms / 1000.0).floor() as i64;
    let days = secs.div_euclid(86_400);
    let rem = secs.rem_euclid(86_400);
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = if m <= 2 { y + 1 } else { y };
    (y, m, d, rem / 3600, (rem % 3600) / 60, rem % 60)
}

const MONTHS_SHORT: [&str; 12] = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
];

/// `new Date(iso).toLocaleDateString()` in en-US: "3/4/2026".
fn locale_date(iso: &str) -> String {
    match iso8601_to_epoch_ms(iso) {
        Some(ms) => {
            let (y, m, d, ..) = utc_civil(ms);
            format!("{m}/{d}/{y}")
        }
        None => String::new(),
    }
}

/// `new Date(iso).toLocaleString()` in en-US: "12/13/2026, 3:30:00 PM".
fn locale_date_time(iso: &str) -> String {
    match iso8601_to_epoch_ms(iso) {
        Some(ms) => {
            let (y, m, d, hh, mm, ss) = utc_civil(ms);
            let (hour, meridiem) = match hh {
                0 => (12, "AM"),
                1..=11 => (hh, "AM"),
                12 => (12, "PM"),
                _ => (hh - 12, "PM"),
            };
            format!("{m}/{d}/{y}, {hour}:{mm:02}:{ss:02} {meridiem}")
        }
        None => String::new(),
    }
}

/// Grouped thousands (`Number#toLocaleString()` in en-US) for an integer.
fn grouped(value: i64) -> String {
    let digits = value.unsigned_abs().to_string();
    let mut out = String::new();
    for (index, ch) in digits.chars().enumerate() {
        if index > 0 && (digits.len() - index).is_multiple_of(3) {
            out.push(',');
        }
        out.push(ch);
    }
    if value < 0 {
        format!("-{out}")
    } else {
        out
    }
}

/// formatUsd (admin-format-utils): grouped USD with two decimals, and
/// "$<0.01" for a positive amount under a cent.
fn format_usd(value: f64) -> String {
    if value > 0.0 && value < 0.01 {
        return "$<0.01".to_string();
    }
    let rounded = (value * 100.0).round() / 100.0;
    let whole = rounded.abs().trunc() as i64;
    let cents = ((rounded.abs() - rounded.abs().trunc()) * 100.0).round() as i64;
    let sign = if rounded < 0.0 { "-" } else { "" };
    format!("{sign}${}.{cents:02}", grouped(whole))
}

/// formatDate (admin-format-utils): "Dec 10, 2026" (en-US, UTC).
fn format_date(iso: &str) -> String {
    match iso8601_to_epoch_ms(iso) {
        Some(ms) => {
            let (y, m, d, ..) = utc_civil(ms);
            format!("{} {d}, {y}", MONTHS_SHORT[(m - 1) as usize])
        }
        None => String::new(),
    }
}

/// date-fns formatDistanceToNow(date, { addSuffix: true }) — the
/// distance words with React's own thresholds ("about 6 hours ago").
fn distance_to_now(iso: &str, now_ms: f64) -> String {
    let Some(then) = iso8601_to_epoch_ms(iso) else {
        return String::new();
    };
    let past = now_ms >= then;
    let seconds = ((now_ms - then).abs() / 1000.0).round();
    let minutes = (seconds / 60.0).round();
    let words = if minutes < 1.0 {
        "less than a minute".to_string()
    } else if minutes < 2.0 {
        "1 minute".to_string()
    } else if minutes < 45.0 {
        format!("{} minutes", minutes as i64)
    } else if minutes < 90.0 {
        "about 1 hour".to_string()
    } else if minutes < 1440.0 {
        format!("about {} hours", (minutes / 60.0).round() as i64)
    } else if minutes < 2520.0 {
        "1 day".to_string()
    } else if minutes < 43_200.0 {
        format!("{} days", (minutes / 1440.0).round() as i64)
    } else if minutes < 86_400.0 {
        let months = (minutes / 43_200.0).round() as i64;
        format!("about {months} month{}", if months == 1 { "" } else { "s" })
    } else {
        let months = (minutes / 43_200.0).floor() as i64;
        if months < 12 {
            format!("{months} months")
        } else {
            let years = months / 12;
            let remainder = months % 12;
            let plural = |n: i64| if n == 1 { "" } else { "s" };
            if remainder < 3 {
                format!("about {years} year{}", plural(years))
            } else if remainder < 9 {
                format!("over {years} year{}", plural(years))
            } else {
                format!("almost {} years", years + 1)
            }
        }
    };
    if past {
        format!("{words} ago")
    } else {
        format!("in {words}")
    }
}

/// formatTokens (admin-format-utils): K/M/B with one decimal, grouped
/// below a thousand.
fn format_tokens(value: f64) -> String {
    if value >= 1_000_000_000.0 {
        format!("{:.1}B", value / 1_000_000_000.0)
    } else if value >= 1_000_000.0 {
        format!("{:.1}M", value / 1_000_000.0)
    } else if value >= 1_000.0 {
        format!("{:.1}K", value / 1_000.0)
    } else {
        grouped(value as i64)
    }
}

/// FormattedDate's default format in en-US (month short, day numeric,
/// 2-digit hour and minute): "Feb 3, 12:00 PM".
fn formatted_date_default(iso: &str) -> String {
    match iso8601_to_epoch_ms(iso) {
        Some(ms) => {
            let (_, m, d, hh, mm, _) = utc_civil(ms);
            let (hour, meridiem) = match hh {
                0 => (12, "AM"),
                1..=11 => (hh, "AM"),
                12 => (12, "PM"),
                _ => (hh - 12, "PM"),
            };
            format!(
                "{} {d}, {hour:02}:{mm:02} {meridiem}",
                MONTHS_SHORT[(m - 1) as usize]
            )
        }
        None => "Never".to_string(),
    }
}

/// Days since the epoch of a civil UTC date.
fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = y.div_euclid(400);
    let yoe = y - era * 400;
    let mp = (m + 9) % 12;
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + doe - 719_468
}

/// The epoch day of an ISO date or date-time ("2026-12-10" or a full
/// stamp — the UTC day it falls on).
fn epoch_day(text: &str) -> Option<i64> {
    if text.len() == 10 {
        let mut parts = text.split('-');
        let y = parts.next()?.parse().ok()?;
        let m = parts.next()?.parse().ok()?;
        let d = parts.next()?.parse().ok()?;
        return Some(days_from_civil(y, m, d));
    }
    iso8601_to_epoch_ms(text).map(|ms| (ms / 86_400_000.0).floor() as i64)
}

/// "Nov 14" (the chart ticks' and FormattedDateRange's same-year form).
fn month_day(day: i64) -> String {
    let (_, m, d, ..) = utc_civil(day as f64 * 86_400_000.0);
    format!("{} {d}", MONTHS_SHORT[(m - 1) as usize])
}

/// FormattedDateRange: "Nov 14 – Dec 14" in one year, else both ends
/// carry their years.
fn formatted_date_range(from_day: i64, to_day: i64) -> String {
    let (fy, ..) = utc_civil(from_day as f64 * 86_400_000.0);
    let (ty, ..) = utc_civil(to_day as f64 * 86_400_000.0);
    if fy == ty {
        format!("{} – {}", month_day(from_day), month_day(to_day))
    } else {
        format!(
            "{}, {fy} – {}, {ty}",
            month_day(from_day),
            month_day(to_day)
        )
    }
}

/// formatSpendDollars: `$${(cents / 100).toFixed(2)}` (no grouping).
fn spend_dollars(cents: f64) -> String {
    format!("${:.2}", cents / 100.0)
}

// ── the members page (members-page-server.tsx) ──────────────────────────────

/// SPEND_PERIOD_WORDS: (window, current, adjective) for a cadence.
fn spend_period_words(period: Option<&str>) -> Option<(&'static str, &'static str, &'static str)> {
    match period? {
        "DAILY" => Some(("day", "today", "Daily")),
        "WEEKLY" => Some(("week", "this week", "Weekly")),
        "MONTHLY" => Some(("month", "this month", "Monthly")),
        _ => None,
    }
}

#[derive(Clone, Debug)]
struct MemberUser {
    id: String,
    kind: String,
    email: String,
    name: Option<String>,
    role_slug: Option<String>,
    disabled: bool,
    seat: String,
    directory_managed: bool,
    created_at: String,
    last_active_at: Option<String>,
}

#[derive(Clone, Debug)]
struct MemberInvite {
    membership_id: Option<String>,
    email: String,
    name: Option<String>,
    role_slug: Option<String>,
    status: String,
    invited_at: String,
}

#[derive(Clone, Debug)]
enum MembersList {
    Members(Vec<MemberUser>),
    Invites(Vec<MemberInvite>),
}

#[derive(Clone, Debug)]
struct MemberSpend {
    id: String,
    current_spend_cents: f64,
    custom_limit_cents: Option<f64>,
    effective_limit_cents: Option<f64>,
}

#[derive(Clone, Debug)]
struct MembersPage {
    used_seats: f64,
    seat_limit: f64,
    unlimited_seats: bool,
    seats_over_limit: bool,
    seat_spend_enabled: bool,
    seat_default_limit_cents: Option<f64>,
    seat_default_period: Option<String>,
    seat_control: String,
    tab: String,
    role: String,
    q: String,
    spend: String,
    page: i64,
    list: MembersList,
    total: i64,
    memberships_synced: bool,
    spend_enabled: bool,
    project_budgets_enabled: bool,
    default_limit_cents: Option<f64>,
    default_period: Option<String>,
    spend_users: Vec<MemberSpend>,
}

fn str_field(value: &Value, key: &str) -> Option<String> {
    value.get(key).and_then(Value::as_str).map(str::to_string)
}

fn num_field(value: &Value, key: &str) -> Option<f64> {
    value.get(key).and_then(Value::as_f64)
}

fn bool_field(value: &Value, key: &str) -> bool {
    value.get(key).and_then(Value::as_bool).unwrap_or(false)
}

fn parse_object(json: &str, what: &str) -> Result<Map<String, Value>, String> {
    let value: Value =
        serde_json::from_str(json).map_err(|err| format!("invalid {what} envelope: {err}"))?;
    match value {
        Value::Object(map) => Ok(map),
        _ => Err(format!("{what} page data is not an object")),
    }
}

/// Parse the members page's scan: the SeatsPanel's props (`seats`), the
/// card's query/list/flags, and the spend-limits config. The seats block
/// and a well-formed list (a known kind with its row array) are required;
/// a row missing its identity skips.
fn parse_members_page(json: &str) -> Result<MembersPage, String> {
    let object = parse_object(json, "members")?;
    let seats = object
        .get("seats")
        .filter(|seats| seats.is_object())
        .ok_or_else(|| "members page data carries no seats panel".to_string())?;
    let used_seats = num_field(seats, "usedSeats")
        .ok_or_else(|| "the seats panel carries no usedSeats".to_string())?;
    let list = object
        .get("list")
        .filter(|list| list.is_object())
        .ok_or_else(|| "members page data carries no list".to_string())?;
    let kind = list.get("kind").and_then(Value::as_str).unwrap_or("");
    let parsed_list = match kind {
        "members" => {
            let rows = list
                .get("users")
                .and_then(Value::as_array)
                .ok_or_else(|| "the members list carries no users array".to_string())?;
            MembersList::Members(
                rows.iter()
                    .filter_map(|row| {
                        let id = str_field(row, "id")?;
                        let email = str_field(row, "email")?;
                        Some(MemberUser {
                            id,
                            kind: str_field(row, "kind").unwrap_or_else(|| "member".to_string()),
                            email,
                            name: str_field(row, "name").filter(|name| !name.is_empty()),
                            role_slug: str_field(row, "roleSlug"),
                            disabled: bool_field(row, "disabled"),
                            seat: str_field(row, "seat").unwrap_or_else(|| "seated".to_string()),
                            directory_managed: bool_field(row, "directoryManaged"),
                            created_at: str_field(row, "createdAt").unwrap_or_default(),
                            last_active_at: str_field(row, "lastActiveAt"),
                        })
                    })
                    .collect(),
            )
        }
        "invites" => {
            let rows = list
                .get("invites")
                .and_then(Value::as_array)
                .ok_or_else(|| "the invites list carries no invites array".to_string())?;
            MembersList::Invites(
                rows.iter()
                    .filter_map(|row| {
                        let email = str_field(row, "email")?;
                        Some(MemberInvite {
                            membership_id: str_field(row, "membershipId"),
                            email,
                            name: str_field(row, "name").filter(|name| !name.is_empty()),
                            role_slug: str_field(row, "roleSlug"),
                            status: str_field(row, "status")
                                .unwrap_or_else(|| "pending".to_string()),
                            invited_at: str_field(row, "invitedAt").unwrap_or_default(),
                        })
                    })
                    .collect(),
            )
        }
        other => return Err(format!("unknown members list kind '{other}'")),
    };
    let query = object.get("query").cloned().unwrap_or(Value::Null);
    let config = object
        .get("spendLimitsConfig")
        .cloned()
        .unwrap_or(Value::Null);
    let rows_len = match &parsed_list {
        MembersList::Members(rows) => rows.len(),
        MembersList::Invites(rows) => rows.len(),
    };
    Ok(MembersPage {
        used_seats,
        seat_limit: num_field(seats, "seatLimit").unwrap_or(0.0),
        unlimited_seats: bool_field(seats, "unlimitedSeats"),
        seats_over_limit: bool_field(seats, "isOverLimit"),
        seat_spend_enabled: bool_field(seats, "spendLimitsEnabled"),
        seat_default_limit_cents: num_field(seats, "defaultLimitCents"),
        seat_default_period: str_field(seats, "defaultPeriod"),
        seat_control: seats
            .get("seatControl")
            .and_then(|control| control.get("kind"))
            .and_then(Value::as_str)
            .unwrap_or("none")
            .to_string(),
        tab: str_field(&query, "tab").unwrap_or_else(|| "all".to_string()),
        role: str_field(&query, "role").unwrap_or_else(|| "all".to_string()),
        q: str_field(&query, "q").unwrap_or_default(),
        spend: str_field(&query, "spend").unwrap_or_else(|| "all".to_string()),
        page: query
            .get("page")
            .and_then(Value::as_i64)
            .filter(|page| *page >= 1)
            .unwrap_or(1),
        list: parsed_list,
        total: list
            .get("total")
            .and_then(Value::as_i64)
            .unwrap_or(rows_len as i64),
        memberships_synced: object
            .get("membershipsSynced")
            .and_then(Value::as_bool)
            .unwrap_or(true),
        spend_enabled: bool_field(&config, "enabled"),
        project_budgets_enabled: bool_field(&config, "projectBudgetsEnabled"),
        default_limit_cents: num_field(&config, "defaultLimitCents"),
        default_period: str_field(&config, "defaultPeriod"),
        spend_users: config
            .get("users")
            .and_then(Value::as_array)
            .map(|users| {
                users
                    .iter()
                    .filter_map(|user| {
                        Some(MemberSpend {
                            id: str_field(user, "id")?,
                            current_spend_cents: num_field(user, "currentSpendCents")
                                .unwrap_or(0.0),
                            custom_limit_cents: num_field(user, "customLimitCents"),
                            effective_limit_cents: num_field(user, "effectiveLimitCents"),
                        })
                    })
                    .collect()
            })
            .unwrap_or_default(),
    })
}

/// memberStatus: the row's one status label and badge variant.
fn member_status(seat: &str, kind: &str) -> (&'static str, BadgeVariant) {
    match seat {
        "disabled" => ("Disabled", BadgeVariant::Secondary),
        "waiting" => ("Waiting for seat", BadgeVariant::WarningOutline),
        "pending" => ("Awaiting sign-in", BadgeVariant::Outline),
        _ => match kind {
            "not-in-org" => ("Not in org", BadgeVariant::Secondary),
            "syncing" => ("Syncing", BadgeVariant::Outline),
            _ => ("Active", BadgeVariant::Default),
        },
    }
}

/// getRoleLabel.
fn role_label(role: Option<&str>) -> &'static str {
    match role {
        Some("admin") => "Admin",
        Some("member") => "Member",
        _ => "-",
    }
}

/// memberSpendStatus (NEAR_LIMIT_SHARE = 0.8).
fn member_spend_status(current: f64, effective: Option<f64>) -> &'static str {
    match effective {
        None => "uncapped",
        Some(limit) if current >= limit => "reached",
        Some(limit) if current >= limit * 0.8 => "near",
        Some(_) => "within",
    }
}

// ── shared paint primitives (the drive-next ui kit's admin shapes) ──────────

/// React's Badge variants as the admin pages use them.
#[derive(Clone, Copy, Debug, PartialEq)]
enum BadgeVariant {
    Default,
    Secondary,
    Outline,
    WarningOutline,
    Warning,
    Error,
    Success,
}

const ADMIN_COLOR_ERROR_FILL: Rgba = Rgba(254, 226, 226, 255);
const ADMIN_COLOR_SUCCESS_FILL: Rgba = Rgba(220, 240, 226, 255);
const ADMIN_COLOR_SUCCESS: Rgba = Rgba(22, 120, 72, 255);
const ADMIN_COLOR_WARNING_FILL: Rgba = Rgba(254, 243, 199, 255);

/// One table column: the header label, its x and width, and whether its
/// cells right-align (React's `text-right`).
#[derive(Clone, Debug)]
struct AdminColumn {
    label: String,
    x: f64,
    w: f64,
    right: bool,
}

/// Lay out a table's columns across `width` from `x`: fixed widths keep
/// their size, the flexible (None) columns share the remainder.
fn admin_columns(x: f64, width: f64, specs: &[(&str, Option<f64>, bool)]) -> Vec<AdminColumn> {
    let fixed: f64 = specs.iter().filter_map(|(_, w, _)| *w).sum();
    let flex = specs.iter().filter(|(_, w, _)| w.is_none()).count().max(1) as f64;
    let share = ((width - fixed) / flex).max(0.0);
    let mut cursor = x;
    specs
        .iter()
        .map(|(label, w, right)| {
            let col_w = w.unwrap_or(share);
            let column = AdminColumn {
                label: label.to_string(),
                x: cursor,
                w: col_w,
                right: *right,
            };
            cursor += col_w;
            column
        })
        .collect()
}

/// The admin pages paint inside the frame; rows past its bottom edge are
/// clipped by the frame (the page band has no scroll), so they emit nothing.
const ADMIN_FRAME_BOTTOM: f64 = 1080.0;

fn z_admin(offset: i64) -> i64 {
    Z_OVERLAY + SEARCH_Z_BASE + offset
}

/// The vertical offset centering a `size` text line in a `height` band.
fn center_text(height: f64, size: f64) -> f64 {
    ((height - size * 1.45) / 2.0).max(0.0)
}

impl AppInteractions {
    /// Whether a block at page y (pre-scroll) shows in the frame — rows
    /// scrolled past either edge emit nothing.
    fn admin_row_visible(&self, y: f64, h: f64) -> bool {
        let scroll = self.admin_pages.scroll;
        y - scroll < ADMIN_FRAME_BOTTOM && y + h - scroll > 0.0
    }

    /// The wheel's scroll over a scanned admin page: clamped at the top
    /// and at the body's bottom (the last paint's); true when it moved.
    pub(super) fn scroll_admin_core(&mut self, dy: f64) -> bool {
        if !self.admin_screen {
            return false;
        }
        if self.admin_pages.painted_generation != self.admin_pages.generation {
            // The page changed since its last paint: measure it afresh.
            let _ = self.admin_overlay_nodes();
        }
        let max = self.admin_scroll_max();
        let next = (self.admin_pages.scroll + dy).clamp(0.0, max);
        let changed = (next - self.admin_pages.scroll).abs() > f64::EPSILON;
        if changed {
            self.admin_pages.scroll = next;
        }
        changed
    }

    fn admin_scroll_max(&self) -> f64 {
        if self.admin_pages.content_bottom <= 0.0 {
            return 0.0;
        }
        (self.admin_pages.content_bottom + ADMIN_PAGE_BOTTOM_PAD - ADMIN_FRAME_BOTTOM).max(0.0)
    }

    /// The page body under the document scroll: the scroll re-clamps to
    /// the freshly painted bottom (a smaller landing shortens the page)
    /// and every body node rides it; the rail stays put.
    pub(super) fn admin_scrolled_body(&mut self, mut body: Vec<SceneNode>) -> Vec<SceneNode> {
        let max = self.admin_scroll_max();
        if self.admin_pages.scroll > max {
            self.admin_pages.scroll = max;
        }
        let scroll = self.admin_pages.scroll;
        if scroll > 0.0 {
            for node in &mut body {
                shift_node(node, 0.0, -scroll);
            }
        }
        body
    }

    /// React's Badge: the rounded pill with its variant's fill/stroke/ink.
    /// Returns the painted width.
    fn admin_badge(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        label: &str,
        x: f64,
        y: f64,
        variant: BadgeVariant,
        z: i64,
    ) -> f64 {
        let w = self.measure_width_at(label, 12.0) + 16.0;
        let (fill, stroke, ink) = match variant {
            BadgeVariant::Default => (COLOR_PRIMARY, Rgba::TRANSPARENT, COLOR_WHITE),
            BadgeVariant::Secondary => (COLOR_TRACK, Rgba::TRANSPARENT, COLOR_TEXT),
            BadgeVariant::Outline => (Rgba::TRANSPARENT, COLOR_BORDER, COLOR_TEXT),
            BadgeVariant::WarningOutline => (Rgba::TRANSPARENT, COLOR_WARNING, COLOR_WARNING),
            BadgeVariant::Warning => (ADMIN_COLOR_WARNING_FILL, Rgba::TRANSPARENT, COLOR_WARNING),
            BadgeVariant::Error => (ADMIN_COLOR_ERROR_FILL, Rgba::TRANSPARENT, COLOR_DESTRUCTIVE),
            BadgeVariant::Success => (
                ADMIN_COLOR_SUCCESS_FILL,
                Rgba::TRANSPARENT,
                ADMIN_COLOR_SUCCESS,
            ),
        };
        let stroke_width = if stroke == Rgba::TRANSPARENT {
            0.0
        } else {
            1.0
        };
        nodes.push(rounded(x, y, w, 22.0, 6.0, fill, stroke, stroke_width, z));
        nodes.push(text_node(label, x + 8.0, y + 3.0, 12.0, ink, z + 1, None));
        w
    }

    /// React's Button at size sm (h-8): outline / primary / ghost. Returns
    /// the painted width.
    fn admin_button(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        label: &str,
        x: f64,
        y: f64,
        primary: bool,
        z: i64,
    ) -> f64 {
        let w = self.measure_width_at(label, 13.0) + 24.0;
        if primary {
            nodes.push(rounded(
                x,
                y,
                w,
                32.0,
                6.0,
                COLOR_PRIMARY,
                Rgba::TRANSPARENT,
                0.0,
                z,
            ));
        } else {
            nodes.push(rounded(
                x,
                y,
                w,
                32.0,
                6.0,
                COLOR_WHITE,
                COLOR_BORDER,
                1.0,
                z,
            ));
        }
        nodes.push(text_node(
            label,
            x + 12.0,
            y + center_text(32.0, 13.0),
            13.0,
            if primary { COLOR_WHITE } else { COLOR_TEXT },
            z + 1,
            None,
        ));
        w
    }

    /// The width a button would paint at (right-aligned toolbars lay out
    /// from the edge).
    fn admin_button_width(&mut self, label: &str) -> f64 {
        self.measure_width_at(label, 13.0) + 24.0
    }

    /// React's Select trigger (h-9, bordered): the value label + the caret.
    fn admin_select(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        label: &str,
        x: f64,
        y: f64,
        w: f64,
        z: i64,
    ) {
        nodes.push(rounded(
            x,
            y,
            w,
            36.0,
            6.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z,
        ));
        nodes.push(text_node(
            label,
            x + 12.0,
            y + center_text(36.0, 13.0),
            13.0,
            COLOR_TEXT,
            z + 1,
            Some((w - 36.0).max(0.0)),
        ));
        nodes.push(text_node(
            "v",
            x + w - 20.0,
            y + 10.0,
            11.0,
            COLOR_MUTED,
            z + 1,
            None,
        ));
    }

    /// The width a select trigger sizes to around its value.
    fn admin_select_width(&mut self, label: &str) -> f64 {
        self.measure_width_at(label, 13.0) + 44.0
    }

    /// React's search Input (h-9, the magnifier at the left, the muted
    /// placeholder).
    fn admin_search(nodes: &mut Vec<SceneNode>, placeholder: &str, x: f64, y: f64, w: f64, z: i64) {
        nodes.push(rounded(
            x,
            y,
            w,
            36.0,
            6.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z,
        ));
        nodes.push(SceneNode::Circle {
            cx: x + 16.0,
            cy: y + 17.0,
            radius: 5.0,
            fill_rgba: Rgba::TRANSPARENT,
            stroke_rgba: COLOR_MUTED,
            stroke_width: 1.5,
            stroke_align: StrokeAlign::Inside,
            z_index: z + 1,
        });
        nodes.push(text_node(
            placeholder,
            x + 36.0,
            y + center_text(36.0, 13.0),
            13.0,
            COLOR_MUTED,
            z + 1,
            Some((w - 44.0).max(0.0)),
        ));
    }

    /// React's TabsList: the muted rail with each trigger, the active one
    /// on the white surface. Returns the rail width.
    fn admin_tabs(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        tabs: &[&str],
        active: Option<usize>,
        x: f64,
        y: f64,
        z: i64,
    ) -> f64 {
        let plain: Vec<(&str, bool)> = tabs.iter().map(|tab| (*tab, false)).collect();
        self.admin_tabs_with_icons(nodes, &plain, active, x, y, z)
    }

    /// The TabsList with per-trigger leading icons (the icon slot rides
    /// ahead of the label, React's h-4 w-4 icon + gap).
    fn admin_tabs_with_icons(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        tabs: &[(&str, bool)],
        active: Option<usize>,
        x: f64,
        y: f64,
        z: i64,
    ) -> f64 {
        let widths: Vec<f64> = tabs
            .iter()
            .map(|(tab, icon)| {
                self.measure_width_at(tab, 13.0) + 20.0 + if *icon { 20.0 } else { 0.0 }
            })
            .collect();
        let rail_w = widths.iter().sum::<f64>() + 6.0;
        nodes.push(rounded(
            x,
            y,
            rail_w,
            36.0,
            8.0,
            COLOR_TRACK,
            Rgba::TRANSPARENT,
            0.0,
            z,
        ));
        let mut cursor = x + 3.0;
        for (index, ((tab, icon), w)) in tabs.iter().zip(widths.iter()).enumerate() {
            let is_active = active == Some(index);
            if is_active {
                nodes.push(rounded(
                    cursor,
                    y + 3.0,
                    *w,
                    30.0,
                    6.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    z + 1,
                ));
            }
            let label_x = if *icon {
                Self::admin_icon_slot(nodes, cursor + 18.0, y + 18.0, 6.0, z + 2);
                cursor + 30.0
            } else {
                cursor + 10.0
            };
            nodes.push(text_node(
                tab,
                label_x,
                y + 3.0 + center_text(30.0, 13.0),
                13.0,
                if is_active { COLOR_TEXT } else { COLOR_MUTED },
                z + 2,
                None,
            ));
            cursor += w;
        }
        rail_w
    }

    /// React's UserAvatar: the initial on the soft circle.
    fn admin_avatar(
        nodes: &mut Vec<SceneNode>,
        cx: f64,
        cy: f64,
        radius: f64,
        name: Option<&str>,
        email: &str,
        z: i64,
    ) {
        nodes.push(SceneNode::Circle {
            cx,
            cy,
            radius,
            fill_rgba: COLOR_BUBBLE_USER,
            stroke_rgba: Rgba::TRANSPARENT,
            stroke_width: 0.0,
            stroke_align: StrokeAlign::Inside,
            z_index: z,
        });
        let initial = avatar_initial(name.unwrap_or(""), email).to_string();
        let size = (radius * 0.85).round();
        nodes.push(text_node(
            &initial,
            cx - size * 0.32,
            cy - size * 0.72,
            size,
            COLOR_PRIMARY,
            z + 1,
            None,
        ));
    }

    /// React's Progress: the track and the filled share.
    fn admin_progress(
        nodes: &mut Vec<SceneNode>,
        x: f64,
        y: f64,
        w: f64,
        h: f64,
        percent: f64,
        z: i64,
    ) {
        nodes.push(rounded(
            x,
            y,
            w,
            h,
            h / 2.0,
            COLOR_TRACK,
            Rgba::TRANSPARENT,
            0.0,
            z,
        ));
        let fill = w * (percent / 100.0).clamp(0.0, 1.0);
        if fill > 0.0 {
            nodes.push(rounded(
                x,
                y,
                fill,
                h,
                h / 2.0,
                COLOR_PRIMARY,
                Rgba::TRANSPARENT,
                0.0,
                z + 1,
            ));
        }
    }

    /// The row actions' kebab (React's DotsThreeVertical ghost button).
    fn admin_kebab(nodes: &mut Vec<SceneNode>, cx: f64, cy: f64, z: i64) {
        for offset in [-5.0, 0.0, 5.0] {
            nodes.push(SceneNode::Circle {
                cx,
                cy: cy + offset,
                radius: 1.5,
                fill_rgba: COLOR_TEXT,
                stroke_rgba: Rgba::TRANSPARENT,
                stroke_width: 0.0,
                stroke_align: StrokeAlign::Inside,
                z_index: z,
            });
        }
    }

    /// A table's header row (React's `header="plain"` TableHeader: the muted
    /// labels over the row border).
    fn admin_table_header(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        columns: &[AdminColumn],
        y: f64,
        z: i64,
    ) {
        for column in columns {
            if column.label.is_empty() {
                continue;
            }
            let x = if column.right {
                column.x + column.w - 8.0 - self.measure_width_at(&column.label, 13.0)
            } else {
                column.x + 8.0
            };
            nodes.push(text_node(
                &column.label,
                x,
                y + center_text(40.0, 13.0),
                13.0,
                COLOR_MUTED,
                z,
                Some((column.w - 16.0).max(0.0)),
            ));
        }
        if let (Some(first), Some(last)) = (columns.first(), columns.last()) {
            nodes.push(SceneNode::Rect {
                x: first.x,
                y: y + 40.0,
                width: last.x + last.w - first.x,
                height: 1.0,
                color_rgba: COLOR_BORDER,
                z_index: z,
            });
        }
    }

    /// One cell's text, honoring the column's alignment.
    #[allow(clippy::too_many_arguments)]
    fn admin_cell(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        column: &AdminColumn,
        text: &str,
        y: f64,
        size: f64,
        color: Rgba,
        z: i64,
    ) {
        let x = if column.right {
            column.x + column.w - 8.0 - self.measure_width_at(text, size)
        } else {
            column.x + 8.0
        };
        nodes.push(text_node(
            text,
            x,
            y,
            size,
            color,
            z,
            Some((column.w - 16.0).max(0.0)),
        ));
    }

    /// A row's bottom border across the table.
    fn admin_row_rule(nodes: &mut Vec<SceneNode>, columns: &[AdminColumn], y: f64, z: i64) {
        if let (Some(first), Some(last)) = (columns.first(), columns.last()) {
            nodes.push(SceneNode::Rect {
                x: first.x,
                y,
                width: last.x + last.w - first.x,
                height: 1.0,
                color_rgba: COLOR_BORDER,
                z_index: z,
            });
        }
    }

    /// The colSpan empty row (React's centered muted cell, py-8).
    fn admin_empty_row(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        text: &str,
        x: f64,
        w: f64,
        y: f64,
        z: i64,
    ) {
        let tw = self.measure_width_at(text, 14.0);
        nodes.push(text_node(
            text,
            x + (w - tw) / 2.0,
            y + 32.0,
            14.0,
            COLOR_MUTED,
            z,
            None,
        ));
    }

    /// AdminTablePagination: the border-t footer's "Showing a–b of n" and,
    /// past one page, the page buttons. Returns the footer's bottom.
    #[allow(clippy::too_many_arguments)]
    fn admin_pagination(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        x: f64,
        right: f64,
        y: f64,
        page: i64,
        page_size: i64,
        total: i64,
        z: i64,
    ) -> f64 {
        let total_pages = ((total + page_size - 1) / page_size).max(1);
        let start = if total == 0 {
            0
        } else {
            (page - 1) * page_size + 1
        };
        let end = (page * page_size).min(total);
        nodes.push(SceneNode::Rect {
            x,
            y: y + 16.0,
            width: right - x,
            height: 1.0,
            color_rgba: COLOR_BORDER,
            z_index: z,
        });
        let text_y = y + 33.0;
        nodes.push(text_node(
            &format!(
                "Showing {}–{} of {}",
                grouped(start),
                grouped(end),
                grouped(total)
            ),
            x,
            text_y + 6.0,
            14.0,
            COLOR_MUTED,
            z,
            None,
        ));
        if total_pages > 1 {
            let mut pages: Vec<i64> = vec![1, page - 1, page, page + 1, total_pages]
                .into_iter()
                .filter(|p| *p >= 1 && *p <= total_pages)
                .collect();
            pages.sort_unstable();
            pages.dedup();
            let mut items: Vec<String> = vec!["<".to_string()];
            let mut previous: Option<i64> = None;
            for p in pages {
                if let Some(prev) = previous {
                    if p - prev > 1 {
                        items.push("…".to_string());
                    }
                }
                items.push(grouped(p));
                previous = Some(p);
            }
            items.push(">".to_string());
            let mut cursor = right;
            for item in items.iter().rev() {
                let w = (self.measure_width_at(item, 13.0) + 16.0).max(32.0);
                cursor -= w;
                if *item == grouped(page) {
                    nodes.push(rounded(
                        cursor,
                        text_y,
                        w,
                        32.0,
                        6.0,
                        COLOR_WHITE,
                        COLOR_BORDER,
                        1.0,
                        z,
                    ));
                }
                nodes.push(text_node(
                    item,
                    cursor + (w - self.measure_width_at(item, 13.0)) / 2.0,
                    text_y + center_text(32.0, 13.0),
                    13.0,
                    if item == "…" {
                        COLOR_MUTED
                    } else {
                        COLOR_TEXT
                    },
                    z + 1,
                    None,
                ));
                cursor -= 4.0;
            }
        }
        text_y + 32.0
    }

    /// The label/value stat group (the seats band's and the workflows
    /// band's: text-xs muted label over the text-2xl semibold value).
    /// Returns the group's width.
    #[allow(clippy::too_many_arguments)]
    fn admin_stat_group(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        label: &str,
        value: &str,
        x: f64,
        y: f64,
        dot: Option<Rgba>,
        z: i64,
    ) -> f64 {
        let mut label_x = x;
        if let Some(color) = dot {
            nodes.push(SceneNode::Circle {
                cx: x + 3.0,
                cy: y + 9.0,
                radius: 3.0,
                fill_rgba: color,
                stroke_rgba: Rgba::TRANSPARENT,
                stroke_width: 0.0,
                stroke_align: StrokeAlign::Inside,
                z_index: z,
            });
            label_x += 12.0;
        }
        nodes.push(text_node(label, label_x, y, 12.0, COLOR_MUTED, z, None));
        nodes.push(text_node_weighted(
            value,
            x,
            y + 18.0,
            24.0,
            COLOR_TEXT,
            z,
            None,
            600,
        ));
        let label_w = label_x - x + self.measure_width_at(label, 12.0);
        label_w.max(self.measure_width_at(value, 24.0))
    }

    /// An icon slot: the outlined-circle interim the admin chrome's icon
    /// lane uses (scene v0 has no path nodes).
    fn admin_icon_slot(nodes: &mut Vec<SceneNode>, cx: f64, cy: f64, radius: f64, z: i64) {
        nodes.push(SceneNode::Circle {
            cx,
            cy,
            radius,
            fill_rgba: Rgba::TRANSPARENT,
            stroke_rgba: COLOR_MUTED,
            stroke_width: 1.5,
            stroke_align: StrokeAlign::Inside,
            z_index: z,
        });
    }

    /// The vertical divider between stat groups (React's h-10 w-px).
    fn admin_vrule(nodes: &mut Vec<SceneNode>, x: f64, y: f64, z: i64) {
        nodes.push(SceneNode::Rect {
            x,
            y,
            width: 1.0,
            height: 40.0,
            color_rgba: COLOR_BORDER,
            z_index: z,
        });
    }
}

// ── the members page's paint ────────────────────────────────────────────────

impl AppInteractions {
    /// Admin data lanes: the portable core behind `apply_admin_members_data`.
    /// A fresh scan replaces the page's truth; a malformed one adopts
    /// nothing. Returns the listed row count.
    pub(super) fn apply_admin_members_data_core(&mut self, page_json: &str) -> Result<u32, String> {
        let parsed = parse_members_page(page_json)?;
        let count = match &parsed.list {
            MembersList::Members(rows) => rows.len(),
            MembersList::Invites(rows) => rows.len(),
        } as u32;
        self.admin_pages.members = Some(parsed);
        self.admin_pages.generation += 1;
        Ok(count)
    }

    /// The members page's body: the scanned page when its lane landed, else
    /// React's MembersPageSkeleton.
    pub(super) fn admin_members_body(&mut self) -> Vec<SceneNode> {
        let Some(page) = self.admin_pages.members.clone() else {
            return Self::admin_titled_page_body(
                "Members",
                None,
                Self::admin_members_skeleton_body(),
            );
        };
        let mut nodes: Vec<SceneNode> = Vec::new();
        Self::admin_page_title(&mut nodes, "Members", None, z_admin(2));
        let band_bottom = self.admin_seats_panel(&mut nodes, &page);
        self.admin_members_card(&mut nodes, &page, band_bottom + 24.0);
        nodes
    }

    /// The SeatsPanel band: Used Seats, Seat Limit (+ the limit badge), the
    /// Spend limits switch with its saved default, and the seat control.
    /// Returns the band's bottom.
    fn admin_seats_panel(&mut self, nodes: &mut Vec<SceneNode>, page: &MembersPage) -> f64 {
        let (bx, by, bw, bh) = (
            ADMIN_CONTENT_X,
            ADMIN_CARDS_TOP,
            ADMIN_CONTENT_RIGHT - ADMIN_CONTENT_X,
            74.0,
        );
        nodes.push(rounded(
            bx,
            by,
            bw,
            bh,
            12.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        let row_y = by + 12.0;
        let mut x = bx + 16.0;
        let used = grouped(page.used_seats as i64);
        x += self.admin_stat_group(
            nodes,
            "Used Seats",
            &used,
            x,
            row_y,
            Some(COLOR_PRIMARY),
            z_admin(3),
        );
        x += 24.0;
        Self::admin_vrule(nodes, x, by + 17.0, z_admin(3));
        x += 25.0;
        let limit = if page.unlimited_seats {
            "Unlimited".to_string()
        } else {
            grouped(page.seat_limit as i64)
        };
        x += self.admin_stat_group(
            nodes,
            "Seat Limit",
            &limit,
            x,
            row_y,
            Some(COLOR_MUTED),
            z_admin(3),
        );
        x += 24.0;
        if !page.unlimited_seats {
            let overage = (page.used_seats - page.seat_limit).max(0.0) as i64;
            let (label, variant) = if page.seats_over_limit {
                (format!("Over limit by {overage}"), BadgeVariant::Error)
            } else {
                ("Within limit".to_string(), BadgeVariant::Success)
            };
            x += self.admin_badge(nodes, &label, x, by + 26.0, variant, z_admin(3));
            x += 24.0;
        }
        Self::admin_vrule(nodes, x, by + 17.0, z_admin(3));
        x += 25.0;
        nodes.push(text_node(
            "Spend limits",
            x,
            row_y,
            12.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        // The switch (on: the primary track with the knob right).
        let switch_y = row_y + 24.0;
        let on = page.seat_spend_enabled;
        nodes.push(rounded(
            x,
            switch_y,
            32.0,
            18.0,
            9.0,
            if on { COLOR_PRIMARY } else { COLOR_TRACK },
            Rgba::TRANSPARENT,
            0.0,
            z_admin(3),
        ));
        nodes.push(SceneNode::Circle {
            cx: if on { x + 23.0 } else { x + 9.0 },
            cy: switch_y + 9.0,
            radius: 7.0,
            fill_rgba: COLOR_WHITE,
            stroke_rgba: Rgba::TRANSPARENT,
            stroke_width: 0.0,
            stroke_align: StrokeAlign::Inside,
            z_index: z_admin(4),
        });
        if let (true, Some(cents)) = (on, page.seat_default_limit_cents) {
            let mut dx = x + 40.0;
            nodes.push(text_node(
                "Default",
                dx,
                switch_y + 1.0,
                12.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
            dx += self.measure_width_at("Default", 12.0) + 6.0;
            let suffix = match spend_period_words(page.seat_default_period.as_deref()) {
                Some((window, _, _)) if page.seat_default_period.as_deref() != Some("DAILY") => {
                    format!("/user per {window}")
                }
                _ => "/user".to_string(),
            };
            let amount = format!("{}{suffix}", spend_dollars(cents));
            nodes.push(text_node_weighted(
                &amount,
                dx,
                switch_y,
                14.0,
                COLOR_TEXT,
                z_admin(3),
                None,
                500,
            ));
            dx += self.measure_width_at(&amount, 14.0) + 10.0;
            // The pencil's ghost button (the outlined-circle icon interim).
            Self::admin_icon_slot(nodes, dx + 6.0, switch_y + 9.0, 5.0, z_admin(3));
        }
        let control = match page.seat_control.as_str() {
            "contact_nomic" => Some("Manage Seats"),
            "business_plan" => Some("Change Seats"),
            _ => None,
        };
        if let Some(label) = control {
            let w = self.admin_button_width(label);
            self.admin_button(
                nodes,
                label,
                bx + bw - 16.0 - w,
                by + (bh - 32.0) / 2.0,
                false,
                z_admin(3),
            );
        }
        by + bh
    }

    /// The MembersManagementCard: the tabs + toolbar, the spend note, the
    /// table (members or invites), and the pagination footer.
    fn admin_members_card(&mut self, nodes: &mut Vec<SceneNode>, page: &MembersPage, top: f64) {
        let card_x = ADMIN_CONTENT_X;
        let card_w = ADMIN_CONTENT_RIGHT - ADMIN_CONTENT_X;
        let inner_x = card_x + 16.0;
        let inner_right = card_x + card_w - 16.0;
        let mut body: Vec<SceneNode> = Vec::new();
        let mut y = top + 16.0;
        if !page.memberships_synced {
            body.push(rounded(
                inner_x,
                y,
                inner_right - inner_x,
                52.0,
                8.0,
                Rgba::TRANSPARENT,
                COLOR_BORDER,
                1.0,
                z_admin(3),
            ));
            body.push(text_node(
                "Member roles are still syncing for your organization. Refresh in a few minutes to see them.",
                inner_x + 40.0,
                y + center_text(52.0, 14.0),
                14.0,
                COLOR_MUTED,
                z_admin(4),
                None,
            ));
            y += 52.0 + 16.0;
        }
        // The tabs rail.
        let tabs = ["Active", "Waiting", "Disabled", "Invited", "All"];
        let active = ["active", "waiting", "disabled", "invited", "all"]
            .iter()
            .position(|tab| *tab == page.tab);
        self.admin_tabs(&mut body, &tabs, active, inner_x, y, z_admin(3));
        // The toolbar, laid out from the right edge.
        let is_members = matches!(page.list, MembersList::Members(_));
        let mut cursor = inner_right;
        let invite_w = self.admin_button_width("Invite");
        cursor -= invite_w;
        self.admin_button(&mut body, "Invite", cursor, y + 2.0, true, z_admin(3));
        if is_members {
            let export_w = self.admin_button_width("Export CSV");
            cursor -= 8.0 + export_w;
            self.admin_button(&mut body, "Export CSV", cursor, y + 2.0, false, z_admin(3));
        }
        let spend_on = page.spend_enabled;
        if spend_on && is_members {
            let label = match page.spend.as_str() {
                "within" => "Within limit",
                "near" => "Near limit",
                "reached" => "Over limit",
                _ => "Any usage",
            };
            let w = self.admin_select_width(label);
            cursor -= 8.0 + w;
            self.admin_select(&mut body, label, cursor, y, w, z_admin(3));
        }
        let role = match page.role.as_str() {
            "admin" => "Admin",
            "member" => "Member",
            _ => "All",
        };
        let role_w = self.admin_select_width(role);
        cursor -= 8.0 + role_w;
        self.admin_select(&mut body, role, cursor, y, role_w, z_admin(3));
        cursor -= 8.0 + 320.0;
        Self::admin_search(
            &mut body,
            "Search by name or email",
            cursor,
            y,
            320.0,
            z_admin(3),
        );
        y += 36.0 + 16.0;
        // The spend note (the project-budgets copy and the cadence copy).
        let period = spend_period_words(page.default_period.as_deref());
        if spend_on && (page.project_budgets_enabled || period.is_some()) {
            let mut note = String::new();
            if page.project_budgets_enabled {
                note.push_str(
                    "Org budget usage includes non-project spend and project spend that falls back to the organization budget. Spend covered by project budgets is excluded. ",
                );
            }
            if let Some((window, _, _)) = period {
                note.push_str(&format!(
                    "Every cap refills at the start of each {window} (UTC); unused budget does not carry over."
                ));
            }
            body.push(text_node(
                note.trim_end(),
                inner_x,
                y,
                14.0,
                COLOR_MUTED,
                z_admin(3),
                Some(inner_right - inner_x),
            ));
            y += 20.0 + 12.0;
        }
        // The table's columns (React's lg:table-fixed: User w-72, the
        // actions w-11, the rest shared; the Disabled tab's selection
        // column leads).
        let selecting = is_members && page.tab == "disabled";
        let mut specs: Vec<(String, Option<f64>, bool)> = Vec::new();
        if selecting {
            specs.push((String::new(), Some(40.0), false));
        }
        specs.push(("User".to_string(), Some(288.0), false));
        for label in ["Status", "Role", "Joined", "Last active"] {
            specs.push((label.to_string(), None, false));
        }
        if spend_on {
            let usage = match period {
                Some((_, current, _)) => format!("Org usage {current}"),
                None => "Org budget usage".to_string(),
            };
            let cap = match period {
                Some((_, _, adjective)) => format!("{adjective} cap"),
                None => "Spend cap".to_string(),
            };
            specs.push((usage, None, false));
            specs.push((cap, None, false));
            specs.push(("Spend status".to_string(), None, false));
        }
        specs.push((String::new(), Some(44.0), false));
        let spec_refs: Vec<(&str, Option<f64>, bool)> =
            specs.iter().map(|(l, w, r)| (l.as_str(), *w, *r)).collect();
        let columns = admin_columns(inner_x, inner_right - inner_x, &spec_refs);
        let lead = usize::from(selecting);
        self.admin_table_header(&mut body, &columns, y, z_admin(3));
        if selecting {
            Self::admin_checkbox(&mut body, columns[0].x + 12.0, y + 12.0, z_admin(3));
        }
        y += 41.0;
        const ROW_H: f64 = 52.0;
        let row_count = match &page.list {
            MembersList::Members(rows) => rows.len(),
            MembersList::Invites(rows) => rows.len(),
        };
        if row_count == 0 {
            let filtered = !page.q.is_empty() || page.role != "all" || page.spend != "all";
            let copy = if !is_members {
                if filtered {
                    "No invited users match your current filters."
                } else {
                    "No pending invitations."
                }
            } else if filtered || page.tab != "all" {
                "No users match your current filters."
            } else {
                "No users found for this organization."
            };
            self.admin_empty_row(
                &mut body,
                copy,
                inner_x,
                inner_right - inner_x,
                y,
                z_admin(3),
            );
            y += 84.0;
        }
        match &page.list {
            MembersList::Members(rows) => {
                for user in rows {
                    if self.admin_row_visible(y, ROW_H) {
                        self.admin_member_row(&mut body, &columns, lead, page, user, y, ROW_H);
                    }
                    y += ROW_H;
                }
            }
            MembersList::Invites(rows) => {
                for invite in rows {
                    if self.admin_row_visible(y, ROW_H) {
                        self.admin_invite_row(&mut body, &columns, page, invite, y, ROW_H);
                    }
                    y += ROW_H;
                }
            }
        }
        let footer_bottom = self.admin_pagination(
            &mut body,
            inner_x,
            inner_right,
            y,
            page.page,
            50,
            page.total,
            z_admin(3),
        );
        let card_h = footer_bottom + 16.0 - top;
        nodes.push(rounded(
            card_x,
            top,
            card_w,
            card_h,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        nodes.extend(body);
        self.admin_pages.content_bottom = top + card_h;
    }

    /// The selection column's checkbox square.
    fn admin_checkbox(nodes: &mut Vec<SceneNode>, x: f64, y: f64, z: i64) {
        nodes.push(rounded(
            x,
            y,
            16.0,
            16.0,
            4.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z,
        ));
    }

    /// The User cell: the avatar, the name (or the email), and the email
    /// line under a name.
    fn admin_identity_cell(
        nodes: &mut Vec<SceneNode>,
        column: &AdminColumn,
        name: Option<&str>,
        email: &str,
        y: f64,
        row_h: f64,
    ) {
        Self::admin_avatar(
            nodes,
            column.x + 24.0,
            y + row_h / 2.0,
            16.0,
            name,
            email,
            z_admin(3),
        );
        let text_x = column.x + 52.0;
        let max_w = Some((column.w - 60.0).max(0.0));
        match name {
            Some(name) => {
                nodes.push(text_node_weighted(
                    name,
                    text_x,
                    y + 8.0,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                    max_w,
                    500,
                ));
                nodes.push(text_node(
                    email,
                    text_x,
                    y + 28.0,
                    12.0,
                    COLOR_MUTED,
                    z_admin(3),
                    max_w,
                ));
            }
            None => {
                nodes.push(text_node_weighted(
                    email,
                    text_x,
                    y + center_text(row_h, 14.0),
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                    max_w,
                    500,
                ));
            }
        }
    }

    /// One MemberRow (members-management-row.tsx).
    #[allow(clippy::too_many_arguments)]
    fn admin_member_row(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        columns: &[AdminColumn],
        lead: usize,
        page: &MembersPage,
        user: &MemberUser,
        y: f64,
        row_h: f64,
    ) {
        if lead == 1 && user.disabled && (user.kind == "member" || user.kind == "syncing") {
            Self::admin_checkbox(
                nodes,
                columns[0].x + 12.0,
                y + (row_h - 16.0) / 2.0,
                z_admin(3),
            );
        }
        Self::admin_identity_cell(
            nodes,
            &columns[lead],
            user.name.as_deref(),
            &user.email,
            y,
            row_h,
        );
        if user.directory_managed {
            // The directory marker beside the name (the icon slot).
            let name_w = self.measure_width_at(user.name.as_deref().unwrap_or(&user.email), 14.0);
            let name_y = if user.name.is_some() {
                y + 8.0
            } else {
                y + center_text(row_h, 14.0)
            };
            Self::admin_icon_slot(
                nodes,
                columns[lead].x + 52.0 + name_w + 12.0,
                name_y + 10.0,
                6.0,
                z_admin(3),
            );
        }
        let (status, variant) = member_status(&user.seat, &user.kind);
        self.admin_badge(
            nodes,
            status,
            columns[lead + 1].x + 8.0,
            y + (row_h - 22.0) / 2.0,
            variant,
            z_admin(3),
        );
        let role_col = columns[lead + 2].clone();
        let label = role_label(user.role_slug.as_deref());
        match user.kind.as_str() {
            "member" => {
                self.admin_select(
                    nodes,
                    label,
                    role_col.x + 8.0,
                    y + (row_h - 32.0) / 2.0,
                    role_col.w - 16.0,
                    z_admin(3),
                );
            }
            "directory" => {
                // The lock icon slot + the directory-owned role.
                Self::admin_icon_slot(nodes, role_col.x + 14.0, y + row_h / 2.0, 5.0, z_admin(3));
                nodes.push(text_node(
                    label,
                    role_col.x + 26.0,
                    y + center_text(row_h, 14.0),
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
            }
            "not-in-org" => {
                nodes.push(text_node(
                    "Not in org",
                    role_col.x + 8.0,
                    y + center_text(row_h, 14.0),
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
            }
            _ => {
                nodes.push(text_node(
                    "-",
                    role_col.x + 8.0,
                    y + center_text(row_h, 14.0),
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
            }
        }
        let text_y = y + center_text(row_h, 14.0);
        self.admin_cell(
            nodes,
            &columns[lead + 3],
            &locale_date(&user.created_at),
            text_y,
            14.0,
            COLOR_MUTED,
            z_admin(3),
        );
        let last_active = match &user.last_active_at {
            Some(at) => locale_date_time(at),
            None => "Never".to_string(),
        };
        self.admin_cell(
            nodes,
            &columns[lead + 4],
            &last_active,
            text_y,
            14.0,
            COLOR_MUTED,
            z_admin(3),
        );
        if page.spend_enabled {
            let spend = page
                .spend_users
                .iter()
                .find(|spend| spend.id == user.id)
                .cloned()
                .unwrap_or(MemberSpend {
                    id: user.id.clone(),
                    current_spend_cents: 0.0,
                    custom_limit_cents: None,
                    effective_limit_cents: page.default_limit_cents,
                });
            let status =
                member_spend_status(spend.current_spend_cents, spend.effective_limit_cents);
            let reached = status == "reached";
            let usage = spend_dollars(spend.current_spend_cents);
            let usage_x = columns[lead + 5].x + 8.0;
            if reached {
                nodes.push(text_node_weighted(
                    &usage,
                    usage_x,
                    text_y,
                    14.0,
                    COLOR_DESTRUCTIVE,
                    z_admin(3),
                    None,
                    600,
                ));
            } else {
                nodes.push(text_node(
                    &usage,
                    usage_x,
                    text_y,
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
            }
            let cap = match spend.effective_limit_cents {
                Some(cents) => spend_dollars(cents),
                None => "—".to_string(),
            };
            let cap_x = columns[lead + 6].x + 8.0;
            if spend.custom_limit_cents.is_some() {
                nodes.push(text_node_weighted(
                    &cap,
                    cap_x,
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                    None,
                    500,
                ));
            } else {
                nodes.push(text_node(
                    &cap,
                    cap_x,
                    text_y,
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
            }
            let (label, variant) = match status {
                "reached" => ("Over limit", BadgeVariant::Error),
                "near" => ("Near limit", BadgeVariant::WarningOutline),
                _ => ("Active", BadgeVariant::Outline),
            };
            self.admin_badge(
                nodes,
                label,
                columns[lead + 7].x + 8.0,
                y + (row_h - 22.0) / 2.0,
                variant,
                z_admin(3),
            );
        }
        let actions = columns.last().expect("the actions column");
        Self::admin_kebab(
            nodes,
            actions.x + actions.w / 2.0,
            y + row_h / 2.0,
            z_admin(3),
        );
        Self::admin_row_rule(nodes, columns, y + row_h, z_admin(3));
    }

    /// One invited-tab row (the card's inline invite TableRow).
    fn admin_invite_row(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        columns: &[AdminColumn],
        page: &MembersPage,
        invite: &MemberInvite,
        y: f64,
        row_h: f64,
    ) {
        Self::admin_identity_cell(
            nodes,
            &columns[0],
            invite.name.as_deref(),
            &invite.email,
            y,
            row_h,
        );
        let (label, variant) = match invite.status.as_str() {
            "expired" => ("Expired", BadgeVariant::WarningOutline),
            "active" => ("Not signed in", BadgeVariant::Secondary),
            _ => ("Invited", BadgeVariant::Secondary),
        };
        self.admin_badge(
            nodes,
            label,
            columns[1].x + 8.0,
            y + (row_h - 22.0) / 2.0,
            variant,
            z_admin(3),
        );
        let role = role_label(invite.role_slug.as_deref());
        let text_y = y + center_text(row_h, 14.0);
        if invite.membership_id.is_some() && invite.status != "expired" {
            let col = columns[2].clone();
            self.admin_select(
                nodes,
                role,
                col.x + 8.0,
                y + (row_h - 32.0) / 2.0,
                col.w - 16.0,
                z_admin(3),
            );
        } else {
            nodes.push(text_node(
                role,
                columns[2].x + 8.0,
                text_y,
                14.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
        }
        self.admin_cell(
            nodes,
            &columns[3],
            &locale_date(&invite.invited_at),
            text_y,
            14.0,
            COLOR_MUTED,
            z_admin(3),
        );
        self.admin_cell(
            nodes,
            &columns[4],
            "-",
            text_y,
            14.0,
            COLOR_MUTED,
            z_admin(3),
        );
        if page.spend_enabled {
            for column in &columns[5..8] {
                self.admin_cell(nodes, column, "—", text_y, 14.0, COLOR_MUTED, z_admin(3));
            }
        }
        let actions = columns.last().expect("the actions column");
        Self::admin_kebab(
            nodes,
            actions.x + actions.w / 2.0,
            y + row_h / 2.0,
            z_admin(3),
        );
        Self::admin_row_rule(nodes, columns, y + row_h, z_admin(3));
    }
}

// ── the requests page (action-requests-page-server.tsx) ─────────────────────

#[derive(Clone, Debug)]
struct ActionRequest {
    kind: String,
    status: String,
    requester_email: String,
    requester_name: Option<String>,
    decider_email: Option<String>,
    can_review: bool,
    reviewer_label: String,
    amount_before_cents: Option<f64>,
    amount_after_cents: Option<f64>,
    pool_name: Option<String>,
    reason: Option<String>,
    created_at: String,
}

#[derive(Clone, Debug)]
struct RequestsPage {
    requests: Vec<ActionRequest>,
    is_at_or_over_limit: bool,
}

/// Parse the requests page's scan: the card's `requests` array (required)
/// and the seat flag. A row missing its requester or kind skips.
fn parse_requests_page(json: &str) -> Result<RequestsPage, String> {
    let object = parse_object(json, "requests")?;
    let rows = object
        .get("requests")
        .and_then(Value::as_array)
        .ok_or_else(|| "requests page data carries no requests array".to_string())?;
    let requests = rows
        .iter()
        .filter_map(|row| {
            Some(ActionRequest {
                kind: str_field(row, "kind")?,
                status: str_field(row, "status")?,
                requester_email: str_field(row, "requesterEmail")?,
                requester_name: str_field(row, "requesterName").filter(|name| !name.is_empty()),
                decider_email: str_field(row, "deciderEmail"),
                can_review: bool_field(row, "canReview"),
                reviewer_label: str_field(row, "reviewerLabel").unwrap_or_default(),
                amount_before_cents: num_field(row, "amountBeforeCents"),
                amount_after_cents: num_field(row, "amountAfterCents"),
                pool_name: str_field(row, "poolName"),
                reason: str_field(row, "reason"),
                created_at: str_field(row, "createdAt").unwrap_or_default(),
            })
        })
        .collect();
    Ok(RequestsPage {
        requests,
        is_at_or_over_limit: object
            .get("isAtOrOverLimit")
            .and_then(Value::as_bool)
            .unwrap_or(false),
    })
}

/// KIND_LABELS.
fn request_kind_label(kind: &str) -> &'static str {
    match kind {
        "SPEND_LIMIT" => "Spend increase",
        "ORG_ACCESS" => "Access request",
        "POOL_TOP_UP" => "Pool top-up",
        _ => "—",
    }
}

/// requestDetails: "before → after", the bare amount, or the dash.
fn request_details(request: &ActionRequest) -> String {
    match (request.amount_before_cents, request.amount_after_cents) {
        (Some(before), Some(after)) => {
            format!(
                "{} → {}",
                format_usd(before / 100.0),
                format_usd(after / 100.0)
            )
        }
        (None, Some(after)) => format_usd(after / 100.0),
        _ => "—".to_string(),
    }
}

impl AppInteractions {
    /// A centered paragraph (React's EmptyState / centered copy).
    #[allow(clippy::too_many_arguments)]
    fn admin_centered_paragraph(
        nodes: &mut Vec<SceneNode>,
        text: &str,
        x: f64,
        y: f64,
        w: f64,
        size: f64,
        color: Rgba,
        weight: i64,
    ) {
        let mut node = text_node_weighted(text, x, y, size, color, z_admin(3), Some(w), weight);
        if let SceneNode::Text {
            align_horizontal,
            box_width_px,
            ..
        } = &mut node
        {
            *align_horizontal = AlignHorizontal::Center;
            *box_width_px = Some(w);
        }
        nodes.push(node);
    }

    /// React's EmptyState: the icon, the title, and the description,
    /// centered in the content column. Returns its height.
    fn admin_empty_state(
        nodes: &mut Vec<SceneNode>,
        title: &str,
        description: &str,
        x: f64,
        w: f64,
        y: f64,
    ) -> f64 {
        let cx = x + w / 2.0;
        nodes.push(SceneNode::Circle {
            cx,
            cy: y + 44.0,
            radius: 20.0,
            fill_rgba: COLOR_TRACK,
            stroke_rgba: Rgba::TRANSPARENT,
            stroke_width: 0.0,
            stroke_align: StrokeAlign::Inside,
            z_index: z_admin(3),
        });
        Self::admin_icon_slot(nodes, cx, y + 44.0, 7.0, z_admin(4));
        Self::admin_centered_paragraph(nodes, title, x, y + 76.0, w, 14.0, COLOR_TEXT, 500);
        let desc_w = 520.0_f64.min(w);
        Self::admin_centered_paragraph(
            nodes,
            description,
            cx - desc_w / 2.0,
            y + 100.0,
            desc_w,
            14.0,
            COLOR_MUTED,
            400,
        );
        168.0
    }

    /// Admin data lanes: the portable core behind
    /// `apply_admin_action_requests_data`. Returns the request count.
    pub(super) fn apply_admin_action_requests_data_core(
        &mut self,
        page_json: &str,
    ) -> Result<u32, String> {
        let parsed = parse_requests_page(page_json)?;
        let count = parsed.requests.len() as u32;
        self.admin_pages.action_requests = Some(parsed);
        self.admin_pages.generation += 1;
        Ok(count)
    }

    /// The requests card's top (the card's p-5 inset) and its seat banner's
    /// height when React renders it.
    fn admin_requests_banner_h(page: &RequestsPage) -> f64 {
        let pending_access = page
            .requests
            .iter()
            .any(|r| r.status == "PENDING" && r.kind == "ORG_ACCESS");
        if page.is_at_or_over_limit && pending_access {
            92.0
        } else {
            0.0
        }
    }

    /// The Pending/History triggers' rects (the paint and the tap dispatch
    /// share them). None until the page's scan landed.
    fn admin_requests_tab_rects(&mut self) -> Option<[(f64, f64, f64, f64); 2]> {
        let page = self.admin_pages.action_requests.clone()?;
        let pending = page
            .requests
            .iter()
            .filter(|r| r.status == "PENDING")
            .count();
        let y = ADMIN_CARDS_TOP + 20.0 + Self::admin_requests_banner_h(&page) + 3.0;
        let first = self.measure_width_at(&format!("Pending ({pending})"), 13.0) + 20.0;
        let second = self.measure_width_at("History", 13.0) + 20.0 + 20.0;
        let x = ADMIN_CONTENT_X + 20.0 + 3.0;
        Some([(x, y, first, 30.0), (x + first, y, second, 30.0)])
    }

    /// The requests page's body: the scanned queue when its lane landed,
    /// else React's WorkflowsTableSkeleton fallback.
    pub(super) fn admin_requests_body(&mut self) -> Vec<SceneNode> {
        let Some(page) = self.admin_pages.action_requests.clone() else {
            return Self::admin_titled_page_body(
                "Requests",
                None,
                Self::admin_workflows_table_skeleton_body(0.0),
            );
        };
        let mut nodes: Vec<SceneNode> = Vec::new();
        Self::admin_page_title(&mut nodes, "Requests", None, z_admin(2));
        let card_x = ADMIN_CONTENT_X;
        let card_w = ADMIN_CONTENT_RIGHT - ADMIN_CONTENT_X;
        let inner_x = card_x + 20.0;
        let inner_right = card_x + card_w - 20.0;
        let top = ADMIN_CARDS_TOP;
        let mut body: Vec<SceneNode> = Vec::new();
        let mut y = top + 20.0;
        let banner_h = Self::admin_requests_banner_h(&page);
        if banner_h > 0.0 {
            body.push(rounded(
                inner_x,
                y,
                inner_right - inner_x,
                banner_h - 16.0,
                8.0,
                ADMIN_COLOR_WARNING_FILL,
                COLOR_WARNING,
                1.0,
                z_admin(3),
            ));
            Self::admin_icon_slot(&mut body, inner_x + 32.0, y + 30.0, 7.0, z_admin(4));
            body.push(text_node_weighted(
                "Your organization has reached its member limit",
                inner_x + 56.0,
                y + 16.0,
                14.0,
                COLOR_TEXT,
                z_admin(4),
                None,
                600,
            ));
            body.push(text_node(
                "People you approve now wait for a seat, and get in once one is free. View members to free a seat or add more to your plan.",
                inner_x + 56.0,
                y + 38.0,
                14.0,
                COLOR_MUTED,
                z_admin(4),
                Some(inner_right - inner_x - 72.0),
            ));
            y += banner_h;
        }
        let pending: Vec<&ActionRequest> = page
            .requests
            .iter()
            .filter(|r| r.status == "PENDING")
            .collect();
        let decided: Vec<&ActionRequest> = page
            .requests
            .iter()
            .filter(|r| r.status != "PENDING")
            .collect();
        let approvable = pending.iter().filter(|r| r.can_review).count();
        let history = self.admin_pages.requests_history;
        let pending_label = format!("Pending ({})", pending.len());
        self.admin_tabs_with_icons(
            &mut body,
            &[(pending_label.as_str(), false), ("History", true)],
            Some(usize::from(history)),
            inner_x,
            y,
            z_admin(3),
        );
        if !history && approvable > 0 {
            let label = format!("Approve all ({approvable})");
            let w = self.admin_button_width(&label);
            self.admin_button(
                &mut body,
                &label,
                inner_right - w,
                y + 2.0,
                true,
                z_admin(3),
            );
        }
        y += 36.0 + 8.0;
        let rows: &[&ActionRequest] = if history { &decided } else { &pending };
        if rows.is_empty() {
            let (title, description) = if history {
                (
                    "No reviewed requests",
                    "After a request is approved or denied, it is recorded here along with the outcome and the administrator who reviewed it.",
                )
            } else {
                (
                    "No pending requests",
                    "Requests from members of your organization that require administrator approval appear here, such as a request to raise a spend limit or to regain access.",
                )
            };
            y += Self::admin_empty_state(
                &mut body,
                title,
                description,
                inner_x,
                inner_right - inner_x,
                y,
            );
        } else {
            let mut specs: Vec<(&str, Option<f64>, bool)> = vec![
                ("Requester", Some(260.0), false),
                ("Type", Some(160.0), false),
                ("Details", Some(220.0), false),
                ("Reason", None, false),
                ("Requested", Some(150.0), false),
            ];
            if history {
                specs.push(("Reviewed by", Some(200.0), false));
                specs.push(("Status", Some(120.0), true));
            } else {
                specs.push(("Actions", Some(200.0), false));
            }
            let columns = admin_columns(inner_x, inner_right - inner_x, &specs);
            self.admin_table_header(&mut body, &columns, y, z_admin(3));
            y += 41.0;
            const ROW_H: f64 = 60.0;
            for request in rows {
                if self.admin_row_visible(y, ROW_H) {
                    self.admin_request_row(&mut body, &columns, request, history, y, ROW_H);
                }
                y += ROW_H;
            }
        }
        let card_h = y + 20.0 - top;
        nodes.push(rounded(
            card_x,
            top,
            card_w,
            card_h,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        nodes.extend(body);
        self.admin_pages.content_bottom = top + card_h;
        nodes
    }

    /// One RequestRow.
    fn admin_request_row(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        columns: &[AdminColumn],
        request: &ActionRequest,
        history: bool,
        y: f64,
        row_h: f64,
    ) {
        let text_y = y + center_text(row_h, 14.0);
        let requester = &columns[0];
        match &request.requester_name {
            Some(name) => {
                nodes.push(text_node_weighted(
                    name,
                    requester.x + 8.0,
                    y + 10.0,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                    Some(requester.w - 16.0),
                    500,
                ));
                nodes.push(text_node(
                    &request.requester_email,
                    requester.x + 8.0,
                    y + 31.0,
                    12.0,
                    COLOR_MUTED,
                    z_admin(3),
                    Some(requester.w - 16.0),
                ));
            }
            None => {
                nodes.push(text_node_weighted(
                    &request.requester_email,
                    requester.x + 8.0,
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                    Some(requester.w - 16.0),
                    500,
                ));
            }
        }
        self.admin_cell(
            nodes,
            &columns[1],
            request_kind_label(&request.kind),
            text_y,
            14.0,
            COLOR_TEXT,
            z_admin(3),
        );
        let details = request_details(request);
        match &request.pool_name {
            Some(pool) => {
                nodes.push(text_node(
                    &details,
                    columns[2].x + 8.0,
                    y + 10.0,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                    None,
                ));
                nodes.push(text_node(
                    pool,
                    columns[2].x + 8.0,
                    y + 31.0,
                    12.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
            }
            None => self.admin_cell(
                nodes,
                &columns[2],
                &details,
                text_y,
                14.0,
                COLOR_TEXT,
                z_admin(3),
            ),
        }
        let reason = request.reason.clone().unwrap_or_else(|| "—".to_string());
        self.admin_cell(
            nodes,
            &columns[3],
            &reason,
            text_y,
            14.0,
            COLOR_MUTED,
            z_admin(3),
        );
        self.admin_cell(
            nodes,
            &columns[4],
            &format_date(&request.created_at),
            text_y,
            14.0,
            COLOR_MUTED,
            z_admin(3),
        );
        if history {
            let decider = request
                .decider_email
                .clone()
                .unwrap_or_else(|| "—".to_string());
            self.admin_cell(
                nodes,
                &columns[5],
                &decider,
                text_y,
                14.0,
                COLOR_MUTED,
                z_admin(3),
            );
            let (label, variant) = match request.status.as_str() {
                "APPROVED" => ("Approved", BadgeVariant::Success),
                "REJECTED" => ("Rejected", BadgeVariant::Error),
                _ => ("Pending", BadgeVariant::Warning),
            };
            let w = self.measure_width_at(label, 12.0) + 16.0;
            let status = &columns[6];
            self.admin_badge(
                nodes,
                label,
                status.x + status.w - 8.0 - w,
                y + (row_h - 22.0) / 2.0,
                variant,
                z_admin(3),
            );
        } else {
            let actions = columns[5].clone();
            if request.can_review {
                let w = self.admin_button(
                    nodes,
                    "Approve",
                    actions.x + 8.0,
                    y + (row_h - 32.0) / 2.0,
                    true,
                    z_admin(3),
                );
                let deny_x = actions.x + 8.0 + w + 8.0;
                nodes.push(text_node(
                    "Deny",
                    deny_x + 12.0,
                    y + center_text(row_h, 13.0),
                    13.0,
                    COLOR_TEXT,
                    z_admin(3),
                    None,
                ));
            } else {
                self.admin_badge(
                    nodes,
                    &request.reviewer_label,
                    actions.x + 8.0,
                    y + (row_h - 22.0) / 2.0,
                    BadgeVariant::Outline,
                    z_admin(3),
                );
            }
        }
        Self::admin_row_rule(nodes, columns, y + row_h, z_admin(3));
    }

    /// The admin pages' own tap zones (React's page-local controls). None
    /// when the tap lands on no page control.
    pub(super) fn dispatch_admin_page_tap(
        &mut self,
        nav: &str,
        x: f64,
        y: f64,
    ) -> Option<TapOutcome> {
        let y = y + self.admin_pages.scroll;
        if nav == "action-requests" {
            let rects = self.admin_requests_tab_rects()?;
            for (index, (tx, ty, tw, th)) in rects.iter().enumerate() {
                if x >= *tx && x <= tx + tw && y >= *ty && y <= ty + th {
                    let history = index == 1;
                    self.admin_pages.requests_history = history;
                    self.last_action = format!(
                        "admin-requests-tab:{}",
                        if history { "history" } else { "pending" }
                    );
                    return Some(self.outcome(1));
                }
            }
        }
        None
    }
}

// ── the budgets page (budgets-page-server.tsx) ──────────────────────────────

/// formatBudgetCents: integer cents as grouped USD with two decimals.
fn budget_cents(cents: f64) -> String {
    let dollars = cents / 100.0;
    let rounded = (dollars * 100.0).round() / 100.0;
    let whole = rounded.abs().trunc() as i64;
    let fraction = ((rounded.abs() - rounded.abs().trunc()) * 100.0).round() as i64;
    let sign = if rounded < 0.0 { "-" } else { "" };
    format!("{sign}${}.{fraction:02}", grouped(whole))
}

#[derive(Clone, Debug)]
struct BudgetPool {
    overage_policy: String,
    granted_cents: f64,
    spent_cents: f64,
    remaining_cents: f64,
}

#[derive(Clone, Debug)]
struct TopUpRequest {
    pool_name: String,
    requested_by_email: String,
    amount_cents: f64,
    note: Option<String>,
}

#[derive(Clone, Debug)]
struct BudgetsPage {
    enabled: bool,
    org_sub_allocated_cents: f64,
    org_remaining_cents: f64,
    has_pools: bool,
    /// The ProjectBudgetsTable's rows: the pooled projects, then the
    /// unpooled ones (pool None) — React's row order.
    rows: Vec<(String, Option<String>, Option<BudgetPool>)>,
    total_granted_cents: f64,
    total_spent_cents: f64,
    total_remaining_cents: f64,
    top_ups: Vec<TopUpRequest>,
}

/// Parse the budgets page's scan: the overview (required, with its
/// `enabled` flag), the pending top-ups, and the project rows.
fn parse_budgets_page(json: &str) -> Result<BudgetsPage, String> {
    let object = parse_object(json, "budgets")?;
    let overview = object
        .get("overview")
        .filter(|overview| overview.is_object())
        .ok_or_else(|| "budgets page data carries no overview".to_string())?;
    let enabled = overview
        .get("enabled")
        .and_then(Value::as_bool)
        .ok_or_else(|| "the budget overview carries no enabled flag".to_string())?;
    let org_pool = overview.get("orgPool").cloned().unwrap_or(Value::Null);
    let mut rows: Vec<(String, Option<String>, Option<BudgetPool>)> = Vec::new();
    for pool in overview
        .get("projectPools")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        let Some(name) = str_field(pool, "name") else {
            continue;
        };
        rows.push((
            name,
            str_field(pool, "projectNumber"),
            Some(BudgetPool {
                overage_policy: str_field(pool, "overagePolicy")
                    .unwrap_or_else(|| "HARD_STOP".to_string()),
                granted_cents: num_field(pool, "grantedCents").unwrap_or(0.0),
                spent_cents: num_field(pool, "spentCents").unwrap_or(0.0),
                remaining_cents: num_field(pool, "remainingCents").unwrap_or(0.0),
            }),
        ));
    }
    for project in overview
        .get("unpooledProjects")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        if let Some(name) = str_field(project, "name") {
            rows.push((name, str_field(project, "projectNumber"), None));
        }
    }
    let top_ups = object
        .get("topUpRequests")
        .and_then(Value::as_array)
        .map(|requests| {
            requests
                .iter()
                .filter_map(|request| {
                    Some(TopUpRequest {
                        pool_name: str_field(request, "poolName")?,
                        requested_by_email: str_field(request, "requestedByEmail")
                            .unwrap_or_default(),
                        amount_cents: num_field(request, "amountCents").unwrap_or(0.0),
                        note: str_field(request, "note"),
                    })
                })
                .collect()
        })
        .unwrap_or_default();
    Ok(BudgetsPage {
        enabled,
        org_sub_allocated_cents: num_field(&org_pool, "subAllocatedCents").unwrap_or(0.0),
        org_remaining_cents: num_field(&org_pool, "remainingCents").unwrap_or(0.0),
        has_pools: overview
            .get("pools")
            .and_then(Value::as_array)
            .is_some_and(|pools| !pools.is_empty()),
        rows,
        total_granted_cents: num_field(overview, "totalGrantedCents").unwrap_or(0.0),
        total_spent_cents: num_field(overview, "totalSpentCents").unwrap_or(0.0),
        total_remaining_cents: num_field(overview, "totalRemainingCents").unwrap_or(0.0),
        top_ups,
    })
}

/// OVERAGE_LABELS / OVERAGE_VARIANT.
fn overage_badge(policy: &str) -> (&'static str, BadgeVariant) {
    match policy {
        "APPROVAL_REQUIRED" => ("Approval", BadgeVariant::Secondary),
        "FALLBACK_TO_PARENT" => ("Company leftover", BadgeVariant::Success),
        "SOFT_OVERAGE" => ("Soft overage", BadgeVariant::Outline),
        _ => ("Own budget", BadgeVariant::Outline),
    }
}

/// The drive-next Card's inset (py-6 / px-6).
const ADMIN_UI_CARD_INSET: f64 = 24.0;

impl AppInteractions {
    /// Admin data lanes: the portable core behind `apply_admin_budgets_data`.
    /// Returns the project row count.
    pub(super) fn apply_admin_budgets_data_core(&mut self, page_json: &str) -> Result<u32, String> {
        let parsed = parse_budgets_page(page_json)?;
        let count = parsed.rows.len() as u32;
        self.admin_pages.budgets = Some(parsed);
        self.admin_pages.generation += 1;
        Ok(count)
    }

    /// A section header (the budgets panels' px-5 h2 + muted description,
    /// with the right-hand actions). Returns the header's bottom.
    fn admin_section_header(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        title: &str,
        description: &str,
        actions: &[(&str, bool)],
        y: f64,
    ) -> f64 {
        let x = ADMIN_CONTENT_X + 20.0;
        let right = ADMIN_CONTENT_RIGHT - 20.0;
        let mut cursor = right;
        for (label, primary) in actions.iter().rev() {
            let w = self.admin_button_width(label);
            cursor -= w;
            self.admin_button(nodes, label, cursor, y, *primary, z_admin(3));
            cursor -= 8.0;
        }
        nodes.push(text_node_weighted(
            title,
            x,
            y,
            14.0,
            COLOR_TEXT,
            z_admin(3),
            None,
            500,
        ));
        let text_w = (cursor - 16.0 - x).max(0.0);
        let lines = self.measure_lines_at(description, 14.0, text_w).max(1) as f64;
        nodes.push(text_node(
            description,
            x,
            y + 20.0,
            14.0,
            COLOR_MUTED,
            z_admin(3),
            Some(text_w),
        ));
        y + 20.0 + lines * 20.0
    }

    /// The budgets page's body: the scanned pools when the lane landed,
    /// else React's MembersPageSkeleton fallback.
    pub(super) fn admin_budgets_body(&mut self) -> Vec<SceneNode> {
        let Some(page) = self.admin_pages.budgets.clone() else {
            return Self::admin_titled_page_body(
                "AI usage budgets",
                None,
                Self::admin_members_skeleton_body(),
            );
        };
        let mut nodes: Vec<SceneNode> = Vec::new();
        Self::admin_page_title(&mut nodes, "AI usage budgets", None, z_admin(2));
        let x = ADMIN_CONTENT_X;
        let w = ADMIN_CONTENT_RIGHT - ADMIN_CONTENT_X;
        let mut y = ADMIN_CARDS_TOP;
        // BudgetPoolsPanel: the company pool header (+ the map dialog's
        // trigger when the hierarchy has pools).
        let description = if page.enabled {
            "Your organization-wide AI allocation, synchronized from billing. Funding a project moves credit into that project's pool."
        } else {
            "Your organization-wide AI allocation, synchronized from billing."
        };
        let map: &[(&str, bool)] = if page.has_pools {
            &[("View map", false)]
        } else {
            &[]
        };
        y = self.admin_section_header(&mut nodes, "Company pool", description, map, y) + 12.0;
        if page.enabled {
            let card_w = (w - 12.0) / 2.0;
            let cards = [
                (
                    "Organization-wide budget",
                    page.total_spent_cents,
                    page.total_granted_cents,
                    format!("{} remaining", budget_cents(page.total_remaining_cents)),
                ),
                (
                    "Allocated to projects",
                    page.org_sub_allocated_cents,
                    page.total_granted_cents,
                    format!(
                        "{} left in the company pool to fund projects",
                        budget_cents(page.org_remaining_cents)
                    ),
                ),
            ];
            let card_h = 168.0;
            for (index, (title, used, total, detail)) in cards.iter().enumerate() {
                let cx = x + (card_w + 12.0) * index as f64;
                Self::admin_body_card(&mut nodes, cx, y, card_w, card_h, z_admin(2));
                let ix = cx + ADMIN_UI_CARD_INSET;
                nodes.push(text_node_weighted(
                    title,
                    ix,
                    y + 24.0,
                    16.0,
                    COLOR_TEXT,
                    z_admin(3),
                    None,
                    500,
                ));
                Self::admin_icon_slot(
                    &mut nodes,
                    ix + self.measure_width_at(title, 16.0) + 12.0,
                    y + 35.0,
                    5.0,
                    z_admin(3),
                );
                let used_text = budget_cents(*used);
                nodes.push(text_node_weighted(
                    &used_text,
                    ix,
                    y + 64.0,
                    24.0,
                    COLOR_TEXT,
                    z_admin(3),
                    None,
                    600,
                ));
                let used_w = self.measure_width_at(&used_text, 24.0);
                nodes.push(text_node(
                    &format!("/ {}", budget_cents(*total)),
                    ix + used_w + 7.0,
                    y + 64.0,
                    24.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
                let ratio = if *total > 0.0 {
                    (used / total * 100.0).min(100.0)
                } else {
                    0.0
                };
                Self::admin_progress(
                    &mut nodes,
                    ix,
                    y + 108.0,
                    card_w - 48.0,
                    8.0,
                    ratio,
                    z_admin(3),
                );
                nodes.push(text_node(
                    detail,
                    ix,
                    y + 124.0,
                    12.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
            }
            y += card_h;
        } else {
            let ix = x + 20.0;
            let mut tx = ix;
            for (label, value) in [
                ("Granted", page.total_granted_cents),
                ("Spent", page.total_spent_cents),
                ("Remaining", page.total_remaining_cents),
            ] {
                let tile_w = self.admin_stat_group(
                    &mut nodes,
                    label,
                    &budget_cents(value),
                    tx,
                    y,
                    None,
                    z_admin(3),
                );
                Self::admin_icon_slot(
                    &mut nodes,
                    tx + self.measure_width_at(label, 12.0) + 10.0,
                    y + 9.0,
                    4.0,
                    z_admin(3),
                );
                tx += tile_w + 32.0;
            }
            let ratio = if page.total_granted_cents > 0.0 {
                (page.total_spent_cents / page.total_granted_cents * 100.0).min(100.0)
            } else {
                0.0
            };
            Self::admin_progress(&mut nodes, ix, y + 72.0, w - 40.0, 8.0, ratio, z_admin(3));
            y += 80.0;
        }
        // BudgetTopUpRequestsPanel (enabled, with pending requests).
        if page.enabled && !page.top_ups.is_empty() {
            y += 16.0;
            let top = y;
            let ix = x + ADMIN_UI_CARD_INSET;
            let iw = w - ADMIN_UI_CARD_INSET * 2.0;
            let mut body: Vec<SceneNode> = Vec::new();
            body.push(text_node_weighted(
                "Pending pool top-up requests",
                ix,
                top + 24.0,
                16.0,
                COLOR_TEXT,
                z_admin(3),
                None,
                600,
            ));
            body.push(text_node(
                "Members asked to move more company budget into an empty project pool. Transferring funds lets them keep working.",
                ix,
                top + 48.0,
                14.0,
                COLOR_MUTED,
                z_admin(3),
                Some(iw),
            ));
            let columns = admin_columns(
                ix,
                iw,
                &[
                    ("Pool", None, false),
                    ("Requested by", None, false),
                    ("Amount", Some(160.0), true),
                    ("Note", Some(260.0), false),
                    ("Actions", Some(200.0), true),
                ],
            );
            let mut ty = top + 92.0;
            self.admin_table_header(&mut body, &columns, ty, z_admin(3));
            ty += 41.0;
            const ROW_H: f64 = 56.0;
            for request in &page.top_ups {
                if self.admin_row_visible(ty, ROW_H) {
                    let text_y = ty + center_text(ROW_H, 14.0);
                    body.push(text_node_weighted(
                        &request.pool_name,
                        columns[0].x + 8.0,
                        text_y,
                        14.0,
                        COLOR_TEXT,
                        z_admin(3),
                        Some(columns[0].w - 16.0),
                        500,
                    ));
                    self.admin_cell(
                        &mut body,
                        &columns[1],
                        &request.requested_by_email,
                        text_y,
                        14.0,
                        COLOR_MUTED,
                        z_admin(3),
                    );
                    self.admin_cell(
                        &mut body,
                        &columns[2],
                        &budget_cents(request.amount_cents),
                        text_y,
                        14.0,
                        COLOR_TEXT,
                        z_admin(3),
                    );
                    let note = request.note.clone().unwrap_or_else(|| "—".to_string());
                    self.admin_cell(
                        &mut body,
                        &columns[3],
                        &note,
                        text_y,
                        14.0,
                        COLOR_MUTED,
                        z_admin(3),
                    );
                    let actions = columns[4].clone();
                    let deny_w = self.measure_width_at("Deny", 13.0) + 24.0;
                    let deny_x = actions.x + actions.w - 8.0 - deny_w;
                    body.push(text_node(
                        "Deny",
                        deny_x + 12.0,
                        ty + center_text(ROW_H, 13.0),
                        13.0,
                        COLOR_TEXT,
                        z_admin(3),
                        None,
                    ));
                    let transfer_w = self.admin_button_width("Transfer");
                    self.admin_button(
                        &mut body,
                        "Transfer",
                        deny_x - 4.0 - transfer_w,
                        ty + (ROW_H - 32.0) / 2.0,
                        true,
                        z_admin(3),
                    );
                    Self::admin_row_rule(&mut body, &columns, ty + ROW_H, z_admin(3));
                }
                ty += ROW_H;
            }
            y = ty + ADMIN_UI_CARD_INSET;
            nodes.push(rounded(
                x,
                top,
                w,
                y - top,
                8.0,
                COLOR_WHITE,
                ADMIN_COLOR_WARNING_BORDER,
                1.0,
                z_admin(2),
            ));
            nodes.extend(body);
        }
        // ProjectBudgetsPanel.
        y += 16.0;
        if page.enabled {
            y = self.admin_section_header(
                &mut nodes,
                "Project pools",
                "Fund a project's pool from the company pool and choose whether leftover company budget can cover overage. Member spend limits live on the project members page.",
                &[("Export CSV", false), ("Turn off", false)],
                y,
            ) + 12.0;
            if page.rows.is_empty() {
                Self::admin_centered_paragraph(
                    &mut nodes,
                    "No projects yet",
                    x,
                    y + 48.0,
                    w,
                    14.0,
                    COLOR_TEXT,
                    500,
                );
                Self::admin_centered_paragraph(
                    &mut nodes,
                    "Create a project to allocate budget from the company pool.",
                    x + (w - 384.0) / 2.0,
                    y + 70.0,
                    384.0,
                    14.0,
                    COLOR_MUTED,
                    400,
                );
                y += 96.0;
            } else {
                Self::admin_search(
                    &mut nodes,
                    "Search projects",
                    x + 16.0,
                    y,
                    384.0,
                    z_admin(3),
                );
                y += 36.0 + 12.0;
                let columns = admin_columns(
                    x + 16.0,
                    w - 32.0,
                    &[
                        ("Project", None, false),
                        ("Granted", Some(180.0), true),
                        ("Spent", Some(180.0), true),
                        ("Remaining", Some(180.0), true),
                        ("Overage", Some(200.0), false),
                        ("", Some(48.0), false),
                    ],
                );
                // The header row rides the secondary fill (React's
                // hover:bg-secondary header row, borderless).
                nodes.push(rounded(
                    columns[0].x,
                    y,
                    w - 32.0,
                    40.0,
                    6.0,
                    COLOR_TRACK,
                    Rgba::TRANSPARENT,
                    0.0,
                    z_admin(2),
                ));
                self.admin_table_header(&mut nodes, &columns, y, z_admin(3));
                y += 41.0;
                const ROW_H: f64 = 56.0;
                for (name, number, pool) in &page.rows {
                    if self.admin_row_visible(y, ROW_H) {
                        let project = &columns[0];
                        match number {
                            Some(number) => {
                                nodes.push(text_node_weighted(
                                    name,
                                    project.x + 8.0,
                                    y + 9.0,
                                    14.0,
                                    COLOR_TEXT,
                                    z_admin(3),
                                    Some(240.0),
                                    500,
                                ));
                                nodes.push(text_node(
                                    number,
                                    project.x + 8.0,
                                    y + 30.0,
                                    12.0,
                                    COLOR_MUTED,
                                    z_admin(3),
                                    Some(240.0),
                                ));
                            }
                            None => {
                                nodes.push(text_node_weighted(
                                    name,
                                    project.x + 8.0,
                                    y + center_text(ROW_H, 14.0),
                                    14.0,
                                    COLOR_TEXT,
                                    z_admin(3),
                                    Some(240.0),
                                    500,
                                ));
                            }
                        }
                        let text_y = y + center_text(ROW_H, 14.0);
                        match pool {
                            Some(pool) => {
                                self.admin_cell(
                                    &mut nodes,
                                    &columns[1],
                                    &budget_cents(pool.granted_cents),
                                    text_y,
                                    14.0,
                                    COLOR_TEXT,
                                    z_admin(3),
                                );
                                self.admin_cell(
                                    &mut nodes,
                                    &columns[2],
                                    &budget_cents(pool.spent_cents),
                                    text_y,
                                    14.0,
                                    COLOR_TEXT,
                                    z_admin(3),
                                );
                                self.admin_cell(
                                    &mut nodes,
                                    &columns[3],
                                    &budget_cents(pool.remaining_cents),
                                    text_y,
                                    14.0,
                                    COLOR_TEXT,
                                    z_admin(3),
                                );
                                let (label, variant) = overage_badge(&pool.overage_policy);
                                self.admin_badge(
                                    &mut nodes,
                                    label,
                                    columns[4].x + 8.0,
                                    y + (ROW_H - 22.0) / 2.0,
                                    variant,
                                    z_admin(3),
                                );
                            }
                            None => {
                                for column in &columns[1..5] {
                                    self.admin_cell(
                                        &mut nodes,
                                        column,
                                        "—",
                                        text_y,
                                        14.0,
                                        COLOR_MUTED,
                                        z_admin(3),
                                    );
                                }
                            }
                        }
                        nodes.push(text_node(
                            ">",
                            columns[5].x + 16.0,
                            y + center_text(ROW_H, 12.0),
                            12.0,
                            COLOR_MUTED,
                            z_admin(3),
                            None,
                        ));
                        Self::admin_row_rule(&mut nodes, &columns, y + ROW_H, z_admin(3));
                    }
                    y += ROW_H;
                }
            }
        } else {
            let top = y;
            let ix = x + ADMIN_UI_CARD_INSET;
            let iw = w - ADMIN_UI_CARD_INSET * 2.0;
            let mut body: Vec<SceneNode> = Vec::new();
            body.push(text_node_weighted(
                "Project Pools",
                ix,
                top + 24.0,
                16.0,
                COLOR_TEXT,
                z_admin(3),
                None,
                600,
            ));
            body.push(text_node(
                "Fund each project from the company pool and choose whether leftover company budget can cover overage. Member spend limits live on the project members page.",
                ix,
                top + 48.0,
                14.0,
                COLOR_MUTED,
                z_admin(3),
                Some(iw),
            ));
            let row_y = top + 100.0;
            body.push(text_node(
                "Until this is on, all AI spend draws from the company pool.",
                ix,
                row_y + center_text(32.0, 14.0),
                14.0,
                COLOR_MUTED,
                z_admin(3),
                Some(576.0),
            ));
            let label = "Enable project budget management";
            let bw = self.admin_button_width(label);
            self.admin_button(&mut body, label, ix + iw - bw, row_y, true, z_admin(3));
            y = row_y + 32.0 + ADMIN_UI_CARD_INSET;
            nodes.push(rounded(
                x,
                top,
                w,
                y - top,
                8.0,
                COLOR_WHITE,
                COLOR_BORDER,
                1.0,
                z_admin(2),
            ));
            nodes.extend(body);
        }
        self.admin_pages.content_bottom = y;
        nodes
    }
}

const ADMIN_COLOR_WARNING_BORDER: Rgba = Rgba(161, 98, 7, 102);

// ── the workflows page (workflows-admin-server.tsx) ─────────────────────────

/// One AvatarStack item: a scope badge (Nomic / company / project) or a
/// person.
#[derive(Clone, Debug)]
enum StackItem {
    Badge,
    Person(Option<String>, String),
}

#[derive(Clone, Debug)]
struct AdminWorkflowRow {
    name: String,
    description: Option<String>,
    run_count: i64,
    avg_spend_usd: Option<f64>,
    last_run: Option<String>,
    visibility: Vec<StackItem>,
}

#[derive(Clone, Debug)]
struct WorkflowsPage {
    stats: Option<(i64, i64, i64)>,
    rows: Vec<AdminWorkflowRow>,
    total_filtered: i64,
    current_page: i64,
    page_size: i64,
    current_search: Option<String>,
    current_sort: Option<String>,
    current_period: Option<String>,
}

/// WorkflowVisibilityCell's items: the Nomic mark alone, or the scope
/// badge (company-wide / placed) ahead of the collaborators.
fn workflow_visibility(row: &Value) -> Vec<StackItem> {
    if bool_field(row, "isNomic") {
        return vec![StackItem::Badge];
    }
    let mut items: Vec<StackItem> = Vec::new();
    let placed = row
        .get("placements")
        .and_then(Value::as_array)
        .is_some_and(|placements| !placements.is_empty())
        || num_field(row, "hiddenPlacementCount").unwrap_or(0.0) > 0.0;
    if bool_field(row, "isOrganizationWide") || placed {
        items.push(StackItem::Badge);
    }
    for collaborator in row
        .get("collaborators")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        if let Some(email) = str_field(collaborator, "email") {
            items.push(StackItem::Person(str_field(collaborator, "name"), email));
        }
    }
    items
}

/// Parse the workflows page's scan: the table's `workflows` array
/// (required), the pager props, and the stats band's counts (optional —
/// its own Suspense boundary).
fn parse_workflows_admin_page(json: &str, now_ms: f64) -> Result<WorkflowsPage, String> {
    let object = parse_object(json, "workflows")?;
    let rows = object
        .get("workflows")
        .and_then(Value::as_array)
        .ok_or_else(|| "workflows page data carries no workflows array".to_string())?;
    let stats = object
        .get("stats")
        .filter(|stats| stats.is_object())
        .and_then(|stats| {
            Some((
                stats.get("total").and_then(Value::as_i64)?,
                stats.get("totalRuns").and_then(Value::as_i64)?,
                stats.get("active").and_then(Value::as_i64)?,
            ))
        });
    let page = Value::Object(object.clone());
    Ok(WorkflowsPage {
        stats,
        rows: rows
            .iter()
            .filter_map(|row| {
                Some(AdminWorkflowRow {
                    name: str_field(row, "name")?,
                    description: str_field(row, "description").filter(|d| !d.is_empty()),
                    run_count: row.get("runCount").and_then(Value::as_i64).unwrap_or(0),
                    avg_spend_usd: num_field(row, "avgSpendUsd"),
                    last_run: str_field(row, "lastRunAt").map(|at| distance_to_now(&at, now_ms)),
                    visibility: workflow_visibility(row),
                })
            })
            .collect(),
        total_filtered: page
            .get("totalFiltered")
            .and_then(Value::as_i64)
            .unwrap_or(0),
        current_page: page
            .get("currentPage")
            .and_then(Value::as_i64)
            .unwrap_or(1)
            .max(1),
        page_size: page
            .get("pageSize")
            .and_then(Value::as_i64)
            .unwrap_or(25)
            .max(1),
        current_search: str_field(&page, "currentSearch").filter(|s| !s.is_empty()),
        current_sort: str_field(&page, "currentSort"),
        current_period: str_field(&page, "currentPeriod"),
    })
}

impl AppInteractions {
    /// Admin data lanes: the portable core behind `apply_admin_workflows_data`
    /// (the last-run distances compute at adopt time, the sessions rows'
    /// contract). Returns the row count.
    pub(super) fn apply_admin_workflows_data_core(
        &mut self,
        page_json: &str,
        now_ms: f64,
    ) -> Result<u32, String> {
        let parsed = parse_workflows_admin_page(page_json, now_ms)?;
        let count = parsed.rows.len() as u32;
        self.admin_pages.workflows = Some(parsed);
        self.admin_pages.generation += 1;
        Ok(count)
    }

    /// QuickSelectButtonGroup (contained): the accent rail with the active
    /// option on the surface. Returns the rail width.
    fn admin_quick_select(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        options: &[&str],
        active: Option<usize>,
        x: f64,
        y: f64,
    ) -> f64 {
        let widths: Vec<f64> = options
            .iter()
            .map(|option| self.measure_width_at(option, 12.0) + 24.0)
            .collect();
        let rail_w = widths.iter().sum::<f64>() + 8.0;
        nodes.push(rounded(
            x,
            y,
            rail_w,
            36.0,
            6.0,
            COLOR_TRACK,
            Rgba::TRANSPARENT,
            0.0,
            z_admin(3),
        ));
        let mut cursor = x + 4.0;
        for (index, (option, w)) in options.iter().zip(widths.iter()).enumerate() {
            let is_active = active == Some(index);
            if is_active {
                nodes.push(rounded(
                    cursor,
                    y + 4.0,
                    *w,
                    28.0,
                    4.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    z_admin(4),
                ));
            }
            nodes.push(text_node(
                option,
                cursor + 12.0,
                y + 4.0 + center_text(28.0, 12.0),
                12.0,
                if is_active { COLOR_TEXT } else { COLOR_MUTED },
                z_admin(5),
                None,
            ));
            cursor += w;
        }
        rail_w
    }

    /// AvatarStack: up to three overlapping 28px circles (badges carry the
    /// icon slot, people their initial) and the "+N" overflow pill; an
    /// empty stack renders the muted dash.
    fn admin_avatar_stack(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        items: &[StackItem],
        x: f64,
        cy: f64,
    ) {
        if items.is_empty() {
            nodes.push(text_node(
                "—",
                x,
                cy - 10.0,
                14.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
            return;
        }
        let mut cx = x + 14.0;
        for item in items.iter().take(3) {
            match item {
                StackItem::Badge => {
                    nodes.push(SceneNode::Circle {
                        cx,
                        cy,
                        radius: 14.0,
                        fill_rgba: COLOR_WHITE,
                        stroke_rgba: COLOR_BORDER,
                        stroke_width: 1.0,
                        stroke_align: StrokeAlign::Inside,
                        z_index: z_admin(3),
                    });
                    Self::admin_icon_slot(nodes, cx, cy, 6.0, z_admin(4));
                }
                StackItem::Person(name, email) => {
                    Self::admin_avatar(nodes, cx, cy, 14.0, name.as_deref(), email, z_admin(3));
                }
            }
            cx += 20.0;
        }
        if items.len() > 3 {
            let label = format!("+{}", items.len() - 3);
            let w = (self.measure_width_at(&label, 12.0) + 12.0).max(28.0);
            nodes.push(rounded(
                cx - 14.0,
                cy - 14.0,
                w,
                28.0,
                14.0,
                COLOR_TRACK,
                COLOR_WHITE,
                2.0,
                z_admin(3),
            ));
            nodes.push(text_node(
                &label,
                cx - 8.0,
                cy - 9.0,
                12.0,
                COLOR_TEXT,
                z_admin(4),
                None,
            ));
        }
    }

    /// The workflows page's body: the stats band (or its skeleton while
    /// that boundary streams) and the All Workflows card (or React's table
    /// skeleton until the scan lands).
    pub(super) fn admin_workflows_page_body(&mut self) -> Vec<SceneNode> {
        let Some(page) = self.admin_pages.workflows.clone() else {
            return Self::admin_workflows_skeleton_body();
        };
        let mut nodes: Vec<SceneNode> = Vec::new();
        Self::admin_page_header(&mut nodes, "Workflows", z_admin(2));
        let x = ADMIN_CONTENT_X;
        let w = ADMIN_CONTENT_RIGHT - ADMIN_CONTENT_X;
        let mut y = ADMIN_CARDS_TOP;
        match page.stats {
            Some((total, runs, active)) => {
                nodes.push(rounded(
                    x,
                    y,
                    w,
                    74.0,
                    12.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    z_admin(2),
                ));
                let mut gx = x + 16.0;
                for (index, (label, value)) in [
                    ("Total Workflows", grouped(total)),
                    ("Total Runs", grouped(runs)),
                    ("Active", grouped(active)),
                ]
                .iter()
                .enumerate()
                {
                    if index > 0 {
                        Self::admin_vrule(&mut nodes, gx, y + 17.0, z_admin(3));
                        gx += 25.0;
                    }
                    let gw = self.admin_stat_group(
                        &mut nodes,
                        label,
                        value,
                        gx,
                        y + 12.0,
                        None,
                        z_admin(3),
                    );
                    gx += gw + 24.0;
                }
                y += 74.0;
            }
            None => {
                // WorkflowsStatsSkeleton (its own boundary still streaming).
                nodes.push(rounded(
                    x,
                    y,
                    w,
                    52.0,
                    12.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    z_admin(2),
                ));
                for column in 0..3 {
                    let group_x = x + 16.0 + 128.0 * column as f64;
                    Self::admin_skeleton_rect(
                        &mut nodes,
                        group_x,
                        y + 12.0,
                        80.0,
                        12.0,
                        z_admin(3),
                    );
                    Self::admin_skeleton_rect(
                        &mut nodes,
                        group_x,
                        y + 28.0,
                        40.0,
                        16.0,
                        z_admin(3),
                    );
                }
                y += 52.0;
            }
        }
        y += 16.0;
        let top = y;
        let ix = x + ADMIN_UI_CARD_INSET;
        let iw = w - ADMIN_UI_CARD_INSET * 2.0;
        let mut body: Vec<SceneNode> = Vec::new();
        Self::admin_icon_slot(&mut body, ix + 10.0, top + 34.0, 7.0, z_admin(3));
        body.push(text_node_weighted(
            "All Workflows",
            ix + 28.0,
            top + 24.0,
            16.0,
            COLOR_TEXT,
            z_admin(3),
            None,
            600,
        ));
        body.push(text_node(
            "View and manage workflows created in your organization",
            ix,
            top + 50.0,
            14.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        let export_w = self.admin_button_width("Export CSV");
        self.admin_button(
            &mut body,
            "Export CSV",
            ix + iw - export_w,
            top + 24.0,
            false,
            z_admin(3),
        );
        let filters_y = top + 90.0;
        Self::admin_search(
            &mut body,
            "Search workflows...",
            ix,
            filters_y,
            384.0,
            z_admin(3),
        );
        let sort = match page.current_sort.as_deref().unwrap_or("runs") {
            "recent" => "Recently Created",
            "spend" => "Highest Avg Spend",
            "last-run" => "Last Run",
            "name" => "Name",
            _ => "Most Runs",
        };
        let sort_x = ix + 384.0 + 16.0;
        self.admin_select(&mut body, sort, sort_x, filters_y, 200.0, z_admin(3));
        let periods = ["1d", "7d", "30d", "All"];
        let active = ["1d", "7d", "30d", "all"]
            .iter()
            .position(|p| *p == page.current_period.as_deref().unwrap_or("all"));
        self.admin_quick_select(
            &mut body,
            &periods,
            active,
            sort_x + 200.0 + 16.0,
            filters_y,
        );
        y = filters_y + 36.0 + 24.0;
        if page.rows.is_empty() {
            let copy = if page.current_search.is_some() {
                "No workflows match your filters"
            } else {
                "No workflows found"
            };
            self.admin_empty_row(&mut body, copy, ix, iw, y - 8.0, z_admin(3));
            y += 72.0;
        } else {
            let columns = admin_columns(
                ix,
                iw,
                &[
                    ("Name", None, false),
                    ("Visibility", Some(200.0), false),
                    ("Runs", Some(140.0), true),
                    ("Avg Spend", Some(140.0), true),
                    ("Last Run", Some(200.0), false),
                    ("", Some(36.0), false),
                ],
            );
            self.admin_table_header(&mut body, &columns, y, z_admin(3));
            y += 41.0;
            const ROW_H: f64 = 60.0;
            for row in &page.rows {
                if self.admin_row_visible(y, ROW_H) {
                    let name_col = &columns[0];
                    match &row.description {
                        Some(description) => {
                            body.push(text_node_weighted(
                                &row.name,
                                name_col.x + 8.0,
                                y + 10.0,
                                14.0,
                                COLOR_TEXT,
                                z_admin(3),
                                Some(name_col.w - 16.0),
                                500,
                            ));
                            body.push(text_node(
                                description,
                                name_col.x + 8.0,
                                y + 31.0,
                                12.0,
                                COLOR_MUTED,
                                z_admin(3),
                                Some(name_col.w - 16.0),
                            ));
                        }
                        None => {
                            body.push(text_node_weighted(
                                &row.name,
                                name_col.x + 8.0,
                                y + center_text(ROW_H, 14.0),
                                14.0,
                                COLOR_TEXT,
                                z_admin(3),
                                Some(name_col.w - 16.0),
                                500,
                            ));
                        }
                    }
                    self.admin_avatar_stack(
                        &mut body,
                        &row.visibility,
                        columns[1].x + 8.0,
                        y + ROW_H / 2.0,
                    );
                    let text_y = y + center_text(ROW_H, 14.0);
                    let runs = grouped(row.run_count);
                    let runs_x =
                        columns[2].x + columns[2].w - 8.0 - self.measure_width_at(&runs, 14.0);
                    body.push(text_node_weighted(
                        &runs,
                        runs_x,
                        text_y,
                        14.0,
                        COLOR_TEXT,
                        z_admin(3),
                        None,
                        500,
                    ));
                    let spend = match row.avg_spend_usd {
                        Some(usd) => format!("${usd:.2}"),
                        None => "-".to_string(),
                    };
                    let spend_x =
                        columns[3].x + columns[3].w - 8.0 - self.measure_width_at(&spend, 14.0);
                    body.push(text_node_weighted(
                        &spend,
                        spend_x,
                        text_y,
                        14.0,
                        COLOR_TEXT,
                        z_admin(3),
                        None,
                        500,
                    ));
                    let last = row.last_run.clone().unwrap_or_else(|| "Never".to_string());
                    self.admin_cell(
                        &mut body,
                        &columns[4],
                        &last,
                        text_y,
                        14.0,
                        COLOR_MUTED,
                        z_admin(3),
                    );
                    body.push(text_node(
                        ">",
                        columns[5].x + 12.0,
                        y + center_text(ROW_H, 12.0),
                        12.0,
                        COLOR_MUTED,
                        z_admin(3),
                        None,
                    ));
                    Self::admin_row_rule(&mut body, &columns, y + ROW_H, z_admin(3));
                }
                y += ROW_H;
            }
            let total_pages = (page.total_filtered + page.page_size - 1) / page.page_size;
            if total_pages > 1 {
                y += 16.0;
                body.push(text_node(
                    &format!(
                        "Page {} of {} ({} workflows)",
                        page.current_page, total_pages, page.total_filtered
                    ),
                    ix,
                    y + center_text(32.0, 14.0),
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
                let next_w = self.admin_button_width("Next") + 20.0;
                self.admin_button(&mut body, "Next", ix + iw - next_w, y, false, z_admin(3));
                let prev_w = self.admin_button_width("Previous") + 20.0;
                self.admin_button(
                    &mut body,
                    "Previous",
                    ix + iw - next_w - 8.0 - prev_w,
                    y,
                    false,
                    z_admin(3),
                );
                y += 32.0;
            }
        }
        y += ADMIN_UI_CARD_INSET;
        nodes.push(rounded(
            x,
            top,
            w,
            y - top,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        nodes.extend(body);
        self.admin_pages.content_bottom = y;
        nodes
    }
}

// ── the projects page (projects-analytics-table.tsx) ────────────────────────

#[derive(Clone, Debug)]
struct AdminProjectRow {
    name: String,
    project_number: Option<String>,
    created_at: String,
    members: Vec<StackItem>,
    attached_file_count: f64,
    workflow_count: f64,
    workflow_run_count: f64,
    assistant_session_count: f64,
    ai_session_spend_usd: f64,
    last_used: Option<String>,
}

#[derive(Clone, Debug)]
struct ProjectsPage {
    rows: Vec<AdminProjectRow>,
    current_search: Option<String>,
    current_sort: Option<String>,
    current_period: Option<String>,
}

/// Parse the projects page's scan: the card's `projects` array (required)
/// and the current search/sort/period.
fn parse_projects_page(json: &str, now_ms: f64) -> Result<ProjectsPage, String> {
    let object = parse_object(json, "projects")?;
    let rows = object
        .get("projects")
        .and_then(Value::as_array)
        .ok_or_else(|| "projects page data carries no projects array".to_string())?;
    let page = Value::Object(object.clone());
    Ok(ProjectsPage {
        rows: rows
            .iter()
            .filter_map(|row| {
                Some(AdminProjectRow {
                    name: str_field(row, "name")?,
                    project_number: str_field(row, "project_number").filter(|n| !n.is_empty()),
                    created_at: str_field(row, "created_at").unwrap_or_default(),
                    members: row
                        .get("members")
                        .and_then(Value::as_array)
                        .into_iter()
                        .flatten()
                        .filter_map(|member| {
                            Some(StackItem::Person(
                                str_field(member, "name"),
                                str_field(member, "email")?,
                            ))
                        })
                        .collect(),
                    attached_file_count: num_field(row, "attached_file_count").unwrap_or(0.0),
                    workflow_count: num_field(row, "workflow_count").unwrap_or(0.0),
                    workflow_run_count: num_field(row, "workflow_run_count").unwrap_or(0.0),
                    assistant_session_count: num_field(row, "assistant_session_count")
                        .unwrap_or(0.0),
                    ai_session_spend_usd: num_field(row, "ai_session_spend_usd").unwrap_or(0.0),
                    last_used: str_field(row, "last_used_at")
                        .map(|at| distance_to_now(&at, now_ms)),
                })
            })
            .collect(),
        current_search: str_field(&page, "currentSearch").filter(|s| !s.is_empty()),
        current_sort: str_field(&page, "currentSort"),
        current_period: str_field(&page, "currentPeriod"),
    })
}

/// SORT_LABELS (the project analytics sort vocabulary; `spend` is the
/// default ordering).
fn project_sort_label(sort: &str) -> &'static str {
    match sort {
        "members" => "Most members",
        "workflows" => "Most workflows",
        "workflow_runs" => "Most workflow runs",
        "assistant_sessions" => "Most assistant sessions",
        "files" => "Most attached files",
        "recent" => "Recently created",
        "last_used" => "Last used",
        "name" => "Name",
        "project_number" => "Project number",
        _ => "Highest AI session spend",
    }
}

impl AppInteractions {
    /// Admin data lanes: the portable core behind `apply_admin_projects_data`
    /// (the last-used distances compute at adopt time). Returns the row
    /// count.
    pub(super) fn apply_admin_projects_data_core(
        &mut self,
        page_json: &str,
        now_ms: f64,
    ) -> Result<u32, String> {
        let parsed = parse_projects_page(page_json, now_ms)?;
        let count = parsed.rows.len() as u32;
        self.admin_pages.projects = Some(parsed);
        self.admin_pages.generation += 1;
        Ok(count)
    }

    /// The projects page's body: the PageSection + the analytics card when
    /// the scan landed, else React's h-16 Skeleton fallback.
    pub(super) fn admin_projects_page_body(&mut self) -> Vec<SceneNode> {
        let Some(page) = self.admin_pages.projects.clone() else {
            return Self::admin_projects_skeleton_body();
        };
        let mut nodes: Vec<SceneNode> = Vec::new();
        Self::admin_page_title(&mut nodes, "Projects", None, z_admin(2));
        let x = ADMIN_CONTENT_X;
        let w = ADMIN_CONTENT_RIGHT - ADMIN_CONTENT_X;
        let mut y = ADMIN_CARDS_TOP;
        // PageSection: the title row (items-end with the export action).
        nodes.push(text_node_weighted(
            "All projects",
            x,
            y,
            14.0,
            COLOR_TEXT,
            z_admin(3),
            None,
            500,
        ));
        nodes.push(text_node(
            "Project activity, owned workflows, and metadata.",
            x,
            y + 20.0,
            14.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        let export_w = self.admin_button_width("Export CSV");
        self.admin_button(
            &mut nodes,
            "Export CSV",
            x + w - export_w,
            y + 8.0,
            false,
            z_admin(3),
        );
        y += 40.0 + 12.0;
        let top = y;
        let ix = x + ADMIN_UI_CARD_INSET;
        let iw = w - ADMIN_UI_CARD_INSET * 2.0;
        let mut body: Vec<SceneNode> = Vec::new();
        let filters_y = top + ADMIN_UI_CARD_INSET;
        Self::admin_search(
            &mut body,
            "Search by name, project number, or owner...",
            ix,
            filters_y,
            384.0,
            z_admin(3),
        );
        let sort = project_sort_label(page.current_sort.as_deref().unwrap_or("spend"));
        let sort_x = ix + 384.0 + 12.0;
        self.admin_select(&mut body, sort, sort_x, filters_y, 208.0, z_admin(3));
        let active = ["1d", "7d", "30d", "all"]
            .iter()
            .position(|p| *p == page.current_period.as_deref().unwrap_or("all"));
        self.admin_quick_select(
            &mut body,
            &["1d", "7d", "30d", "All"],
            active,
            sort_x + 208.0 + 12.0,
            filters_y,
        );
        y = filters_y + 36.0 + 8.0;
        let columns = admin_columns(
            ix,
            iw,
            &[
                ("Name", None, false),
                ("Project number", Some(130.0), false),
                ("Members", Some(110.0), false),
                ("Created on", Some(140.0), false),
                ("Last used", Some(120.0), false),
                ("Attached files", Some(110.0), false),
                ("Workflows", Some(90.0), false),
                ("Workflow runs", Some(110.0), false),
                ("Assistant sessions", Some(130.0), false),
                ("AI session spend", Some(120.0), false),
                ("", Some(36.0), false),
            ],
        );
        self.admin_table_header(&mut body, &columns, y, z_admin(3));
        y += 41.0;
        const ROW_H: f64 = 52.0;
        for row in &page.rows {
            if self.admin_row_visible(y, ROW_H) {
                let text_y = y + center_text(ROW_H, 14.0);
                body.push(text_node_weighted(
                    &row.name,
                    columns[0].x + 8.0,
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                    Some(columns[0].w - 16.0),
                    500,
                ));
                match &row.project_number {
                    Some(number) => self.admin_cell(
                        &mut body,
                        &columns[1],
                        number,
                        y + center_text(ROW_H, 12.0),
                        12.0,
                        COLOR_TEXT,
                        z_admin(3),
                    ),
                    None => self.admin_cell(
                        &mut body,
                        &columns[1],
                        "—",
                        text_y,
                        14.0,
                        COLOR_MUTED,
                        z_admin(3),
                    ),
                }
                self.admin_avatar_stack(
                    &mut body,
                    &row.members,
                    columns[2].x + 8.0,
                    y + ROW_H / 2.0,
                );
                self.admin_cell(
                    &mut body,
                    &columns[3],
                    &formatted_date_default(&row.created_at),
                    text_y,
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                );
                let last = row.last_used.clone().unwrap_or_else(|| "Never".to_string());
                self.admin_cell(
                    &mut body,
                    &columns[4],
                    &last,
                    text_y,
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                );
                self.admin_cell(
                    &mut body,
                    &columns[5],
                    &grouped(row.attached_file_count as i64),
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                );
                self.admin_cell(
                    &mut body,
                    &columns[6],
                    &grouped(row.workflow_count as i64),
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                );
                self.admin_cell(
                    &mut body,
                    &columns[7],
                    &format_tokens(row.workflow_run_count),
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                );
                self.admin_cell(
                    &mut body,
                    &columns[8],
                    &format_tokens(row.assistant_session_count),
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                );
                self.admin_cell(
                    &mut body,
                    &columns[9],
                    &format_usd(row.ai_session_spend_usd),
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                );
                body.push(text_node(
                    ">",
                    columns[10].x + 12.0,
                    y + center_text(ROW_H, 12.0),
                    12.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
                Self::admin_row_rule(&mut body, &columns, y + ROW_H, z_admin(3));
            }
            y += ROW_H;
        }
        if page.rows.is_empty() {
            let copy = if page.current_search.is_some() {
                "No projects match your filters"
            } else {
                "No projects found."
            };
            self.admin_empty_row(&mut body, copy, ix, iw, y, z_admin(3));
            y += 84.0;
        }
        y += ADMIN_UI_CARD_INSET;
        nodes.push(rounded(
            x,
            top,
            w,
            y - top,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        nodes.extend(body);
        self.admin_pages.content_bottom = y;
        nodes
    }
}

// ── the analytics page (analytics-page-server.tsx + the leaderboard) ────────

const MONTHS_LONG: [&str; 12] = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
];

#[derive(Clone, Debug)]
struct LeaderboardUser {
    email: String,
    name: Option<String>,
    session_count: i64,
    message_count: i64,
    file_count: i64,
    favorite_model: Option<String>,
}

/// The ActivityHeatmapChart's computed year: the 53-week grid's cells
/// (week, weekday, total), the month labels, the in-grid total, and the
/// stats row.
#[derive(Clone, Debug, Default)]
struct HeatmapYear {
    cells: Vec<(usize, usize, f64)>,
    weeks: usize,
    month_labels: Vec<(String, usize)>,
    total: f64,
    max: f64,
    most_active_month: Option<String>,
    most_active_day: Option<i64>,
    longest_streak: i64,
    current_streak: i64,
}

#[derive(Clone, Debug)]
struct AnalyticsPage {
    from_day: i64,
    to_day: i64,
    quick_select: Option<String>,
    user_filtered: bool,
    /// The ActiveUsersChart's filled series (every day in range, weekends
    /// per the filter; missing days count zero).
    series: Vec<(i64, f64)>,
    totals: (f64, f64, f64, f64),
    heatmap: HeatmapYear,
    leaderboard: Option<Vec<LeaderboardUser>>,
}

/// The heatmap's year: today back 364 days, widened to the week's Sunday
/// (React's startOfWeek), one column per week; stats over the grid days.
fn heatmap_year(data: &[(i64, f64)], today: i64) -> HeatmapYear {
    let start = today - 364;
    let weekday = |day: i64| (day + 4).rem_euclid(7) as usize;
    let first = start - weekday(start) as i64;
    let mut year = HeatmapYear::default();
    let mut week = 0usize;
    let mut last_month = 0i64;
    let mut month_totals: Vec<(i64, f64)> = Vec::new();
    let mut streak = 0i64;
    let mut most_day: (Option<i64>, f64) = (None, 0.0);
    for day in first..=today {
        let total = data
            .iter()
            .filter(|(d, _)| *d == day)
            .map(|(_, t)| *t)
            .sum::<f64>();
        let (_, month, ..) = utc_civil(day as f64 * 86_400_000.0);
        if month != last_month {
            year.month_labels
                .push((MONTHS_SHORT[(month - 1) as usize].to_string(), week));
            last_month = month;
        }
        let dow = weekday(day);
        year.cells.push((week, dow, total));
        year.total += total;
        year.max = year.max.max(total);
        match month_totals.iter_mut().find(|(m, _)| *m == month) {
            Some((_, sum)) => *sum += total,
            None => month_totals.push((month, total)),
        }
        if total > most_day.1 {
            most_day = (Some(day), total);
        }
        if total > 0.0 {
            streak += 1;
            year.longest_streak = year.longest_streak.max(streak);
        } else {
            streak = 0;
        }
        if dow == 6 {
            week += 1;
        }
    }
    year.weeks = if weekday(today) == 6 { week } else { week + 1 };
    year.current_streak = streak;
    year.most_active_day = most_day.0;
    let mut best: (Option<i64>, f64) = (None, 0.0);
    for (month, sum) in &month_totals {
        if *sum > best.1 {
            best = (Some(*month), *sum);
        }
    }
    year.most_active_month = best
        .0
        .map(|month| MONTHS_LONG[(month - 1) as usize].to_string());
    year
}

/// Parse the analytics page's scan: the date range and the active-users
/// series + totals are required; the heatmap days and the leaderboard
/// (its own boundary) are optional.
fn parse_analytics_page(json: &str, now_ms: f64) -> Result<AnalyticsPage, String> {
    let object = parse_object(json, "analytics")?;
    let range = object
        .get("dateRange")
        .filter(|range| range.is_object())
        .ok_or_else(|| "analytics page data carries no dateRange".to_string())?;
    let from_day = str_field(range, "from")
        .and_then(|from| epoch_day(&from))
        .ok_or_else(|| "the analytics dateRange carries no from".to_string())?;
    let to_day = str_field(range, "to")
        .and_then(|to| epoch_day(&to))
        .ok_or_else(|| "the analytics dateRange carries no to".to_string())?;
    let points = object
        .get("activeUsersData")
        .and_then(Value::as_array)
        .ok_or_else(|| "analytics page data carries no activeUsersData".to_string())?;
    let totals = object
        .get("activeUserTotals")
        .filter(|totals| totals.is_object())
        .ok_or_else(|| "analytics page data carries no activeUserTotals".to_string())?;
    let include_weekends = object
        .get("includeWeekends")
        .and_then(Value::as_bool)
        .unwrap_or(true);
    let counts: Vec<(i64, f64)> = points
        .iter()
        .filter(|point| {
            point
                .get("category")
                .and_then(Value::as_str)
                .unwrap_or("all")
                == "all"
        })
        .filter_map(|point| {
            Some((
                epoch_day(&str_field(point, "date")?)?,
                num_field(point, "count")?,
            ))
        })
        .collect();
    let series: Vec<(i64, f64)> = (from_day..=to_day)
        .filter(|day| {
            let dow = (day + 4).rem_euclid(7);
            include_weekends || (dow != 0 && dow != 6)
        })
        .map(|day| {
            let count = counts
                .iter()
                .rev()
                .find(|(d, _)| *d == day)
                .map(|(_, c)| *c)
                .unwrap_or(0.0);
            (day, count)
        })
        .collect();
    let heat: Vec<(i64, f64)> = object
        .get("activityHeatmapData")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(|point| {
            let day = epoch_day(&str_field(point, "date")?)?;
            let total = num_field(point, "sessions").unwrap_or(0.0)
                + num_field(point, "workflows").unwrap_or(0.0);
            Some((day, total))
        })
        .collect();
    let today = (now_ms / 86_400_000.0).floor() as i64;
    let leaderboard = object
        .get("leaderboard")
        .and_then(Value::as_array)
        .map(|users| {
            users
                .iter()
                .filter_map(|user| {
                    Some(LeaderboardUser {
                        email: str_field(user, "email")?,
                        name: str_field(user, "name").filter(|name| !name.is_empty()),
                        session_count: user
                            .get("sessionCount")
                            .and_then(Value::as_i64)
                            .unwrap_or(0),
                        message_count: user
                            .get("messageCount")
                            .and_then(Value::as_i64)
                            .unwrap_or(0),
                        file_count: user.get("fileCount").and_then(Value::as_i64).unwrap_or(0),
                        favorite_model: str_field(user, "favoriteModel")
                            .filter(|model| !model.is_empty()),
                    })
                })
                .collect()
        });
    Ok(AnalyticsPage {
        from_day,
        to_day,
        quick_select: object
            .get("quickSelect")
            .and_then(Value::as_str)
            .map(str::to_string),
        user_filtered: object
            .get("selectedUserId")
            .and_then(Value::as_str)
            .is_some(),
        totals: (
            num_field(totals, "period").unwrap_or(0.0),
            num_field(totals, "last24h").unwrap_or(0.0),
            num_field(totals, "last7d").unwrap_or(0.0),
            num_field(totals, "last30d").unwrap_or(0.0),
        ),
        series,
        heatmap: heatmap_year(&heat, today),
        leaderboard,
    })
}

/// HEATMAP_COLORS over the white card (the rgba fills' own alphas).
fn heatmap_color(total: f64, max: f64) -> Rgba {
    if total <= 0.0 {
        return Rgba(128, 128, 128, 38);
    }
    let ratio = total / max.max(1.0);
    let alpha = if ratio < 0.25 {
        102
    } else if ratio < 0.5 {
        153
    } else if ratio < 0.75 {
        204
    } else {
        255
    };
    Rgba(52, 120, 90, alpha)
}

impl AppInteractions {
    /// Admin data lanes: the portable core behind `apply_admin_analytics_data`
    /// (the heatmap's year rides `now_ms`, React's `new Date()`). Returns
    /// the active-users point count.
    pub(super) fn apply_admin_analytics_data_core(
        &mut self,
        page_json: &str,
        now_ms: f64,
    ) -> Result<u32, String> {
        let parsed = parse_analytics_page(page_json, now_ms)?;
        let count = parsed
            .series
            .iter()
            .filter(|(_, count)| *count > 0.0)
            .count() as u32;
        self.admin_pages.analytics = Some(parsed);
        self.admin_pages.generation += 1;
        Ok(count)
    }

    /// An outline icon button (React's size="icon", the icon slot inside).
    fn admin_icon_button(nodes: &mut Vec<SceneNode>, x: f64, y: f64, active: bool) {
        nodes.push(rounded(
            x,
            y,
            36.0,
            36.0,
            6.0,
            if active { COLOR_TRACK } else { COLOR_WHITE },
            COLOR_BORDER,
            1.0,
            z_admin(3),
        ));
        Self::admin_icon_slot(nodes, x + 18.0, y + 18.0, 6.0, z_admin(4));
    }

    /// The analytics page's body: the filter bar, the active users card,
    /// the heatmap card, and the leaderboard (or its skeleton while that
    /// boundary streams); React's skeletons until the scan lands.
    pub(super) fn admin_analytics_page_body(&mut self) -> Vec<SceneNode> {
        let Some(page) = self.admin_pages.analytics.clone() else {
            return Self::admin_analytics_skeleton_body();
        };
        let mut nodes: Vec<SceneNode> = Vec::new();
        Self::admin_page_header(&mut nodes, "Analytics", z_admin(2));
        let x = ADMIN_CONTENT_X;
        let w = ADMIN_CONTENT_RIGHT - ADMIN_CONTENT_X;
        let mut y = ADMIN_CARDS_TOP;
        // AnalyticsFilterBar: the range button, the quick-select, and the
        // user/settings icon buttons at the right.
        let range = formatted_date_range(page.from_day, page.to_day);
        let range_w = self.measure_width_at(&range, 13.0) + 44.0;
        nodes.push(rounded(
            x,
            y,
            range_w,
            32.0,
            6.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(3),
        ));
        nodes.push(text_node(
            &range,
            x + 12.0,
            y + center_text(32.0, 13.0),
            13.0,
            COLOR_TEXT,
            z_admin(4),
            None,
        ));
        nodes.push(text_node(
            "v",
            x + range_w - 20.0,
            y + 9.0,
            10.0,
            COLOR_MUTED,
            z_admin(4),
            None,
        ));
        let active = ["1d", "7d", "30d"]
            .iter()
            .position(|option| page.quick_select.as_deref() == Some(*option));
        self.admin_quick_select(
            &mut nodes,
            &["1d", "7d", "30d"],
            active,
            x + range_w + 12.0,
            y - 2.0,
        );
        Self::admin_icon_button(&mut nodes, x + w - 84.0, y - 2.0, page.user_filtered);
        Self::admin_icon_button(&mut nodes, x + w - 36.0, y - 2.0, false);
        y += 32.0 + 24.0;
        y = self.admin_active_users_card(&mut nodes, &page, y) + 24.0;
        y = self.admin_heatmap_card(&mut nodes, &page.heatmap, y) + 24.0;
        y = match &page.leaderboard {
            Some(users) => self.admin_leaderboard_card(&mut nodes, users, y),
            None => Self::admin_leaderboard_skeleton(&mut nodes, y),
        };
        self.admin_pages.content_bottom = y;
        nodes
    }

    /// ActiveUsersChart: the title + the period total, the plot (the
    /// point-marker interim for Observable Plot's line — scene v0 has no
    /// path nodes), and the window totals + export zones. Returns the
    /// card's bottom.
    fn admin_active_users_card(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        page: &AnalyticsPage,
        top: f64,
    ) -> f64 {
        let x = ADMIN_CONTENT_X;
        let w = ADMIN_CONTENT_RIGHT - ADMIN_CONTENT_X;
        let ix = x + 20.0;
        let iw = w - 40.0;
        let card_h = 505.0;
        Self::admin_body_card(nodes, x, top, w, card_h, z_admin(2));
        nodes.push(text_node_weighted(
            "Active users",
            ix,
            top + 20.0,
            18.0,
            COLOR_TEXT,
            z_admin(3),
            None,
            500,
        ));
        Self::admin_icon_slot(
            nodes,
            ix + self.measure_width_at("Active users", 18.0) + 16.0,
            top + 33.0,
            6.0,
            z_admin(3),
        );
        nodes.push(text_node_weighted(
            &grouped(page.totals.0 as i64),
            ix,
            top + 52.0,
            24.0,
            COLOR_TEXT,
            z_admin(3),
            None,
            600,
        ));
        let (px, py, pw, ph) = (ix, top + 104.0, iw, 288.0);
        if page.series.is_empty() {
            Self::admin_centered_paragraph(
                nodes,
                "No activity data for this period",
                px,
                py + ph / 2.0 - 10.0,
                pw,
                14.0,
                COLOR_MUTED,
                400,
            );
            return top + card_h;
        }
        let max_count = page.series.iter().map(|(_, c)| *c).fold(0.0_f64, f64::max);
        let y_max = (max_count * 1.15).ceil().max(1.0);
        let plot_top = py + ADMIN_CHART_MARGIN_TOP;
        let plot_h = ph - ADMIN_CHART_MARGIN_TOP - ADMIN_CHART_MARGIN_BOTTOM;
        let plot_left = px + ADMIN_CHART_MARGIN_LEFT;
        let span = pw - ADMIN_CHART_MARGIN_LEFT - ADMIN_CHART_MARGIN_RIGHT;
        let ticks = y_max.min(4.0) as u32;
        for tick in 0..=ticks {
            let value = if ticks == 0 {
                0.0
            } else {
                y_max * tick as f64 / ticks as f64
            };
            let ty = plot_top + plot_h * (1.0 - value / y_max);
            nodes.push(SceneNode::Rect {
                x: plot_left,
                y: ty,
                width: span,
                height: 1.0,
                color_rgba: COLOR_BORDER,
                z_index: z_admin(3),
            });
            nodes.push(text_node(
                &format!("{}", value.round() as i64),
                px + 4.0,
                ty - 7.0,
                12.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
        }
        let count = page.series.len();
        let point = |index: usize, value: f64| {
            let t = if count <= 1 {
                0.0
            } else {
                index as f64 / (count - 1) as f64
            };
            (
                plot_left + t * span,
                plot_top + plot_h * (1.0 - value / y_max),
            )
        };
        for (index, (_, value)) in page.series.iter().enumerate() {
            let (cx, cy) = point(index, *value);
            if index > 0 {
                let (lx, ly) = point(index - 1, page.series[index - 1].1);
                let steps = ((cx - lx).abs() / 8.0).ceil().max(1.0);
                for step in 1..steps as usize {
                    let t = step as f64 / steps;
                    nodes.push(SceneNode::Circle {
                        cx: lx + (cx - lx) * t,
                        cy: ly + (cy - ly) * t,
                        radius: 1.5,
                        fill_rgba: COLOR_PRIMARY,
                        stroke_rgba: Rgba::TRANSPARENT,
                        stroke_width: 0.0,
                        stroke_align: StrokeAlign::Inside,
                        z_index: z_admin(4),
                    });
                }
            }
            nodes.push(SceneNode::Circle {
                cx,
                cy,
                radius: 3.0,
                fill_rgba: COLOR_PRIMARY,
                stroke_rgba: Rgba::TRANSPARENT,
                stroke_width: 0.0,
                stroke_align: StrokeAlign::Inside,
                z_index: z_admin(5),
            });
        }
        // The x ticks: the first, middle, and last days (the documented
        // interim for Plot's time ticks).
        let picks = if count == 1 {
            vec![0]
        } else {
            vec![0, count / 2, count - 1]
        };
        let label_y = py + ph - ADMIN_CHART_MARGIN_BOTTOM + 10.0;
        for (slot, index) in picks.iter().enumerate() {
            let label = month_day(page.series[*index].0);
            let (cx, _) = point(*index, 0.0);
            let lw = self.measure_width_at(&label, 12.0);
            let lx = if slot == 0 {
                cx
            } else if slot == picks.len() - 1 {
                cx - lw
            } else {
                cx - lw / 2.0
            };
            nodes.push(text_node(
                &label,
                lx,
                label_y,
                12.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
        }
        let footer_y = py + ph + 20.0;
        nodes.push(SceneNode::Rect {
            x: ix,
            y: footer_y,
            width: iw,
            height: 1.0,
            color_rgba: COLOR_BORDER,
            z_index: z_admin(3),
        });
        let windows = [
            ("Last 24h", page.totals.1),
            ("Last 7d", page.totals.2),
            ("Last 30d", page.totals.3),
        ];
        let mut wx = ix;
        for (label, value) in windows {
            nodes.push(text_node(
                label,
                wx,
                footer_y + 21.0,
                14.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
            nodes.push(text_node_weighted(
                &grouped(value as i64),
                wx,
                footer_y + 45.0,
                18.0,
                COLOR_TEXT,
                z_admin(3),
                None,
                600,
            ));
            wx += self.measure_width_at(label, 14.0).max(80.0) + 20.0;
        }
        Self::admin_icon_slot(nodes, ix + iw - 62.0, footer_y + 54.0, 6.0, z_admin(3));
        Self::admin_icon_slot(nodes, ix + iw - 18.0, footer_y + 54.0, 6.0, z_admin(3));
        top + card_h
    }

    /// ActivityHeatmapChart: the total + the view toggle, the 53-week grid
    /// (month labels, the M/W/F day labels, the level fills), and the stats
    /// row with the legend. Returns the card's bottom.
    fn admin_heatmap_card(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        year: &HeatmapYear,
        top: f64,
    ) -> f64 {
        let x = ADMIN_CONTENT_X;
        let w = ADMIN_CONTENT_RIGHT - ADMIN_CONTENT_X;
        let ix = x + ADMIN_UI_CARD_INSET;
        let iw = w - ADMIN_UI_CARD_INSET * 2.0;
        let card_h = 331.0;
        Self::admin_body_card(nodes, x, top, w, card_h, z_admin(2));
        nodes.push(text_node(
            "Total Activity",
            ix,
            top + 24.0,
            14.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        Self::admin_icon_slot(
            nodes,
            ix + self.measure_width_at("Total Activity", 14.0) + 14.0,
            top + 34.0,
            6.0,
            z_admin(3),
        );
        nodes.push(text_node_weighted(
            &grouped(year.total as i64),
            ix,
            top + 44.0,
            24.0,
            COLOR_TEXT,
            z_admin(3),
            None,
            700,
        ));
        let toggle_w = ["All", "Assistant", "Workflows"]
            .iter()
            .map(|label| self.measure_width_at(label, 12.0) + 24.0)
            .sum::<f64>()
            + 8.0;
        self.admin_quick_select(
            nodes,
            &["All", "Assistant", "Workflows"],
            Some(0),
            ix + iw - toggle_w,
            top + 24.0,
        );
        // The grid, centered in the content (cell 12 + gap 3).
        const PITCH: f64 = 15.0;
        let grid_w = 16.0 + year.weeks as f64 * PITCH;
        let gx = ix + ((iw - grid_w) / 2.0).max(0.0);
        let labels_y = top + 108.0;
        let cells_x = gx + 16.0;
        let cells_y = labels_y + 20.0;
        for (index, (label, week)) in year.month_labels.iter().enumerate() {
            let next = year
                .month_labels
                .get(index + 1)
                .map(|(_, w)| *w)
                .unwrap_or(year.weeks);
            if ((next - week) as f64) * PITCH >= 30.0 {
                nodes.push(text_node(
                    label,
                    cells_x + *week as f64 * PITCH,
                    labels_y,
                    12.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
            }
        }
        for (row, label) in [(1usize, "M"), (3, "W"), (5, "F")] {
            nodes.push(text_node(
                label,
                gx,
                cells_y + row as f64 * PITCH - 3.0,
                12.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
        }
        for (week, dow, total) in &year.cells {
            nodes.push(rounded(
                cells_x + *week as f64 * PITCH,
                cells_y + *dow as f64 * PITCH,
                12.0,
                12.0,
                2.0,
                heatmap_color(*total, year.max),
                Rgba::TRANSPARENT,
                0.0,
                z_admin(3),
            ));
        }
        // The stats row.
        let stats_y = cells_y + 7.0 * PITCH + 24.0;
        nodes.push(SceneNode::Rect {
            x: ix,
            y: stats_y,
            width: iw,
            height: 1.0,
            color_rgba: COLOR_BORDER,
            z_index: z_admin(3),
        });
        let mut sx = ix;
        let stats = [
            (
                "Most Active Month",
                year.most_active_month
                    .clone()
                    .unwrap_or_else(|| "-".to_string()),
            ),
            (
                "Most Active Day",
                year.most_active_day
                    .map(|day| {
                        let (y, ..) = utc_civil(day as f64 * 86_400_000.0);
                        format!("{}, {y}", month_day(day))
                    })
                    .unwrap_or_else(|| "-".to_string()),
            ),
            ("Longest Streak", format!("{}d", year.longest_streak)),
            ("Current Streak", format!("{}d", year.current_streak)),
        ];
        for (label, value) in &stats {
            nodes.push(text_node(
                label,
                sx,
                stats_y + 17.0,
                12.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
            nodes.push(text_node_weighted(
                value,
                sx,
                stats_y + 35.0,
                14.0,
                COLOR_TEXT,
                z_admin(3),
                None,
                600,
            ));
            sx += self
                .measure_width_at(label, 12.0)
                .max(self.measure_width_at(value, 14.0))
                + 32.0;
        }
        let legend_y = stats_y + 38.0;
        let mut lx = ix + iw - 44.0;
        let more_w = self.measure_width_at("More", 12.0);
        lx -= more_w;
        nodes.push(text_node(
            "More",
            lx,
            legend_y - 3.0,
            12.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        for level in [4.0, 3.0, 2.0, 1.0, 0.0] {
            lx -= 16.0;
            let fill = if level == 0.0 {
                heatmap_color(0.0, 4.0)
            } else {
                heatmap_color(level - 0.01, 4.0)
            };
            nodes.push(rounded(
                lx,
                legend_y,
                12.0,
                12.0,
                2.0,
                fill,
                Rgba::TRANSPARENT,
                0.0,
                z_admin(3),
            ));
        }
        let fewer_w = self.measure_width_at("Fewer", 12.0);
        nodes.push(text_node(
            "Fewer",
            lx - 4.0 - fewer_w,
            legend_y - 3.0,
            12.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        Self::admin_icon_slot(nodes, ix + iw - 16.0, legend_y + 6.0, 6.0, z_admin(3));
        top + card_h
    }

    /// UsageLeaderboard: the header + export, the top ten by messages
    /// (React's default sort), and the count footer. Returns the card's
    /// bottom.
    fn admin_leaderboard_card(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        users: &[LeaderboardUser],
        top: f64,
    ) -> f64 {
        let x = ADMIN_CONTENT_X;
        let w = ADMIN_CONTENT_RIGHT - ADMIN_CONTENT_X;
        let ix = x + ADMIN_UI_CARD_INSET;
        let iw = w - ADMIN_UI_CARD_INSET * 2.0;
        let mut body: Vec<SceneNode> = Vec::new();
        body.push(text_node(
            "Usage Leaderboard",
            ix,
            top + 24.0 + center_text(32.0, 14.0),
            14.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        let export_w = self.admin_button_width("Export CSV");
        self.admin_button(
            &mut body,
            "Export CSV",
            ix + iw - export_w,
            top + 24.0,
            false,
            z_admin(3),
        );
        let mut sorted: Vec<&LeaderboardUser> = users.iter().collect();
        sorted.sort_by_key(|user| std::cmp::Reverse(user.message_count));
        let columns = admin_columns(
            ix,
            iw,
            &[
                ("", Some(32.0), false),
                ("User", None, false),
                ("Favorite Model", Some(260.0), false),
                ("Assistant Messages", Some(190.0), true),
                ("Assistant Sessions", Some(190.0), true),
                ("Files Uploaded", Some(170.0), true),
            ],
        );
        let mut y = top + 24.0 + 32.0 + 8.0 + 24.0;
        self.admin_table_header(&mut body, &columns, y, z_admin(3));
        y += 41.0;
        const ROW_H: f64 = 52.0;
        for (rank, user) in sorted.iter().take(10).enumerate() {
            if self.admin_row_visible(y, ROW_H) {
                let text_y = y + center_text(ROW_H, 14.0);
                body.push(text_node_weighted(
                    &format!("{}", rank + 1),
                    columns[0].x + 8.0,
                    text_y,
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                    500,
                ));
                let user_col = &columns[1];
                Self::admin_avatar(
                    &mut body,
                    user_col.x + 20.0,
                    y + ROW_H / 2.0,
                    12.0,
                    user.name.as_deref(),
                    &user.email,
                    z_admin(3),
                );
                let display = user
                    .name
                    .clone()
                    .unwrap_or_else(|| user.email.split('@').next().unwrap_or("").to_string());
                body.push(text_node_weighted(
                    &display,
                    user_col.x + 40.0,
                    y + 8.0,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                    Some(user_col.w - 48.0),
                    500,
                ));
                body.push(text_node(
                    &user.email,
                    user_col.x + 40.0,
                    y + 28.0,
                    12.0,
                    COLOR_MUTED,
                    z_admin(3),
                    Some(user_col.w - 48.0),
                ));
                let model = user
                    .favorite_model
                    .clone()
                    .unwrap_or_else(|| "—".to_string());
                body.push(text_node_weighted(
                    &model,
                    columns[2].x + 8.0,
                    y + center_text(ROW_H, 12.0),
                    12.0,
                    COLOR_TEXT,
                    z_admin(3),
                    Some(columns[2].w - 16.0),
                    500,
                ));
                self.admin_cell(
                    &mut body,
                    &columns[3],
                    &grouped(user.message_count),
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                );
                self.admin_cell(
                    &mut body,
                    &columns[4],
                    &grouped(user.session_count),
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                );
                self.admin_cell(
                    &mut body,
                    &columns[5],
                    &grouped(user.file_count),
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                );
                Self::admin_row_rule(&mut body, &columns, y + ROW_H, z_admin(3));
            }
            y += ROW_H;
        }
        if users.is_empty() {
            self.admin_empty_row(
                &mut body,
                "No usage data for this period.",
                ix,
                iw,
                y,
                z_admin(3),
            );
            y += 84.0;
        }
        body.push(text_node(
            &format!("Top {} of {} Members", users.len().min(10), users.len()),
            ix,
            y + 16.0,
            14.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        y += 16.0 + 20.0 + ADMIN_UI_CARD_INSET;
        nodes.push(rounded(
            x,
            top,
            w,
            y - top,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        nodes.extend(body);
        y
    }

    /// UsageLeaderboardSkeleton under the landed charts (its boundary
    /// still streaming). Returns the card's bottom.
    fn admin_leaderboard_skeleton(nodes: &mut Vec<SceneNode>, top: f64) -> f64 {
        let x = ADMIN_CONTENT_X;
        let w = ADMIN_CONTENT_RIGHT - ADMIN_CONTENT_X;
        Self::admin_body_card(nodes, x, top, w, 480.0, z_admin(2));
        Self::admin_skeleton_rect(nodes, x + 16.0, top + 16.0, 160.0, 24.0, z_admin(3));
        Self::admin_skeleton_rect(nodes, x + 16.0, top + 56.0, w - 32.0, 40.0, z_admin(3));
        for row in 0..8 {
            nodes.push(SceneNode::Circle {
                cx: x + 32.0,
                cy: top + 112.0 + 52.0 * row as f64 + 16.0,
                radius: 16.0,
                fill_rgba: COLOR_TRACK,
                stroke_rgba: Rgba::TRANSPARENT,
                stroke_width: 0.0,
                stroke_align: StrokeAlign::Inside,
                z_index: z_admin(3),
            });
        }
        top + 480.0
    }
}

// ── the usage page (usage-page-server.tsx) ──────────────────────────────────

/// spendUsageTypeForModel → SPEND_USAGE_TYPE_LABEL (getUsageTypeLabel).
fn usage_type_label(model: &str) -> &'static str {
    let normalized = model.to_lowercase();
    if normalized.starts_with("nomic-parse") {
        "Indexing"
    } else if normalized == "in region computer usage" || normalized == "general computer usage" {
        "Computer"
    } else {
        "Assistant"
    }
}

/// The daily chart's seriesColor: the type palette, else the vendor's hue
/// shaded by React's name hash (JS's int32 shift semantics), else a
/// muted hue.
fn series_color(name: &str, vendor: Option<&str>) -> Rgba {
    match name {
        "Indexing" => return Rgba(0x3B, 0x82, 0xF6, 255),
        "Assistant" => return Rgba(0x8B, 0x5C, 0xF6, 255),
        "Computer" => return Rgba(0x10, 0xB9, 0x81, 255),
        _ => {}
    }
    let to_int32 = |value: f64| -> i32 {
        let wrapped = (value as i128).rem_euclid(1 << 32);
        (if wrapped >= 1 << 31 {
            wrapped - (1 << 32)
        } else {
            wrapped
        }) as i32
    };
    let mut hash = 0.0_f64;
    for unit in name.encode_utf16() {
        let shifted = to_int32(hash).wrapping_shl(5) as f64;
        hash = unit as f64 + (shifted - hash);
    }
    let hash = hash.abs() as i64;
    let (hue, saturation, lightness) = match vendor {
        Some("anthropic") => (18.0, 0.60, (45 + hash % 30) as f64 / 100.0),
        Some("google") => (217.0, 0.60, (45 + hash % 30) as f64 / 100.0),
        Some("openai") => (160.0, 0.60, (45 + hash % 30) as f64 / 100.0),
        _ => ((hash % 360) as f64, 0.15, 0.60),
    };
    hsl_to_rgba(hue, saturation, lightness)
}

fn hsl_to_rgba(hue: f64, saturation: f64, lightness: f64) -> Rgba {
    let c = (1.0 - (2.0 * lightness - 1.0).abs()) * saturation;
    let h = hue / 60.0;
    let x = c * (1.0 - (h % 2.0 - 1.0).abs());
    let (r, g, b) = match h as i64 {
        0 => (c, x, 0.0),
        1 => (x, c, 0.0),
        2 => (0.0, c, x),
        3 => (0.0, x, c),
        4 => (x, 0.0, c),
        _ => (c, 0.0, x),
    };
    let m = lightness - c / 2.0;
    let channel = |v: f64| ((v + m) * 255.0).round().clamp(0.0, 255.0) as u8;
    Rgba(channel(r), channel(g), channel(b), 255)
}

/// formatCurrencyRounded: "$1,235".
fn currency_rounded(value: f64) -> String {
    let rounded = value.round() as i64;
    if rounded < 0 {
        format!("-${}", grouped(-rounded))
    } else {
        format!("${}", grouped(rounded))
    }
}

/// The usage-events Date cell (FormattedDate month short, day 2-digit,
/// hour numeric, minute 2-digit): "Dec 03, 5:30 PM".
fn usage_event_stamp(iso: &str) -> String {
    match iso8601_to_epoch_ms(iso) {
        Some(ms) => {
            let (_, m, d, hh, mm, _) = utc_civil(ms);
            let (hour, meridiem) = match hh {
                0 => (12, "AM"),
                1..=11 => (hh, "AM"),
                12 => (12, "PM"),
                _ => (hh - 12, "PM"),
            };
            format!(
                "{} {d:02}, {hour}:{mm:02} {meridiem}",
                MONTHS_SHORT[(m - 1) as usize]
            )
        }
        None => String::new(),
    }
}

#[derive(Clone, Debug)]
struct UsageEventRow {
    stamp: String,
    user_email: Option<String>,
    type_label: &'static str,
    model: String,
    tokens: Option<f64>,
    cost: f64,
}

/// The DailyUsageChart's processed series (React's processedData): the
/// groups by total (desc) and, per day, each group's cumulative value.
#[derive(Clone, Debug, Default)]
struct DailySeries {
    days: Vec<i64>,
    groups: Vec<(String, Rgba)>,
    /// cumulative[day][group]
    cumulative: Vec<Vec<f64>>,
    max_cumulative: f64,
}

#[derive(Clone, Debug)]
struct UsagePage {
    organization_name: Option<String>,
    org_used: f64,
    org_included: f64,
    billing_frequency: String,
    period_label: String,
    reset_label: String,
    from_day: i64,
    to_day: i64,
    quick_select: Option<&'static str>,
    daily: DailySeries,
    by_user: Option<(Vec<(String, f64)>, String)>,
    events: Vec<UsageEventRow>,
    has_more_events: bool,
}

/// The billing-period day (BILLING_DAY: month short, day, year — UTC for a
/// utc_day boundary).
fn billing_day(iso: &str) -> String {
    format_date(iso)
}

/// formatDateString ("yyyy-MM-dd" → "Nov 14, 2026").
fn format_date_string(ymd: &str) -> String {
    epoch_day(ymd)
        .map(|day| {
            let (y, ..) = utc_civil(day as f64 * 86_400_000.0);
            format!("{}, {y}", month_day(day))
        })
        .unwrap_or_default()
}

/// Process the daily chart's points like React (spend metric, by model):
/// the UTC days across the range, the groups sorted by total, and each
/// group's running cumulative value per day.
fn daily_series(points: &[Value], start_day: i64, end_day: i64) -> DailySeries {
    let mut groups: Vec<(String, Option<String>, f64)> = Vec::new();
    let mut values: Vec<(i64, String, f64)> = Vec::new();
    for point in points {
        let (Some(day), Some(model)) = (
            str_field(point, "date").and_then(|date| epoch_day(&date)),
            str_field(point, "model"),
        ) else {
            continue;
        };
        let cost = num_field(point, "cost").unwrap_or(0.0);
        match groups.iter_mut().find(|(name, _, _)| *name == model) {
            Some((_, vendor, total)) => {
                *total += cost;
                *vendor = str_field(point, "vendor");
            }
            None => groups.push((model.clone(), str_field(point, "vendor"), cost)),
        }
        values.push((day, model, cost));
    }
    if groups.is_empty() {
        return DailySeries::default();
    }
    groups.sort_by(|a, b| b.2.partial_cmp(&a.2).unwrap_or(std::cmp::Ordering::Equal));
    let days: Vec<i64> = (start_day..=end_day).collect();
    let mut running = vec![0.0; groups.len()];
    let mut cumulative: Vec<Vec<f64>> = Vec::new();
    for day in &days {
        for (index, (name, _, _)) in groups.iter().enumerate() {
            running[index] += values
                .iter()
                .filter(|(d, model, _)| d == day && model == name)
                .map(|(_, _, cost)| *cost)
                .sum::<f64>();
        }
        cumulative.push(running.clone());
    }
    DailySeries {
        max_cumulative: running.iter().sum(),
        days,
        groups: groups
            .iter()
            .map(|(name, vendor, _)| (name.clone(), series_color(name, vendor.as_deref())))
            .collect(),
        cumulative,
    }
}

/// Parse the usage page's scan: the summary (with its org usage) is
/// required; the range, chart, by-user rows, and events ride along.
fn parse_usage_page(json: &str, now_ms: f64) -> Result<UsagePage, String> {
    let object = parse_object(json, "usage")?;
    let summary = object
        .get("summary")
        .filter(|summary| summary.is_object())
        .ok_or_else(|| "usage page data carries no summary".to_string())?;
    let org = summary
        .get("orgUsage")
        .filter(|org| org.is_object())
        .ok_or_else(|| "the usage summary carries no orgUsage".to_string())?;
    let range = object.get("dateRange").cloned().unwrap_or(Value::Null);
    let today = (now_ms / 86_400_000.0).floor() as i64;
    let from_day = str_field(&range, "from")
        .and_then(|from| epoch_day(&from))
        .unwrap_or(today - 30);
    let to_day = str_field(&range, "to")
        .and_then(|to| epoch_day(&to))
        .unwrap_or(today);
    // getActiveQuickSelect: a range ending today whose span is 1/7/~30 days.
    let span_days = match (
        str_field(&range, "from").and_then(|from| iso8601_to_epoch_ms(&from)),
        str_field(&range, "to").and_then(|to| iso8601_to_epoch_ms(&to)),
    ) {
        (Some(from), Some(to)) => ((to - from) / 86_400_000.0).round() as i64,
        _ => to_day - from_day,
    };
    let quick_select = if to_day == today {
        match span_days {
            1 => Some("1d"),
            7 => Some("7d"),
            29..=31 => Some("30d"),
            _ => None,
        }
    } else {
        None
    };
    let daily = object.get("daily").cloned().unwrap_or(Value::Null);
    let chart_start = str_field(&daily, "periodStart")
        .and_then(|at| epoch_day(&at))
        .unwrap_or(from_day);
    let chart_end = str_field(&daily, "periodEnd")
        .and_then(|at| epoch_day(&at))
        .unwrap_or(to_day);
    let points = daily
        .get("data")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    let by_user = object
        .get("usageByUser")
        .filter(|value| value.is_object())
        .map(|card| {
            let mut rows: Vec<(String, f64)> = card
                .get("rows")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .filter_map(|row| {
                    Some((
                        str_field(row, "userEmail")?,
                        num_field(row, "cost").unwrap_or(0.0),
                    ))
                })
                .collect();
            rows.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal));
            let label = format!(
                "{} - {}",
                format_date_string(&str_field(card, "periodStart").unwrap_or_default()),
                format_date_string(&str_field(card, "periodEnd").unwrap_or_default())
            );
            (rows, label)
        });
    let events = object.get("events").cloned().unwrap_or(Value::Null);
    let rows = events
        .get("initialEvents")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(|event| {
            let model = str_field(event, "model")?;
            if model == "chat-title-generator" {
                return None;
            }
            Some(UsageEventRow {
                stamp: usage_event_stamp(&str_field(event, "timestamp").unwrap_or_default()),
                user_email: str_field(event, "user_email").filter(|email| !email.is_empty()),
                type_label: usage_type_label(&model),
                model,
                tokens: num_field(event, "tokens"),
                cost: num_field(event, "cost").unwrap_or(0.0),
            })
        })
        .collect();
    Ok(UsagePage {
        organization_name: object
            .get("organizationName")
            .and_then(Value::as_str)
            .map(str::to_string)
            .filter(|name| !name.is_empty()),
        org_used: num_field(org, "used").unwrap_or(0.0),
        org_included: num_field(org, "includedAmount").unwrap_or(0.0),
        billing_frequency: str_field(summary, "billingFrequency")
            .unwrap_or_else(|| "Monthly".to_string()),
        period_label: format!(
            "{} – {}",
            billing_day(&str_field(summary, "periodStart").unwrap_or_default()),
            billing_day(&str_field(summary, "periodEnd").unwrap_or_default())
        ),
        reset_label: format!(
            "Resets {}",
            billing_day(&str_field(summary, "resetDate").unwrap_or_default())
        ),
        from_day,
        to_day,
        quick_select,
        daily: daily_series(&points, chart_start, chart_end),
        by_user,
        events: rows,
        has_more_events: events
            .get("initialNextCursor")
            .and_then(Value::as_str)
            .is_some(),
    })
}

impl AppInteractions {
    /// Admin data lanes: the portable core behind `apply_admin_usage_data`
    /// (the range's quick-select rides `now_ms`). Returns the event rows.
    pub(super) fn apply_admin_usage_data_core(
        &mut self,
        page_json: &str,
        now_ms: f64,
    ) -> Result<u32, String> {
        let parsed = parse_usage_page(page_json, now_ms)?;
        let count = parsed.events.len() as u32;
        self.admin_pages.usage = Some(parsed);
        self.admin_pages.generation += 1;
        Ok(count)
    }

    /// The usage page's body (space-y-6): the organization name, the
    /// summary cards, the range controls, the daily chart, the by-user
    /// card (the business-plan gate), and the events table; React's
    /// UsagePageSkeleton until the scan lands.
    pub(super) fn admin_usage_page_body(&mut self) -> Vec<SceneNode> {
        let Some(page) = self.admin_pages.usage.clone() else {
            return Self::admin_titled_page_body("Usage", None, Self::admin_usage_skeleton_body());
        };
        let mut nodes: Vec<SceneNode> = Vec::new();
        Self::admin_page_title(&mut nodes, "Usage", None, z_admin(2));
        let x = ADMIN_CONTENT_X;
        let w = ADMIN_CONTENT_RIGHT - ADMIN_CONTENT_X;
        let mut y = ADMIN_CARDS_TOP;
        if let Some(name) = &page.organization_name {
            nodes.push(text_node(name, x, y, 14.0, COLOR_TEXT, z_admin(3), None));
            y += 20.0 + 24.0;
        }
        // UsageSummaryCards: the billing line + the org usage card.
        let mut lx = x;
        for (text, color) in [
            ("Billing Period:", COLOR_MUTED),
            (page.billing_frequency.as_str(), COLOR_TEXT),
            ("·", COLOR_MUTED),
            (page.period_label.as_str(), COLOR_TEXT),
        ] {
            if color == COLOR_TEXT {
                nodes.push(text_node_weighted(
                    text,
                    lx,
                    y,
                    14.0,
                    color,
                    z_admin(3),
                    None,
                    500,
                ));
            } else {
                nodes.push(text_node(text, lx, y, 14.0, color, z_admin(3), None));
            }
            lx += self.measure_width_at(text, 14.0) + 6.0;
        }
        y += 20.0 + 8.0;
        let card_h = 118.0;
        Self::admin_body_card(&mut nodes, x, y, w, card_h, z_admin(2));
        let ix = x + ADMIN_UI_CARD_INSET;
        nodes.push(text_node_weighted(
            "Organization included usage",
            ix,
            y + 12.0,
            14.0,
            COLOR_MUTED,
            z_admin(3),
            None,
            500,
        ));
        let used = format_usd(page.org_used);
        let total = format_usd(page.org_included);
        nodes.push(text_node_weighted(
            &used,
            ix,
            y + 38.0,
            20.0,
            COLOR_TEXT,
            z_admin(3),
            None,
            600,
        ));
        let mut ax = ix + self.measure_width_at(&used, 20.0) + 6.0;
        nodes.push(text_node_weighted(
            "/",
            ax,
            y + 38.0,
            20.0,
            COLOR_MUTED,
            z_admin(3),
            None,
            600,
        ));
        ax += self.measure_width_at("/", 20.0) + 6.0;
        nodes.push(text_node_weighted(
            &total,
            ax,
            y + 38.0,
            20.0,
            COLOR_MUTED,
            z_admin(3),
            None,
            600,
        ));
        let percent = if page.org_included > 0.0 {
            (page.org_used / page.org_included * 100.0).min(100.0)
        } else {
            0.0
        };
        Self::admin_progress(&mut nodes, ix, y + 76.0, w - 48.0, 6.0, percent, z_admin(3));
        nodes.push(text_node(
            &page.reset_label,
            ix,
            y + 90.0,
            12.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        y += card_h + 24.0;
        // UsageRangeControls.
        let range = formatted_date_range(page.from_day, page.to_day);
        let range_w = self.measure_width_at(&range, 13.0) + 44.0;
        nodes.push(rounded(
            x,
            y,
            range_w,
            32.0,
            6.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(3),
        ));
        nodes.push(text_node(
            &range,
            x + 12.0,
            y + center_text(32.0, 13.0),
            13.0,
            COLOR_TEXT,
            z_admin(4),
            None,
        ));
        nodes.push(text_node(
            "v",
            x + range_w - 20.0,
            y + 9.0,
            10.0,
            COLOR_MUTED,
            z_admin(4),
            None,
        ));
        let active = ["1d", "7d", "30d"]
            .iter()
            .position(|option| page.quick_select == Some(*option));
        self.admin_quick_select(
            &mut nodes,
            &["1d", "7d", "30d"],
            active,
            x + range_w + 12.0,
            y - 2.0,
        );
        y += 32.0 + 24.0;
        y = self.admin_daily_usage_card(&mut nodes, &page.daily, y) + 24.0;
        if let Some((rows, label)) = &page.by_user {
            y = self.admin_usage_by_user_card(&mut nodes, rows, label, y) + 24.0;
        }
        y = self.admin_usage_events_card(&mut nodes, &page, y);
        self.admin_pages.content_bottom = y;
        nodes
    }

    /// DailyUsageChart: the header + the view/metric selects, the stacked
    /// cumulative spend (React's areaY, painted as per-day stacked columns
    /// — scene v0 has no path nodes), and the legend; React's empty copy
    /// with no points. Returns the card's bottom.
    fn admin_daily_usage_card(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        series: &DailySeries,
        top: f64,
    ) -> f64 {
        let x = ADMIN_CONTENT_X;
        let w = ADMIN_CONTENT_RIGHT - ADMIN_CONTENT_X;
        let ix = x + ADMIN_UI_CARD_INSET;
        let iw = w - ADMIN_UI_CARD_INSET * 2.0;
        let mut body: Vec<SceneNode> = Vec::new();
        body.push(text_node_weighted(
            "Daily Usage",
            ix,
            top + 24.0,
            18.0,
            COLOR_TEXT,
            z_admin(3),
            None,
            600,
        ));
        body.push(text_node(
            "Usage per day (UTC) across the selected range",
            ix,
            top + 54.0,
            14.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        self.admin_select(
            &mut body,
            "Spend",
            ix + iw - 100.0,
            top + 30.0,
            100.0,
            z_admin(3),
        );
        let view_w = self.admin_select_width("By Model");
        self.admin_select(
            &mut body,
            "By Model",
            ix + iw - 100.0 - 8.0 - view_w,
            top + 30.0,
            view_w,
            z_admin(3),
        );
        let plot_top = top + 24.0 + 52.0 + 24.0;
        let bottom;
        if series.groups.is_empty() {
            Self::admin_centered_paragraph(
                &mut body,
                "No usage data for this range",
                ix,
                plot_top + 150.0,
                iw,
                14.0,
                COLOR_MUTED,
                400,
            );
            bottom = plot_top + 320.0 + ADMIN_UI_CARD_INSET;
        } else {
            const MARGIN_LEFT: f64 = 60.0;
            const MARGIN_RIGHT: f64 = 40.0;
            const MARGIN_TOP: f64 = 20.0;
            const MARGIN_BOTTOM: f64 = 70.0;
            let chart_h = 320.0 - MARGIN_TOP - MARGIN_BOTTOM;
            let left = ix + MARGIN_LEFT;
            let span = iw - MARGIN_LEFT - MARGIN_RIGHT;
            let y_max = (series.max_cumulative * 1.15).max(1e-9);
            let base = plot_top + MARGIN_TOP + chart_h;
            for tick in 0..=4 {
                let value = y_max * tick as f64 / 4.0;
                let ty = base - chart_h * value / y_max;
                body.push(SceneNode::Rect {
                    x: left,
                    y: ty,
                    width: span,
                    height: 1.0,
                    color_rgba: COLOR_BORDER,
                    z_index: z_admin(3),
                });
                let label = currency_rounded(value);
                let lw = self.measure_width_at(&label, 12.0);
                body.push(text_node(
                    &label,
                    left - 8.0 - lw,
                    ty - 8.0,
                    12.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
            }
            let days = series.days.len().max(1) as f64;
            let column_w = (span / days - 1.0).max(1.0);
            for (index, stack) in series.cumulative.iter().enumerate() {
                let cx = left + span * index as f64 / days;
                let mut y0 = 0.0;
                for (group, value) in stack.iter().enumerate() {
                    if *value <= 0.0 {
                        continue;
                    }
                    let y1 = y0 + value;
                    let top_y = base - chart_h * y1 / y_max;
                    let h = chart_h * value / y_max;
                    let mut color = series.groups[group].1;
                    color.3 = 217;
                    body.push(SceneNode::Rect {
                        x: cx,
                        y: top_y,
                        width: column_w,
                        height: h,
                        color_rgba: color,
                        z_index: z_admin(4),
                    });
                    y0 = y1;
                }
            }
            let picks = if series.days.len() == 1 {
                vec![0]
            } else {
                vec![0, series.days.len() / 2, series.days.len() - 1]
            };
            for index in picks {
                let label = month_day(series.days[index]);
                body.push(text_node(
                    &label,
                    left + span * index as f64 / days,
                    base + 8.0,
                    12.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
            }
            body.push(text_node(
                "Cumulative Spend",
                left - MARGIN_LEFT + 4.0,
                plot_top,
                12.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
            // The legend (the first eight groups + the overflow count).
            let mut lx = ix;
            let legend_y = plot_top + 320.0 + 16.0;
            for (name, color) in series.groups.iter().take(8) {
                body.push(rounded(
                    lx,
                    legend_y + 2.0,
                    12.0,
                    12.0,
                    2.0,
                    *color,
                    Rgba::TRANSPARENT,
                    0.0,
                    z_admin(3),
                ));
                body.push(text_node(
                    name,
                    lx + 18.0,
                    legend_y,
                    12.0,
                    COLOR_MUTED,
                    z_admin(3),
                    Some(180.0),
                ));
                lx += 18.0 + self.measure_width_at(name, 12.0).min(180.0) + 16.0;
            }
            if series.groups.len() > 8 {
                body.push(text_node(
                    &format!("+{} more", series.groups.len() - 8),
                    lx,
                    legend_y,
                    12.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
            }
            bottom = legend_y + 16.0 + ADMIN_UI_CARD_INSET;
        }
        nodes.push(rounded(
            x,
            top,
            w,
            bottom - top,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        nodes.extend(body);
        bottom
    }

    /// UsageByUserCard: the period label, the top ten by cost (Show
    /// more... past ten), and the Total row. Returns the card's bottom.
    fn admin_usage_by_user_card(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        rows: &[(String, f64)],
        label: &str,
        top: f64,
    ) -> f64 {
        let x = ADMIN_CONTENT_X;
        let w = ADMIN_CONTENT_RIGHT - ADMIN_CONTENT_X;
        let ix = x + ADMIN_UI_CARD_INSET;
        let iw = w - ADMIN_UI_CARD_INSET * 2.0;
        let mut body: Vec<SceneNode> = Vec::new();
        body.push(text_node_weighted(
            "By User",
            ix,
            top + 24.0,
            18.0,
            COLOR_TEXT,
            z_admin(3),
            None,
            600,
        ));
        body.push(text_node(
            label,
            ix,
            top + 52.0,
            14.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        let columns = admin_columns(
            ix,
            iw,
            &[("User", None, false), ("Cost", Some(200.0), true)],
        );
        let mut y = top + 24.0 + 48.0 + 24.0;
        self.admin_table_header(&mut body, &columns, y, z_admin(3));
        y += 41.0;
        const ROW_H: f64 = 52.0;
        if rows.is_empty() {
            self.admin_empty_row(
                &mut body,
                "No usage data for this period",
                ix,
                iw,
                y,
                z_admin(3),
            );
            y += 84.0;
        } else {
            for (email, cost) in rows.iter().take(10) {
                if self.admin_row_visible(y, ROW_H) {
                    let text_y = y + center_text(ROW_H, 14.0);
                    self.admin_cell(
                        &mut body,
                        &columns[0],
                        email,
                        text_y,
                        14.0,
                        COLOR_TEXT,
                        z_admin(3),
                    );
                    self.admin_cell(
                        &mut body,
                        &columns[1],
                        &format_usd(*cost),
                        text_y,
                        14.0,
                        COLOR_TEXT,
                        z_admin(3),
                    );
                    Self::admin_row_rule(&mut body, &columns, y + ROW_H, z_admin(3));
                }
                y += ROW_H;
            }
            if rows.len() > 10 {
                body.push(text_node(
                    "Show more...",
                    ix + 8.0,
                    y + center_text(ROW_H, 14.0),
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
                y += ROW_H;
            }
            let total: f64 = rows.iter().map(|(_, cost)| *cost).sum();
            let text_y = y + center_text(ROW_H, 14.0);
            body.push(SceneNode::Rect {
                x: ix,
                y,
                width: iw,
                height: 2.0,
                color_rgba: COLOR_BORDER,
                z_index: z_admin(3),
            });
            body.push(text_node_weighted(
                "Total",
                ix + 8.0,
                text_y,
                14.0,
                COLOR_TEXT,
                z_admin(3),
                None,
                600,
            ));
            let total_text = format_usd(total);
            let tw = self.measure_width_at(&total_text, 14.0);
            body.push(text_node_weighted(
                &total_text,
                ix + iw - 8.0 - tw,
                text_y,
                14.0,
                COLOR_TEXT,
                z_admin(3),
                None,
                600,
            ));
            y += ROW_H;
        }
        y += ADMIN_UI_CARD_INSET;
        nodes.push(rounded(
            x,
            top,
            w,
            y - top,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        nodes.extend(body);
        y
    }

    /// UsageEventsTable: the export trigger, the Date/User/Type/Model/
    /// Tokens/Cost rows, and the count footer once the cursor is spent.
    /// Returns the card's bottom.
    fn admin_usage_events_card(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        page: &UsagePage,
        top: f64,
    ) -> f64 {
        let x = ADMIN_CONTENT_X;
        let w = ADMIN_CONTENT_RIGHT - ADMIN_CONTENT_X;
        let ix = x + ADMIN_UI_CARD_INSET;
        let iw = w - ADMIN_UI_CARD_INSET * 2.0;
        let mut body: Vec<SceneNode> = Vec::new();
        let export_w = self.admin_button_width("Export CSV") + 16.0;
        self.admin_button(
            &mut body,
            "Export CSV",
            ix + iw - export_w,
            top + 24.0,
            false,
            z_admin(3),
        );
        body.push(text_node(
            "v",
            ix + iw - 18.0,
            top + 33.0,
            10.0,
            COLOR_MUTED,
            z_admin(4),
            None,
        ));
        let columns = admin_columns(
            ix,
            iw,
            &[
                ("Date", Some(200.0), false),
                ("User", Some(240.0), false),
                ("Type", Some(160.0), false),
                ("Model", None, false),
                ("Tokens", Some(160.0), true),
                ("Cost", Some(140.0), true),
            ],
        );
        let mut y = top + 24.0 + 32.0 + 16.0;
        self.admin_table_header(&mut body, &columns, y, z_admin(3));
        y += 41.0;
        const ROW_H: f64 = 52.0;
        if page.events.is_empty() {
            self.admin_empty_row(&mut body, "No usage events found", ix, iw, y, z_admin(3));
            y += 84.0;
        }
        for event in &page.events {
            if self.admin_row_visible(y, ROW_H) {
                let text_y = y + center_text(ROW_H, 14.0);
                self.admin_cell(
                    &mut body,
                    &columns[0],
                    &event.stamp,
                    text_y,
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                );
                let user = event.user_email.clone().unwrap_or_else(|| "-".to_string());
                self.admin_cell(
                    &mut body,
                    &columns[1],
                    &user,
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                );
                self.admin_badge(
                    &mut body,
                    event.type_label,
                    columns[2].x + 8.0,
                    y + (ROW_H - 22.0) / 2.0,
                    BadgeVariant::Secondary,
                    z_admin(3),
                );
                self.admin_cell(
                    &mut body,
                    &columns[3],
                    &event.model,
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                );
                let tokens = event
                    .tokens
                    .map(format_tokens)
                    .unwrap_or_else(|| "-".to_string());
                self.admin_cell(
                    &mut body,
                    &columns[4],
                    &tokens,
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                );
                self.admin_cell(
                    &mut body,
                    &columns[5],
                    &format_usd(event.cost),
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                );
                Self::admin_row_rule(&mut body, &columns, y + ROW_H, z_admin(3));
            }
            y += ROW_H;
        }
        y += 4.0;
        if !page.has_more_events && !page.events.is_empty() {
            let count = page.events.len();
            let label = format!("{count} event{} total", if count == 1 { "" } else { "s" });
            Self::admin_centered_paragraph(
                &mut body,
                &label,
                ix,
                y + 16.0,
                iw,
                12.0,
                COLOR_MUTED,
                400,
            );
            y += 48.0;
        }
        y += ADMIN_UI_CARD_INSET;
        nodes.push(rounded(
            x,
            top,
            w,
            y - top,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        nodes.extend(body);
        y
    }
}

// ── the parsing page (indexing-spend-analytics.tsx) ─────────────────────────

#[derive(Clone, Debug)]
struct ParseEventRow {
    stamp: String,
    user_label: String,
    user_email_line: Option<String>,
    file_label: String,
    pages: f64,
    cost_usd: f64,
}

#[derive(Clone, Debug)]
struct ParsingPage {
    range: Option<(i64, i64)>,
    period: Option<String>,
    total_event_count: i64,
    current_page: i64,
    total_pages: i64,
    events: Vec<ParseEventRow>,
}

/// Parse the parsing page's scan: the event rows and their total
/// (required) plus the filter's range/period and the pager.
fn parse_parsing_page(json: &str) -> Result<ParsingPage, String> {
    let object = parse_object(json, "parsing")?;
    let events = object
        .get("events")
        .and_then(Value::as_array)
        .ok_or_else(|| "parsing page data carries no events array".to_string())?;
    let total_event_count = object
        .get("totalEventCount")
        .and_then(Value::as_i64)
        .ok_or_else(|| "parsing page data carries no totalEventCount".to_string())?;
    let range = object
        .get("currentDateRange")
        .filter(|range| range.is_object())
        .and_then(|range| {
            Some((
                epoch_day(&str_field(range, "from")?)?,
                epoch_day(&str_field(range, "to")?)?,
            ))
        });
    Ok(ParsingPage {
        range,
        period: object
            .get("currentPeriod")
            .and_then(Value::as_str)
            .map(str::to_string),
        total_event_count,
        current_page: object
            .get("currentEventsPage")
            .and_then(Value::as_i64)
            .unwrap_or(1),
        total_pages: object
            .get("totalEventPages")
            .and_then(Value::as_i64)
            .unwrap_or(1),
        events: events
            .iter()
            .map(|event| {
                let name = str_field(event, "userName")
                    .filter(|name| name != "null null" && !name.is_empty());
                let email = str_field(event, "userEmail").filter(|email| !email.is_empty());
                ParseEventRow {
                    stamp: usage_event_stamp(&str_field(event, "createdAt").unwrap_or_default()),
                    user_label: name
                        .clone()
                        .or_else(|| email.clone())
                        .unwrap_or_else(|| "Unknown".to_string()),
                    user_email_line: name.and(email),
                    file_label: str_field(event, "fileName")
                        .unwrap_or_else(|| "Unknown file".to_string()),
                    pages: num_field(event, "pages").unwrap_or(0.0),
                    cost_usd: num_field(event, "costUsd").unwrap_or(0.0),
                }
            })
            .collect(),
    })
}

impl AppInteractions {
    /// Admin data lanes: the portable core behind `apply_admin_parsing_data`.
    /// Returns the event rows.
    pub(super) fn apply_admin_parsing_data_core(&mut self, page_json: &str) -> Result<u32, String> {
        let parsed = parse_parsing_page(page_json)?;
        let count = parsed.events.len() as u32;
        self.admin_pages.parsing = Some(parsed);
        self.admin_pages.generation += 1;
        Ok(count)
    }

    /// The parsing page's body: the breadcrumb header, the period filter,
    /// and the Parse Spend Events card; React's UsagePageSkeleton until the
    /// scan lands.
    pub(super) fn admin_parsing_page_body(&mut self) -> Vec<SceneNode> {
        let Some(page) = self.admin_pages.parsing.clone() else {
            return Self::admin_parsing_body();
        };
        let mut nodes: Vec<SceneNode> = Self::admin_parsing_body()
            .into_iter()
            .filter(|node| matches!(node, SceneNode::Text { y, .. } if *y < ADMIN_CARDS_TOP))
            .collect();
        let x = ADMIN_CONTENT_X;
        let w = ADMIN_CONTENT_RIGHT - ADMIN_CONTENT_X;
        let mut y = ADMIN_CARDS_TOP;
        // IndexingSpendPeriodFilter: the calendar button + the periods.
        let label = match page.range {
            Some((from, to)) => formatted_date_range(from, to),
            None => "All time".to_string(),
        };
        let button_w = self.measure_width_at(&label, 13.0) + 64.0;
        nodes.push(rounded(
            x,
            y,
            button_w,
            32.0,
            6.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(3),
        ));
        Self::admin_icon_slot(&mut nodes, x + 18.0, y + 16.0, 6.0, z_admin(4));
        nodes.push(text_node(
            &label,
            x + 34.0,
            y + center_text(32.0, 13.0),
            13.0,
            COLOR_TEXT,
            z_admin(4),
            None,
        ));
        nodes.push(text_node(
            "v",
            x + button_w - 20.0,
            y + 9.0,
            10.0,
            COLOR_MUTED,
            z_admin(4),
            None,
        ));
        let options = ["1d", "7d", "30d", "All"];
        let quick_w = options
            .iter()
            .map(|o| self.measure_width_at(o, 12.0) + 24.0)
            .sum::<f64>()
            + 8.0;
        let active = ["1d", "7d", "30d", "all"]
            .iter()
            .position(|p| page.period.as_deref() == Some(*p));
        self.admin_quick_select(&mut nodes, &options, active, x + w - quick_w, y - 2.0);
        y += 32.0 + 24.0;
        let top = y;
        let ix = x + ADMIN_UI_CARD_INSET;
        let iw = w - ADMIN_UI_CARD_INSET * 2.0;
        let mut body: Vec<SceneNode> = Vec::new();
        body.push(text_node_weighted(
            "Parse Spend Events",
            ix,
            top + 24.0,
            18.0,
            COLOR_TEXT,
            z_admin(3),
            None,
            600,
        ));
        body.push(text_node(
            "Individual parse spend events for this organization",
            ix,
            top + 54.0,
            14.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        let export_w = self.admin_button_width("Export CSV");
        self.admin_button(
            &mut body,
            "Export CSV",
            ix + iw - export_w,
            top + 24.0,
            false,
            z_admin(3),
        );
        let columns = admin_columns(
            ix,
            iw,
            &[
                ("Date", Some(200.0), false),
                ("User", Some(260.0), false),
                ("File", None, false),
                ("Pages", Some(140.0), true),
                ("Cost", Some(140.0), true),
            ],
        );
        let mut y = top + 24.0 + 52.0 + 24.0;
        self.admin_table_header(&mut body, &columns, y, z_admin(3));
        y += 41.0;
        const ROW_H: f64 = 56.0;
        if page.events.is_empty() {
            self.admin_empty_row(
                &mut body,
                "No parse spend events found for this date range.",
                ix,
                iw,
                y,
                z_admin(3),
            );
            y += 84.0;
        }
        for event in &page.events {
            if self.admin_row_visible(y, ROW_H) {
                let text_y = y + center_text(ROW_H, 14.0);
                self.admin_cell(
                    &mut body,
                    &columns[0],
                    &event.stamp,
                    text_y,
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                );
                match &event.user_email_line {
                    Some(email) => {
                        body.push(text_node(
                            &event.user_label,
                            columns[1].x + 8.0,
                            y + 9.0,
                            14.0,
                            COLOR_TEXT,
                            z_admin(3),
                            Some(columns[1].w - 16.0),
                        ));
                        body.push(text_node(
                            email,
                            columns[1].x + 8.0,
                            y + 30.0,
                            12.0,
                            COLOR_MUTED,
                            z_admin(3),
                            Some(columns[1].w - 16.0),
                        ));
                    }
                    None => self.admin_cell(
                        &mut body,
                        &columns[1],
                        &event.user_label,
                        text_y,
                        14.0,
                        COLOR_TEXT,
                        z_admin(3),
                    ),
                }
                self.admin_cell(
                    &mut body,
                    &columns[2],
                    &event.file_label,
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                );
                self.admin_cell(
                    &mut body,
                    &columns[3],
                    &grouped(event.pages as i64),
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                );
                self.admin_cell(
                    &mut body,
                    &columns[4],
                    &format_usd(event.cost_usd),
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                );
                Self::admin_row_rule(&mut body, &columns, y + ROW_H, z_admin(3));
            }
            y += ROW_H;
        }
        if page.total_event_count > 0 {
            y += 16.0;
            body.push(SceneNode::Rect {
                x: ix,
                y,
                width: iw,
                height: 1.0,
                color_rgba: COLOR_BORDER,
                z_index: z_admin(3),
            });
            y += 16.0;
            let count = page.total_event_count;
            body.push(text_node(
                &format!(
                    "{} event{} total",
                    grouped(count),
                    if count == 1 { "" } else { "s" }
                ),
                ix,
                y + center_text(32.0, 12.0),
                12.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
            let pager = format!("{} / {}", page.current_page, page.total_pages);
            let pager_w = self.measure_width_at(&pager, 14.0);
            let right = ix + iw;
            body.push(text_node(
                ">",
                right - 20.0,
                y + center_text(32.0, 13.0),
                13.0,
                if page.current_page < page.total_pages {
                    COLOR_TEXT
                } else {
                    COLOR_MUTED
                },
                z_admin(3),
                None,
            ));
            body.push(text_node(
                &pager,
                right - 40.0 - pager_w,
                y + center_text(32.0, 14.0),
                14.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
            body.push(text_node(
                "<",
                right - 40.0 - pager_w - 28.0,
                y + center_text(32.0, 13.0),
                13.0,
                if page.current_page > 1 {
                    COLOR_TEXT
                } else {
                    COLOR_MUTED
                },
                z_admin(3),
                None,
            ));
            y += 32.0;
        }
        y += ADMIN_UI_CARD_INSET;
        nodes.push(rounded(
            x,
            top,
            w,
            y - top,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        nodes.extend(body);
        self.admin_pages.content_bottom = y;
        nodes
    }
}

// ── the forecast page (forecast-page-server.tsx) ────────────────────────────

/// FORECAST_DRIVERS: the drivers' order, short labels, and colors.
const FORECAST_DRIVERS: [(&str, Rgba); 3] = [
    ("Assistant", Rgba(52, 120, 90, 255)),
    ("Workflows", Rgba(37, 99, 235, 255)),
    ("Indexing", Rgba(217, 119, 6, 255)),
];

/// A UserUsageStat: the total and its [assistant, workflow, parse] split.
#[derive(Clone, Copy, Debug, Default)]
struct UsageStat {
    total: f64,
    parts: [f64; 3],
}

fn parse_usage_stat(value: &Value) -> UsageStat {
    let components = value.get("components").cloned().unwrap_or(Value::Null);
    UsageStat {
        total: num_field(value, "totalUsd").unwrap_or(0.0),
        parts: [
            num_field(&components, "assistantUsd").unwrap_or(0.0),
            num_field(&components, "workflowUsd").unwrap_or(0.0),
            num_field(&components, "parseUsd").unwrap_or(0.0),
        ],
    }
}

/// One CadenceDistribution's low / typical / high and sample count.
#[derive(Clone, Copy, Debug, Default)]
struct Cadence {
    low: UsageStat,
    typical: UsageStat,
    high: UsageStat,
    sample_count: i64,
}

/// One histogram bin (binUsageSamples): its edges and the per-driver
/// dominant-driver head counts (the "By users" stack).
#[derive(Clone, Debug)]
struct UsageBin {
    low: f64,
    high: f64,
    users: [f64; 3],
}

#[derive(Clone, Debug)]
struct ForecastPage {
    active_users: i64,
    window_label: String,
    monthly: Option<Cadence>,
    weekly: Option<Cadence>,
    daily: Option<Cadence>,
    bins: Vec<UsageBin>,
    sample_count: usize,
    intensity: (f64, f64, String),
}

/// dominantDriver (ties: assistant > workflow > parse).
fn dominant_driver(parts: &[f64; 3]) -> usize {
    let mut best = 0;
    for index in 1..3 {
        if parts[index] > parts[best] {
            best = index;
        }
    }
    best
}

/// binUsageSamples at React's defaults (the log scale; sqrt-n bins
/// clamped to 6..16; the floor keeps a $0 sample on the first bin).
fn bin_usage_samples(samples: &[UsageStat]) -> Vec<UsageBin> {
    if samples.is_empty() {
        return Vec::new();
    }
    let totals: Vec<f64> = samples.iter().map(|s| s.total.max(0.0)).collect();
    let max = totals.iter().cloned().fold(0.0_f64, f64::max);
    if max <= 0.0 {
        let mut bin = UsageBin {
            low: 0.0,
            high: 0.0,
            users: [0.0; 3],
        };
        for sample in samples {
            bin.users[dominant_driver(&sample.parts)] += 1.0;
        }
        return vec![bin];
    }
    let count = ((samples.len() as f64).sqrt().round() as usize).clamp(6, 16);
    let min_positive = totals
        .iter()
        .cloned()
        .filter(|t| *t > 0.0)
        .fold(f64::INFINITY, f64::min);
    let lo = 0.01_f64.max(min_positive).log10();
    let hi = max.log10();
    let span = if hi - lo == 0.0 { 1.0 } else { hi - lo };
    let edges: Vec<f64> = (0..=count)
        .map(|i| 10f64.powf(lo + span * i as f64 / count as f64))
        .collect();
    let mut bins: Vec<UsageBin> = (0..count)
        .map(|i| UsageBin {
            low: edges[i],
            high: edges[i + 1],
            users: [0.0; 3],
        })
        .collect();
    for sample in samples {
        let total = sample.total.max(0.0);
        let mut index = 0;
        while index < count - 1 && total > edges[index + 1] {
            index += 1;
        }
        bins[index].users[dominant_driver(&sample.parts)] += 1.0;
    }
    bins
}

/// Parse the forecast page's scan: the distribution (with its cadences
/// array) is required; the fitted intensity rides along.
fn parse_forecast_page(json: &str) -> Result<ForecastPage, String> {
    let object = parse_object(json, "forecast")?;
    let distribution = object
        .get("distribution")
        .filter(|distribution| distribution.is_object())
        .ok_or_else(|| "forecast page data carries no distribution".to_string())?;
    let cadences = distribution
        .get("cadences")
        .and_then(Value::as_array)
        .ok_or_else(|| "the forecast distribution carries no cadences".to_string())?;
    let cadence = |name: &str| {
        cadences
            .iter()
            .find(|c| c.get("cadence").and_then(Value::as_str) == Some(name))
            .map(|c| Cadence {
                low: parse_usage_stat(c.get("low").unwrap_or(&Value::Null)),
                typical: parse_usage_stat(c.get("typical").unwrap_or(&Value::Null)),
                high: parse_usage_stat(c.get("high").unwrap_or(&Value::Null)),
                sample_count: c.get("sampleCount").and_then(Value::as_i64).unwrap_or(0),
            })
    };
    let samples: Vec<UsageStat> = distribution
        .get("monthlySamples")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .map(parse_usage_stat)
        .collect();
    let intensity = object
        .get("fitted")
        .and_then(|fitted| fitted.get("intensity"))
        .cloned()
        .unwrap_or(Value::Null);
    Ok(ForecastPage {
        active_users: distribution
            .get("activeUsers")
            .and_then(Value::as_i64)
            .unwrap_or(0),
        window_label: str_field(distribution, "windowLabel").unwrap_or_default(),
        monthly: cadence("monthly"),
        weekly: cadence("weekly"),
        daily: cadence("daily"),
        bins: bin_usage_samples(&samples),
        sample_count: samples.len(),
        intensity: (
            num_field(&intensity, "lowUsd").unwrap_or(0.0),
            num_field(&intensity, "highUsd").unwrap_or(0.0),
            str_field(&intensity, "source").unwrap_or_else(|| "assumption".to_string()),
        ),
    })
}

impl AppInteractions {
    /// Admin data lanes: the portable core behind `apply_admin_forecast_data`.
    /// Returns the monthly sample count.
    pub(super) fn apply_admin_forecast_data_core(
        &mut self,
        page_json: &str,
    ) -> Result<u32, String> {
        let parsed = parse_forecast_page(page_json)?;
        let count = parsed.sample_count as u32;
        self.admin_pages.forecast = Some(parsed);
        self.admin_pages.generation += 1;
        Ok(count)
    }

    /// The ComponentBar: the stat's driver split as one rounded bar.
    fn admin_component_bar(nodes: &mut Vec<SceneNode>, stat: &UsageStat, x: f64, y: f64, w: f64) {
        nodes.push(rounded(
            x,
            y,
            w,
            8.0,
            4.0,
            COLOR_TRACK,
            Rgba::TRANSPARENT,
            0.0,
            z_admin(3),
        ));
        let total: f64 = stat.parts.iter().sum();
        if total <= 0.0 {
            return;
        }
        let mut cursor = x;
        for (index, part) in stat.parts.iter().enumerate() {
            if *part <= 0.0 {
                continue;
            }
            let seg = w * part / total;
            nodes.push(SceneNode::Rect {
                x: cursor,
                y,
                width: seg,
                height: 8.0,
                color_rgba: FORECAST_DRIVERS[index].1,
                z_index: z_admin(4),
            });
            cursor += seg;
        }
    }

    /// The forecast page's body: ForecastUsageDistribution's card (the
    /// profiles, the monthly histogram with its markers, the fitted
    /// intensity) under the PageTitle; React's UsagePageSkeleton until the
    /// scan lands.
    pub(super) fn admin_forecast_page_body(&mut self) -> Vec<SceneNode> {
        const DESCRIPTION: &str =
            "See how AI spend is distributed across users, measured per active user-week and user-month.";
        let Some(page) = self.admin_pages.forecast.clone() else {
            return Self::admin_titled_page_body(
                "Forecast",
                Some(DESCRIPTION),
                Self::admin_usage_skeleton_body(),
            );
        };
        let mut nodes: Vec<SceneNode> = Vec::new();
        Self::admin_page_title(&mut nodes, "Forecast", Some(DESCRIPTION), z_admin(2));
        let x = ADMIN_CONTENT_X;
        let w = ADMIN_CONTENT_RIGHT - ADMIN_CONTENT_X;
        let top = ADMIN_CARDS_TOP;
        let ix = x + ADMIN_UI_CARD_INSET;
        let iw = w - ADMIN_UI_CARD_INSET * 2.0;
        let mut body: Vec<SceneNode> = Vec::new();
        body.push(text_node_weighted(
            "Historical usage across users",
            ix,
            top + 24.0,
            18.0,
            COLOR_TEXT,
            z_admin(3),
            None,
            600,
        ));
        Self::admin_icon_slot(
            &mut body,
            ix + self.measure_width_at("Historical usage across users", 18.0) + 14.0,
            top + 37.0,
            6.0,
            z_admin(3),
        );
        let description = format!(
            "Based on {} active user{} in the {}. Low / typical / high are the 10th / median / 90th percentile active user-periods.",
            page.active_users,
            if page.active_users == 1 { "" } else { "s" },
            page.window_label
        );
        body.push(text_node(
            &description,
            ix,
            top + 56.0,
            14.0,
            COLOR_MUTED,
            z_admin(3),
            Some(iw),
        ));
        let mut y = top + 56.0 + 20.0 + 24.0;
        let has_data = page.monthly.is_some_and(|monthly| monthly.sample_count > 0);
        if let (true, Some(monthly), Some(weekly), Some(daily)) =
            (has_data, page.monthly, page.weekly, page.daily)
        {
            // The three ProfileCards.
            let card_w = (iw - 32.0) / 3.0;
            let profiles = [
                (
                    "Low-usage user",
                    "10th percentile",
                    monthly.low,
                    weekly.low,
                    daily.low,
                ),
                (
                    "Typical user",
                    "median",
                    monthly.typical,
                    weekly.typical,
                    daily.typical,
                ),
                (
                    "High-usage user",
                    "90th percentile",
                    monthly.high,
                    weekly.high,
                    daily.high,
                ),
            ];
            for (index, (title, percentile, month, week, day)) in profiles.iter().enumerate() {
                let cx = ix + (card_w + 16.0) * index as f64;
                body.push(rounded(
                    cx,
                    y,
                    card_w,
                    150.0,
                    8.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    z_admin(3),
                ));
                let px = cx + 16.0;
                let pw = card_w - 32.0;
                body.push(text_node_weighted(
                    title,
                    px,
                    y + 16.0,
                    14.0,
                    COLOR_TEXT,
                    z_admin(4),
                    None,
                    500,
                ));
                let pct_w = self.measure_width_at(percentile, 12.0);
                body.push(text_node(
                    percentile,
                    px + pw - pct_w,
                    y + 18.0,
                    12.0,
                    COLOR_MUTED,
                    z_admin(4),
                    None,
                ));
                body.push(text_node_weighted(
                    &format_usd(month.total),
                    px,
                    y + 44.0,
                    24.0,
                    COLOR_TEXT,
                    z_admin(4),
                    None,
                    600,
                ));
                body.push(text_node(
                    "per active user-month",
                    px,
                    y + 76.0,
                    12.0,
                    COLOR_MUTED,
                    z_admin(4),
                    None,
                ));
                Self::admin_component_bar(&mut body, month, px, y + 102.0, pw);
                body.push(text_node(
                    &format!("Weekly {}", format_usd(week.total)),
                    px,
                    y + 118.0,
                    12.0,
                    COLOR_MUTED,
                    z_admin(4),
                    None,
                ));
                let daily_text = format!("Daily {}", format_usd(day.total));
                let daily_w = self.measure_width_at(&daily_text, 12.0);
                body.push(text_node(
                    &daily_text,
                    px + pw - daily_w,
                    y + 118.0,
                    12.0,
                    COLOR_MUTED,
                    z_admin(4),
                    None,
                ));
            }
            y += 150.0 + 24.0;
            // The histogram header: the title + its toggles, the legend.
            body.push(text_node_weighted(
                "Monthly spend distribution across users",
                ix,
                y + 4.0,
                14.0,
                COLOR_TEXT,
                z_admin(3),
                None,
                500,
            ));
            Self::admin_icon_slot(
                &mut body,
                ix + self.measure_width_at("Monthly spend distribution across users", 14.0) + 12.0,
                y + 14.0,
                5.0,
                z_admin(3),
            );
            let scale_w = ["Log", "Linear"]
                .iter()
                .map(|o| self.measure_width_at(o, 12.0) + 24.0)
                .sum::<f64>()
                + 8.0;
            let metric_w = ["By users", "By spend"]
                .iter()
                .map(|o| self.measure_width_at(o, 12.0) + 24.0)
                .sum::<f64>()
                + 8.0;
            self.admin_quick_select(
                &mut body,
                &["Log", "Linear"],
                Some(0),
                ix + iw - scale_w,
                y - 4.0,
            );
            self.admin_quick_select(
                &mut body,
                &["By users", "By spend"],
                Some(0),
                ix + iw - scale_w - 8.0 - metric_w,
                y - 4.0,
            );
            y += 32.0 + 8.0;
            let mut lx = ix;
            for (label, color) in FORECAST_DRIVERS {
                body.push(SceneNode::Circle {
                    cx: lx + 4.0,
                    cy: y + 8.0,
                    radius: 4.0,
                    fill_rgba: color,
                    stroke_rgba: Rgba::TRANSPARENT,
                    stroke_width: 0.0,
                    stroke_align: StrokeAlign::Inside,
                    z_index: z_admin(3),
                });
                body.push(text_node(
                    label,
                    lx + 14.0,
                    y,
                    12.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
                lx += 14.0 + self.measure_width_at(label, 12.0) + 16.0;
            }
            y += 16.0 + 8.0;
            y = self.admin_usage_histogram(&mut body, &page, &monthly, ix, y, iw);
            // The fitted intensity footer.
            y += 24.0;
            body.push(SceneNode::Rect {
                x: ix,
                y,
                width: iw,
                height: 1.0,
                color_rgba: COLOR_BORDER,
                z_index: z_admin(3),
            });
            y += 16.0;
            let range = format!(
                "{}–{}",
                currency_rounded(page.intensity.0),
                currency_rounded(page.intensity.1)
            );
            let source = match page.intensity.2.as_str() {
                "history" => ("Learned from your usage", BadgeVariant::Secondary),
                "blended" => ("Learning", BadgeVariant::Outline),
                _ => ("Estimate", BadgeVariant::Outline),
            };
            let mut fx = ix;
            for (text, color, weight) in [
                ("Forecast intensity assumption:", COLOR_MUTED, 400),
                (range.as_str(), COLOR_TEXT, 500),
                ("per active user-week", COLOR_MUTED, 400),
            ] {
                body.push(text_node_weighted(
                    text,
                    fx,
                    y + 1.0,
                    14.0,
                    color,
                    z_admin(3),
                    None,
                    weight,
                ));
                fx += self.measure_width_at(text, 14.0) + 5.0;
            }
            fx += 4.0;
            fx += self.admin_badge(&mut body, source.0, fx, y, source.1, z_admin(3)) + 8.0;
            body.push(text_node(
                &format!(
                    "— fitted from this distribution ({} active user-weeks).",
                    weekly.sample_count
                ),
                fx,
                y + 1.0,
                14.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
            y += 22.0;
        } else {
            body.push(text_node(
                &format!(
                    "No per-user usage recorded yet in the {}. The distribution will populate as users start spending.",
                    page.window_label
                ),
                ix,
                y,
                14.0,
                COLOR_MUTED,
                z_admin(3),
                Some(iw),
            ));
            y += 20.0;
        }
        y += ADMIN_UI_CARD_INSET;
        nodes.push(rounded(
            x,
            top,
            w,
            y - top,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        nodes.extend(body);
        self.admin_pages.content_bottom = y;
        nodes
    }

    /// UsageHistogram ("By users", log scale): the bins' dominant-driver
    /// stacks over the log axis, the P10 / Median / P90 markers. Returns
    /// the plot's bottom.
    fn admin_usage_histogram(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        page: &ForecastPage,
        monthly: &Cadence,
        x: f64,
        y: f64,
        w: f64,
    ) -> f64 {
        const HEIGHT: f64 = 240.0;
        const MARGIN_LEFT: f64 = 48.0;
        const MARGIN_BOTTOM: f64 = 40.0;
        const MARGIN_TOP: f64 = 48.0;
        let left = x + MARGIN_LEFT;
        let span = w - MARGIN_LEFT - 16.0;
        let base = y + HEIGHT - MARGIN_BOTTOM;
        let plot_h = HEIGHT - MARGIN_BOTTOM - MARGIN_TOP;
        let (Some(first), Some(last)) = (page.bins.first(), page.bins.last()) else {
            return y + HEIGHT;
        };
        let lo = first.low.max(0.01).log10();
        let hi = last.high.max(0.01).log10();
        let width = if hi - lo == 0.0 { 1.0 } else { hi - lo };
        let to_x = |usd: f64| left + span * ((usd.max(0.01).log10() - lo) / width).clamp(0.0, 1.0);
        let max_users = page
            .bins
            .iter()
            .map(|bin| bin.users.iter().sum::<f64>())
            .fold(0.0_f64, f64::max)
            .max(1.0);
        let ticks = max_users.min(4.0) as i64;
        for tick in 0..=ticks {
            let value = max_users * tick as f64 / ticks.max(1) as f64;
            let ty = base - plot_h * value / max_users;
            nodes.push(SceneNode::Rect {
                x: left,
                y: ty,
                width: span,
                height: 1.0,
                color_rgba: COLOR_BORDER,
                z_index: z_admin(3),
            });
            let label = format!("{}", value.round() as i64);
            let lw = self.measure_width_at(&label, 12.0);
            nodes.push(text_node(
                &label,
                left - 8.0 - lw,
                ty - 8.0,
                12.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
        }
        for bin in &page.bins {
            let bx = to_x(bin.low) + 0.5;
            let bw = (to_x(bin.high) - to_x(bin.low) - 1.0).max(1.0);
            let mut stacked = 0.0;
            for (driver, users) in bin.users.iter().enumerate() {
                if *users <= 0.0 {
                    continue;
                }
                let top_y = base - plot_h * (stacked + users) / max_users;
                nodes.push(SceneNode::Rect {
                    x: bx,
                    y: top_y,
                    width: bw,
                    height: plot_h * users / max_users,
                    color_rgba: FORECAST_DRIVERS[driver].1,
                    z_index: z_admin(4),
                });
                stacked += users;
            }
        }
        // The percentile markers (the staggered labels' dy).
        for (label, value, dy) in [
            ("P10", monthly.low.total, 2.0),
            ("Median", monthly.typical.total, 16.0),
            ("P90", monthly.high.total, 30.0),
        ] {
            let mx = to_x(value);
            nodes.push(SceneNode::Rect {
                x: mx,
                y: y + MARGIN_TOP - 4.0,
                width: 1.0,
                height: base - (y + MARGIN_TOP - 4.0),
                color_rgba: COLOR_TEXT,
                z_index: z_admin(5),
            });
            nodes.push(text_node(
                &format!("{label} {}", format_usd(value)),
                mx + 4.0,
                y + dy,
                11.0,
                COLOR_TEXT,
                z_admin(5),
                None,
            ));
        }
        nodes.push(text_node(
            "Monthly spend per active user (USD) →",
            left,
            base + 20.0,
            12.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        nodes.push(text_node(
            "Active user-months",
            x,
            y + MARGIN_TOP - 24.0,
            12.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        y + HEIGHT
    }
}

// ── the implementation page (implementation-overview-server.tsx) ────────────

#[derive(Clone, Debug)]
struct AttentionTask {
    title: String,
    blocked: bool,
    owner: Option<(Option<String>, String)>,
    owner_fallback: Option<String>,
    due_date: Option<String>,
    overdue: bool,
    stage: String,
}

#[derive(Clone, Debug)]
struct TimelineRow {
    label: String,
    end: String,
    left: f64,
    width: f64,
    fill: f64,
    tone: String,
}

#[derive(Clone, Debug)]
struct ImplementationPlan {
    target_date: String,
    days_left: i64,
    done: i64,
    total: i64,
    health: String,
    overridden: bool,
    note: Option<String>,
    overdue_count: i64,
    blocked_count: i64,
    due_soon_count: i64,
    additions: Vec<String>,
    timeline: Vec<TimelineRow>,
    ticks: Vec<(String, f64)>,
    today_fraction: f64,
    target_fraction: Option<f64>,
    attention: Vec<AttentionTask>,
    stages: Vec<(String, i64, i64)>,
    wins_count: i64,
    hours_saved: f64,
    annualized_hours: f64,
    win_items: Vec<(String, String, Option<f64>)>,
    cohorts_at_risk: Vec<(String, Vec<String>)>,
    cohort_count: i64,
}

#[derive(Clone, Debug)]
enum ImplementationPage {
    /// ImplementationEmptyState: the org name, the template count, and the
    /// date pickers' defaults (today, today + 112 days).
    Empty {
        organization_name: String,
        suggested_task_count: i64,
        start_day: i64,
    },
    Plan(Box<ImplementationPlan>),
}

/// The DatePicker's 'd MMM yyyy' ("31 Mar 2027").
fn date_picker_label(day: i64) -> String {
    let (y, m, d, ..) = utc_civil(day as f64 * 86_400_000.0);
    format!("{d} {} {y}", MONTHS_SHORT[(m - 1) as usize])
}

/// FormatDay (day numeric, month short, year numeric): "Mar 31, 2027".
fn format_day(ymd: &str) -> String {
    format_date_string(ymd)
}

/// formatHours: whole hours, grouped.
fn format_hours(hours: f64) -> String {
    grouped(hours.round() as i64)
}

/// Parse the implementation page's scan: the empty state's props, or the
/// plan's target and health cards (both required) with the rest of the
/// overview riding along.
fn parse_implementation_page(json: &str, now_ms: f64) -> Result<ImplementationPage, String> {
    let object = parse_object(json, "implementation")?;
    if let Some(empty) = object.get("empty").filter(|empty| !empty.is_null()) {
        if !empty.is_object() {
            return Err("the implementation empty state is not an object".to_string());
        }
        return Ok(ImplementationPage::Empty {
            organization_name: str_field(empty, "organizationName").unwrap_or_default(),
            suggested_task_count: empty
                .get("suggestedTaskCount")
                .and_then(Value::as_i64)
                .unwrap_or(0),
            start_day: (now_ms / 86_400_000.0).floor() as i64,
        });
    }
    let target = object
        .get("target")
        .filter(|target| target.is_object())
        .ok_or_else(|| "implementation page data carries no target card".to_string())?;
    let health = object
        .get("health")
        .filter(|health| health.is_object())
        .ok_or_else(|| "implementation page data carries no health card".to_string())?;
    let target_date = str_field(target, "targetDate")
        .ok_or_else(|| "the target card carries no targetDate".to_string())?;
    let timeline = object.get("timeline").cloned().unwrap_or(Value::Null);
    let wins = object.get("wins").cloned().unwrap_or(Value::Null);
    let array = |value: &Value, key: &str| {
        value
            .get(key)
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default()
    };
    Ok(ImplementationPage::Plan(Box::new(ImplementationPlan {
        target_date,
        days_left: target.get("daysLeft").and_then(Value::as_i64).unwrap_or(0),
        done: target.get("done").and_then(Value::as_i64).unwrap_or(0),
        total: target.get("total").and_then(Value::as_i64).unwrap_or(0),
        health: str_field(health, "health").unwrap_or_else(|| "GREEN".to_string()),
        overridden: bool_field(health, "overridden"),
        note: str_field(health, "note").filter(|note| !note.is_empty()),
        overdue_count: health
            .get("overdueCount")
            .and_then(Value::as_i64)
            .unwrap_or(0),
        blocked_count: health
            .get("blockedCount")
            .and_then(Value::as_i64)
            .unwrap_or(0),
        due_soon_count: health
            .get("dueSoonCount")
            .and_then(Value::as_i64)
            .unwrap_or(0),
        additions: object
            .get("templateUpdate")
            .map(|update| array(update, "additions"))
            .unwrap_or_default()
            .iter()
            .filter_map(|addition| str_field(addition, "title"))
            .collect(),
        timeline: array(&timeline, "rows")
            .iter()
            .filter_map(|row| {
                Some(TimelineRow {
                    label: str_field(row, "label")?,
                    end: str_field(row, "end").unwrap_or_default(),
                    left: num_field(row, "left").unwrap_or(0.0),
                    width: num_field(row, "width").unwrap_or(0.0),
                    fill: num_field(row, "fill").unwrap_or(0.0),
                    tone: str_field(row, "tone").unwrap_or_else(|| "default".to_string()),
                })
            })
            .collect(),
        ticks: array(&timeline, "ticks")
            .iter()
            .filter_map(|tick| Some((str_field(tick, "label")?, num_field(tick, "fraction")?)))
            .collect(),
        today_fraction: num_field(&timeline, "todayFraction").unwrap_or(0.0),
        target_fraction: num_field(&timeline, "targetFraction"),
        attention: object
            .get("attention")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(|task| {
                Some(AttentionTask {
                    title: str_field(task, "title")?,
                    blocked: bool_field(task, "blocked"),
                    owner: task
                        .get("owner")
                        .filter(|owner| owner.is_object())
                        .and_then(|owner| {
                            Some((str_field(owner, "name"), str_field(owner, "email")?))
                        }),
                    owner_fallback: str_field(task, "ownerFallback"),
                    due_date: str_field(task, "dueDate"),
                    overdue: bool_field(task, "overdue"),
                    stage: str_field(task, "stage").unwrap_or_default(),
                })
            })
            .collect(),
        stages: object
            .get("stages")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(|stage| {
                Some((
                    str_field(stage, "label")?,
                    stage.get("done").and_then(Value::as_i64).unwrap_or(0),
                    stage.get("total").and_then(Value::as_i64).unwrap_or(0),
                ))
            })
            .collect(),
        wins_count: wins.get("count").and_then(Value::as_i64).unwrap_or(0),
        hours_saved: num_field(&wins, "hoursSaved").unwrap_or(0.0),
        annualized_hours: num_field(&wins, "annualizedHoursSaved").unwrap_or(0.0),
        win_items: array(&wins, "items")
            .iter()
            .filter_map(|win| {
                Some((
                    str_field(win, "person")?,
                    str_field(win, "summary").unwrap_or_default(),
                    num_field(win, "annualizedHours"),
                ))
            })
            .collect(),
        cohorts_at_risk: object
            .get("cohortsAtRisk")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(|cohort| {
                Some((
                    str_field(cohort, "name")?,
                    cohort
                        .get("risks")
                        .and_then(Value::as_array)
                        .into_iter()
                        .flatten()
                        .filter_map(|risk| risk.as_str().map(str::to_string))
                        .collect(),
                ))
            })
            .collect(),
        cohort_count: object
            .get("cohortCount")
            .and_then(Value::as_i64)
            .unwrap_or(0),
    })))
}

/// The implementation section's content column (React's secondary-nav
/// layout: the 234px rail, then the gap-10 content — the settings page's
/// geometry).
const IMPL_X: f64 = 870.0;

impl AppInteractions {
    /// Admin data lanes: the portable core behind
    /// `apply_admin_implementation_data` (the empty state's date defaults
    /// ride `now_ms`). Returns the attention rows.
    pub(super) fn apply_admin_implementation_data_core(
        &mut self,
        page_json: &str,
        now_ms: f64,
    ) -> Result<u32, String> {
        let parsed = parse_implementation_page(page_json, now_ms)?;
        let count = match &parsed {
            ImplementationPage::Plan(plan) => plan.attention.len() as u32,
            ImplementationPage::Empty { .. } => 0,
        };
        self.admin_pages.implementation = Some(parsed);
        self.admin_pages.generation += 1;
        Ok(count)
    }

    /// The implementation section's rail (React's ImplementationNav:
    /// Overview / Plan / Team / Wins / Reports, Overview active).
    fn admin_implementation_rail(nodes: &mut Vec<SceneNode>) {
        for (index, label) in ["Overview", "Plan", "Team", "Wins", "Reports"]
            .iter()
            .enumerate()
        {
            let (tx, ty, tw, th) = (
                ADMIN_CONTENT_X,
                ADMIN_TITLE_Y + 29.0 * index as f64,
                234.0,
                28.0,
            );
            let active = index == 0;
            if active {
                nodes.push(rounded(
                    tx,
                    ty,
                    tw,
                    th,
                    4.0,
                    COLOR_TRACK,
                    Rgba::TRANSPARENT,
                    0.0,
                    z_admin(2),
                ));
            }
            nodes.push(SceneNode::Circle {
                cx: tx + 16.0,
                cy: ty + th / 2.0,
                radius: 7.0,
                fill_rgba: Rgba::TRANSPARENT,
                stroke_rgba: if active { COLOR_PRIMARY } else { COLOR_MUTED },
                stroke_width: 1.5,
                stroke_align: StrokeAlign::Inside,
                z_index: z_admin(3),
            });
            nodes.push(text_node(
                label,
                tx + 32.0,
                ty + 6.0,
                13.0,
                if active { COLOR_TEXT } else { COLOR_MUTED },
                z_admin(3),
                None,
            ));
        }
    }

    /// An OverviewCard's header (the text-sm title, the xs description,
    /// the ghost hand-off link). Returns the content's top.
    #[allow(clippy::too_many_arguments)]
    fn admin_overview_card_header(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        title: &str,
        description: &str,
        link: Option<&str>,
        x: f64,
        w: f64,
        top: f64,
    ) -> f64 {
        nodes.push(text_node_weighted(
            title,
            x + 12.0,
            top + 10.0,
            14.0,
            COLOR_TEXT,
            z_admin(3),
            None,
            600,
        ));
        nodes.push(text_node(
            description,
            x + 12.0,
            top + 30.0,
            12.0,
            COLOR_MUTED,
            z_admin(3),
            Some(w - 160.0),
        ));
        if let Some(link) = link {
            let lw = self.measure_width_at(link, 12.0);
            nodes.push(text_node(
                link,
                x + w - 12.0 - 18.0 - lw,
                top + 12.0,
                12.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
            nodes.push(text_node(
                "→",
                x + w - 12.0 - 14.0,
                top + 11.0,
                12.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
        }
        top + 56.0
    }

    /// The implementation page's body: the rail + the PageTitle and the
    /// overview (or the empty state); React's shell fallback until the scan
    /// lands.
    pub(super) fn admin_implementation_page_body(&mut self) -> Vec<SceneNode> {
        const DESCRIPTION: &str = "The shared plan for rolling Nomic out here: who owns what, when it is due, and what this instance already shows as done.";
        let Some(page) = self.admin_pages.implementation.clone() else {
            return Self::admin_implementation_fallback_body();
        };
        let mut nodes: Vec<SceneNode> = Vec::new();
        Self::admin_implementation_rail(&mut nodes);
        nodes.push(text_node(
            "Overview",
            IMPL_X,
            ADMIN_TITLE_Y,
            24.0,
            COLOR_TEXT,
            z_admin(2),
            None,
        ));
        nodes.push(text_node(
            DESCRIPTION,
            IMPL_X,
            ADMIN_TITLE_DESC_Y,
            13.0,
            COLOR_MUTED,
            z_admin(2),
            Some(ADMIN_CONTENT_RIGHT - IMPL_X),
        ));
        let x = IMPL_X;
        let w = ADMIN_CONTENT_RIGHT - IMPL_X;
        let mut y = ADMIN_CARDS_TOP;
        match page {
            ImplementationPage::Empty {
                organization_name,
                suggested_task_count,
                start_day,
            } => {
                let top = y;
                let ix = x + ADMIN_UI_CARD_INSET;
                let iw = w - ADMIN_UI_CARD_INSET * 2.0;
                let mut body: Vec<SceneNode> = Vec::new();
                body.push(text_node_weighted(
                    "Start an implementation plan",
                    ix,
                    top + 24.0,
                    18.0,
                    COLOR_TEXT,
                    z_admin(3),
                    None,
                    600,
                ));
                let copy = format!(
                    "One checklist shared by the Nomic and {organization_name} teams: who owns which part of the rollout, when it is due, and what is already done. Tasks that can be checked against this instance — integrations, indexing, seats, spend limits, published workflows — update themselves."
                );
                let lines = self.measure_lines_at(&copy, 14.0, iw).max(1) as f64;
                body.push(text_node(
                    &copy,
                    ix,
                    top + 54.0,
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                    Some(iw),
                ));
                let mut cy = top + 54.0 + lines * 20.0 + 24.0;
                let field_w = (iw - 16.0) / 2.0;
                for (index, (label, day)) in [
                    ("Start date", start_day),
                    ("Target completion", start_day + 112),
                ]
                .iter()
                .enumerate()
                {
                    let fx = ix + (field_w + 16.0) * index as f64;
                    body.push(text_node_weighted(
                        label,
                        fx,
                        cy,
                        14.0,
                        COLOR_TEXT,
                        z_admin(3),
                        None,
                        500,
                    ));
                    body.push(rounded(
                        fx,
                        cy + 26.0,
                        field_w,
                        36.0,
                        6.0,
                        COLOR_WHITE,
                        COLOR_BORDER,
                        1.0,
                        z_admin(3),
                    ));
                    body.push(text_node(
                        &date_picker_label(*day),
                        fx + 12.0,
                        cy + 26.0 + center_text(36.0, 14.0),
                        14.0,
                        COLOR_TEXT,
                        z_admin(4),
                        None,
                    ));
                }
                cy += 26.0 + 36.0 + 24.0;
                body.push(SceneNode::Rect {
                    x: ix,
                    y: cy,
                    width: iw,
                    height: 1.0,
                    color_rgba: COLOR_BORDER,
                    z_index: z_admin(3),
                });
                cy += 16.0;
                body.push(text_node(
                    &format!(
                        "{suggested_task_count} suggested tasks across four stages. Rename, reassign or dismiss anything that does not apply."
                    ),
                    ix,
                    cy + center_text(32.0, 14.0),
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
                let create_w = self.admin_button_width("Create plan");
                self.admin_button(
                    &mut body,
                    "Create plan",
                    ix + iw - create_w,
                    cy,
                    true,
                    z_admin(3),
                );
                y = cy + 32.0 + ADMIN_UI_CARD_INSET;
                nodes.push(rounded(
                    x,
                    top,
                    w,
                    y - top,
                    8.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    z_admin(2),
                ));
                nodes.extend(body);
            }
            ImplementationPage::Plan(plan) => {
                y = self.admin_implementation_plan(&mut nodes, &plan, x, w, y);
            }
        }
        self.admin_pages.content_bottom = y;
        nodes
    }

    /// The plan's overview stack (space-y-6). Returns the stack's bottom.
    fn admin_implementation_plan(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        plan: &ImplementationPlan,
        x: f64,
        w: f64,
        top: f64,
    ) -> f64 {
        let mut y = top;
        // TemplateUpdateBanner (Alert, mb-6).
        if !plan.additions.is_empty() {
            let count = plan.additions.len();
            let h = 16.0 + 20.0 + 8.0 + 20.0 * count as f64 + 12.0 + 32.0 + 16.0;
            nodes.push(rounded(
                x,
                y,
                w,
                h,
                8.0,
                COLOR_WHITE,
                COLOR_BORDER,
                1.0,
                z_admin(2),
            ));
            Self::admin_icon_slot(nodes, x + 24.0, y + 26.0, 6.0, z_admin(3));
            nodes.push(text_node_weighted(
                &format!(
                    "{count} new recommended {}",
                    if count == 1 { "task" } else { "tasks" }
                ),
                x + 44.0,
                y + 16.0,
                14.0,
                COLOR_TEXT,
                z_admin(3),
                None,
                500,
            ));
            let mut ly = y + 44.0;
            for title in &plan.additions {
                nodes.push(text_node(
                    "•",
                    x + 44.0,
                    ly,
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
                nodes.push(text_node(
                    title,
                    x + 56.0,
                    ly,
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
                ly += 20.0;
            }
            ly += 12.0;
            let add_w = self.admin_button(nodes, "Add to plan", x + 44.0, ly, true, z_admin(3));
            nodes.push(text_node(
                "No thanks",
                x + 44.0 + add_w + 8.0 + 12.0,
                ly + center_text(32.0, 13.0),
                13.0,
                COLOR_TEXT,
                z_admin(3),
                None,
            ));
            y += h + 24.0;
        }
        // The target + health cards (lg:grid-cols-3, the target spans 2).
        let col = (w - 32.0) / 3.0;
        let target_w = col * 2.0 + 16.0;
        let card_h = 132.0;
        Self::admin_body_card(nodes, x, y, target_w, card_h, z_admin(2));
        let tx = x + 24.0;
        nodes.push(text_node_weighted(
            "PROGRESS",
            tx,
            y + 16.0,
            12.0,
            COLOR_MUTED,
            z_admin(3),
            None,
            500,
        ));
        let done = format!("{}", plan.done);
        nodes.push(text_node_weighted(
            &done,
            tx,
            y + 34.0,
            24.0,
            COLOR_TEXT,
            z_admin(3),
            None,
            600,
        ));
        nodes.push(text_node(
            &format!("/ {} tasks", plan.total),
            tx + self.measure_width_at(&done, 24.0) + 6.0,
            y + 40.0,
            18.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        if let Some(day) = epoch_day(&plan.target_date) {
            let label = date_picker_label(day);
            let lw = self.measure_width_at(&label, 13.0) + 40.0;
            nodes.push(rounded(
                x + target_w - 24.0 - lw,
                y + 16.0,
                lw,
                32.0,
                6.0,
                COLOR_WHITE,
                COLOR_BORDER,
                1.0,
                z_admin(3),
            ));
            nodes.push(text_node(
                &label,
                x + target_w - 24.0 - lw + 12.0,
                y + 16.0 + center_text(32.0, 13.0),
                13.0,
                COLOR_TEXT,
                z_admin(4),
                None,
            ));
        }
        let percent = if plan.total == 0 {
            0
        } else {
            ((plan.done as f64 / plan.total as f64) * 100.0).round() as i64
        };
        Self::admin_progress(
            nodes,
            tx,
            y + 80.0,
            target_w - 48.0,
            8.0,
            percent as f64,
            z_admin(3),
        );
        let pct = format!("{percent}%");
        nodes.push(text_node_weighted(
            &pct,
            tx,
            y + 98.0,
            14.0,
            COLOR_TEXT,
            z_admin(3),
            None,
            500,
        ));
        let mut px = tx + self.measure_width_at(&pct, 14.0) + 6.0;
        nodes.push(text_node(
            "·",
            px,
            y + 98.0,
            14.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        px += 12.0;
        let day_text = format_day(&plan.target_date);
        let (deadline, late) = if plan.days_left >= 0 {
            (format!("{} days until {day_text}", plan.days_left), false)
        } else {
            (format!("{} days past {day_text}", -plan.days_left), true)
        };
        nodes.push(text_node(
            &deadline,
            px,
            y + 98.0,
            14.0,
            if late { COLOR_DESTRUCTIVE } else { COLOR_MUTED },
            z_admin(3),
            None,
        ));
        // The health card.
        let hx = x + target_w + 16.0;
        let health_h = card_h
            + if plan.note.is_some() { 28.0 } else { 0.0 }
            + if plan.overridden { 20.0 } else { 0.0 };
        Self::admin_body_card(nodes, hx, y, col, health_h, z_admin(2));
        let ix = hx + 24.0;
        nodes.push(text_node_weighted(
            "STATUS",
            ix,
            y + 16.0,
            12.0,
            COLOR_MUTED,
            z_admin(3),
            None,
            500,
        ));
        let (label, dot) = match plan.health.as_str() {
            "YELLOW" => ("At risk", COLOR_WARNING),
            "RED" => ("Off track", COLOR_DESTRUCTIVE),
            _ => ("On track", ADMIN_COLOR_SUCCESS),
        };
        nodes.push(SceneNode::Circle {
            cx: ix + 5.0,
            cy: y + 50.0,
            radius: 5.0,
            fill_rgba: dot,
            stroke_rgba: Rgba(dot.0, dot.1, dot.2, 51),
            stroke_width: 4.0,
            stroke_align: StrokeAlign::Outside,
            z_index: z_admin(3),
        });
        nodes.push(text_node_weighted(
            label,
            ix + 20.0,
            y + 34.0,
            24.0,
            COLOR_TEXT,
            z_admin(3),
            None,
            600,
        ));
        Self::admin_kebab(nodes, hx + col - 24.0, y + 30.0, z_admin(3));
        let mut mx = ix;
        for (index, (count, words, tone)) in [
            (plan.overdue_count, "overdue", COLOR_DESTRUCTIVE),
            (plan.blocked_count, "blocked", COLOR_WARNING),
            (plan.due_soon_count, "due in 14 days", COLOR_MUTED),
        ]
        .iter()
        .enumerate()
        {
            if index > 0 {
                nodes.push(text_node(
                    "·",
                    mx,
                    y + 76.0,
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
                mx += 12.0;
            }
            let text = format!("{count} {words}");
            nodes.push(text_node(
                &text,
                mx,
                y + 76.0,
                14.0,
                if *count > 0 { *tone } else { COLOR_MUTED },
                z_admin(3),
                None,
            ));
            mx += self.measure_width_at(&text, 14.0) + 6.0;
        }
        let mut ny = y + 100.0;
        if let Some(note) = &plan.note {
            nodes.push(SceneNode::Rect {
                x: ix,
                y: ny,
                width: col - 48.0,
                height: 1.0,
                color_rgba: COLOR_BORDER,
                z_index: z_admin(3),
            });
            nodes.push(text_node(
                note,
                ix,
                ny + 8.0,
                14.0,
                COLOR_TEXT,
                z_admin(3),
                Some(col - 48.0),
            ));
            ny += 28.0;
        }
        if plan.overridden {
            nodes.push(text_node(
                "Set manually.",
                ix,
                ny + 4.0,
                12.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
        }
        y += health_h.max(card_h) + 24.0;
        // The rollout calendar (React renders it only when stages carry tasks).
        if !plan.timeline.is_empty() {
            y = self.admin_rollout_timeline(nodes, plan, x, w, y) + 24.0;
        }
        // Needs attention.
        let top = y;
        let mut body: Vec<SceneNode> = Vec::new();
        let mut cy = self.admin_overview_card_header(
            &mut body,
            "Needs attention",
            "Overdue or blocked right now. Due-soon is normal and stays on the plan.",
            Some("Open the plan"),
            x,
            w,
            top,
        );
        let columns = admin_columns(
            x,
            w,
            &[
                ("Task", None, false),
                ("Owner", Some(200.0), false),
                ("Due", Some(140.0), false),
                ("Stage", Some(120.0), false),
            ],
        );
        self.admin_table_header(&mut body, &columns, cy, z_admin(3));
        cy += 41.0;
        const ROW_H: f64 = 52.0;
        if plan.attention.is_empty() {
            Self::admin_centered_paragraph(
                &mut body,
                "Nothing overdue or blocked.",
                x,
                cy + 32.0,
                w,
                14.0,
                COLOR_MUTED,
                400,
            );
            cy += 84.0;
        }
        for task in &plan.attention {
            if self.admin_row_visible(cy, ROW_H) {
                let text_y = cy + center_text(ROW_H, 14.0);
                body.push(text_node_weighted(
                    &task.title,
                    columns[0].x + 8.0,
                    text_y,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                    None,
                    500,
                ));
                if task.blocked {
                    let tw = self.measure_width_at(&task.title, 14.0);
                    self.admin_badge(
                        &mut body,
                        "Blocked",
                        columns[0].x + 8.0 + tw + 8.0,
                        cy + (ROW_H - 22.0) / 2.0,
                        BadgeVariant::Warning,
                        z_admin(3),
                    );
                }
                match &task.owner {
                    Some((name, email)) => {
                        Self::admin_avatar(
                            &mut body,
                            columns[1].x + 20.0,
                            cy + ROW_H / 2.0,
                            12.0,
                            name.as_deref(),
                            email,
                            z_admin(3),
                        );
                        let display = name.clone().unwrap_or_else(|| email.clone());
                        body.push(text_node(
                            &display,
                            columns[1].x + 40.0,
                            text_y,
                            14.0,
                            COLOR_TEXT,
                            z_admin(3),
                            Some(columns[1].w - 48.0),
                        ));
                    }
                    None => {
                        let fallback = task.owner_fallback.clone().unwrap_or_default();
                        self.admin_cell(
                            &mut body,
                            &columns[1],
                            &fallback,
                            text_y,
                            14.0,
                            COLOR_MUTED,
                            z_admin(3),
                        );
                    }
                }
                match &task.due_date {
                    Some(due) => {
                        let label = format_day(due);
                        if task.overdue {
                            Self::admin_icon_slot(
                                &mut body,
                                columns[2].x + 14.0,
                                cy + ROW_H / 2.0,
                                6.0,
                                z_admin(3),
                            );
                            body.push(text_node_weighted(
                                &label,
                                columns[2].x + 28.0,
                                text_y,
                                14.0,
                                COLOR_DESTRUCTIVE,
                                z_admin(3),
                                None,
                                500,
                            ));
                        } else {
                            self.admin_cell(
                                &mut body,
                                &columns[2],
                                &label,
                                text_y,
                                14.0,
                                COLOR_TEXT,
                                z_admin(3),
                            );
                        }
                    }
                    None => self.admin_cell(
                        &mut body,
                        &columns[2],
                        "—",
                        text_y,
                        14.0,
                        COLOR_MUTED,
                        z_admin(3),
                    ),
                }
                self.admin_badge(
                    &mut body,
                    &task.stage,
                    columns[3].x + 8.0,
                    cy + (ROW_H - 22.0) / 2.0,
                    BadgeVariant::Outline,
                    z_admin(3),
                );
                Self::admin_row_rule(&mut body, &columns, cy + ROW_H, z_admin(3));
            }
            cy += ROW_H;
        }
        cy += 10.0;
        nodes.push(rounded(
            x,
            top,
            w,
            cy - top,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        nodes.extend(body);
        y = cy + 24.0;
        // Stages + Wins (lg:grid-cols-2).
        let half = (w - 16.0) / 2.0;
        let top = y;
        let mut stages_body: Vec<SceneNode> = Vec::new();
        let mut sy = self.admin_overview_card_header(
            &mut stages_body,
            "Stages",
            "How far each stage of the rollout has got.",
            Some("Open the plan"),
            x,
            half,
            top,
        );
        for (label, done, total) in &plan.stages {
            stages_body.push(text_node(
                label,
                x + 12.0,
                sy,
                14.0,
                COLOR_TEXT,
                z_admin(3),
                None,
            ));
            let count = format!("{done} / {total}");
            let cw = self.measure_width_at(&count, 14.0);
            stages_body.push(text_node(
                &count,
                x + half - 12.0 - cw,
                sy,
                14.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
            let percent = if *total == 0 {
                0.0
            } else {
                *done as f64 / *total as f64 * 100.0
            };
            Self::admin_progress(
                &mut stages_body,
                x + 12.0,
                sy + 26.0,
                half - 24.0,
                6.0,
                percent,
                z_admin(3),
            );
            sy += 44.0;
        }
        let mut wins_body: Vec<SceneNode> = Vec::new();
        let wx = x + half + 16.0;
        let mut wy = self.admin_overview_card_header(
            &mut wins_body,
            "Wins",
            "What people have got out of it so far.",
            Some("All wins"),
            wx,
            half,
            top,
        );
        if plan.wins_count == 0 {
            wins_body.push(text_node(
                "Nothing recorded yet. One named person and one number is enough to start.",
                wx + 12.0,
                wy + 16.0,
                14.0,
                COLOR_MUTED,
                z_admin(3),
                Some(half - 24.0),
            ));
            wy += 56.0;
        } else {
            let third = (half - 24.0 - 24.0) / 3.0;
            let annualized = if plan.annualized_hours > 0.0 {
                format!("~{}", format_hours(plan.annualized_hours))
            } else {
                "—".to_string()
            };
            for (index, (value, caption)) in [
                (grouped(plan.wins_count), "recorded"),
                (format_hours(plan.hours_saved), "hours saved"),
                (annualized, "hours a year at scale"),
            ]
            .iter()
            .enumerate()
            {
                let gx = wx + 12.0 + (third + 12.0) * index as f64;
                wins_body.push(text_node_weighted(
                    value,
                    gx,
                    wy,
                    20.0,
                    COLOR_TEXT,
                    z_admin(3),
                    None,
                    600,
                ));
                wins_body.push(text_node(
                    caption,
                    gx,
                    wy + 30.0,
                    12.0,
                    COLOR_MUTED,
                    z_admin(3),
                    Some(third),
                ));
            }
            wy += 60.0;
            wins_body.push(SceneNode::Rect {
                x: wx + 12.0,
                y: wy,
                width: half - 24.0,
                height: 1.0,
                color_rgba: COLOR_BORDER,
                z_index: z_admin(3),
            });
            wy += 12.0;
            for (person, summary, scale) in plan.win_items.iter().take(3) {
                let mut lx = wx + 12.0;
                wins_body.push(text_node_weighted(
                    person,
                    lx,
                    wy,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                    None,
                    500,
                ));
                lx += self.measure_width_at(person, 14.0) + 5.0;
                wins_body.push(text_node(
                    summary,
                    lx,
                    wy,
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
                lx += self.measure_width_at(summary, 14.0) + 5.0;
                if let Some(hours) = scale {
                    wins_body.push(text_node(
                        &format!("(~{} hours a year at scale)", format_hours(*hours)),
                        lx,
                        wy,
                        14.0,
                        COLOR_MUTED,
                        z_admin(3),
                        None,
                    ));
                }
                wy += 28.0;
            }
        }
        let pair_bottom = sy.max(wy) + 10.0;
        nodes.push(rounded(
            x,
            top,
            half,
            pair_bottom - top,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        nodes.push(rounded(
            wx,
            top,
            half,
            pair_bottom - top,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        nodes.extend(stages_body);
        nodes.extend(wins_body);
        y = pair_bottom + 24.0;
        // Cohorts at risk.
        let top = y;
        let mut body: Vec<SceneNode> = Vec::new();
        let mut cy = self.admin_overview_card_header(
            &mut body,
            "Cohorts at risk",
            "Groups with nobody driving them, or that have gone quiet.",
            Some("All cohorts"),
            x,
            w,
            top,
        );
        if plan.cohorts_at_risk.is_empty() {
            let copy = if plan.cohort_count == 0 {
                "No cohorts defined yet."
            } else {
                "Every cohort has a champion, a backup and a recent session."
            };
            body.push(text_node(
                copy,
                x + 12.0,
                cy + 16.0,
                14.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
            cy += 56.0;
        } else {
            let columns = admin_columns(
                x,
                w,
                &[
                    ("Cohort", Some(320.0), false),
                    ("What needs attention", None, false),
                ],
            );
            self.admin_table_header(&mut body, &columns, cy, z_admin(3));
            cy += 41.0;
            for (name, risks) in &plan.cohorts_at_risk {
                if self.admin_row_visible(cy, ROW_H) {
                    body.push(text_node_weighted(
                        name,
                        columns[0].x + 8.0,
                        cy + center_text(ROW_H, 14.0),
                        14.0,
                        COLOR_TEXT,
                        z_admin(3),
                        None,
                        500,
                    ));
                    let mut bx = columns[1].x + 8.0;
                    for risk in risks {
                        bx += self.admin_badge(
                            &mut body,
                            risk,
                            bx,
                            cy + (ROW_H - 22.0) / 2.0,
                            BadgeVariant::Outline,
                            z_admin(3),
                        ) + 6.0;
                    }
                    Self::admin_row_rule(&mut body, &columns, cy + ROW_H, z_admin(3));
                }
                cy += ROW_H;
            }
        }
        cy += 10.0;
        nodes.push(rounded(
            x,
            top,
            w,
            cy - top,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        nodes.extend(body);
        y = cy + 24.0;
        // The status report hand-off.
        let label = "Export a status report";
        let bw = self.admin_button_width(label) + 20.0;
        self.admin_button(nodes, label, x + w - bw, y, false, z_admin(3));
        nodes.push(text_node(
            "→",
            x + w - 24.0,
            y + center_text(32.0, 13.0),
            13.0,
            COLOR_TEXT,
            z_admin(4),
            None,
        ));
        y + 32.0
    }

    /// The rollout calendar (ImplementationCalendarChart): the stage rows'
    /// tracks and bars, the month ticks, the today/target rules, and the
    /// legend. Returns the card's bottom.
    fn admin_rollout_timeline(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        plan: &ImplementationPlan,
        x: f64,
        w: f64,
        top: f64,
    ) -> f64 {
        let ix = x + ADMIN_UI_CARD_INSET;
        let iw = w - ADMIN_UI_CARD_INSET * 2.0;
        let mut body: Vec<SceneNode> = Vec::new();
        body.push(text_node_weighted(
            "Rollout timeline",
            ix,
            top + 16.0,
            16.0,
            COLOR_TEXT,
            z_admin(3),
            None,
            600,
        ));
        body.push(text_node(
            "Stages follow dated plan work. Sessions land on Enablement; wins on Value.",
            ix,
            top + 40.0,
            14.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        const LABEL_W: f64 = 128.0;
        const END_W: f64 = 48.0;
        let track_x = ix + LABEL_W;
        let track_w = iw - LABEL_W - END_W;
        let mut ry = top + 76.0;
        let rows_top = ry;
        for row in &plan.timeline {
            body.push(text_node(
                &row.label,
                ix,
                ry + center_text(28.0, 14.0),
                14.0,
                COLOR_TEXT,
                z_admin(3),
                Some(LABEL_W - 12.0),
            ));
            body.push(rounded(
                track_x,
                ry + 4.0,
                track_w,
                20.0,
                3.0,
                Rgba(238, 238, 233, 140),
                Rgba::TRANSPARENT,
                0.0,
                z_admin(3),
            ));
            let (surface, fill) = match row.tone.as_str() {
                "success" => (Rgba(22, 120, 72, 38), Rgba(22, 120, 72, 128)),
                "danger" => (Rgba(220, 38, 38, 38), Rgba(220, 38, 38, 102)),
                _ => (Rgba(38, 43, 39, 26), Rgba(38, 43, 39, 89)),
            };
            let bx = track_x + track_w * row.left / 100.0;
            let bw = track_w * row.width / 100.0;
            body.push(rounded(
                bx,
                ry + 4.0,
                bw,
                20.0,
                3.0,
                surface,
                Rgba::TRANSPARENT,
                0.0,
                z_admin(4),
            ));
            body.push(rounded(
                bx,
                ry + 4.0,
                bw * (row.fill / 100.0).clamp(0.0, 1.0),
                20.0,
                3.0,
                fill,
                Rgba::TRANSPARENT,
                0.0,
                z_admin(5),
            ));
            let ew = self.measure_width_at(&row.end, 12.0);
            body.push(text_node(
                &row.end,
                ix + iw - ew,
                ry + center_text(28.0, 12.0),
                12.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
            ry += 28.0 + 8.0;
        }
        let rows_bottom = ry - 8.0;
        for (_, fraction) in &plan.ticks {
            body.push(SceneNode::Rect {
                x: track_x + track_w * fraction,
                y: rows_top,
                width: 1.0,
                height: rows_bottom - rows_top,
                color_rgba: Rgba(220, 218, 210, 153),
                z_index: z_admin(6),
            });
        }
        if let Some(target) = plan.target_fraction {
            body.push(SceneNode::Rect {
                x: track_x + track_w * target,
                y: rows_top,
                width: 1.0,
                height: rows_bottom - rows_top,
                color_rgba: COLOR_MUTED,
                z_index: z_admin(6),
            });
        }
        let today_x = track_x + track_w * plan.today_fraction;
        body.push(SceneNode::Rect {
            x: today_x,
            y: rows_top,
            width: 1.0,
            height: rows_bottom - rows_top,
            color_rgba: COLOR_TEXT,
            z_index: z_admin(6),
        });
        let axis_y = rows_bottom + 12.0;
        for (label, fraction) in &plan.ticks {
            let lw = self.measure_width_at(label, 12.0);
            body.push(text_node(
                label,
                track_x + track_w * fraction - lw / 2.0,
                axis_y,
                12.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
        }
        let today_w = self.measure_width_at("Today", 11.0);
        body.push(text_node_weighted(
            "Today",
            today_x - today_w / 2.0,
            axis_y + 14.0,
            11.0,
            COLOR_TEXT,
            z_admin(3),
            None,
            500,
        ));
        let legend_y = axis_y + 28.0 + 12.0;
        body.push(SceneNode::Rect {
            x: ix,
            y: legend_y,
            width: iw,
            height: 1.0,
            color_rgba: COLOR_BORDER,
            z_index: z_admin(3),
        });
        let mut lx = ix;
        let mut legend = vec!["Session", "Win", "Today"];
        if plan.target_fraction.is_some() {
            legend.push("Target");
        }
        for label in legend {
            body.push(SceneNode::Circle {
                cx: lx + 4.0,
                cy: legend_y + 20.0,
                radius: 4.0,
                fill_rgba: Rgba(38, 43, 39, 178),
                stroke_rgba: Rgba::TRANSPARENT,
                stroke_width: 0.0,
                stroke_align: StrokeAlign::Inside,
                z_index: z_admin(3),
            });
            body.push(text_node(
                label,
                lx + 14.0,
                legend_y + 12.0,
                12.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
            lx += 14.0 + self.measure_width_at(label, 12.0) + 16.0;
        }
        let bottom = legend_y + 12.0 + 16.0 + 16.0;
        nodes.push(rounded(
            x,
            top,
            w,
            bottom - top,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        nodes.extend(body);
        bottom
    }
}

// ── the outcomes page (outcomes-panel-server.tsx) ───────────────────────────

/// The outcomes window (firm.ts): WEEKS, QUARTER_WEEKS, and the minimum
/// team size the widest-use order reads.
const OUTCOMES_WEEKS: i64 = 26;
const OUTCOMES_QUARTER_WEEKS: i64 = 13;

/// LEVEL_INFO: each level's name, description, and climb copy.
fn level_info(level: &str) -> Option<(usize, &'static str, &'static str, Option<&'static str>)> {
    Some(match level {
        "active" => (0, "Active", "Asks questions over project files", None),
        "results" => (
            1,
            "Gets results",
            "Gets markups, findings or documents out",
            Some("of active people get results"),
        ),
        "reuse" => (
            2,
            "Reuse",
            "Runs a workflow again, not from scratch",
            Some("of those reuse a workflow"),
        ),
        "build" => (
            3,
            "Build",
            "Writes workflows they rely on",
            Some("of those build their own"),
        ),
        "spread" => (
            4,
            "Spread",
            "Builds workflows colleagues run",
            Some("of those have a workflow colleagues run"),
        ),
        _ => return None,
    })
}

/// formatPercent: the rounded share.
fn format_percent(share: f64) -> String {
    format!("{}%", (share * 100.0).round() as i64)
}

/// formatDaysAgo.
fn format_days_ago(days: i64) -> String {
    if days <= 0 {
        "today".to_string()
    } else if days == 1 {
        "yesterday".to_string()
    } else if days < 14 {
        format!("{days} days ago")
    } else if days < 60 {
        format!("{} weeks ago", (days as f64 / 7.0).round() as i64)
    } else {
        format!("{} months ago", (days as f64 / 30.0).round() as i64)
    }
}

/// Change (the points format, no period): the rounded points with the
/// direction, None where React renders nothing.
fn change_points(current: f64, previous: f64) -> Option<(String, bool)> {
    if previous == 0.0 {
        return None;
    }
    let change = current - previous;
    let rounded = (change.abs() * 100.0).round() as i64;
    if rounded == 0 {
        return None;
    }
    Some((
        format!("{rounded} {}", if rounded == 1 { "pt" } else { "pts" }),
        change > 0.0,
    ))
}

#[derive(Clone, Debug)]
struct OutcomesProjectRow {
    name: String,
    detail: String,
    share: Option<(f64, f64)>,
    runs: i64,
    runs_by_week: Vec<f64>,
    deliverables: i64,
    main_workflow: Option<(String, i64)>,
    days_since_active: Option<i64>,
}

/// One MetricExplorer headline tab: the label, the figure, the Change
/// (text, up), and the comparison period.
type HeadlineTab = (String, String, Option<(String, bool)>, String);

/// One Top workflows row: the name, the creator (name, email), the runs,
/// and the people who ran it.
type TopWorkflowRow = (String, Option<(Option<String>, String)>, i64, i64);

#[derive(Clone, Debug)]
struct OutcomesPage {
    period: (i64, i64),
    headlines: Vec<HeadlineTab>,
    chart_title: Option<String>,
    active: i64,
    /// The ladder's rungs, lowest first: (level, reached, arrived).
    levels: Vec<(String, i64, i64)>,
    moved_up: i64,
    results_mix: (i64, i64, i64),
    top_workflows: Vec<TopWorkflowRow>,
    projects_current: i64,
    projects_total: i64,
    project_rows: Vec<OutcomesProjectRow>,
}

/// Parse the outcomes page's scan: the `views` prop with its period,
/// overview, and maturity (required) plus the explorer's headline tabs.
fn parse_outcomes_page(json: &str) -> Result<OutcomesPage, String> {
    let object = parse_object(json, "outcomes")?;
    let views = object
        .get("views")
        .filter(|views| views.is_object())
        .ok_or_else(|| "outcomes page data carries no views".to_string())?;
    let period = views.get("period").cloned().unwrap_or(Value::Null);
    let start = str_field(&period, "start")
        .and_then(|at| epoch_day(&at))
        .ok_or_else(|| "the outcomes views carry no period start".to_string())?;
    let end = str_field(&period, "end")
        .and_then(|at| epoch_day(&at))
        .ok_or_else(|| "the outcomes views carry no period end".to_string())?;
    let overview = views
        .get("overview")
        .filter(|overview| overview.is_object())
        .ok_or_else(|| "the outcomes views carry no overview".to_string())?;
    let maturity = views
        .get("maturity")
        .filter(|maturity| maturity.is_object())
        .ok_or_else(|| "the outcomes views carry no maturity".to_string())?;
    let mix = maturity.get("resultsMix").cloned().unwrap_or(Value::Null);
    let projects = overview.get("projects").cloned().unwrap_or(Value::Null);
    let int = |value: &Value, key: &str| value.get(key).and_then(Value::as_i64).unwrap_or(0);
    Ok(OutcomesPage {
        period: (start, end),
        headlines: object
            .get("headlines")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(|tab| {
                let change = str_field(tab, "change").map(|change| (change, bool_field(tab, "up")));
                Some((
                    str_field(tab, "label")?,
                    str_field(tab, "value")?,
                    change,
                    str_field(tab, "period").unwrap_or_default(),
                ))
            })
            .collect(),
        chart_title: str_field(&Value::Object(object.clone()), "chartTitle"),
        active: int(maturity, "active"),
        levels: maturity
            .get("levels")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(|entry| {
                Some((
                    str_field(entry, "level")?,
                    int(entry, "reached"),
                    int(entry, "arrived"),
                ))
            })
            .filter(|(level, _, _)| level_info(level).is_some())
            .collect(),
        moved_up: int(maturity, "movedUp"),
        results_mix: (
            int(&mix, "reviewed"),
            int(&mix, "created"),
            int(&mix, "both"),
        ),
        top_workflows: overview
            .get("topWorkflows")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(|entry| {
                let name = entry
                    .get("workflow")
                    .and_then(|workflow| str_field(workflow, "name"))?;
                let creator = entry
                    .get("creator")
                    .filter(|creator| creator.is_object())
                    .and_then(|creator| {
                        Some((str_field(creator, "name"), str_field(creator, "email")?))
                    });
                Some((name, creator, int(entry, "runs"), int(entry, "people")))
            })
            .collect(),
        projects_current: int(&projects, "current"),
        projects_total: int(&projects, "total"),
        project_rows: overview
            .get("projectRows")
            .and_then(|rows| rows.get("mostRuns"))
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(|row| {
                let project = row.get("project")?;
                let members = int(row, "members");
                let detail = [
                    str_field(project, "number"),
                    Some(format!(
                        "{} {}",
                        grouped(members),
                        if members == 1 { "member" } else { "members" }
                    )),
                ]
                .into_iter()
                .flatten()
                .collect::<Vec<_>>()
                .join(" · ");
                Some(OutcomesProjectRow {
                    name: str_field(project, "name")?,
                    detail,
                    share: row
                        .get("activity")
                        .filter(|activity| activity.is_object())
                        .map(|activity| {
                            (
                                num_field(activity, "share").unwrap_or(0.0),
                                num_field(activity, "previousShare").unwrap_or(0.0),
                            )
                        }),
                    runs: int(row, "runs"),
                    runs_by_week: row
                        .get("runsByWeek")
                        .and_then(Value::as_array)
                        .map(|weeks| weeks.iter().filter_map(Value::as_f64).collect())
                        .unwrap_or_default(),
                    deliverables: int(row, "deliverables"),
                    main_workflow: row
                        .get("mainWorkflow")
                        .filter(|main| main.is_object())
                        .and_then(|main| {
                            Some((
                                main.get("workflow")
                                    .and_then(|workflow| str_field(workflow, "name"))?,
                                int(main, "others"),
                            ))
                        }),
                    days_since_active: row.get("daysSinceActive").and_then(Value::as_i64),
                })
            })
            .collect(),
    })
}

impl AppInteractions {
    /// Admin data lanes: the portable core behind `apply_admin_outcomes_data`.
    /// Returns the project rows.
    pub(super) fn apply_admin_outcomes_data_core(
        &mut self,
        page_json: &str,
    ) -> Result<u32, String> {
        let parsed = parse_outcomes_page(page_json)?;
        let count = parsed.project_rows.len() as u32;
        self.admin_pages.outcomes = Some(parsed);
        self.admin_pages.generation += 1;
        Ok(count)
    }

    /// A SectionCard's header: the text-sm title + info slot, the optional
    /// xs description. Returns the content's top.
    fn admin_section_card_header(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        title: &str,
        description: Option<&str>,
        x: f64,
        top: f64,
    ) -> f64 {
        nodes.push(text_node_weighted(
            title,
            x + 20.0,
            top + 16.0,
            14.0,
            COLOR_TEXT,
            z_admin(3),
            None,
            500,
        ));
        Self::admin_icon_slot(
            nodes,
            x + 20.0 + self.measure_width_at(title, 14.0) + 12.0,
            top + 26.0,
            5.0,
            z_admin(3),
        );
        match description {
            Some(description) => {
                nodes.push(text_node(
                    description,
                    x + 20.0,
                    top + 38.0,
                    12.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
                top + 16.0 + 40.0 + 12.0
            }
            None => top + 16.0 + 20.0 + 12.0,
        }
    }

    /// The outcomes page's body: the panel's tabs + period + search, the
    /// explorer's headline tabs, the maturity ladder, the top workflows,
    /// and the projects card; React's OutcomesPanelSkeleton until the scan
    /// lands.
    pub(super) fn admin_outcomes_page_body(&mut self) -> Vec<SceneNode> {
        const DESCRIPTION: &str = "How your organization uses Nomic, how far along the AI maturity ladder people are, and who to help next.";
        let Some(page) = self.admin_pages.outcomes.clone() else {
            return Self::admin_outcomes_skeleton_body();
        };
        let mut nodes: Vec<SceneNode> = Vec::new();
        Self::admin_page_title(&mut nodes, "Outcomes", Some(DESCRIPTION), z_admin(2));
        let x = ADMIN_CONTENT_X;
        let w = ADMIN_CONTENT_RIGHT - ADMIN_CONTENT_X;
        let mut y = ADMIN_CARDS_TOP;
        // The tabs row: Overview / Next steps, the period, Search.
        self.admin_tabs(
            &mut nodes,
            &["Overview", "Next steps"],
            Some(0),
            x,
            y,
            z_admin(3),
        );
        let search_w = self.admin_button_width("Search") + 20.0;
        let search_x = x + w - search_w;
        self.admin_button(&mut nodes, "Search", search_x, y + 2.0, false, z_admin(3));
        let suffix = "· vs the 13 weeks before";
        let suffix_w = self.measure_width_at(suffix, 12.0);
        let suffix_x = search_x - 12.0 - suffix_w;
        nodes.push(text_node(
            suffix,
            suffix_x,
            y + center_text(36.0, 12.0),
            12.0,
            Rgba(163, 163, 154, 178),
            z_admin(3),
            None,
        ));
        let range = format!(
            "{} – {}",
            month_day(page.period.0),
            month_day(page.period.1)
        );
        let range_w = self.measure_width_at(&range, 12.0);
        nodes.push(text_node(
            &range,
            suffix_x - 4.0 - range_w,
            y + center_text(36.0, 12.0),
            12.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        y += 36.0 + 20.0;
        // MetricExplorer's headline tabs (the scanned figures) and the chart
        // title.
        if !page.headlines.is_empty() {
            let top = y;
            let tab_w = w / 4.0;
            for (index, (label, value, change, period)) in page.headlines.iter().take(4).enumerate()
            {
                let tx = x + tab_w * index as f64;
                if index == 0 {
                    nodes.push(SceneNode::Rect {
                        x: tx,
                        y: top,
                        width: tab_w,
                        height: 96.0,
                        color_rgba: Rgba(238, 238, 233, 77),
                        z_index: z_admin(3),
                    });
                    nodes.push(SceneNode::Rect {
                        x: tx,
                        y: top,
                        width: tab_w,
                        height: 2.0,
                        color_rgba: COLOR_PRIMARY,
                        z_index: z_admin(4),
                    });
                }
                nodes.push(text_node_weighted(
                    label,
                    tx + 20.0,
                    top + 16.0,
                    12.0,
                    if index == 0 { COLOR_TEXT } else { COLOR_MUTED },
                    z_admin(4),
                    None,
                    500,
                ));
                nodes.push(text_node_weighted(
                    value,
                    tx + 20.0,
                    top + 36.0,
                    24.0,
                    COLOR_TEXT,
                    z_admin(4),
                    None,
                    600,
                ));
                if let Some((text, up)) = change {
                    let color = if *up {
                        ADMIN_COLOR_SUCCESS
                    } else {
                        COLOR_MUTED
                    };
                    Self::admin_icon_slot(&mut nodes, tx + 25.0, top + 79.0, 4.0, z_admin(4));
                    nodes.push(text_node_weighted(
                        text,
                        tx + 34.0,
                        top + 71.0,
                        12.0,
                        color,
                        z_admin(4),
                        None,
                        500,
                    ));
                    let cw = self.measure_width_at(text, 12.0);
                    nodes.push(text_node(
                        period,
                        tx + 38.0 + cw,
                        top + 71.0,
                        12.0,
                        COLOR_MUTED,
                        z_admin(4),
                        None,
                    ));
                }
            }
            nodes.push(SceneNode::Rect {
                x,
                y: top + 96.0,
                width: w,
                height: 1.0,
                color_rgba: COLOR_BORDER,
                z_index: z_admin(3),
            });
            let mut bottom = top + 96.0;
            if let Some(title) = &page.chart_title {
                nodes.push(text_node(
                    title,
                    x + 20.0,
                    bottom + 20.0,
                    14.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
                bottom += 20.0 + 20.0 + 20.0;
            }
            nodes.push(rounded(
                x,
                top,
                w,
                bottom - top,
                8.0,
                COLOR_WHITE,
                COLOR_BORDER,
                1.0,
                z_admin(2),
            ));
            y = bottom + 24.0;
        }
        // The maturity ladder + the top workflows (the 2:1 grid).
        let third = (w - 48.0) / 3.0;
        let ladder_w = third * 2.0 + 24.0;
        let top = y;
        let mut ladder: Vec<SceneNode> = Vec::new();
        let mut ly = self.admin_section_card_header(&mut ladder, "AI maturity", None, x, top);
        let moved = format!(
            "{} moved up in {OUTCOMES_QUARTER_WEEKS} weeks",
            grouped(page.moved_up)
        );
        let moved_w = self.measure_width_at(&moved, 12.0);
        ladder.push(text_node(
            &moved,
            x + ladder_w - 20.0 - moved_w,
            top + 18.0,
            12.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        if page.active == 0 {
            ladder.push(text_node(
                &format!("Nobody was active in the last {OUTCOMES_WEEKS} weeks."),
                x + 20.0,
                ly,
                14.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
            ly += 20.0;
        } else {
            let track_x = x + 20.0 + 240.0 + 16.0;
            let right_w = 96.0;
            let track_w = ladder_w - 40.0 - 240.0 - 32.0 - right_w - 112.0;
            for (index, (level, reached, arrived)) in page.levels.iter().enumerate().rev() {
                let Some((step, name, description, climb)) = level_info(level) else {
                    continue;
                };
                let share = *reached as f64 / page.active as f64;
                ladder.push(text_node(
                    &format!("{step}"),
                    x + 20.0,
                    ly + 6.0,
                    12.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
                ladder.push(text_node_weighted(
                    name,
                    x + 34.0,
                    ly + 4.0,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                    None,
                    500,
                ));
                ladder.push(text_node(
                    description,
                    x + 20.0,
                    ly + 24.0,
                    12.0,
                    COLOR_MUTED,
                    z_admin(3),
                    Some(240.0),
                ));
                // The bar (the results level splits by its mix).
                ladder.push(rounded(
                    track_x,
                    ly + 14.0,
                    track_w,
                    20.0,
                    3.0,
                    Rgba(238, 238, 233, 128),
                    Rgba::TRANSPARENT,
                    0.0,
                    z_admin(3),
                ));
                let bar_w = (track_w * share).max(2.0);
                let mut segments: Vec<(Option<&str>, i64, Rgba)> = Vec::new();
                if level == "results" {
                    let (reviewed, created, both) = page.results_mix;
                    for (label, people, alpha) in [
                        ("Reviewed", reviewed, 255u8),
                        ("Created", created, 178),
                        ("Both", both, 115),
                    ] {
                        if people > 0 {
                            segments.push((
                                Some(label),
                                people,
                                Rgba(COLOR_PRIMARY.0, COLOR_PRIMARY.1, COLOR_PRIMARY.2, alpha),
                            ));
                        }
                    }
                }
                let named: i64 = segments.iter().map(|(_, people, _)| *people).sum();
                if *reached - named > 0 {
                    segments.push((
                        None,
                        *reached - named,
                        Rgba(COLOR_PRIMARY.0, COLOR_PRIMARY.1, COLOR_PRIMARY.2, 64),
                    ));
                }
                let mut sx = track_x;
                for (label, people, color) in &segments {
                    let seg_w = bar_w * *people as f64 / (*reached).max(1) as f64;
                    ladder.push(SceneNode::Rect {
                        x: sx,
                        y: ly + 14.0,
                        width: (seg_w - 1.0).max(1.0),
                        height: 20.0,
                        color_rgba: *color,
                        z_index: z_admin(4),
                    });
                    if label.is_some() {
                        let count = grouped(*people);
                        if seg_w >= self.measure_width_at(&count, 10.0) + 8.0 {
                            ladder.push(text_node(
                                &count,
                                sx + 4.0,
                                ly + 16.0,
                                10.0,
                                COLOR_WHITE,
                                z_admin(5),
                                None,
                            ));
                        }
                    }
                    sx += seg_w;
                }
                if *arrived > 0 {
                    ladder.push(text_node(
                        &format!("+{} in {OUTCOMES_QUARTER_WEEKS} weeks", grouped(*arrived)),
                        track_x + track_w + 8.0,
                        ly + 16.0,
                        12.0,
                        COLOR_MUTED,
                        z_admin(3),
                        None,
                    ));
                }
                let rx = x + ladder_w - 20.0;
                let count = grouped(*reached);
                let cw = self.measure_width_at(&count, 14.0);
                ladder.push(text_node_weighted(
                    &count,
                    rx - cw,
                    ly + 4.0,
                    14.0,
                    COLOR_TEXT,
                    z_admin(3),
                    None,
                    600,
                ));
                let caption = if step == 0 {
                    "everyone active".to_string()
                } else if step == 4 {
                    format_percent(share)
                } else {
                    format!("{} or higher", format_percent(share))
                };
                let capw = self.measure_width_at(&caption, 12.0);
                ladder.push(text_node(
                    &caption,
                    rx - capw,
                    ly + 24.0,
                    12.0,
                    COLOR_MUTED,
                    z_admin(3),
                    None,
                ));
                let mut legend_y = ly + 48.0;
                if level == "results" && segments.iter().any(|(label, _, _)| label.is_some()) {
                    let mut lx = x + 20.0;
                    for (label, _, color) in segments.iter().filter(|(label, _, _)| label.is_some())
                    {
                        ladder.push(rounded(
                            lx,
                            legend_y + 2.0,
                            8.0,
                            8.0,
                            2.0,
                            *color,
                            Rgba::TRANSPARENT,
                            0.0,
                            z_admin(3),
                        ));
                        let label = label.unwrap_or("");
                        ladder.push(text_node(
                            label,
                            lx + 12.0,
                            legend_y - 1.0,
                            10.0,
                            COLOR_MUTED,
                            z_admin(3),
                            None,
                        ));
                        lx += 12.0 + self.measure_width_at(label, 10.0) + 10.0;
                    }
                    legend_y += 14.0;
                }
                if let (Some(climb), Some((_, below, _))) = (
                    climb,
                    index
                        .checked_sub(1)
                        .and_then(|below| page.levels.get(below)),
                ) {
                    let ratio = if *below > 0 {
                        *reached as f64 / *below as f64
                    } else {
                        0.0
                    };
                    ladder.push(text_node(
                        &format!("↑ {} {climb}", format_percent(ratio)),
                        track_x,
                        legend_y,
                        10.0,
                        COLOR_MUTED,
                        z_admin(3),
                        None,
                    ));
                    legend_y += 16.0;
                }
                ly = legend_y + 4.0;
            }
        }
        let mut workflows: Vec<SceneNode> = Vec::new();
        let wx = x + ladder_w + 24.0;
        let mut wy = self.admin_section_card_header(&mut workflows, "Top workflows", None, wx, top);
        let max_runs = page
            .top_workflows
            .iter()
            .map(|(_, _, runs, _)| *runs)
            .max()
            .unwrap_or(1)
            .max(1);
        let right = wx + third - 20.0;
        let runs_w = self.measure_width_at("Runs", 10.0);
        workflows.push(text_node(
            "Runs",
            right - 10.0 - runs_w,
            wy,
            10.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        workflows.push(text_node(
            "People",
            right - 48.0 - 12.0 - self.measure_width_at("People", 10.0),
            wy,
            10.0,
            COLOR_MUTED,
            z_admin(3),
            None,
        ));
        wy += 20.0;
        for (name, creator, runs, people) in &page.top_workflows {
            let row_w = third - 40.0;
            workflows.push(rounded(
                wx + 20.0,
                wy,
                row_w * *runs as f64 / max_runs as f64,
                32.0,
                6.0,
                Rgba(COLOR_PRIMARY.0, COLOR_PRIMARY.1, COLOR_PRIMARY.2, 26),
                Rgba::TRANSPARENT,
                0.0,
                z_admin(3),
            ));
            match creator {
                Some((creator_name, email)) => Self::admin_avatar(
                    &mut workflows,
                    wx + 40.0,
                    wy + 16.0,
                    10.0,
                    creator_name.as_deref(),
                    email,
                    z_admin(4),
                ),
                None => {
                    workflows.push(SceneNode::Circle {
                        cx: wx + 40.0,
                        cy: wy + 16.0,
                        radius: 10.0,
                        fill_rgba: COLOR_TRACK,
                        stroke_rgba: Rgba::TRANSPARENT,
                        stroke_width: 0.0,
                        stroke_align: StrokeAlign::Inside,
                        z_index: z_admin(4),
                    });
                    Self::admin_icon_slot(&mut workflows, wx + 40.0, wy + 16.0, 4.0, z_admin(5));
                }
            }
            workflows.push(text_node(
                name,
                wx + 62.0,
                wy + center_text(32.0, 14.0),
                14.0,
                COLOR_TEXT,
                z_admin(4),
                Some(row_w - 140.0),
            ));
            let runs_text = grouped(*runs);
            let rw = self.measure_width_at(&runs_text, 14.0);
            workflows.push(text_node_weighted(
                &runs_text,
                right - 10.0 - rw,
                wy + center_text(32.0, 14.0),
                14.0,
                COLOR_TEXT,
                z_admin(4),
                None,
                500,
            ));
            let people_text = grouped(*people);
            let pw = self.measure_width_at(&people_text, 12.0);
            workflows.push(text_node(
                &people_text,
                right - 48.0 - 12.0 - pw,
                wy + center_text(32.0, 12.0),
                12.0,
                COLOR_MUTED,
                z_admin(4),
                None,
            ));
            wy += 36.0;
        }
        let grid_bottom = (ly + 20.0).max(wy + 20.0);
        nodes.push(rounded(
            x,
            top,
            ladder_w,
            grid_bottom - top,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        nodes.push(rounded(
            wx,
            top,
            third,
            grid_bottom - top,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        nodes.extend(ladder);
        nodes.extend(workflows);
        y = grid_bottom + 24.0;
        // The projects card (Most runs order).
        let top = y;
        let mut body: Vec<SceneNode> = Vec::new();
        let description = format!(
            "{} of {} projects ran a workflow in the last {OUTCOMES_QUARTER_WEEKS} weeks",
            grouped(page.projects_current),
            grouped(page.projects_total)
        );
        let mut py =
            self.admin_section_card_header(&mut body, "Projects", Some(&description), x, top);
        let options = ["Most runs", "Widest use"];
        let seg_w = options
            .iter()
            .map(|o| self.measure_width_at(o, 12.0) + 20.0)
            .sum::<f64>()
            + 4.0;
        let seg_x = x + w - 20.0 - seg_w;
        body.push(rounded(
            seg_x,
            top + 14.0,
            seg_w,
            28.0,
            8.0,
            COLOR_TRACK,
            Rgba::TRANSPARENT,
            0.0,
            z_admin(3),
        ));
        let mut ox = seg_x + 2.0;
        for (index, option) in options.iter().enumerate() {
            let ow = self.measure_width_at(option, 12.0) + 20.0;
            if index == 0 {
                body.push(rounded(
                    ox,
                    top + 16.0,
                    ow,
                    24.0,
                    6.0,
                    COLOR_WHITE,
                    Rgba::TRANSPARENT,
                    0.0,
                    z_admin(4),
                ));
            }
            body.push(text_node_weighted(
                option,
                ox + 10.0,
                top + 16.0 + center_text(24.0, 12.0),
                12.0,
                if index == 0 { COLOR_TEXT } else { COLOR_MUTED },
                z_admin(5),
                None,
                500,
            ));
            ox += ow;
        }
        if page.project_rows.is_empty() {
            body.push(text_node(
                &format!("No project ran a workflow in the last {OUTCOMES_QUARTER_WEEKS} weeks."),
                x + 20.0,
                py,
                14.0,
                COLOR_MUTED,
                z_admin(3),
                None,
            ));
            py += 20.0;
        } else {
            let columns = admin_columns(
                x + 20.0,
                w - 40.0,
                &[
                    ("Project", None, false),
                    ("Active each week", Some(192.0), false),
                    ("Runs", Some(128.0), false),
                    ("Deliverables", Some(112.0), true),
                    ("Main workflow", None, false),
                    ("Last active", Some(112.0), true),
                ],
            );
            for column in &columns {
                if column.right {
                    let lw = self.measure_width_at(&column.label, 12.0);
                    body.push(text_node(
                        &column.label,
                        column.x + column.w - 8.0 - lw,
                        py,
                        12.0,
                        COLOR_MUTED,
                        z_admin(3),
                        None,
                    ));
                } else {
                    body.push(text_node(
                        &column.label,
                        column.x + 8.0,
                        py,
                        12.0,
                        COLOR_MUTED,
                        z_admin(3),
                        None,
                    ));
                }
            }
            py += 26.0;
            Self::admin_row_rule(&mut body, &columns, py, z_admin(3));
            const ROW_H: f64 = 48.0;
            for row in &page.project_rows {
                if self.admin_row_visible(py, ROW_H) {
                    let c = &columns;
                    body.push(text_node_weighted(
                        &row.name,
                        c[0].x + 8.0,
                        py + 6.0,
                        14.0,
                        COLOR_TEXT,
                        z_admin(3),
                        Some(c[0].w - 16.0),
                        500,
                    ));
                    body.push(text_node(
                        &row.detail,
                        c[0].x + 8.0,
                        py + 26.0,
                        12.0,
                        COLOR_MUTED,
                        z_admin(3),
                        Some(c[0].w - 16.0),
                    ));
                    match row.share {
                        Some((share, previous)) => {
                            Self::admin_progress(
                                &mut body,
                                c[1].x + 8.0,
                                py + 22.0,
                                72.0,
                                4.0,
                                share * 100.0,
                                z_admin(3),
                            );
                            let pct = format_percent(share);
                            body.push(text_node_weighted(
                                &pct,
                                c[1].x + 88.0,
                                py + center_text(ROW_H, 12.0),
                                12.0,
                                COLOR_TEXT,
                                z_admin(3),
                                None,
                                500,
                            ));
                            if let Some((text, up)) = change_points(share, previous) {
                                body.push(text_node_weighted(
                                    &text,
                                    c[1].x + 128.0,
                                    py + center_text(ROW_H, 12.0),
                                    12.0,
                                    if up { ADMIN_COLOR_SUCCESS } else { COLOR_MUTED },
                                    z_admin(3),
                                    None,
                                    500,
                                ));
                            }
                        }
                        None => body.push(text_node(
                            "No members",
                            c[1].x + 8.0,
                            py + center_text(ROW_H, 12.0),
                            12.0,
                            COLOR_MUTED,
                            z_admin(3),
                            None,
                        )),
                    }
                    let runs = grouped(row.runs);
                    body.push(text_node_weighted(
                        &runs,
                        c[2].x + 8.0,
                        py + center_text(ROW_H, 14.0),
                        14.0,
                        COLOR_TEXT,
                        z_admin(3),
                        None,
                        500,
                    ));
                    // The sparkline as weekly ticks (the bar interim).
                    let spark_x = c[2].x + 52.0;
                    let peak = row
                        .runs_by_week
                        .iter()
                        .cloned()
                        .fold(0.0_f64, f64::max)
                        .max(1.0);
                    for (week, value) in row.runs_by_week.iter().enumerate() {
                        let h = (16.0 * value / peak).max(1.0);
                        body.push(SceneNode::Rect {
                            x: spark_x + week as f64 * 4.0,
                            y: py + 32.0 - h,
                            width: 3.0,
                            height: h,
                            color_rgba: Rgba(
                                COLOR_PRIMARY.0,
                                COLOR_PRIMARY.1,
                                COLOR_PRIMARY.2,
                                153,
                            ),
                            z_index: z_admin(3),
                        });
                    }
                    self.admin_cell(
                        &mut body,
                        &c[3],
                        &grouped(row.deliverables),
                        py + center_text(ROW_H, 14.0),
                        14.0,
                        COLOR_TEXT,
                        z_admin(3),
                    );
                    match &row.main_workflow {
                        Some((name, others)) => {
                            body.push(text_node(
                                name,
                                c[4].x + 8.0,
                                py + center_text(ROW_H, 12.0),
                                12.0,
                                COLOR_TEXT,
                                z_admin(3),
                                None,
                            ));
                            if *others > 0 {
                                let nw = self.measure_width_at(name, 12.0);
                                body.push(text_node(
                                    &format!("+{} more", grouped(*others)),
                                    c[4].x + 8.0 + nw + 4.0,
                                    py + center_text(ROW_H, 12.0),
                                    12.0,
                                    COLOR_MUTED,
                                    z_admin(3),
                                    None,
                                ));
                            }
                        }
                        None => body.push(text_node(
                            "No runs",
                            c[4].x + 8.0,
                            py + center_text(ROW_H, 12.0),
                            12.0,
                            COLOR_MUTED,
                            z_admin(3),
                            None,
                        )),
                    }
                    let last = match row.days_since_active {
                        Some(days) => format_days_ago(days),
                        None => format!("Over {OUTCOMES_WEEKS} weeks ago"),
                    };
                    self.admin_cell(
                        &mut body,
                        &c[5],
                        &last,
                        py + center_text(ROW_H, 12.0),
                        12.0,
                        COLOR_MUTED,
                        z_admin(3),
                    );
                    Self::admin_row_rule(&mut body, &columns, py + ROW_H, z_admin(3));
                }
                py += ROW_H;
            }
        }
        let bottom = py + 20.0;
        nodes.push(rounded(
            x,
            top,
            w,
            bottom - top,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z_admin(2),
        ));
        nodes.extend(body);
        self.admin_pages.content_bottom = bottom;
        nodes
    }
}
