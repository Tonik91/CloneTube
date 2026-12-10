"""Preferences shared explicitly between a user's browser profiles."""

from dataclasses import dataclass
from typing import Literal


Theme = Literal["system", "light", "dark"]
CommentMode = Literal["flat", "tree"]
PLAYBACK_RATES = (0.25, 0.5, 0.75, 1, 1.25, 1.5, 1.75, 2)


@dataclass(frozen=True)
class AccountPreferences:
    theme: Theme
    comment_mode: CommentMode
    autoplay: bool
    autoplay_next: bool
    playback_rate: float
