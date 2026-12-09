"""S11 global kill switch and per-user daily application cap controls."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel


class KillSwitchEngagedError(RuntimeError):
    """Raised immediately when the global worker kill switch is active."""


class DailyCapExceededError(RuntimeError):
    """Raised when a user reaches their configured daily application submission cap."""


class WorkerControlsSnapshot(BaseModel):
    """Read-only status snapshot exposed by `GET /worker/controls`."""

    kill_switch_active: bool
    kill_switch_reason: str
    daily_application_cap: int
    enable_real_submit: bool


class WorkerSafetyControls:
    """In-process safety controls enforcing global kill switch and daily submission cap."""

    def __init__(
        self,
        *,
        daily_application_cap: int = 10,
        kill_switch_active: bool = False,
        kill_switch_reason: str = "",
    ) -> None:
        self.daily_application_cap = max(1, daily_application_cap)
        self.kill_switch_active = kill_switch_active
        self.kill_switch_reason = kill_switch_reason
        self._daily_counts: dict[tuple[str, str], int] = {}

    @staticmethod
    def _today_key() -> str:
        return datetime.now(UTC).strftime("%Y-%m-%d")

    def activate_kill_switch(self, reason: str = "Global kill switch activated") -> None:
        """Immediately halt all new and in-flight worker submissions."""
        self.kill_switch_active = True
        self.kill_switch_reason = reason or "Global kill switch activated"

    def reset_kill_switch(self) -> None:
        """Clear the global kill switch."""
        self.kill_switch_active = False
        self.kill_switch_reason = ""

    def assert_not_killed(self) -> None:
        """Raise KillSwitchEngagedError if the global kill switch is active."""
        if self.kill_switch_active:
            raise KillSwitchEngagedError(
                f"Worker halted by global kill switch: {self.kill_switch_reason}"
            )

    def today_count(self, user_id: str) -> int:
        """Return verified submission count for `user_id` today (UTC)."""
        return self._daily_counts.get((user_id, self._today_key()), 0)

    def assert_under_daily_cap(self, user_id: str) -> None:
        """Raise DailyCapExceededError if `user_id` has reached the daily application cap."""
        count = self.today_count(user_id)
        if count >= self.daily_application_cap:
            raise DailyCapExceededError(
                f"Daily application cap ({self.daily_application_cap}) reached for '{user_id}'."
            )

    def record_verified_submission(self, user_id: str) -> int:
        """Increment and return today's verified submission count for `user_id`."""
        key = (user_id, self._today_key())
        new_count = self._daily_counts.get(key, 0) + 1
        self._daily_counts[key] = new_count
        return new_count
