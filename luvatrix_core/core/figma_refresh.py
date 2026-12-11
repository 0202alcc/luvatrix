"""Opt-in live Figma REST refresh for the engine.

The engine renders from snapshots by default. When a read-only Figma
personal access token is available it is read from the ``FIGMA_TOKEN``
environment variable at runtime (never from a file inside any repo) and
sent only as the ``X-Figma-Token`` header on ``api.figma.com`` requests.
Responses are cached on disk, so runs without a token keep working from
the cached or frozen snapshots and tests/CI never touch the network.

The token value must never be committed, printed, logged, written into a
cache file, or included in an error message; this module only places it
in request headers and keeps every other surface token-free.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlencode

from .figma_document import FigmaDocument, parse_figma_document

__all__ = [
    "FigmaRefreshClient",
    "FigmaRefreshError",
    "FigmaRefreshResult",
]

Transport = Callable[[str, dict[str, str], float], tuple[int, bytes]]

_SCOPE_SLUG_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
_SCOPE_SLUG_MAX = 60


def _scope_slug(node_ids: Sequence[str]) -> str:
    """Deterministic filename slug for a scoped fetch's node ids."""
    normalized = sorted({str(node_id) for node_id in node_ids})
    joined = _SCOPE_SLUG_SAFE.sub("-", "-".join(normalized))
    if len(joined) > _SCOPE_SLUG_MAX:
        digest = hashlib.sha1(joined.encode("utf-8")).hexdigest()[:12]
        joined = f"{joined[: _SCOPE_SLUG_MAX - 13]}-{digest}"
    return joined


class FigmaRefreshError(RuntimeError):
    """Raised when a live refresh cannot be performed.

    Messages must never contain the token value; they carry the failing
    request path, HTTP status, and a short response excerpt.
    """


def _urllib_transport(url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as error:
        return int(error.code), error.read()
    except urllib.error.URLError as error:
        raise FigmaRefreshError(f"request to {url} failed: {error.reason}") from error


@dataclass(frozen=True)
class FigmaRefreshResult:
    document: FigmaDocument
    source: str  # "live" or "cache"
    cache_path: Path | None
    fetched_at: float


class FigmaRefreshClient:
    """Fetch and cache Figma REST payloads behind the snapshot-first engine."""

    def __init__(
        self,
        *,
        token: str | None = None,
        file_key: str,
        cache_dir: Path | None = None,
        api_base: str = "https://api.figma.com",
        transport: Transport | None = None,
        timeout: float = 30.0,
    ) -> None:
        if not file_key:
            raise ValueError("file_key must be non-empty")
        self._token = (token or "").strip() or None
        self._file_key = str(file_key)
        self._cache_dir = Path(cache_dir) if cache_dir is not None else None
        self._api_base = str(api_base).rstrip("/")
        self._transport: Transport = transport or _urllib_transport
        self._timeout = float(timeout)

    @classmethod
    def from_env(
        cls,
        *,
        file_key: str,
        cache_dir: Path | None = None,
        api_base: str = "https://api.figma.com",
        transport: Transport | None = None,
        timeout: float = 30.0,
        env: Mapping[str, str] | None = None,
    ) -> "FigmaRefreshClient":
        environment = os.environ if env is None else env
        return cls(
            token=environment.get("FIGMA_TOKEN"),
            file_key=file_key,
            cache_dir=cache_dir,
            api_base=api_base,
            transport=transport,
            timeout=timeout,
        )

    @property
    def has_token(self) -> bool:
        return self._token is not None

    def fetch_document(
        self,
        *,
        force: bool = False,
        node_ids: Sequence[str] | None = None,
    ) -> FigmaRefreshResult:
        """Fetch (or reuse a cached) document payload and parse it.

        With ``node_ids`` the REST call scopes the payload to those node
        subtrees (``GET /v1/files/:key?ids=...``), keeping the response
        small for per-frame refreshes. Scoped fetches cache to
        scope-tagged files so a partial payload can never poison the
        full-document snapshot cache.
        """
        cache_path = self._document_cache_path(node_ids)
        if not force and cache_path is not None and cache_path.exists():
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            return FigmaRefreshResult(
                document=parse_figma_document(data),
                source="cache",
                cache_path=cache_path,
                fetched_at=cache_path.stat().st_mtime,
            )
        if not self._token:
            raise FigmaRefreshError(
                "no FIGMA_TOKEN is set and no cached document snapshot is available; "
                "provide the read-only token via the FIGMA_TOKEN environment variable "
                "or run one live refresh to seed the cache"
            )
        path = f"/v1/files/{self._file_key}"
        if node_ids:
            path += "?" + urlencode({"ids": ",".join(node_ids)})
        data = self._get_json(path)
        if cache_path is not None:
            self._write_cache(cache_path, data)
        return FigmaRefreshResult(
            document=parse_figma_document(data),
            source="live",
            cache_path=cache_path,
            fetched_at=time.time(),
        )

    def fetch_node_images(
        self,
        node_ids: Sequence[str],
        *,
        image_format: str = "png",
        scale: int = 1,
    ) -> dict[str, str]:
        """Export node renders: returns node id -> hosted image URL."""
        if not node_ids:
            return {}
        query = urlencode({"ids": ",".join(node_ids), "format": image_format, "scale": str(scale)})
        data = self._get_json(f"/v1/images/{self._file_key}?{query}")
        images = data.get("images") if isinstance(data, Mapping) else None
        if not isinstance(images, Mapping):
            return {}
        return {str(key): str(value) for key, value in images.items() if value}

    def fetch_image_fills(self) -> dict[str, str]:
        """Image fill refs -> hosted URLs (``GET /v1/files/:key/images``)."""
        data = self._get_json(f"/v1/files/{self._file_key}/images")
        meta = data.get("meta") if isinstance(data, Mapping) else None
        images = meta.get("images") if isinstance(meta, Mapping) else None
        if not isinstance(images, Mapping):
            return {}
        return {str(key): str(value) for key, value in images.items() if value}

    def fetch_image_bytes(self, url: str) -> bytes:
        """Download asset bytes from a hosted image URL (no token header)."""
        status, body = self._transport(url, {"Accept": "*/*"}, self._timeout)
        if status != 200:
            raise FigmaRefreshError(f"asset download failed with HTTP {status}: {url}")
        return body

    def _document_cache_path(self, node_ids: Sequence[str] | None = None) -> Path | None:
        if self._cache_dir is None:
            return None
        base = f"{self._file_key}.document"
        if not node_ids:
            # Full-document fetches keep the historical filename so
            # existing caches stay valid.
            return self._cache_dir / f"{base}.json"
        return self._cache_dir / f"{base}.{_scope_slug(node_ids)}.json"

    def _get_json(self, path_and_query: str) -> Any:
        url = f"{self._api_base}{path_and_query}"
        status, body = self._transport(url, self._api_headers(), self._timeout)
        if status != 200:
            excerpt = body[:200].decode("utf-8", "replace")
            raise FigmaRefreshError(f"GET {path_and_query} failed with HTTP {status}: {excerpt}")
        return json.loads(body.decode("utf-8"))

    def _api_headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._token:
            headers["X-Figma-Token"] = self._token
        return headers

    @staticmethod
    def _write_cache(cache_path: Path, data: Any) -> None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = cache_path.with_name(cache_path.name + ".tmp")
        tmp_path.write_text(json.dumps(data), encoding="utf-8")
        tmp_path.replace(cache_path)