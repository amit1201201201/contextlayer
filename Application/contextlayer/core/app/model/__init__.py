"""The model seam. One client, one place to swap, one place to account."""
from .client import Completion, complete, probe

__all__ = ["Completion", "complete", "probe"]
