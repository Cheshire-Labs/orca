"""Read a field a request names, wherever its model keeps it."""

from pydantic import BaseModel


def named_by(req: BaseModel, field: str) -> str | None:
    """The value a request names for `field`, at its top level or in its scope."""
    fields = req.model_dump(mode="json")
    scope = fields.get("scope")
    for value in (fields.get(field), scope.get(field) if isinstance(scope, dict) else None):
        if isinstance(value, str):
            return value
    return None
