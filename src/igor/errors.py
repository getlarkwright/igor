"""Igor error hierarchy.

All Igor errors derive from IgorError so server.py can catch them in one place
and return them as structured tool results rather than unhandled exceptions.
"""


class IgorError(Exception):
    """Base class for all Igor errors."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

    def __str__(self) -> str:
        return self.message


class RefusedError(IgorError):
    """Raised by allowlist.check() when a command is not permitted.

    Message form: Refused: "<token>" changes the device. Igor is read-only.
    """


class UnknownDeviceError(IgorError):
    """Raised when a device name is not in devices.yaml."""


class PortBlockedError(IgorError):
    """Raised when a device maps to console port 1 (TCP 7001)."""


class PortBusyError(IgorError):
    """Raised when the SSH connection to the console server is refused or times out."""


class SessionTimeoutError(IgorError):
    """Raised when pexpect times out waiting for an expected prompt."""


class MissingCredentialError(IgorError):
    """Raised when a required environment variable is absent."""


class InventoryError(IgorError):
    """Raised when devices.yaml is absent or cannot be parsed."""


class SnmpError(IgorError):
    """Raised when an SNMP operation fails (agent error, timeout, noSuchObject)."""


class UnknownTransportError(IgorError):
    """Raised when device.transport is not a known value."""


class ConfigModeError(IgorError):
    """Raised when a console was left in config mode. Igor sends nothing."""


class LoginFailedError(IgorError):
    """Raised when the device rejects the login. Igor never retries a login."""
