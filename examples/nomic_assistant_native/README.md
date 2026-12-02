# Nomic Assistant (native iOS scaffold)

Headless-testable Luvatrix scene scaffold for Option A native iOS UI:

- Sidebar sessions + transcript + composer chrome
- Auth helpers that harvest `wos-session` from a WKWebView login sheet into a Keychain-backed string store
- HTTP client stubs with Cookie injection, `Set-Cookie` rotation, and `/api/docs-session` refresh on 401

## Why `examples/`?

`nomic-ai/drive-next` was not available on the Linux same_vm worker. The plan still
targets `apps/nomic-assistant-native/` beside `apps/drive-desktop` once drive-next is
reachable; this folder is the portable scaffold until then.

## Tests

From a Luvatrix worktree:

```bash
uv run --extra desktop --with pytest pytest examples/nomic_assistant_native/tests -q
```

## Bundle id

`ai.nomic.drive.assistant.native` — coexists with the WebKit shell `ai.nomic.drive.assistant`.
