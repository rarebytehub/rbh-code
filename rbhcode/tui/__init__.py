
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from rbhcode.agent import Agent
    from rbhcode.attachments import Attachment
    from rbhcode.session import SessionStore


def run_tui(
    agent: "Agent",
    session: "SessionStore",
    *,
    initial_prompt: str | None = None,
    resumed: bool = False,
    theme: str | None = None,
    mascot: bool = True,
    initial_attachments: "list[Attachment] | None" = None,
) -> None:
    from rbhcode.provider_store import ProviderStore
    from rbhcode.tui.app import RBHCodeApp
    from rbhcode.tui.imageview import prepare

    # Must run before the UI starts.
    prepare()

    def save_theme(name: str) -> None:
        try:
            store = ProviderStore()
            store.data["theme"] = name
            store.save()
        except Exception:
            pass

    def save_mascot(visible: bool) -> None:
        try:
            store = ProviderStore()
            store.data["mascot"] = visible
            store.save()
        except Exception:
            pass

    app = RBHCodeApp(agent, session, initial_prompt=initial_prompt, resumed=resumed, theme=theme,
                       on_theme_change=save_theme, mascot=mascot, on_mascot_change=save_mascot,
                       initial_attachments=initial_attachments)
    app.run()
