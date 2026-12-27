"""Niva AI Companion v2 — orchestrated intelligence layer."""

def process_message(*args, **kwargs):
    # Importing lightweight modules such as flags must not load Django models
    # before the application registry is ready.
    from .services.orchestrator import process_message as _process_message

    return _process_message(*args, **kwargs)

__all__ = ["process_message"]
