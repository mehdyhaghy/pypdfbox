"""Execution context for Type 4 (PostScript calculator) functions.

Mirrors upstream
``org.apache.pdfbox.pdmodel.common.function.type4.ExecutionContext``.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .instruction_sequence import InstructionSequence
    from .operators import Operators

# PDFBOX-6362
# The PDF specification limits the operand stack to 100 entries, be more lenient
_MAX_STACK_SIZE = 1000
# Procedures are nested as deep as their braces, unless they are executed from
# the stack
_MAX_DEPTH = 100
# Without procedures executed from the stack, each instruction is executed at
# most once
_MAX_EXECUTIONS_PER_INSTRUCTION = 10


class ExecutionContext:
    """Makes up the execution context, holding the available operators
    and the execution stack.

    The stack is a plain Python ``list`` (used as a LIFO stack); upstream
    uses ``java.util.Stack``.
    """

    def __init__(self, operator_set: Operators) -> None:
        """Create a new execution context.

        :param operator_set: the operator set to use
        """
        self._operators = operator_set
        self._stack: list[object] = []
        self._depth = 0
        self._max_instructions = 0
        self._executed_instructions = 0

    def enter_sequence(self, sequence: InstructionSequence) -> None:
        """Called before the given instruction sequence is executed.

        Mirrors upstream ``enterSequence`` (PDFBOX-6362). The executed
        instructions of the outermost sequence and of all sequences it
        executes are limited in proportion to the size of the outermost
        sequence.

        :raises RuntimeError: if the sequences are nested too deep
            (upstream ``IllegalStateException``)
        """
        if self._depth == 0:
            self._max_instructions = (
                _MAX_EXECUTIONS_PER_INSTRUCTION * sequence.get_instruction_count()
            )
            self._executed_instructions = 0
        self._depth += 1
        if self._depth > _MAX_DEPTH:
            raise RuntimeError(
                f"procedures are nested deeper than {_MAX_DEPTH} levels"
            )

    def leave_sequence(self) -> None:
        """Called after an instruction sequence has been executed.

        Mirrors upstream ``leaveSequence``.
        """
        self._depth -= 1

    def instruction_executed(self) -> None:
        """Called after each executed instruction.

        Mirrors upstream ``instructionExecuted``.

        :raises RuntimeError: if too many instructions have been executed
            or the stack has become too large (upstream
            ``IllegalStateException``)
        """
        self._executed_instructions += 1
        if self._executed_instructions > self._max_instructions:
            raise RuntimeError(
                f"more than {self._max_instructions} instructions executed"
            )
        if len(self._stack) > _MAX_STACK_SIZE:
            raise RuntimeError(f"stack has more than {_MAX_STACK_SIZE} entries")

    def get_stack(self) -> list[object]:
        """Return the stack used by this execution context.

        Mirrors upstream ``getStack()``. The returned list is mutable and
        is the live stack; callers can ``append``/``pop`` directly.
        """
        return self._stack

    def get_operators(self) -> Operators:
        """Return the operator set used by this execution context.

        Mirrors upstream ``getOperators()``.
        """
        return self._operators

    def pop_number(self) -> int | float:
        """Pop a number (int or real) from the stack.

        Mirrors upstream ``popNumber()`` — raises ``TypeError`` (Python's
        equivalent of ``ClassCastException``) when the popped value is
        neither ``int`` nor ``float``. Booleans (which are technically
        ``int`` subclasses in Python) are explicitly rejected.
        """
        value = self._stack.pop()
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(
                f"expected number on stack, got {type(value).__name__}"
            )
        return value

    def pop_int(self) -> int:
        """Pop a value of type ``int`` from the stack.

        Mirrors upstream ``popInt()`` — raises ``TypeError`` when the
        popped value is not an ``int``. Booleans (``int`` subclasses in
        Python) are rejected to match the Java semantics where
        ``Boolean`` cannot cast to ``Integer``.
        """
        value = self._stack.pop()
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(
                f"expected int on stack, got {type(value).__name__}"
            )
        return value

    def pop_real(self) -> float:
        """Pop a number from the stack and return it as a real value.

        Mirrors upstream ``popReal()`` — raises ``TypeError`` when the
        popped value is not numeric. Integers are widened to ``float``
        (mirrors Java ``Number.floatValue()``).
        """
        value = self._stack.pop()
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(
                f"expected number on stack, got {type(value).__name__}"
            )
        return float(value)


__all__ = ["ExecutionContext"]
