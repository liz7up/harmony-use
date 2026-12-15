from __future__ import annotations

from contextvars import ContextVar

from harmony_use.errors import (
    BlockedActionError,
    CommandExecutionError,
    HumanInterventionError,
)
from harmony_use.models import SafetyConfig


class SafetyGuard:
    def __init__(self, config=None, query_input_time_fn=None):
        self.config = config or SafetyConfig()
        self.query_input_time_fn = query_input_time_fn
        self._baselines = {}
        self._query_timeout = ContextVar("input_query_timeout", default=30.0)

    def check_keys(self, codes, allow_blocked=False):
        if self.config.allow_blocked_keys or allow_blocked:
            return
        blocked = sorted(set(codes) & set(self.config.blocked_keycodes))
        if blocked:
            raise BlockedActionError(
                "blocked keycode(s): "
                + ", ".join(map(str, blocked))
                + " (pass --allow-blocked-keys to override)"
            )

    def check_device_admin(self, action=None):
        if self.config.allow_device_admin:
            return
        prefix = (
            f"device admin action '{action}' is disabled"
            if action
            else "device admin is disabled"
        )
        raise BlockedActionError(
            f"{prefix} (pass --allow-device-admin, set HARMONY_ALLOW_DEVICE_ADMIN=1, "
            "or configure SafetyConfig(allow_device_admin=True))"
        )

    @property
    def query_timeout(self):
        """Budget for the current input-time query, including wrapped callbacks."""
        return self._query_timeout.get()

    def _query(self, display_id, deadline):
        # Preserve the one-argument callback API. A nested or concurrent query
        # must not inherit a stale budget when this callback returns or fails.
        timeout = 30.0 if deadline is None else deadline.io_timeout()
        if timeout is None:
            raise CommandExecutionError("input-time deadline expired", timed_out=True)
        token = self._query_timeout.set(min(30.0, timeout))
        try:
            return self.query_input_time_fn(display_id)
        finally:
            self._query_timeout.reset(token)

    def arm(self, display_id=0, *, deadline=None):
        if self.query_input_time_fn:
            self._baselines[display_id] = self._query(display_id, deadline)

    def resume(self, display_id=0):
        self.arm(display_id)

    def before_action(self, display_id=0, *, deadline=None):
        if not self.config.hitl_guard or not self.query_input_time_fn:
            return
        if display_id not in self._baselines:
            self.arm(display_id, deadline=deadline)
            return
        current = self._query(display_id, deadline)
        if current > self._baselines[display_id]:
            raise HumanInterventionError(
                "human input detected since last automated action; call resume() to continue"
            )

    def after_action(self, display_id=0, *, deadline=None):
        if self.config.hitl_guard:
            self.arm(display_id, deadline=deadline)

    @property
    def is_dry_run(self):
        return self.config.dry_run


HumanInputGuard = SafetyGuard


def require_device_admin(guard, action: str) -> None:
    """Enforce device-admin permission fail-closed for SDK/actions callers."""
    if guard is None:
        SafetyGuard().check_device_admin(action)
    elif isinstance(guard, SafetyConfig):
        SafetyGuard(guard).check_device_admin(action)
    else:
        guard.check_device_admin(action)
