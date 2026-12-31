from typing import Any


def to_dict(value: Any) -> Any:
    """Copy `value`, with a dict in place of each object of the package."""
    if isinstance(value, list):
        return [to_dict(v) for v in value]
    if isinstance(value, dict):
        return {k: to_dict(v) for k, v in value.items()}
    if hasattr(value, "__dict__"):
        return to_dict(vars(value))
    return value
