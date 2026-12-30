"""What every dialogue shares: the look of questions and cancelling."""

from __future__ import annotations

import questionary

QUESTION_STYLE = questionary.Style(
    [
        ("qmark", "fg:#7dcfff bold"),
        ("question", "bold"),
        ("answer", "fg:#9ece6a bold"),
        ("pointer", "fg:#bb9af7 bold"),
        ("highlighted", "fg:#bb9af7 bold"),
        ("selected", "fg:#9ece6a"),
        ("separator", "fg:#565f89"),
        ("instruction", "fg:#565f89"),
    ]
)


class Cancelled(Exception):
    """The user aborted the wizard."""


def ask(question):
    answer = question.ask()
    if answer is None:
        raise Cancelled
    return answer
