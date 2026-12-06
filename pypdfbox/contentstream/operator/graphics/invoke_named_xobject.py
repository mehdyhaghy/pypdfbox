import logging
from typing import TYPE_CHECKING, TypeGuard, cast

from pypdfbox.cos import COSBase, COSName
from pypdfbox.pdmodel.missing_resource_exception import MissingResourceException

from .. import MissingOperandException, Operator
from ..operator_processor import OperatorProcessor

if TYPE_CHECKING:
    from pypdfbox.contentstream.pdf_graphics_stream_engine import (
        PDFGraphicsStreamEngine,
    )
    from pypdfbox.pdmodel.graphics.form.pd_form_x_object import PDFormXObject
    from pypdfbox.pdmodel.graphics.form.pd_transparency_group import (
        PDTransparencyGroup,
    )

_log = logging.getLogger(__name__)


class InvokeNamedXObject(OperatorProcessor):
    """``Do`` — Paint the form or image XObject referenced by the named
    resource. Mirrors
    ``org.apache.pdfbox.contentstream.operator.graphics.DrawObject``.

    Operand validation matches upstream:

    * Fewer than one operand raises :class:`MissingOperandException`
      (upstream throws the same exception type).
    * If the first operand is not a :class:`COSName`, the operator is
      silently skipped — mirrors upstream's early-return on the
      ``instanceof COSName`` guard.

    Resolution then mirrors upstream's type dispatch on the resolved
    ``PDXObject``:

    * an unresolved name raises :class:`MissingResourceException`;
    * an image XObject is forwarded to ``context.draw_image(image)`` —
      unless it is non-stencil *and* colour-operator processing is
      suppressed, in which case it is skipped (upstream's
      ``!image.isStencil() && !context.isShouldProcessColorOperators()``
      early return);
    * a transparency group is forwarded to
      ``context.show_transparency_group(group)``;
    * any other form XObject is forwarded to ``context.show_form(form)``.

    The graphics ``DrawObject`` (unlike the text-extraction one) does *not*
    short-circuit image XObjects — the whole point of
    :class:`~pypdfbox.contentstream.pdf_graphics_stream_engine.PDFGraphicsStreamEngine`
    is the ``draw_image`` hook, which tools such as ``ExtractImages`` and the
    renderer rely on. Recursion depth for nested forms is bounded by the
    engine level counter (``increase_level`` / ``get_level() > 50`` /
    ``decrease_level``), matching upstream's graphics ``DrawObject``.
    """

    OPERATOR_NAME = "Do"

    def process(self, operator: Operator, operands: list[COSBase]) -> None:
        if len(operands) < 1:
            raise MissingOperandException(operator, operands)
        base0 = operands[0]
        if not isinstance(base0, COSName):
            return
        name: COSName = base0

        context = self._context
        if context is None:
            return
        resources = context.get_resources()
        if resources is None:
            return

        xobject = resources.get_x_object(name)
        if xobject is None:
            raise MissingResourceException(f"Missing XObject: {name.get_name()}")

        if _is_image_xobject(xobject):
            # Upstream graphics ``DrawObject`` skips a non-stencil image when
            # colour operators are suppressed (uncoloured tiling pattern /
            # Type3 ``d1`` charproc): ``if (!image.isStencil() &&
            # !context.isShouldProcessColorOperators()) return;``. Only then
            # is the image painted.
            is_stencil = getattr(xobject, "is_stencil", None)
            stencil = bool(is_stencil()) if callable(is_stencil) else False
            should = getattr(context, "is_should_process_color_operators", None)
            process_colors = bool(should()) if callable(should) else True
            if not stencil and not process_colors:
                return
            cast("PDFGraphicsStreamEngine", context).draw_image(xobject)
        elif _is_form_xobject(xobject):
            # Upstream guards the form/group dispatch with the recursion
            # level counter (graphics ``DrawObject.process``): bump the
            # level, bail (logging) when it exceeds 50 so a self-referencing
            # or mutually-recursive form is capped instead of overflowing
            # the Python stack, and always restore the level in ``finally``.
            try:
                context.increase_level()
                if context.get_level() > 50:
                    _log.error("recursion is too deep, skipping form XObject")
                    return
                if _is_transparency_group(xobject):
                    context.show_transparency_group(xobject)
                else:
                    context.show_form(xobject)
            finally:
                context.decrease_level()


def _is_image_xobject(obj: object) -> bool:
    return type(obj).__name__ == "PDImageXObject"


def _is_transparency_group(obj: object) -> TypeGuard[PDTransparencyGroup]:
    return type(obj).__name__ == "PDTransparencyGroup"


def _is_form_xobject(obj: object) -> TypeGuard[PDFormXObject]:
    # Upstream nests the transparency-group branch *inside* the
    # ``instanceof PDFormXObject`` arm because Java's ``PDTransparencyGroup``
    # extends ``PDFormXObject`` (so a group IS a form). Mirror that: a
    # transparency group must satisfy the form predicate too, otherwise the
    # nested ``_is_transparency_group`` dispatch is never reached.
    return (
        type(obj).__name__ in {"PDFormXObject", "PDTransparencyGroup"}
        or getattr(obj, "is_form_xobject", False)
    )
