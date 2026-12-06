"""PDFBOX-6362: limit the stack size, the executed instructions and the
nesting depth of Type 4 (PostScript calculator) functions."""

import pytest

from pypdfbox.cos import COSArray, COSStream
from pypdfbox.pdmodel.common.function import PDFunctionType4
from pypdfbox.pdmodel.common.function import pd_function_type4 as ps_module
from pypdfbox.pdmodel.common.function.type4 import (
    ExecutionContext,
    InstructionSequence,
    Operators,
)


def _function(body: str) -> PDFunctionType4:
    raw = COSStream()
    raw.set_int("FunctionType", 4)
    domain = COSArray()
    domain.set_float_array([0.0, 1.0])
    raw.set_item("Domain", domain)
    rng = COSArray()
    rng.set_float_array([0.0, 1.0])
    raw.set_item("Range", rng)
    raw.set_data(body.encode("ascii"))
    return PDFunctionType4(raw)


# ---------- PDFunctionType4.eval ----------


def test_stack_of_1000_entries_is_allowed() -> None:
    # input + 999 pushes leave 1000 entries, the limit itself
    body = "{ " + "0 " * 999 + "pop " * 999 + "}"
    assert _function(body).eval([0.25]) == [0.25]


def test_stack_above_1000_entries_is_rejected() -> None:
    # input + 1000 pushes
    body = "{ " + "0 " * 1000 + "pop " * 1000 + "}"
    with pytest.raises(OSError, match="stack has more than 1000 entries"):
        _function(body).eval([0.25])


def test_copy_chain_rejected_by_stack_limit() -> None:
    body = "{ 1" + "".join(f" {1 << i} copy" for i in range(20)) + " }"
    with pytest.raises(OSError, match="stack has more than 1000 entries"):
        _function(body).eval([0.5])


def test_self_duplicating_procedure_rejected() -> None:
    # 4 instructions in all -> at most 40 executed
    with pytest.raises(OSError, match="more than 40 instructions executed"):
        _function("{ { dup } dup }").eval([0.5])


def test_procedure_tree_rejected_by_instruction_limit() -> None:
    procedure = (
        "{ dup 0 gt { 1 sub 2 copy 1 index true exch if "
        "1 index true exch if } { pop pop } ifelse }"
    )
    with pytest.raises(OSError, match="instructions executed"):
        _function("{ " + procedure + " 30 1 index true exch if }").eval([0.5])


def test_deep_brace_nesting_rejected() -> None:
    # main sequence + 101 procedures, each run by ``true {...} if``
    body = "{ " + "true { " * 100 + "} if " * 100 + "}"
    with pytest.raises(OSError, match="nested deeper than 100 levels"):
        _function(body).eval([0.5])


def test_nesting_at_the_limit_is_allowed() -> None:
    # main sequence (1) + outer proc (2) + 98 ``if`` procs = depth 100
    body = "{ " + "true { " * 98 + "} if " * 98 + "}"
    assert _function(body).eval([0.5]) == [0.5]


def test_regular_programs_still_evaluate_repeatedly() -> None:
    fn = _function("{ dup 0.5 gt { 0.5 sub } { 0.5 add } ifelse }")
    for _ in range(3):
        assert fn.eval([0.75]) == [0.25]
        assert fn.eval([0.25]) == [0.75]


def test_instruction_count_counts_nested_procedures() -> None:
    assert ps_module._instruction_count([]) == 0
    assert ps_module._instruction_count([1, 2, "add"]) == 3
    # outer list: 2 entries; inner: 3 entries; innermost: 1 entry
    assert ps_module._instruction_count([[1, [2], "add"], "dup"]) == 6


def test_clear_instruction_cache_resets_count() -> None:
    fn = _function("{ dup }")
    fn.eval([0.5])
    assert fn._instruction_count_cache is not None
    fn.clear_instruction_cache()
    assert fn._instruction_count_cache is None


def test_direct_executor_with_plain_list_is_unlimited() -> None:
    stack: list[object] = []
    ps_module._execute([0] * 2000, stack)
    assert len(stack) == 2000


# ---------- type4 package: ExecutionContext / InstructionSequence ----------


def test_instruction_sequence_count_and_invalidation() -> None:
    seq = InstructionSequence()
    seq.add_integer(1)
    child = InstructionSequence()
    child.add_name("dup")
    seq.add_proc(child)
    assert seq.get_instruction_count() == 3
    seq.add_real(0.5)
    assert seq.get_instruction_count() == 4
    seq.add_boolean(True)
    seq.add_name("pop")
    assert seq.get_instruction_count() == 6


def test_execution_context_stack_limit() -> None:
    seq = InstructionSequence()
    for _ in range(1001):
        seq.add_integer(0)
    ctx = ExecutionContext(Operators())
    with pytest.raises(RuntimeError, match="stack has more than 1000 entries"):
        seq.execute(ctx)


def test_execution_context_self_duplicating_procedure() -> None:
    inner = InstructionSequence()
    inner.add_name("dup")
    outer = InstructionSequence()
    outer.add_proc(inner)
    outer.add_name("dup")
    main = InstructionSequence()
    main.add_proc(outer)
    ctx = ExecutionContext(Operators())
    with pytest.raises(RuntimeError, match="more than 40 instructions executed"):
        main.execute(ctx)


def test_execution_context_depth_limit() -> None:
    ctx = ExecutionContext(Operators())
    seq = InstructionSequence()
    seq.add_integer(1)
    for _ in range(100):
        ctx.enter_sequence(seq)
    with pytest.raises(RuntimeError, match="nested deeper than 100 levels"):
        ctx.enter_sequence(seq)


def test_execution_context_depth_restored_after_execute() -> None:
    seq = InstructionSequence()
    seq.add_integer(2)
    seq.add_integer(3)
    seq.add_name("add")
    ctx = ExecutionContext(Operators())
    seq.execute(ctx)
    seq.execute(ctx)
    assert ctx.get_stack() == [5, 5]
    assert ctx._depth == 0
