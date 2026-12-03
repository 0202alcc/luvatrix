"""Native HTTP client stubs for assistant REST with cookie jar + silent refresh."""
from __future__ import annotations

import http.client
import json
import socket
import time
from dataclasses import dataclass
from typing import Any, Iterator, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

import na_auth
import na_config
import na_seed
import na_sse
import na_store


class AuthRequiredError(RuntimeError):
    """Raised when ``wos-session`` refresh fails and the login sheet must return."""


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes


class HttpTransport(Protocol):
    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> HttpResponse: ...


class UrllibTransport:
    """Minimal stdlib transport used outside unit tests."""

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> HttpResponse:
        req = Request(url, data=body, method=method.upper())
        for key, value in (headers or {}).items():
            req.add_header(key, value)
        try:
            with urlopen(req, timeout=30) as resp:  # noqa: S310 - host pinned by callers
                raw_headers = {str(k): str(v) for k, v in resp.headers.items()}
                return HttpResponse(status=int(resp.status), headers=raw_headers, body=resp.read())
        except HTTPError as exc:
            raw_headers = {str(k): str(v) for k, v in (exc.headers or {}).items()}
            return HttpResponse(status=int(exc.code), headers=raw_headers, body=exc.read() or b"")
        except URLError as exc:
            raise RuntimeError(f"network error contacting {url}") from exc


def _header_get(headers: dict[str, str], name: str) -> str | None:
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value
    return None


class AssistantApiClient:
    def __init__(
        self,
        *,
        auth: na_auth.AuthSession,
        transport: HttpTransport | None = None,
        base_url: str = na_config.BASE_URL,
    ) -> None:
        self.auth = auth
        self.transport = transport or UrllibTransport()
        self.base_url = base_url.rstrip("/")

    def _auth_headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        cookie = self.auth.cookie_header()
        if cookie:
            headers["Cookie"] = cookie
        return headers

    def _capture_set_cookie(self, response: HttpResponse) -> None:
        set_cookie = _header_get(response.headers, "Set-Cookie")
        if set_cookie:
            self.auth.apply_set_cookie(set_cookie)

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        retry_on_unauthorized: bool = True,
    ) -> Any:
        url = f"{self.base_url}{path}"
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        headers = self._auth_headers()
        if body is not None:
            headers["Content-Type"] = "application/json"
        response = self.transport.request(method, url, headers=headers, body=body)
        self._capture_set_cookie(response)

        if response.status == 401 and retry_on_unauthorized:
            if not self.refresh_session():
                self.auth.clear()
                raise AuthRequiredError("wos-session refresh failed; login required")
            return self._request_json(
                method,
                path,
                payload=payload,
                retry_on_unauthorized=False,
            )

        if response.status >= 400:
            raise RuntimeError(f"{method} {path} failed with HTTP {response.status}")
        if not response.body:
            return None
        return json.loads(response.body.decode("utf-8"))

    def refresh_session(self) -> bool:
        """Hit Next ``/api/docs-session`` to rotate ``wos-session`` when possible."""
        headers = self._auth_headers()
        response = self.transport.request(
            "GET",
            f"{self.base_url}/api/docs-session",
            headers=headers,
            body=None,
        )
        self._capture_set_cookie(response)
        return response.status == 200 and not self.auth.needs_login()

    def get_docs_session(self) -> dict[str, Any]:
        result = self._request_json("GET", "/api/docs-session", retry_on_unauthorized=False)
        if not isinstance(result, dict):
            raise RuntimeError("docs-session returned a non-object payload")
        return result

    def submit_prompt(
        self,
        *,
        session_id: str,
        text: str,
        client_request_id: str,
    ) -> dict[str, Any]:
        result = self._request_json(
            "POST",
            f"/api/assistant/{session_id}/submit",
            payload={
                "clientRequestId": client_request_id,
                "prompt": {"text": text},
            },
        )
        if not isinstance(result, dict):
            raise RuntimeError("submit returned a non-object payload")
        return result

    def _request_raw(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        retry_on_unauthorized: bool = True,
    ) -> HttpResponse:
        url = path if path.startswith("http://") or path.startswith("https://") else f"{self.base_url}{path}"
        merged = self._auth_headers()
        if headers:
            merged.update(headers)
        response = self.transport.request(method, url, headers=merged, body=body)
        self._capture_set_cookie(response)
        if response.status == 401 and retry_on_unauthorized:
            if not self.refresh_session():
                self.auth.clear()
                raise AuthRequiredError("wos-session refresh failed; login required")
            return self._request_raw(
                method,
                path,
                headers=headers,
                body=body,
                retry_on_unauthorized=False,
            )
        return response

    def _load_action_id_map(self) -> dict[str, str]:
        """Discover Next-Action hashes from `/assistant` HTML + referenced JS."""
        page = self._request_raw(
            "GET",
            "/assistant",
            headers={"Accept": "text/html"},
        )
        if page.status >= 400:
            raise RuntimeError(f"GET /assistant failed with HTTP {page.status}")
        html = page.body.decode("utf-8", errors="replace")
        found = na_seed.discover_server_action_ids(html)
        for script_url in na_seed.extract_script_urls(html, base_url=self.base_url):
            # Limit fan-out — action maps usually live in a small set of chunks.
            if len(found) >= 2:
                break
            try:
                script = self._request_raw(
                    "GET",
                    script_url,
                    headers={"Accept": "*/*"},
                    retry_on_unauthorized=False,
                )
            except Exception:  # noqa: BLE001
                continue
            if script.status >= 400 or not script.body:
                continue
            found.update(
                na_seed.discover_server_action_ids(
                    script.body.decode("utf-8", errors="replace")
                )
            )
        return found

    def _post_server_action(
        self,
        *,
        action_id: str,
        args: list[Any],
        path: str = "/assistant",
    ) -> str:
        body = json.dumps(args).encode("utf-8")
        response = self._request_raw(
            "POST",
            path,
            headers={
                "Accept": "text/x-component",
                "Content-Type": "text/plain;charset=UTF-8",
                "Next-Action": action_id,
                "Origin": self.base_url,
            },
            body=body,
        )
        if response.status >= 400:
            raise RuntimeError(
                f"Server Action POST {path} failed with HTTP {response.status}"
            )
        return response.body.decode("utf-8", errors="replace")

    def seed_chat_history(self) -> list[na_store.SessionSummary]:
        """Load interactive sidebar sessions via Server Action, else RSC scrape."""
        if self.auth.needs_login():
            raise AuthRequiredError("login required before seeding chat history")
        action_map = self._load_action_id_map()
        action_id = action_map.get("getChatHistoryAction")
        if action_id:
            flight = self._post_server_action(action_id=action_id, args=[{}])
            sessions = na_seed.parse_sessions_from_payload(flight)
            if sessions:
                return sessions
        # Fallback: authenticated RSC payload of /assistant.
        rsc = self._request_raw(
            "GET",
            "/assistant",
            headers={
                "Accept": "text/x-component",
                "RSC": "1",
            },
        )
        if rsc.status >= 400:
            raise RuntimeError(f"GET /assistant RSC failed with HTTP {rsc.status}")
        return na_seed.parse_sessions_from_payload(
            rsc.body.decode("utf-8", errors="replace")
        )

    def create_interactive_session(self) -> str:
        """Create an empty interactive session via ``createAssistantSessionAction``."""
        if self.auth.needs_login():
            raise AuthRequiredError("login required before creating a session")
        action_map = self._load_action_id_map()
        action_id = action_map.get("createAssistantSessionAction")
        if not action_id:
            raise RuntimeError("createAssistantSessionAction hash not found in page JS")
        flight = self._post_server_action(
            action_id=action_id,
            args=[{"fileIds": []}],
        )
        session_id = na_seed.parse_created_session_id(flight)
        if not session_id:
            raise RuntimeError("createAssistantSessionAction returned no session id")
        return session_id

    def _fetch_sse_chunk_streaming(self, url: str, headers: dict[str, str], *, timeout_s: float) -> HttpResponse:
        """Read a short SSE window without waiting for the stream to close."""
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            raise RuntimeError(f"unsupported SSE URL scheme: {parsed.scheme}")
        host = parsed.hostname or ""
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        conn: http.client.HTTPConnection
        if parsed.scheme == "https":
            conn = http.client.HTTPSConnection(host, port, timeout=timeout_s)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout_s)
        try:
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            raw_headers = {str(k): str(v) for k, v in resp.getheaders()}
            chunks: list[bytes] = []
            deadline = time.monotonic() + max(0.5, float(timeout_s))
            while time.monotonic() < deadline:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if resp.fp is not None and hasattr(resp.fp, "raw"):
                    sock = getattr(resp.fp.raw, "_sock", None)
                    if sock is not None:
                        try:
                            sock.settimeout(min(1.0, remaining))
                        except Exception:  # noqa: BLE001
                            pass
                try:
                    piece = resp.read(4096)
                except (TimeoutError, socket.timeout):
                    break
                if not piece:
                    break
                chunks.append(piece)
                joined = b"".join(chunks)
                # Stop once we have at least one framed event + a little buffer.
                if joined.count(b"\n\n") >= 1 and len(joined) >= 32:
                    break
                if len(joined) >= 65536:
                    break
            return HttpResponse(
                status=int(resp.status),
                headers=raw_headers,
                body=b"".join(chunks),
            )
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    def fetch_session_list_sse_chunk(self, *, timeout_s: float = 5.0) -> str:
        """Read a short window of the list-watch SSE stream (Cookie-authenticated).

        Uses a streaming socket read for the live UrllibTransport path so we do
        not block until the server closes the event stream. Fake/unit transports
        still go through ``transport.request`` and return the full body.
        """
        path = na_sse.session_list_watch_path(kind="user")
        url = f"{self.base_url}{path}"
        headers = self._auth_headers()
        headers["Accept"] = "text/event-stream"

        if isinstance(self.transport, UrllibTransport):
            response = self._fetch_sse_chunk_streaming(url, headers, timeout_s=timeout_s)
        else:
            response = self.transport.request("GET", url, headers=headers, body=None)

        self._capture_set_cookie(response)
        if response.status == 401:
            if not self.refresh_session():
                self.auth.clear()
                raise AuthRequiredError("wos-session refresh failed; login required")
            headers = self._auth_headers() | {"Accept": "text/event-stream"}
            if isinstance(self.transport, UrllibTransport):
                response = self._fetch_sse_chunk_streaming(
                    url, headers, timeout_s=timeout_s
                )
            else:
                response = self.transport.request("GET", url, headers=headers, body=None)
            self._capture_set_cookie(response)
        if response.status >= 400:
            raise RuntimeError(f"GET {path} failed with HTTP {response.status}")
        return response.body.decode("utf-8", errors="replace")

    def iter_session_list_frames(self) -> Iterator[dict[str, Any]]:
        chunk = self.fetch_session_list_sse_chunk()
        yield from na_sse.parse_sse_frames(chunk)
