"""assert 失败与 AW 调用的报告关联测试。

覆盖场景：
- 用例层直接 assert 原子方法（`assert userA.image_exist(...)`）、赋值后断言、and / not 组合、helper 内断言；
- AW 方法内部的 assert、assert 业务方法的返回值；
- parallel 块内业务方法断言失败时按用户关联；
- 未命中的 get_text / get_position / same_row 的行内摘要与区域截图；
- exist 类传输异常 / Worker 失败的失败行；
- API 响应非 JSON。
"""

import base64
import importlib.util
import inspect
import os
from types import SimpleNamespace

import requests

from aw.api.base_api_aw import ApiError, BaseApiAW
from aw.base_aw import BaseAW
from common.assert_correlation import exception_summary
from common.parallel import ParallelActionError, ParallelExecutionError
from common.report_generator import HTMLReportGenerator
from common.report_logger import ReportLogger
from conftest import _record_test_failure


class _FakeClient:
    """按 action_type（或 (action_type, value)）返回固定结果的假 Worker 客户端，并记录收到的 action。"""

    def __init__(self, results=None, raise_for=()) -> None:
        self.results = results or {}
        self.raise_for = set(raise_for)
        self.actions: list[dict] = []

    def execute(self, platform, actions, device_id=None, user_key=None, config=None,
                level=None, window=None, timeout=None):
        self.actions.extend(actions)
        action = actions[0]
        action_type = action["action_type"]
        if action_type in self.raise_for:
            raise ConnectionError("Worker 连接失败")
        if action_type == "screenshot":
            return {"status": "success", "actions": [
                {"number": 0, "action_type": action_type, "output": "SHOT" * 60},
            ]}
        action_result = {"number": 0, "action_type": action_type, "request_id": "req-1", "duration_ms": 12}
        default = self.results.get(action_type, {"status": "success", "output": "{}"})
        action_result.update(self.results.get((action_type, action.get("value")), default))
        return {"status": "success", "actions": [action_result], "request_id": "req-1"}


class _ProbeAW(BaseAW):
    """被测 AW：直接使用 BaseAW 的原子方法。"""

    PLATFORM = "windows"

    def should_see_home(self) -> None:
        """断言首页可见。"""
        assert self.ocr_exist("首页")

    def should_window_spec_exist(self) -> bool:
        """规格窗口是否存在。"""
        return self.ocr_exist("规格")


class _ProbeApiAW(BaseApiAW):
    """被测 API AW。"""

    def should_list_meetings(self) -> dict:
        """查询会议列表。"""
        return self._get("https://api.example.com/meetings", need_token=False)


# 以 aw 包内的模块名加载的临时 AW：验证 assert 写在真实 AW 文件里时按 AW 实例识别用户
_TEMP_AW_SOURCE = '''\
from aw.base_aw import BaseAW


class ProbeAW(BaseAW):
    PLATFORM = "windows"

    def should_see_home(self):
        """断言首页可见。"""
        assert self.ocr_exist("首页")
'''


def _user(user_key="userA"):
    return SimpleNamespace(
        user_key=user_key, platform="windows", account="account", password="password",
        name="测试用户", ip="127.0.0.1", _get_ui_platform=lambda: "windows",
    )


# Worker 对 exist 类检查"未找到"的真实返回形态：动作 success，诊断信息在 diagnostic 里
_IMAGE_MISS = {
    "status": "success",
    "output": '{"exists": false}',
    "error_type": "相似度不足",
    "diagnostic": {
        "message": "未找到目标图片：最高相似度 0.72，低于阈值 0.90",
        "error_type": "相似度不足",
        "threshold": 0.9,
        "not_found_reason": "below_threshold",
        "best_confidence": 0.7231,
    },
}
_OCR_MISS = {
    "status": "success",
    "output": '{"exists": false}',
    "error_type": "文本未找到",
    "diagnostic": {
        "message": '未找到文本 "静音"',
        "error_type": "文本未找到",
        "not_found_reason": "text_not_found",
    },
    "ocr_info": [
        {"text": "会议中", "center": {"x": 48, "y": 660}},
        {"text": "离开", "center": {"x": 948, "y": 647}},
    ],
}
_OCR_FOUND = {"status": "success", "output": '{"exists": true}', "ocr_info": _OCR_MISS["ocr_info"]}
_OCR_TEXT = {
    "status": "success",
    "output": "会议中 离开",
    "ocr_info": _OCR_MISS["ocr_info"],
}
# get_text / get_position / same_row 未命中：动作 success，结果为空，原因在 diagnostic 里
_GET_TEXT_EMPTY = {
    "status": "success",
    "output": "",
    "ocr_info": [],
    "error_type": "文本未找到",
    "diagnostic": {
        "message": "屏幕上未识别到任何文字，未找到",
        "error_type": "文本未找到",
        "not_found_reason": "no_text_recognized",
    },
}
_GET_POSITION_EMPTY = {
    "status": "success",
    "output": {"positions": []},
    "error_type": "文本未找到",
    "diagnostic": _OCR_MISS["diagnostic"],
    "ocr_info": _OCR_MISS["ocr_info"],
}
_SAME_ROW_MISS = {
    "status": "success",
    "output": '{"exists": false}',
    "error_type": "文本未找到",
    "diagnostic": _OCR_MISS["diagnostic"],
    "ocr_info": _OCR_MISS["ocr_info"],
    "region_screenshot": "R" * 300,
}


def _template(tmp_path, name="mute.png"):
    """生成一个模板文件（报告只关心能否读到内容，不解析图片格式）。"""
    path = tmp_path / name
    path.write_bytes(b"\x89PNG" + b"0" * 200)
    return str(path)


def _catch(func, *args):
    """执行并返回它抛出的异常，模拟 pytest 的 excinfo。"""
    try:
        func(*args)
    except Exception as error:
        return error
    raise AssertionError("应当抛出异常")


def _record(case, results, user=None, client=None):
    """执行用例函数，捕获它抛出的 AssertionError，再走 conftest 的失败记录。"""
    ReportLogger.reset()
    aw = _ProbeAW(client or _FakeClient(results), user or _user())
    raised = _catch(case, aw)
    assert isinstance(raised, AssertionError), raised
    logger = ReportLogger.get_current()
    # conftest 在记录失败之前会为没有截图的用户补拍失败截图
    logger.log_screenshot((user or _user()).user_key, "S" * 300)
    scope = _record_test_failure(logger, "assert False\n +  where False = ...", raised)
    return logger, scope, _rows()


def _rows():
    return [log for log in ReportLogger.get_current().get_logs() if log.get("type") == "aw_call"]


def _render_groups(logger):
    """渲染全部业务分组（不含页面框架），用于断言步骤与行的展开状态。"""
    timeline = HTMLReportGenerator._build_timeline(logger.get_logs())
    return "".join(
        HTMLReportGenerator._render_group(entry, "", 0, {})
        for entry in timeline if entry["kind"] == "group"
    )


def _line_of(func, marker):
    """返回 func 源码里第一处包含 marker 的行号（用于校验 call_site）。"""
    source_lines, start = inspect.getsourcelines(func)
    return start + next(i for i, line in enumerate(source_lines) if marker in line)


def _same_path(left, right) -> bool:
    return os.path.normcase(os.path.normpath(left)) == os.path.normcase(os.path.normpath(right))


# ── 直接 assert 原子方法 ─────────────────────────────────


def test_direct_assert_image_exist_marks_row_failed_with_similarity(tmp_path):
    """`assert userA.image_exist(...)` 失败：该行改判为失败，带相似度、截图和模板图。"""
    template = _template(tmp_path)

    def case(aw):
        assert aw.image_exist(template)

    logger, scope, rows = _record(case, {"image_exist": _IMAGE_MISS})
    (row,) = rows

    assert row["method"] == "image_exist"
    assert row["success"] is False
    assert row["assert_failed"] is True
    assert row["result"]["error"].startswith("断言失败：")
    # Worker 给出的相似度诊断保留在行上，报告"查找诊断"区块据此展示
    assert row["result"]["diagnostic"]["best_confidence"] == 0.7231
    assert row["result"]["diagnostic"]["threshold"] == 0.9
    assert row["result"]["error_type"] == "相似度不足"
    # 失败截图挂到这一行，模板图补上，两者在报告里并排展示
    assert row["result"]["error_screenshot"] == "S" * 300
    assert base64.b64decode(row["target_image"]).startswith(b"\x89PNG")
    assert row["target_image_path"] == template
    # 调用位置是用例里的断言行
    assert _same_path(row["call_site"][0], __file__)
    assert row["call_site"][1] == _line_of(case, "assert aw.image_exist")
    # 错误框跟随该原子操作的用户
    assert scope == {"error_user_key": "userA", "suppress_error_box": False}


def test_direct_assert_ocr_exist_shows_recognized_texts():
    """`assert userA.ocr_exist(...)` 失败：展示屏幕实际识别到的文字。"""
    def case(aw):
        assert aw.ocr_exist("静音")

    _logger, scope, rows = _record(case, {"ocr_exist": _OCR_MISS})
    (row,) = rows

    assert row["success"] is False
    assert scope["error_user_key"] == "userA"
    detail = HTMLReportGenerator._render_row_detail(row)
    assert "屏幕实际识别到" in detail
    assert '"会议中" (48, 660)' in detail
    assert '"离开" (948, 647)' in detail


def test_assign_then_assert_is_correlated_to_the_assignment():
    """`text = userA.ocr_get_text()` 后 `assert "静音" in text`：关联到取文本的那一行。"""
    def case(aw):
        text = aw.ocr_get_text()
        assert "静音" in text

    _logger, scope, rows = _record(case, {"ocr_get_text": _OCR_TEXT})
    (row,) = rows

    assert row["method"] == "ocr_get_text"
    assert row["success"] is False
    assert row["assert_failed"] is True
    assert scope["error_user_key"] == "userA"


def test_multiline_assert_is_correlated(tmp_path):
    """多行写法的 assert 同样能定位到语句范围。"""
    template = _template(tmp_path)

    def case(aw):
        assert aw.image_exist(
            template,
            confidence=0.9,
        )

    _logger, _scope, rows = _record(case, {"image_exist": _IMAGE_MISS})
    (row,) = rows
    assert row["assert_failed"] is True


def test_unrelated_assert_does_not_blame_previous_check():
    """断言的是别的变量时，不把之前的检查误标成失败。"""
    def case(aw):
        found = aw.ocr_exist("弹窗")   # 未命中，但与下面的断言无关
        count = 2
        assert count == 3

    _logger, scope, rows = _record(case, {"ocr_exist": _OCR_MISS})
    (row,) = rows

    assert row["success"] is True
    assert "assert_failed" not in row
    assert scope == {"error_user_key": "", "suppress_error_box": False}


def test_and_chain_marks_only_the_failing_check():
    """`assert a and b`：返回 True 的检查不是失败原因，只标记返回 False 的那个。"""
    def case(aw):
        assert aw.ocr_exist("会议中") and aw.ocr_exist("静音")

    _logger, scope, rows = _record(
        case, {"ocr_exist": _OCR_MISS, ("ocr_exist", "会议中"): _OCR_FOUND},
    )

    assert [row["success"] for row in rows] == [True, False]
    assert "assert_failed" not in rows[0]
    assert rows[1]["assert_failed"] is True
    assert scope["error_user_key"] == "userA"


def test_negated_assert_marks_the_check_that_was_found():
    """`assert not userA.ocr_exist(...)`：文字存在才失败，标记的是这个返回 True 的检查。"""
    def case(aw):
        assert not aw.ocr_exist("会议中")

    _logger, _scope, rows = _record(case, {"ocr_exist": _OCR_FOUND})
    (row,) = rows

    assert row["success"] is False
    assert row["assert_failed"] is True


def test_assert_raised_inside_helper_is_correlated(tmp_path):
    """断言写在用例调用的普通函数里：按该函数内的断言行关联。"""
    template = _template(tmp_path)

    def helper(aw):
        assert aw.image_exist(template)

    def case(aw):
        helper(aw)

    logger, scope, rows = _record(case, {"image_exist": _IMAGE_MISS})
    (row,) = rows

    assert row["assert_failed"] is True
    assert _same_path(row["call_site"][0], __file__)
    assert row["call_site"][1] == _line_of(helper, "assert aw.image_exist")
    assert scope["error_user_key"] == "userA"
    assert '<div class="group failed open"' in _render_groups(logger)


# ── AW 方法内部 assert / 业务方法返回值 ─────────────────


def test_assert_inside_business_method_marks_inner_row():
    """AW 方法里直接写 assert：步骤显示断言源码，它内部被断言的原子操作改判为失败。"""
    ReportLogger.reset()
    aw = _ProbeAW(_FakeClient({"ocr_exist": _OCR_MISS}), _user())

    raised = _catch(aw.should_see_home)

    assert isinstance(raised, AssertionError)
    logger = ReportLogger.get_current()
    logger.log_screenshot("userA", "S" * 300)
    scope = _record_test_failure(logger, "E       AssertionError", raised)
    atomic, business = _rows()

    assert atomic["method"] == "ocr_exist"
    assert atomic["call_site"] == (
        atomic["call_site"][0], _line_of(_ProbeAW.should_see_home, "assert self.ocr_exist"),
    )
    assert _same_path(atomic["call_site"][0], __file__)
    assert atomic["success"] is False
    assert atomic["assert_failed"] is True
    # 错误说明沿用 pytest 给出的断言解释（真实 AW 文件里没有消息时用 assert 源码，见 parallel 用例）
    assert atomic["result"]["error"].startswith("断言失败：")
    assert "ocr_exist('首页')" in atomic["result"]["error"]
    assert " object at 0x" not in atomic["result"]["error"]
    assert atomic["result"]["error_screenshot"] == "S" * 300

    assert business["is_business_method"] is True
    assert business["success"] is False
    assert business["result"]["error"] == atomic["result"]["error"]
    assert scope == {"error_user_key": "userA", "suppress_error_box": False}

    html = _render_groups(logger)
    assert '<div class="group failed open"' in html
    assert "断言失败：" in html
    assert "屏幕实际识别到" in html


def test_assert_on_business_return_value_marks_business_row():
    """`assert userA.should_xxx()` 断言的是业务方法返回值：步骤标记失败，内部检查保持原样。"""
    def case(aw):
        assert aw.should_window_spec_exist()

    logger, scope, rows = _record(case, {"ocr_exist": _OCR_MISS})
    atomic, business = rows

    assert business["is_business_method"] is True
    assert business["success"] is False
    assert business["assert_failed"] is True
    assert business["result"]["error"].startswith("断言失败：")
    assert business["result"]["error_screenshot"] == "S" * 300
    # 内部检查本身执行成功，不误标为失败；未命中原因在行内可见
    assert atomic["success"] is True
    assert "assert_failed" not in atomic
    assert scope["error_user_key"] == "userA"

    html = _render_groups(logger)
    assert '<div class="group failed open"' in html
    assert 'class="r-tag"' in html


def test_assign_business_return_then_assert_marks_business_row():
    """`ok = userA.should_xxx()` 后 `assert ok`：同样关联到赋值行上的业务方法。"""
    def case(aw):
        ok = aw.should_window_spec_exist()
        assert ok

    _logger, scope, rows = _record(case, {"ocr_exist": _OCR_MISS})
    atomic, business = rows

    assert business["assert_failed"] is True
    assert "assert_failed" not in atomic
    assert scope["error_user_key"] == "userA"


# ── parallel 块 ─────────────────────────────────────────


def _load_temp_aw(tmp_path):
    """以 aw 包内的模块名加载临时 AW 文件（不写入工程）。"""
    source = tmp_path / "aw" / "probe_aw.py"
    source.parent.mkdir()
    source.write_text(_TEMP_AW_SOURCE, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("aw.probe_aw", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.ProbeAW


def test_parallel_block_assert_correlates_to_own_user_rows(tmp_path):
    """并行块内业务方法断言失败：只关联该用户的调用，不受其它用户交错写入的日志影响。"""
    probe_aw = _load_temp_aw(tmp_path)
    ReportLogger.reset()
    aw_a = probe_aw(_FakeClient({"ocr_exist": _OCR_MISS}), _user("userA"))
    aw_b = probe_aw(_FakeClient({"ocr_exist": _OCR_FOUND}), _user("userB"))

    # 模拟两个线程交错写日志：B 的检查分别落在 A 的原子行之前、业务行之后
    execute_a = aw_a.client.execute

    def execute_with_interleave(platform, actions, **kwargs):
        result = execute_a(platform, actions, **kwargs)
        if actions[0]["action_type"] == "ocr_exist":
            aw_b.ocr_exist("会议中")
        return result

    aw_a.client.execute = execute_with_interleave
    raised = _catch(aw_a.should_see_home)
    aw_b.ocr_exist("会议中")

    task = SimpleNamespace(user_key="userA", aw_name="ProbeAW", method="should_see_home")
    parallel_raised = ParallelExecutionError([ParallelActionError(task, raised)])
    logger = ReportLogger.get_current()
    scope = _record_test_failure(logger, str(parallel_raised), parallel_raised)

    # 真实 AW 文件不走 pytest 断言改写，异常本身没有消息
    assert not str(raised)
    row_a, business_a = [log for log in _rows() if log["args"]["user_key"] == "userA"]
    assert row_a["assert_failed"] is True
    assert row_a["result"]["error"] == '断言失败：assert self.ocr_exist("首页")'
    assert business_a["success"] is False
    assert business_a["result"]["error"] == '断言失败：assert self.ocr_exist("首页")'
    # B 的调用不受影响
    assert all(log["success"] for log in _rows() if log["args"]["user_key"] == "userB")

    assert scope == {"error_user_key": "", "suppress_error_box": True}
    (error_log,) = [log for log in logger.get_logs() if log.get("type") == "error"]
    assert error_log["user_key"] == "userA"
    # 并行失败的错误文本里带上断言源码，而不是一个没有消息的 AssertionError
    assert '断言失败：assert self.ocr_exist("首页")' in error_log["error"]


# ── 未命中的取值 / 同行检查 ─────────────────────────────


def test_empty_ocr_text_shows_inline_summary():
    """ocr_get_text 没识别到文字：行内直接显示原因，行本身仍为成功。"""
    ReportLogger.reset()
    aw = _ProbeAW(_FakeClient({"ocr_get_text": _GET_TEXT_EMPTY}), _user())

    assert aw.ocr_get_text() == ""

    (row,) = _rows()
    assert row["success"] is True
    html = HTMLReportGenerator._render_row(row)
    assert "row fail" not in html
    assert 'class="r-tag"' in html
    assert "屏幕上未识别到任何文字，未找到" in html


def test_empty_position_shows_inline_summary(tmp_path):
    """ocr_get_position / image_get_position 没找到：行内显示未命中原因。"""
    ReportLogger.reset()
    aw = _ProbeAW(_FakeClient({
        "ocr_get_position": _GET_POSITION_EMPTY,
        "image_get_position": {
            "status": "success", "output": {"positions": []},
            "error_type": "相似度不足", "diagnostic": _IMAGE_MISS["diagnostic"],
        },
    }), _user())
    template = _template(tmp_path)

    assert aw.ocr_get_position("静音") == []
    assert aw.image_get_position(template) == []

    ocr_row, image_row = _rows()
    ocr_html = HTMLReportGenerator._render_row(ocr_row)
    assert '未找到文本 &quot;静音&quot;（屏幕识别到 2 条文字）' in ocr_html
    assert "未找到目标图片：最高相似度 0.72，低于阈值 0.90" in HTMLReportGenerator._render_row(image_row)


def test_same_row_miss_shows_summary_and_region_screenshot():
    """同行检查未命中：行内显示原因，展开可见查找区域截图。"""
    ReportLogger.reset()
    aw = _ProbeAW(_FakeClient({"ocr_check_same_row_text": _SAME_ROW_MISS}), _user())

    assert aw.ocr_check_same_row_text("名称", "静音") is False

    (row,) = _rows()
    assert row["result"]["region_screenshot"] == "R" * 300
    html = HTMLReportGenerator._render_row(row)
    assert '未找到文本 &quot;静音&quot;（屏幕识别到 2 条文字）' in html
    assert "📷 1" in html
    assert '<span class="cap">🔍 查找区域</span>' in html
    # 行本身是成功的，详情默认折叠
    assert '<div class="row-detail">' in html


def test_missed_check_without_failing_assert_shows_inline_summary(tmp_path):
    """检查未命中但用例没失败：行内直接显示未命中原因，行本身仍为成功。"""
    ReportLogger.reset()
    aw = _ProbeAW(_FakeClient({"image_exist": _IMAGE_MISS}), _user())

    assert aw.image_exist(_template(tmp_path)) is False

    (row,) = _rows()
    html = HTMLReportGenerator._render_row(row)
    assert 'class="row"' in html
    assert "row fail" not in html
    assert 'class="r-tag"' in html
    assert "未找到目标图片：最高相似度 0.72，低于阈值 0.90" in html


def test_missed_ocr_check_inline_summary_counts_recognized_texts():
    ReportLogger.reset()
    aw = _ProbeAW(_FakeClient({"ocr_exist": _OCR_MISS}), _user())

    assert aw.ocr_exist("静音") is False

    (row,) = _rows()
    html = HTMLReportGenerator._render_row(row)
    assert "未找到文本 &quot;静音&quot;（屏幕识别到 2 条文字）" in html


def test_found_check_has_no_inline_summary(tmp_path):
    ReportLogger.reset()
    aw = _ProbeAW(_FakeClient({"image_exist": {"status": "success", "output": '{"exists": true}'}}), _user())

    assert aw.image_exist(_template(tmp_path)) is True

    (row,) = _rows()
    assert 'class="r-tag"' not in HTMLReportGenerator._render_row(row)


# ── exist 类失败行 ───────────────────────────────────────


def test_exist_transport_error_row_keeps_user_info_and_screenshot():
    """exist 类遇到传输异常：返回 False 的同时，失败行带用户信息和补拍的截图。"""
    ReportLogger.reset()
    aw = _ProbeAW(_FakeClient(raise_for={"ocr_exist"}), _user())

    assert aw.ocr_exist("静音") is False

    (row,) = _rows()
    assert row["success"] is False
    assert row["args"]["user_key"] == "userA"
    assert row["args"]["user_account"] == "account"
    assert row["args"]["user_ip"] == "127.0.0.1"
    assert "Worker 连接失败" in row["result"]["error"]
    assert row["result"]["error_screenshot"].startswith("SHOT")
    assert _same_path(row["call_site"][0], __file__)
    assert '<div class="row-detail open">' in HTMLReportGenerator._render_row(row)


def test_exist_worker_failure_row_keeps_screenshot_and_request_id():
    """exist 类 Worker 返回失败：与普通原子操作的失败行一致（截图 + request_id）。"""
    ReportLogger.reset()
    aw = _ProbeAW(_FakeClient({"ocr_exist": {
        "status": "failed", "error": "OCR client not available", "error_type": "OCR服务错误",
    }}), _user())

    assert aw.ocr_exist("静音") is False

    (row,) = _rows()
    assert row["success"] is False
    assert row["result"]["error"] == "OCR client not available"
    assert row["result"]["error_type"] == "OCR服务错误"
    assert row["result"]["error_screenshot"].startswith("SHOT")
    assert row["result"]["request_id"] == "req-1"


# ── API ─────────────────────────────────────────────────


def test_api_non_json_response_raises_clear_error_and_opens_http_row():
    """HTTP 200 但响应体不是 JSON：报错点明原因，步骤失败并自动展开这条 HTTP 行。"""
    ReportLogger.reset()
    aw = _ProbeApiAW(None, _user("userA_api"))
    response = requests.Response()
    response.status_code = 200
    response._content = b"<html>502 Bad Gateway</html>"
    aw._session = requests.Session()
    aw._session.request = lambda **kwargs: response

    raised = _catch(aw.should_list_meetings)

    assert isinstance(raised, ApiError)
    assert "响应不是合法 JSON" in str(raised)
    http_row, business_row = _rows()
    assert http_row["method"] == "GET" and http_row["success"] is True
    assert business_row["success"] is False
    assert "响应不是合法 JSON" in business_row["result"]["error"]

    logger = ReportLogger.get_current()
    scope = _record_test_failure(logger, str(raised), raised)
    assert scope["error_user_key"] == "userA_api"

    html = _render_groups(logger)
    assert '<div class="group failed open"' in html
    # 业务方法行 + 被自动展开的 HTTP 行
    assert html.count('<div class="row-detail open">') == 2
    assert "502 Bad Gateway" in html


def test_exception_summary_falls_back_to_type_name():
    """没有消息的普通异常用类名代替，不再显示成空的失败原因。"""
    assert exception_summary(RuntimeError("boom")) == "boom"
    assert exception_summary(ValueError()) == "ValueError"


# ── 报告渲染 ─────────────────────────────────────────────


def test_report_expands_failed_direct_assert_group(tmp_path):
    """整份报告：直接操作组标记失败并自动展开，首个失败步骤显示原子方法名，截图不重复。"""
    template = _template(tmp_path)

    def case(aw):
        assert aw.image_exist(template)

    logger, scope, _rows_ = _record(case, {"image_exist": _IMAGE_MISS})
    report_path = SimpleNamespace(html="")
    report_path.write_text = lambda content, encoding="utf-8": setattr(report_path, "html", content)

    HTMLReportGenerator.generate(
        report_path, "test_direct_assert", logs=logger.get_logs(), status="failed",
        error_msg="assert False\n +  where False = userA.image_exist('mute.png')",
        user_details={"userA": {"platform": "windows", "display_platform": "windows"}},
        error_user_key=scope["error_user_key"],
    )

    html = report_path.html
    assert '<div class="group failed open"' in html
    assert '<span class="num small red">image_exist</span>' in html
    assert '<div class="error-box" data-user="userA">' in html
    assert '<div class="row-detail open">' in html
    # 查找诊断展示最高相似度与阈值
    assert "查找诊断" in html
    assert "best_confidence&quot;: 0.7231" in html
    assert "threshold&quot;: 0.9" in html
    # 纯图像匹配没有 OCR 识别结果，不显示误导性的"未识别到任何文字"
    assert "OCR 未识别到任何文字" not in html
    assert '<span class="cap">当前屏幕</span>' in html
    assert '<span class="cap">目标图片</span>' in html
    # 截图已挂到失败步骤，底部不再重复展示
    assert "其他用户截图" not in html


# ── check_color 透传 ─────────────────────────────────────


def test_image_methods_pass_check_color_only_when_disabled(tmp_path):
    """关闭颜色校验才携带 check_color=False；默认不传，兼容旧 Worker。"""
    template = _template(tmp_path, "icon.png")
    client = _FakeClient({})
    aw = _ProbeAW(client, _user())

    aw.image_exist(template)
    aw.image_exist(template, check_color=False)
    aw.image_click(template, check_color=False)
    aw.image_assert(template, check_color=False)
    aw.ocr_click_same_row_image("名称", template, check_color=False)
    aw.ocr_check_same_row_image("名称", template, check_color=False)
    # 文本类方法不涉及颜色校验，不受该参数影响
    aw.ocr_check_same_row_text("名称", "目标", check_color=False)

    sent = [(action["action_type"], action.get("check_color")) for action in client.actions]
    assert sent == [
        ("image_exist", None),
        ("image_exist", False),
        ("image_click", False),
        ("image_assert", False),
        ("ocr_click_same_row_image", False),
        ("ocr_check_same_row_image", False),
        ("ocr_check_same_row_text", None),
    ]
