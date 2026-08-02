"""Domain errors raised by the CustomerOps extension."""


class CustomerOpsError(ValueError):
    """Base class for errors that can be returned to an Agent safely."""


class NotFoundError(CustomerOpsError):
    """Requested customer, ticket, or approval does not exist."""


class ConflictError(CustomerOpsError):
    """The requested write conflicts with current state."""


class ApprovalError(CustomerOpsError):
    """An approval token is invalid, expired, or already used."""
