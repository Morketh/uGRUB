"""Exception hierarchy for the provisioning control plane."""


class ProvisioningError(Exception):
    """Base class for every error raised by the provisioning control plane."""


class ValidationError(ProvisioningError):
    """Raised when a manifest, profile, preseed or generated reference is invalid."""

    def __init__(self, message: str, problems: list[str] | None = None) -> None:
        """Store the individual validation problems alongside the summary message."""
        super().__init__(message)
        self.problems = problems or []


class InspectionError(ProvisioningError):
    """Raised when an ISO image cannot be opened or read as ISO9660."""


class ClassificationError(ProvisioningError):
    """Raised when media cannot be classified and no explicit override was supplied."""


class DuplicateMediaError(ProvisioningError):
    """Raised when media is already staged and overwrite was not requested."""


class SafetyError(ProvisioningError):
    """Raised when an operation would cross a documented safety boundary."""


class TargetError(ProvisioningError):
    """Raised when a deployment target cannot satisfy a requested operation."""
