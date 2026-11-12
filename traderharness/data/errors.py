"""Stable control-flow exceptions shared by imported and CLI data workers."""


class CancelledError(Exception):
    """The user stopped a data job; this is not a supplier failure."""
