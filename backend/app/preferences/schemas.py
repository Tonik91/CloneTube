"""Validate complete account snapshots at the HTTP boundary."""

from pydantic import BaseModel, ConfigDict, field_validator

from app.preferences.model import PLAYBACK_RATES, AccountPreferences, CommentMode, Theme


class PreferencesInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    theme: Theme
    comment_mode: CommentMode
    autoplay: bool
    autoplay_next: bool
    playback_rate: float

    @field_validator("playback_rate")
    @classmethod
    def supported_rate(cls, value: float) -> float:
        if value not in PLAYBACK_RATES:
            raise ValueError("Unsupported playback rate")
        return value

    def snapshot(self) -> AccountPreferences:
        return AccountPreferences(**self.model_dump())
