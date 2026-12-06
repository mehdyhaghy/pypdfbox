"""Instruction sequence for Type 4 (PostScript calculator) functions.

Mirrors upstream
``org.apache.pdfbox.pdmodel.common.function.type4.InstructionSequence``.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .execution_context import ExecutionContext


class InstructionSequence:
    """Represents an instruction sequence — a combination of values,
    operands and nested procedures.

    Each entry on the internal list is one of:

    * ``str``: an operator name (looked up against the
      :class:`Operators <pypdfbox.pdmodel.common.function.type4.Operators>`
      registry)
    * ``int`` / ``float`` / ``bool``: a literal pushed onto the stack
    * ``InstructionSequence``: a nested ``{...}`` proc, pushed as a
      first-class value (consumed by ``if`` / ``ifelse``)
    """

    def __init__(self) -> None:
        self._instructions: list[object] = []
        # number of instructions including those of nested procedures, -1 if
        # not yet counted
        self._instruction_count = -1

    def get_instructions(self) -> list[object]:
        """Return the underlying instruction list.

        Not present in upstream Java (the field is private with no
        accessor). Provided for inspection / debugging — callers must
        not mutate the returned list.
        """
        return self._instructions

    def add_name(self, name: str) -> None:
        """Add a name (e.g. an operator)."""
        self._instructions.append(name)
        self._instruction_count = -1

    def add_integer(self, value: int) -> None:
        """Add an int value."""
        self._instructions.append(value)
        self._instruction_count = -1

    def add_real(self, value: float) -> None:
        """Add a real value."""
        self._instructions.append(value)
        self._instruction_count = -1

    def add_boolean(self, value: bool) -> None:
        """Add a bool value."""
        self._instructions.append(value)
        self._instruction_count = -1

    def add_proc(self, child: InstructionSequence) -> None:
        """Add a proc (sub-sequence of instructions)."""
        self._instructions.append(child)
        self._instruction_count = -1

    def execute(self, context: ExecutionContext) -> None:
        """Execute the instruction sequence.

        Mirrors upstream ``execute(ExecutionContext)``: walk the
        instruction list, dispatching name tokens against the registry
        and pushing literal/proc values onto the stack. After the walk,
        any top-level :class:`InstructionSequence` left on the stack is
        executed in turn (this lets a procedure value be called by
        simply leaving it on top).
        """
        try:
            context.enter_sequence(self)
            stack = context.get_stack()
            for instruction in self._instructions:
                if isinstance(instruction, str):
                    cmd = context.get_operators().get_operator(instruction)
                    if cmd is not None:
                        cmd.execute(context)
                    else:
                        raise NotImplementedError(
                            f"Unknown operator or name: {instruction}"
                        )
                else:
                    stack.append(instruction)
                context.instruction_executed()

            # Handles top-level procs that simply need to be executed.
            while stack and isinstance(stack[-1], InstructionSequence):
                nested = stack.pop()
                assert isinstance(nested, InstructionSequence)
                nested.execute(context)
        finally:
            context.leave_sequence()

    def get_instruction_count(self) -> int:
        """Return the number of instructions of this sequence, including
        those of nested procedures.

        Mirrors upstream ``getInstructionCount()`` (PDFBOX-6362). Counted
        without recursion, as the nesting depth of the procedures isn't
        limited when parsing.
        """
        if self._instruction_count >= 0:
            return self._instruction_count
        count = 0
        sequences: list[InstructionSequence] = [self]
        while sequences:
            sequence_instructions = sequences.pop()._instructions
            count += len(sequence_instructions)
            for o in sequence_instructions:
                if isinstance(o, InstructionSequence):
                    sequences.append(o)
        self._instruction_count = count
        return count


__all__ = ["InstructionSequence"]
