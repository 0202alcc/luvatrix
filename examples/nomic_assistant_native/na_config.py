"""Host URLs and design tokens for the native iOS Nomic Assistant scaffold."""
from __future__ import annotations

BASE_HOST = "alec.drive-research.nomic.ai"
BASE_URL = f"https://{BASE_HOST}"
LOGIN_URL = f"{BASE_URL}/login"
ASSISTANT_URL = f"{BASE_URL}/assistant"
DOCS_SESSION_URL = f"{BASE_URL}/api/docs-session"
SESSION_COOKIE_NAME = "wos-session"
APP_ID = "ai.nomic.drive.assistant.native"
BUNDLE_DISPLAY_NAME = "Nomic Assistant"
DEFAULT_WIDTH = 393.0
DEFAULT_HEIGHT = 852.0

# Keep WorkOS / AuthKit / IdP hosts inside the login sheet (not Safari).
DEFAULT_IN_APP_HOSTS: tuple[str, ...] = (
    "alec.drive-research.nomic.ai",
    "alec.app-research.nomic.ai",
    "*.drive-research.nomic.ai",
    "*.app-research.nomic.ai",
    "auth.nomic.ai",
    "login.nomic.ai",
    "*.workos.com",
    "*.authkit.app",
    "accounts.google.com",
    "*.google.com",
    "accounts.youtube.com",
    "*.googleapis.com",
    "*.gstatic.com",
    "login.microsoftonline.com",
    "appleid.apple.com",
)

# Dark edge-to-edge chrome (matches WKWebView shell #1c1c1c learning).
COLOR_BG = (28, 28, 28, 255)  # #1c1c1c
COLOR_SIDEBAR = (22, 22, 22, 255)
COLOR_SURFACE = (36, 36, 36, 255)
COLOR_BORDER = (58, 58, 58, 255)
COLOR_FG = (242, 242, 242, 255)
COLOR_MUTED = (160, 160, 160, 255)
COLOR_PRIMARY = (102, 154, 144, 255)  # teal-500
COLOR_SIDEBAR_ACTIVE_BG = (68, 127, 117, 48)

SIDEBAR_WIDTH = 256
COMPOSER_HEIGHT = 120
HEADER_HEIGHT = 52
# Approximate iPhone safe areas until the runtime exposes live insets.
SAFE_AREA_TOP_PX = 59.0
SAFE_AREA_BOTTOM_PX = 34.0
DEFAULT_PLACEHOLDER = "Task Nomic with anything..."

# Brand type (Fontshare Switzer — see assets/fonts/FFL.txt + README.md).
FONT_FAMILY = "Switzer"
FONT_SIZE_BRAND_PX = 22.0
FONT_SIZE_UI_PX = 15.0
FONT_SIZE_MUTED_PX = 13.0
