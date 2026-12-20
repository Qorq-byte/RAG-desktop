"""Release adapters owned by a short-lived command, probe or rebuild."""

from contextlib import closing, nullcontext


def managed_adapter(adapter):
    """Lightweight providers can implement the same port without a close method."""
    return closing(adapter) if callable(getattr(adapter, "close", None)) else nullcontext(adapter)
