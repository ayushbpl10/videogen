"""Generated visuals: free remote GPUs (Cloudflare Workers AI images, Kaggle notebook GPUs) with failover."""
from __future__ import annotations


class ProviderExhausted(Exception):
    """A provider's free allowance is used up (or it is not configured); try the next one."""

    def __init__(self, provider: str, reason: str = ""):
        super().__init__(f"{provider} exhausted: {reason}" if reason else f"{provider} exhausted")
        self.provider, self.reason = provider, reason
