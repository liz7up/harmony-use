import re


class HarmonyUseError(Exception):
    """Base exception for harmony-use."""


class TransportError(HarmonyUseError):
    pass


class DeviceNotFoundError(TransportError):
    pass


_SENSITIVE_COMMAND_MARKERS = (
    "inputtext",
    "uiinput text",
    "text_b64",
    "hilog",
    "pasteboard",
    "clipboardability",
    "preserveability",
)


def is_sensitive_command(command) -> bool:
    text = str(command or "").lower()
    return any(marker in text for marker in _SENSITIVE_COMMAND_MARKERS)


_PRE_DISCONNECT_PATTERNS = (
    "need connect-key",
    "not match target founded",
    "target not found",
    "device not found",
)


class CommandExecutionError(TransportError):
    def __init__(
        self,
        message,
        command=None,
        returncode=None,
        stdout="",
        stderr="",
        *,
        sensitive=False,
        timed_out=False,
    ):
        raw_message = str(message or "")
        raw_out = str(stdout or "")
        raw_err = str(stderr or "")
        self.timed_out = bool(timed_out) or (
            returncode is None and "timed out" in raw_message.lower()
        )
        combined = f"{raw_out}\n{raw_err}".lower()
        has_fail = (returncode is not None and returncode != 0) or any(
            line.strip().lower().startswith("[fail]")
            for line in combined.splitlines()
        )
        self.pre_dispatch_disconnect = bool(
            has_fail and any(pat in combined for pat in _PRE_DISCONNECT_PATTERNS)
        )
        self.invalid_wms = False
        is_sens = (
            bool(sensitive)
            or is_sensitive_command(command)
            or is_sensitive_command(raw_message)
        )
        self.sensitive = is_sens
        if is_sens:
            if self.timed_out:
                safe_msg = "sensitive device command timed out"
            elif returncode is not None:
                safe_msg = f"sensitive device command failed ({returncode})"
            else:
                safe_msg = "sensitive device command failed"
            super().__init__(safe_msg)
            self.command = "[redacted sensitive command]"
            self.returncode = returncode
            self.stdout = ""
            self.stderr = ""
        else:
            super().__init__(message)
            self.command = command
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    def diagnostic(self):
        """Bound device output for CLI/MCP and suppress payload-bearing commands."""
        message = str(self)
        if self.sensitive or is_sensitive_command(f"{self.command} {message}"):
            return f"device command failed (rc={self.returncode}, sensitive output omitted)"

        def excerpt(value):
            text = " ".join((value or "").split())
            if re.search(
                r"(?i)(authorization|password|token|secret|api[_-]?key)\b", text
            ):
                return "[sensitive output omitted]"
            return text if len(text) <= 320 else text[:317] + "..."

        parts = [excerpt(message)]
        for stream, value in (("stderr", self.stderr), ("stdout", self.stdout)):
            detail = excerpt(value)
            if detail:
                parts.append(f"{stream}: {detail}")
        return "\n".join(parts)


class ValidationError(HarmonyUseError):
    pass


class BlockedActionError(HarmonyUseError):
    pass


class HumanInterventionError(HarmonyUseError):
    pass


class ElementNotFoundError(HarmonyUseError):
    pass


class WindowFocusError(HarmonyUseError):
    """The target window cannot be safely focused or focus was not confirmed."""


def redact_error_summary(exc: Exception) -> str:
    """Return a safe, redacted error summary without query/input/target/path leaks."""
    if isinstance(exc, SemanticError):
        return str(exc)
    if isinstance(exc, DeviceNotFoundError):
        return "device target unavailable or invalid"
    if isinstance(exc, CommandExecutionError):
        if exc.sensitive or is_sensitive_command(f"{exc.command} {exc}"):
            return f"device command failed (rc={exc.returncode}, sensitive output omitted)"
        return f"device command failed (rc={exc.returncode})"
    if isinstance(exc, TransportError):
        return "transport communication failed"
    if isinstance(exc, ValidationError):
        return "invalid argument"
    if isinstance(exc, BlockedActionError):
        return "action blocked by safety guard"
    if isinstance(exc, HumanInterventionError):
        return "human intervention detected"
    return f"{type(exc).__name__}"


class SemanticError(HarmonyUseError):
    """Base domain exception for v0.4 semantic operations carrying a redacted result."""

    def __init__(self, result):
        self.result = result
        parts = [f"{result.operation} failed"]
        if result.reason:
            parts.append(f"reason={result.reason}")
        if result.phase:
            parts.append(f"phase={result.phase}")
        if result.dispatch:
            parts.append(f"dispatch={result.dispatch}")
        if result.requires_user_action:
            parts.append("requires_user_action=true")
        super().__init__(" ".join(parts))


class AssertionFailedError(SemanticError):
    """Raised by Locator.expect when the expected state is not met."""


class ActionError(SemanticError):
    """Raised by Locator.click / fill / scroll_into_view on action failure."""


class ObservationError(SemanticError):
    """Raised when observation/layout/scope fails rather than a normal non-match."""
