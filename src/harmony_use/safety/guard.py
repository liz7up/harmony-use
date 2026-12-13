from __future__ import annotations

from harmony_use.errors import BlockedActionError, HumanInterventionError
from harmony_use.models import SafetyConfig


class SafetyGuard:
    def __init__(self, config=None, query_input_time_fn=None):
        self.config = config or SafetyConfig()
        self.query_input_time_fn = query_input_time_fn
        self._baselines = {}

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

    def arm(self, display_id=0):
        if self.query_input_time_fn:
            self._baselines[display_id] = self.query_input_time_fn(display_id)

    def resume(self, display_id=0):
        self.arm(display_id)

    def before_action(self, display_id=0):
        if not self.config.hitl_guard or not self.query_input_time_fn:
            return
        if display_id not in self._baselines:
            self.arm(display_id)
            return
        current = self.query_input_time_fn(display_id)
        if current > self._baselines[display_id]:
            raise HumanInterventionError(
                "human input detected since last automated action; call resume() to continue"
            )

    def after_action(self, display_id=0):
        if self.config.hitl_guard:
            self.arm(display_id)

    @property
    def is_dry_run(self):
        return self.config.dry_run


HumanInputGuard = SafetyGuard
