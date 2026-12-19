"""用例 / AW 方法里的 assert 失败与 AW 调用的关联。

`assert userA.image_exist(...)` 这类断言失败时，被断言的 AW 调用本身是执行成功的
（exist 类检查没找到也返回 success），报告里看不出失败依据。这里提供：

- call_site：记录每次 AW 调用的源码位置，失败时按 assert 语句的行范围反查；
- failing_assert：从 AssertionError 的 traceback 定位失败的 assert 语句及其求值依赖的赋值语句，
  以及条件里各调用期望的真假（`assert a() and b()` 都应为真，`assert not a()` 应为假）；
- exception_summary / assert_description：AssertionError 的说明文本（没有消息时用 assert 源码代替）。

关联与标记由 conftest._correlate_assert 调度，日志改判见 ReportLogger.mark_calls_failed。
"""

import ast
import linecache
import re
import sys
from dataclasses import dataclass
from typing import Any, List, Optional, Tuple

# 框架自身执行的栈帧（含线程池、pytest 内部）：定位调用位置时跳过，取第一帧用户代码
_INTERNAL_MODULE_PREFIXES = (
    "aw.base_aw", "aw.api.base_api_aw", "common.", "conftest",
    "_pytest", "pytest", "pluggy", "threading", "concurrent",
)

# pytest 断言解释里的方法值形如 <bound method BaseAW.image_exist of <aw.base_aw.BaseAW object at 0x…>>
# 或 <aw.xxx.SomeAW object at 0x…>.method，去掉对象地址便于阅读
_BOUND_METHOD_RE = re.compile(r"<bound method ([\w.]+) of <[^>]*>>")
_OBJECT_ADDR_RE = re.compile(r" object at 0x[0-9a-fA-F]+")


def _is_internal_module(name: str) -> bool:
    return name.startswith(_INTERNAL_MODULE_PREFIXES)


def call_site() -> Optional[Tuple[str, int]]:
    """定位本次 AW 调用的源码位置 (文件路径, 行号)。

    用例层调用返回用例行；业务方法内部的调用返回 AW 文件里发起调用的那一行。
    调用来自 hooks、并行线程等没有用户代码栈帧的场景时返回 None。
    """
    frame = sys._getframe(1)
    while frame is not None:
        if not _is_internal_module(frame.f_globals.get("__name__", "")):
            return (frame.f_code.co_filename, frame.f_lineno)
        frame = frame.f_back
    return None


def _raising_frame(error: BaseException) -> Optional[Tuple[Any, int]]:
    """返回异常抛出处的用户代码栈帧及其行号；traceback 里没有用户代码时返回 None。

    取最深的一帧用户代码：AW 包装器（框架内部）重新抛出时 traceback 末尾是包装器的栈帧，
    真正 raise 的位置是它前面的用例函数或 AW 方法。
    """
    found = None
    traceback = error.__traceback__
    while traceback is not None:
        frame = traceback.tb_frame
        if not _is_internal_module(frame.f_globals.get("__name__", "")):
            found = (frame, traceback.tb_lineno)
        traceback = traceback.tb_next
    return found


@dataclass
class AssertSite:
    """失败的 assert 语句的位置信息。"""

    filename: str
    line_ranges: List[Tuple[int, int]]  # assert 语句及其求值依赖的赋值语句的行范围 [(首行, 末行)]
    source: str  # 断言条件的源码
    falsy_ranges: Optional[List[Tuple[int, int]]]
    # 条件里期望为假的调用的行范围（如 `assert not userA.ocr_exist(...)`）；
    # 条件无法静态判定（含比较、运算等）时为 None，此时不做真假筛选


def _statement_blocks(tree: ast.AST) -> List[List[ast.stmt]]:
    """遍历语法树中所有语句列表（函数体、if/for/try 各分支体等）。"""
    blocks: List[List[ast.stmt]] = []
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if isinstance(block, list) and block and isinstance(block[0], ast.stmt):
                blocks.append(block)
    return blocks


def _dependent_ranges(tree: ast.AST, stmt: ast.stmt) -> List[Tuple[int, int]]:
    """语句自身的行范围 + 同一代码块内、给它用到的变量赋值的最近语句的行范围。

    只在同一代码块内按语句顺序向前找赋值，不做跨分支的数据流分析，用于覆盖
    `text = userA.ocr_get_text()` 之后 `assert "静音" in text` 这类写法。
    """
    ranges = [(stmt.lineno, stmt.end_lineno)]
    names = {
        node.id for node in ast.walk(stmt)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
    body = next((block for block in _statement_blocks(tree) if stmt in block), None)
    if body is None or not names:
        return ranges
    pending = set(names)
    for prev in reversed(body[: body.index(stmt)]):
        if not pending:
            break
        stored = {
            node.id for node in ast.walk(prev)
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
        }
        if stored & pending:
            ranges.append((prev.lineno, prev.end_lineno))
            pending -= stored
    return ranges


def _expected_falsy_ranges(node: ast.AST, falsy: bool, calls: List[Tuple[int, int, bool]]) -> bool:
    """递归收集断言条件里各调用期望的真假，返回条件能否静态判定。

    只认调用、not、and / or：`a() and b()` 失败时至少一个为假，`a() or b()` 失败时全部为假，
    两种情况里每个调用都应为真；取反后都应为假。出现比较、运算等其它结构时无法判定。
    """
    if isinstance(node, ast.Call):
        calls.append((node.lineno, node.end_lineno, falsy))
        return True
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return _expected_falsy_ranges(node.operand, not falsy, calls)
    if isinstance(node, ast.BoolOp):
        return all(_expected_falsy_ranges(value, falsy, calls) for value in node.values)
    return False


def failing_assert(error: BaseException) -> Optional[AssertSite]:
    """定位 error 抛出处的 assert 语句。

    AssertionError 必须由用户代码（用例或 AW 方法）里的 assert 直接抛出；
    从框架、pytest 或第三方库内部抛出的不关联。源码解析失败或该行不属于 assert 时返回 None。
    """
    if not isinstance(error, AssertionError):
        return None
    raised_at = _raising_frame(error)
    if raised_at is None:
        return None
    frame, lineno = raised_at
    filename = frame.f_code.co_filename
    try:
        source = "".join(linecache.getlines(filename))
        tree = ast.parse(source, filename=filename)
    except (SyntaxError, ValueError):
        return None
    stmt = next(
        (
            node for node in ast.walk(tree)
            if isinstance(node, ast.Assert) and node.lineno <= lineno <= node.end_lineno
        ),
        None,
    )
    if stmt is None:
        return None
    calls: List[Tuple[int, int, bool]] = []
    determined = _expected_falsy_ranges(stmt.test, False, calls)
    return AssertSite(
        filename=filename,
        line_ranges=_dependent_ranges(tree, stmt),
        source=(ast.get_source_segment(source, stmt.test) or "").strip(),
        falsy_ranges=(
            [(first, last) for first, last, falsy in calls if falsy] if determined else None
        ),
    )


def failing_user_key(error: BaseException) -> str:
    """assert 写在 AW 方法内部时返回该 AW 实例的用户键，写在用例里时返回空串。

    并行执行时多个用户的 AW 调用会交错写日志，关联时据此把扫描范围限定到该用户。
    """
    raised_at = _raising_frame(error)
    if raised_at is None:
        return ""
    frame = raised_at[0]
    if not frame.f_globals.get("__name__", "").startswith("aw."):
        return ""
    return str(getattr(getattr(frame.f_locals.get("self"), "user", None), "user_key", "") or "")


def _clean_addresses(message: str) -> str:
    """去掉断言解释里的对象地址（<bound method X of <… object at 0x…>> → X）。"""
    return _OBJECT_ADDR_RE.sub("", _BOUND_METHOD_RE.sub(r"\1", message)).strip()


def assert_description(error: AssertionError, source: str) -> str:
    """断言失败的说明：优先用 pytest 的断言解释，AW 模块里的裸 assert 用断言源码。"""
    explanation = _clean_addresses(str(error))
    fallback = f"assert {source}" if source else "assert 失败"
    return f"断言失败：{explanation or fallback}"


def exception_summary(error: BaseException) -> str:
    """异常在报告里的说明文本。

    AssertionError 统一成"断言失败：…"：有 pytest 断言解释时用它；AW 方法里直接写
    `assert ...` 时没有消息（AW 模块不走 pytest 断言改写），用失败的 assert 源码代替，
    报告里不再是一个没有说明的失败步骤；其它没有消息的异常显示异常类名。
    """
    if isinstance(error, AssertionError):
        site = failing_assert(error)
        return assert_description(error, site.source if site else "")
    return str(error) or type(error).__name__
