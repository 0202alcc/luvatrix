"""Drop-in ``luvatrix permissions`` CLI subcommand plugin.

Registered automatically via ``CliCommandRegistry.discover_package`` so
``main.py`` stays minimal and free of eager heavy imports.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from luvatrix_core.cli.registry import CliCommandRegistry


def _add_common_store_args(parser: argparse.ArgumentParser, *, suppress_default: bool) -> None:
    store_kwargs: dict[str, Any] = {
        "type": Path,
        "help": "Override path to permissions.json store.",
    }
    json_kwargs: dict[str, Any] = {
        "action": "store_true",
        "help": "Emit machine-readable JSON output.",
    }
    if suppress_default:
        store_kwargs["default"] = argparse.SUPPRESS
        json_kwargs["default"] = argparse.SUPPRESS
    else:
        store_kwargs["default"] = None
        json_kwargs["default"] = False
    parser.add_argument("--store", **store_kwargs)
    parser.add_argument("--json", dest="json_output", **json_kwargs)


def _add_audit_sink_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--audit-sqlite", type=Path, default=None, help="SQLite audit database path.")
    parser.add_argument("--audit-jsonl", type=Path, default=None, help="JSONL audit log path.")


def _configure_permissions_parser(parser: argparse.ArgumentParser) -> None:
    _add_common_store_args(parser, suppress_default=False)
    sub = parser.add_subparsers(dest="permissions_action")
    sub.required = True

    p_list = sub.add_parser("list", help="List apps with recorded capability permissions")
    _add_common_store_args(p_list, suppress_default=True)

    p_show = sub.add_parser("show", help="Show capability grants for an app")
    p_show.add_argument("app_id", help="Application identifier (from app.toml)")
    p_show.add_argument("--hash", dest="content_hash", default=None, help="Specific app content SHA-256 hash.")
    p_show.add_argument("--app-dir", type=Path, default=None, help="Compute content hash from an app directory.")
    _add_common_store_args(p_show, suppress_default=True)

    p_grant = sub.add_parser("grant", help="Grant one or more capabilities to an app")
    p_grant.add_argument("app_id", help="Application identifier")
    p_grant.add_argument("capabilities", nargs="+", help="Capability names to grant")
    p_grant.add_argument("--hash", dest="content_hash", default=None, help="Target app content SHA-256 hash.")
    p_grant.add_argument("--app-dir", type=Path, default=None, help="Compute content hash from an app directory.")
    p_grant.add_argument("--reason", default=None, help="Optional human-readable reason for the grant.")
    _add_audit_sink_args(p_grant)
    _add_common_store_args(p_grant, suppress_default=True)

    p_revoke = sub.add_parser("revoke", help="Revoke or explicitly deny capabilities for an app")
    p_revoke.add_argument("app_id", help="Application identifier")
    p_revoke.add_argument(
        "capabilities",
        nargs="*",
        help="Capabilities to revoke (omit to revoke all recorded grants for the app).",
    )
    p_revoke.add_argument("--hash", dest="content_hash", default=None, help="Specific app content SHA-256 hash.")
    p_revoke.add_argument("--app-dir", type=Path, default=None, help="Compute content hash from an app directory.")
    p_revoke.add_argument(
        "--deny",
        action="store_true",
        help="Persist explicit DENIED decisions instead of deleting entries (blocks Tier 0 auto-grant).",
    )
    p_revoke.add_argument("--reason", default=None, help="Optional reason recorded with --deny.")
    _add_audit_sink_args(p_revoke)
    _add_common_store_args(p_revoke, suppress_default=True)

    p_reset = sub.add_parser("reset", help="Clear recorded permissions for an app or all apps")
    p_reset.add_argument("app_id", nargs="?", default=None, help="Application identifier to reset.")
    p_reset.add_argument("--all", dest="reset_all", action="store_true", help="Reset permissions for all apps.")
    p_reset.add_argument("--hash", dest="content_hash", default=None, help="Specific app content SHA-256 hash.")
    p_reset.add_argument("--app-dir", type=Path, default=None, help="Compute content hash from an app directory.")
    _add_audit_sink_args(p_reset)
    _add_common_store_args(p_reset, suppress_default=True)

    p_audit = sub.add_parser("audit", help="Inspect recorded capability policy audit logs")
    _add_audit_sink_args(p_audit)
    p_audit.add_argument("--app-id", default=None, help="Filter audit events to a single app_id.")
    p_audit.add_argument("--action", default=None, help="Filter audit events by action name.")
    p_audit.add_argument("--limit", type=int, default=50, help="Maximum events to display (0 for unlimited).")
    p_audit.add_argument("--summary", action="store_true", help="Show aggregated counts instead of raw events.")
    _add_common_store_args(p_audit, suppress_default=True)


def register_cli_commands(registry: CliCommandRegistry) -> None:
    """Register the ``permissions`` subcommand on the given CLI registry."""
    registry.register_command(
        "permissions",
        help="Inspect, grant, revoke, reset, and audit app capability permissions",
        configure_parser=_configure_permissions_parser,
        handler="luvatrix_core.cli.commands.permissions:handle_permissions_command",
    )


def _open_audit_logger(audit_sqlite: Path | None, audit_jsonl: Path | None):
    sinks = []
    if audit_sqlite is not None:
        from luvatrix_core.core.audit import SQLiteAuditSink

        sinks.append(SQLiteAuditSink(audit_sqlite))
    if audit_jsonl is not None:
        from luvatrix_core.core.audit import JsonlAuditSink

        sinks.append(JsonlAuditSink(audit_jsonl))
    if not sinks:
        return None, None
    if len(sinks) == 1:
        return sinks[0].log, sinks[0]
    from luvatrix_core.core.audit import CompositeAuditSink

    composite = CompositeAuditSink(sinks)
    return composite.log, composite


def _resolve_target_hash(
    store,
    app_id: str,
    *,
    content_hash: str | None,
    app_dir: Path | None,
    fallback_to_latest: bool,
) -> str | None:
    from luvatrix_core.core.capability_policy import compute_app_content_hash

    if content_hash is not None and app_dir is not None:
        raise ValueError("pass either --hash or --app-dir, not both")
    if content_hash is not None:
        if not content_hash.strip():
            raise ValueError("--hash must be non-empty")
        return content_hash.strip()
    if app_dir is not None:
        return compute_app_content_hash(app_dir)
    if fallback_to_latest:
        return store.latest_content_hash(app_id)
    return None


def _emit_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


def _grant_to_dict(grant) -> dict[str, Any]:
    out = grant.to_dict()
    out["capability"] = grant.capability
    return out


def _read_audit_events(
    *,
    audit_sqlite: Path | None,
    audit_jsonl: Path | None,
    app_id: str | None,
    action: str | None,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    if audit_jsonl is not None and audit_jsonl.exists():
        for line in audit_jsonl.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                events.append(row)
    if audit_sqlite is not None and audit_sqlite.exists():
        with closing(sqlite3.connect(audit_sqlite)) as conn:
            try:
                rows = conn.execute(
                    "SELECT payload_json FROM audit_events ORDER BY id ASC"
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
            for (payload_json,) in rows:
                try:
                    row = json.loads(payload_json)
                except (TypeError, json.JSONDecodeError):
                    continue
                if isinstance(row, dict):
                    events.append(row)

    filtered: list[dict[str, Any]] = []
    for ev in events:
        if app_id is not None and ev.get("app_id") != app_id:
            continue
        if action is not None and ev.get("action") != action:
            continue
        filtered.append(ev)
    return filtered


def _summarize_events(events: list[dict[str, Any]]) -> dict[str, Any]:
    by_action: dict[str, int] = {}
    by_capability: dict[str, int] = {}
    by_actor: dict[str, int] = {}
    for ev in events:
        act = str(ev.get("action", ""))
        by_action[act] = by_action.get(act, 0) + 1
        cap = ev.get("capability")
        if isinstance(cap, str) and cap:
            by_capability[cap] = by_capability.get(cap, 0) + 1
        actor = str(ev.get("actor", ""))
        if actor:
            by_actor[actor] = by_actor.get(actor, 0) + 1
    return {
        "total": len(events),
        "by_action": by_action,
        "by_capability": by_capability,
        "by_actor": by_actor,
    }


def handle_permissions_command(args: argparse.Namespace) -> int:
    """Execute ``luvatrix permissions <action>`` subcommands."""
    from luvatrix_core.core.capability_policy import (
        InvalidCapabilityError,
        PermissionDecision,
        PermissionStore,
        PermissionStoreError,
        SymlinkEscapeError,
        default_permissions_store_path,
    )

    action = getattr(args, "permissions_action", None)
    json_output = bool(getattr(args, "json_output", False))

    if action == "audit":
        audit_sqlite: Path | None = getattr(args, "audit_sqlite", None)
        audit_jsonl: Path | None = getattr(args, "audit_jsonl", None)
        if audit_sqlite is None and audit_jsonl is None:
            print("error: specify at least one of --audit-sqlite or --audit-jsonl", file=sys.stderr)
            return 2
        events = _read_audit_events(
            audit_sqlite=audit_sqlite,
            audit_jsonl=audit_jsonl,
            app_id=getattr(args, "app_id", None),
            action=getattr(args, "action", None),
        )
        if getattr(args, "summary", False):
            summary = _summarize_events(events)
            if json_output:
                _emit_json(summary)
            else:
                print(f"total={summary['total']}")
                for act, count in sorted(summary["by_action"].items()):
                    print(f"  {act}: {count}")
            return 0

        limit = int(getattr(args, "limit", 50))
        shown = events[-limit:] if limit > 0 else events
        if json_output:
            _emit_json({"total": len(events), "events": shown})
        else:
            if not shown:
                print("No matching audit events.")
            for ev in shown:
                print(
                    f"{ev.get('ts_ns', 0)} actor={ev.get('actor', '')} "
                    f"action={ev.get('action', '')} app_id={ev.get('app_id', '')} "
                    f"capability={ev.get('capability', '')} source={ev.get('source', '')}"
                )
        return 0

    store_path = getattr(args, "store", None) or default_permissions_store_path()
    try:
        store = PermissionStore(store_path)
    except PermissionStoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if action == "list":
        apps_out: list[dict[str, Any]] = []
        for app_id in store.list_apps():
            latest_hash = store.latest_content_hash(app_id)
            grants = store.list_grants(app_id, content_hash=latest_hash)
            granted_count = sum(1 for g in grants.values() if g.decision == PermissionDecision.GRANTED)
            denied_count = sum(1 for g in grants.values() if g.decision == PermissionDecision.DENIED)
            apps_out.append(
                {
                    "app_id": app_id,
                    "latest_content_hash": latest_hash,
                    "granted": granted_count,
                    "denied": denied_count,
                    "total": len(grants),
                }
            )
        if json_output:
            _emit_json({"store": str(store.path), "apps": apps_out})
        elif not apps_out:
            print("No recorded app permissions.")
        else:
            for item in apps_out:
                print(
                    f"{item['app_id']} hash={item['latest_content_hash']} "
                    f"granted={item['granted']} denied={item['denied']}"
                )
        return 0

    if action == "show":
        try:
            target_hash = _resolve_target_hash(
                store,
                args.app_id,
                content_hash=args.content_hash,
                app_dir=args.app_dir,
                fallback_to_latest=True,
            )
        except (ValueError, FileNotFoundError, NotADirectoryError, SymlinkEscapeError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

        grants_map = store.list_grants(args.app_id, content_hash=target_hash) if target_hash else {}
        grants_list = [
            _grant_to_dict(g)
            for g in sorted(grants_map.values(), key=lambda item: (int(item.tier), item.capability))
        ]
        if json_output:
            _emit_json(
                {
                    "app_id": args.app_id,
                    "content_hash": target_hash,
                    "grants": grants_list,
                }
            )
        elif not grants_list:
            print(f"No recorded permissions for {args.app_id}.")
        else:
            print(f"{args.app_id} (hash={target_hash})")
            for g in grants_list:
                reason_suffix = f" reason={g['reason']}" if g.get("reason") else ""
                print(
                    f"  [tier {g['tier']}] {g['capability']}: {g['decision']} "
                    f"(source={g['source']}{reason_suffix})"
                )
        return 0

    audit_logger, audit_sink = _open_audit_logger(
        getattr(args, "audit_sqlite", None),
        getattr(args, "audit_jsonl", None),
    )
    try:
        if action == "grant":
            try:
                target_hash = _resolve_target_hash(
                    store,
                    args.app_id,
                    content_hash=args.content_hash,
                    app_dir=args.app_dir,
                    fallback_to_latest=True,
                )
            except (ValueError, FileNotFoundError, NotADirectoryError, SymlinkEscapeError) as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            if not target_hash:
                print(
                    "error: content hash required; pass --hash or --app-dir for an app with no recorded hash",
                    file=sys.stderr,
                )
                return 2

            recorded = []
            try:
                for raw_cap in args.capabilities:
                    grant = store.grant(
                        args.app_id,
                        target_hash,
                        raw_cap,
                        source="cli",
                        reason=args.reason,
                    )
                    recorded.append(grant)
                    if audit_logger is not None:
                        audit_logger(
                            {
                                "ts_ns": time.time_ns(),
                                "action": "cli_permission_granted",
                                "actor": "cli_permissions",
                                "app_id": args.app_id,
                                "content_hash": target_hash,
                                "capability": grant.capability,
                                "tier": int(grant.tier),
                                "source": "cli",
                                "reason": args.reason,
                            }
                        )
            except (InvalidCapabilityError, ValueError) as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2

            if json_output:
                _emit_json(
                    {
                        "app_id": args.app_id,
                        "content_hash": target_hash,
                        "grants": [_grant_to_dict(g) for g in recorded],
                    }
                )
            else:
                for g in recorded:
                    print(f"granted {g.capability} (tier {int(g.tier)}) for {args.app_id}")
            return 0

        if action == "revoke":
            try:
                target_hash = _resolve_target_hash(
                    store,
                    args.app_id,
                    content_hash=args.content_hash,
                    app_dir=args.app_dir,
                    fallback_to_latest=bool(args.deny),
                )
            except (ValueError, FileNotFoundError, NotADirectoryError, SymlinkEscapeError) as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2

            if args.deny:
                if not args.capabilities:
                    print("error: --deny requires at least one capability name", file=sys.stderr)
                    return 2
                if not target_hash:
                    print(
                        "error: content hash required for --deny; pass --hash or --app-dir",
                        file=sys.stderr,
                    )
                    return 2
                denied = []
                try:
                    for raw_cap in args.capabilities:
                        entry = store.deny(
                            args.app_id,
                            target_hash,
                            raw_cap,
                            source="cli",
                            reason=args.reason,
                        )
                        denied.append(entry)
                        if audit_logger is not None:
                            audit_logger(
                                {
                                    "ts_ns": time.time_ns(),
                                    "action": "cli_permission_denied",
                                    "actor": "cli_permissions",
                                    "app_id": args.app_id,
                                    "content_hash": target_hash,
                                    "capability": entry.capability,
                                    "tier": int(entry.tier),
                                    "source": "cli",
                                    "reason": args.reason,
                                }
                            )
                except (InvalidCapabilityError, ValueError) as exc:
                    print(f"error: {exc}", file=sys.stderr)
                    return 2
                if json_output:
                    _emit_json(
                        {
                            "app_id": args.app_id,
                            "content_hash": target_hash,
                            "denied": [_grant_to_dict(g) for g in denied],
                        }
                    )
                else:
                    for g in denied:
                        print(f"denied {g.capability} (tier {int(g.tier)}) for {args.app_id}")
                return 0

            removed_total = 0
            try:
                if args.capabilities:
                    for raw_cap in args.capabilities:
                        removed = store.revoke(args.app_id, raw_cap, content_hash=target_hash)
                        removed_total += removed
                        if audit_logger is not None:
                            audit_logger(
                                {
                                    "ts_ns": time.time_ns(),
                                    "action": "cli_permission_revoked",
                                    "actor": "cli_permissions",
                                    "app_id": args.app_id,
                                    "content_hash": target_hash or "",
                                    "capability": raw_cap,
                                    "removed": removed,
                                    "source": "cli",
                                }
                            )
                else:
                    removed_total = store.revoke(args.app_id, content_hash=target_hash)
                    if audit_logger is not None:
                        audit_logger(
                            {
                                "ts_ns": time.time_ns(),
                                "action": "cli_permission_revoked",
                                "actor": "cli_permissions",
                                "app_id": args.app_id,
                                "content_hash": target_hash or "",
                                "capability": "*",
                                "removed": removed_total,
                                "source": "cli",
                            }
                        )
            except (InvalidCapabilityError, ValueError) as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2

            if json_output:
                _emit_json(
                    {
                        "app_id": args.app_id,
                        "content_hash": target_hash,
                        "removed": removed_total,
                    }
                )
            else:
                print(f"revoked {removed_total} permission entry(ies) for {args.app_id}")
            return 0

        if action == "reset":
            if args.reset_all:
                if args.app_id is not None:
                    print("error: do not pass both an app_id and --all", file=sys.stderr)
                    return 2
                apps = store.list_apps()
                removed_total = 0
                for app_id in apps:
                    removed_total += store.revoke(app_id)
                if audit_logger is not None:
                    audit_logger(
                        {
                            "ts_ns": time.time_ns(),
                            "action": "cli_permission_reset_all",
                            "actor": "cli_permissions",
                            "apps_cleared": len(apps),
                            "removed": removed_total,
                            "source": "cli",
                        }
                    )
                if json_output:
                    _emit_json({"reset_all": True, "apps_cleared": len(apps), "removed": removed_total})
                else:
                    print(f"reset permissions for {len(apps)} app(s) ({removed_total} entries removed)")
                return 0

            if not args.app_id:
                print("error: specify an app_id or pass --all", file=sys.stderr)
                return 2
            try:
                target_hash = _resolve_target_hash(
                    store,
                    args.app_id,
                    content_hash=args.content_hash,
                    app_dir=args.app_dir,
                    fallback_to_latest=False,
                )
            except (ValueError, FileNotFoundError, NotADirectoryError, SymlinkEscapeError) as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2

            removed_total = store.revoke(args.app_id, content_hash=target_hash)
            if audit_logger is not None:
                audit_logger(
                    {
                        "ts_ns": time.time_ns(),
                        "action": "cli_permission_reset",
                        "actor": "cli_permissions",
                        "app_id": args.app_id,
                        "content_hash": target_hash or "",
                        "removed": removed_total,
                        "source": "cli",
                    }
                )
            if json_output:
                _emit_json(
                    {
                        "app_id": args.app_id,
                        "content_hash": target_hash,
                        "removed": removed_total,
                    }
                )
            else:
                print(f"reset permissions for {args.app_id} ({removed_total} entries removed)")
            return 0
    finally:
        close_fn = getattr(audit_sink, "close", None)
        if callable(close_fn):
            close_fn()

    print(f"error: unknown permissions action: {action!r}", file=sys.stderr)
    return 2
