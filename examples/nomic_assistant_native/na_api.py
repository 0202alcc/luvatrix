"""Native HTTP client stubs for assistant REST with cookie jar + silent refresh."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterator, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import na_auth
import na_config
import na_sse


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

    def fetch_session_list_sse_chunk(self, *, timeout_s: float = 5.0) -> str:
        """One blocking read of the list-watch SSE endpoint (tests / poll loop).

        Production will eventually keep a long-lived stream; this chunked read
        is enough to apply frames and prove Cookie injection on the watch URL.
        """
        _ = timeout_s
        path = na_sse.session_list_watch_path(kind="user")
        url = f"{self.base_url}{path}"
        headers = self._auth_headers()
        headers["Accept"] = "text/event-stream"
        response = self.transport.request("GET", url, headers=headers, body=None)
        self._capture_set_cookie(response)
        if response.status == 401:
            if not self.refresh_session():
                self.auth.clear()
                raise AuthRequiredError("wos-session refresh failed; login required")
            response = self.transport.request(
                "GET",
                url,
                headers=self._auth_headers() | {"Accept": "text/event-stream"},
                body=None,
            )
            self._capture_set_cookie(response)
        if response.status >= 400:
            raise RuntimeError(f"GET {path} failed with HTTP {response.status}")
        return response.body.decode("utf-8", errors="replace")

    def iter_session_list_frames(self) -> Iterator[dict[str, Any]]:
        chunk = self.fetch_session_list_sse_chunk()
        yield from na_sse.parse_sse_frames(chunk)
