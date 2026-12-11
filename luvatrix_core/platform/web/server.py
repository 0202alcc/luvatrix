from __future__ import annotations

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile

from .build import build_web_app

CROSS_ORIGIN_ISOLATION_HEADERS = (
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Cross-Origin-Embedder-Policy", "require-corp"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
)


class CrossIsolatedRequestHandler(SimpleHTTPRequestHandler):
    """Static file handler that opts the page into cross-origin isolation.

    The COOP/COEP pair makes `SharedArrayBuffer` available to the served app so
    Pyodide pthreads (background threads) can start from the main thread.
    """

    def end_headers(self) -> None:
        for name, value in CROSS_ORIGIN_ISOLATION_HEADERS:
            self.send_header(name, value)
        super().end_headers()


def web_request_handler(directory: str | Path):
    return partial(CrossIsolatedRequestHandler, directory=str(directory))


def serve_web_app(app_dir: str | Path, *, host: str = "127.0.0.1", port: int = 8765) -> None:
    with tempfile.TemporaryDirectory(prefix="luvatrix_web_") as tmp:
        result = build_web_app(app_dir, tmp)
        handler = web_request_handler(result.out_dir)
        server = ThreadingHTTPServer((host, int(port)), handler)
        print(f"[luvatrix] Browser-side web app ready at http://{host}:{int(port)}")
        print("[luvatrix] Serving static files only; app loop and rendering run in the browser.")
        print("[luvatrix] Cross-origin isolation headers enabled (SharedArrayBuffer/pthreads ready).")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
