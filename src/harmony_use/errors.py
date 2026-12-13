import re


class HarmonyUseError(Exception):
    """Base exception for harmony-use."""


class TransportError(HarmonyUseError):
    pass


class DeviceNotFoundError(TransportError):
    pass


class CommandExecutionError(TransportError):
    def __init__(self, message, command=None, returncode=None, stdout="", stderr=""):
        super().__init__(message)
        self.command = command
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr

    def diagnostic(self):
        """Bound device output for CLI/MCP and suppress payload-bearing commands."""
        message = str(self)
        command = f"{self.command} {message}".lower()
        if any(
            marker in command
            for marker in ("inputtext", "text_b64", "hilog", "pasteboard")
        ):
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
