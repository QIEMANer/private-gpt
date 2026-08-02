"""Customer operations domain extension for PrivateGPT."""

from private_gpt.customerops.repository import CustomerOpsRepository
from private_gpt.customerops.service import CustomerOpsService

__all__ = ["CustomerOpsRepository", "CustomerOpsService"]
