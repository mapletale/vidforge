"""Shared palette and interface styles."""

from __future__ import annotations

from rich.theme import Theme

VIDFORGE_THEME = Theme(
    {
        "brand": "bold #7dcfff",
        "accent": "#bb9af7",
        "ok": "bold #9ece6a",
        "warn": "bold #e0af68",
        "err": "bold #f7768e",
        "muted": "#565f89",
        "value": "bold #c0caf5",
        "key": "#7aa2f7",
        "bar.done": "#9ece6a",
        "bar.pending": "#3b4261",
        "panel.border": "#3d59a1",
    }
)

BANNER = r"""
 _   _ _     _ ___
| | | (_) __| | __|__ _ _ __ _ ___
| |_| | |/ _` | _/ _ \ '_/ _` / -_)
 \___/|_|\__,_|_|\___/_| \__, \___|
                         |___/"""

ICON = {
    "success": "[ok]✔[/ok]",
    "failed": "[err]✘[/err]",
    "skipped": "[muted]⏭[/muted]",
    "conflict": "[warn]⚠[/warn]",
    "cancelled": "[muted]■[/muted]",
    "pending": "[muted]·[/muted]",
    "deferred": "[muted]⏸[/muted]",
}
