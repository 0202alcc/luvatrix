"""In-memory session list + transcript state for the native assistant MVP."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class SessionSummary:
    id: str
    title: str
    status: str = "finished"


@dataclass
class ChatMessage:
    id: str
    role: str
    text: str


@dataclass
class AssistantStore:
    sessions: list[SessionSummary] = field(default_factory=list)
    active_session_id: str | None = None
    messages: list[ChatMessage] = field(default_factory=list)
    composer_text: str = ""
    needs_login: bool = True
    status_message: str = ""
    # Inner-list scroll only (whole scene does not rubber-band).
    sidebar_scroll_y: float = 0.0
    transcript_scroll_y: float = 0.0

    def active_session(self) -> SessionSummary | None:
        if self.active_session_id is None:
            return None
        for session in self.sessions:
            if session.id == self.active_session_id:
                return session
        return None
