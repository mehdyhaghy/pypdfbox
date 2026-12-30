"""Deprecated location of :class:`PDAnnotationRedaction`."""

import warnings
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .pd_annotation_redaction import PDAnnotationRedaction as PDAnnotationRedact


def __getattr__(name: str) -> Any:
    if name != "PDAnnotationRedact":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    warnings.warn(
        "PDAnnotationRedact is deprecated, use PDAnnotationRedaction",
        DeprecationWarning,
        stacklevel=2,
    )
    from .pd_annotation_redaction import PDAnnotationRedaction

    return PDAnnotationRedaction


__all__ = ["PDAnnotationRedact"]
