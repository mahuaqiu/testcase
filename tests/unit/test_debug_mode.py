"""debug 模式开关测试。

debug 开启时，发给 Worker 的每个原子操作都带 screenshot 标志，Worker 返回的截图
随原始 action 结果进入报告日志；关闭时请求体与改动前完全一致。
"""

from types import SimpleNamespace

import pytest

from aw.base_aw import BaseAW
from common import runtime
from common.report_logger import ReportLogger

# 超过最短长度判定的一段"截图" base64
_SHOT = "A" * 200


class _FakeClient:
    """记录收到的 action，并按需在结果里带上截图的假 Worker 客户端。"""

    def __init__(self, screenshot: str = "") -> None:
        self.screenshot = screenshot
        self.actions: list[dict] = []

    def execute(self, platform, actions, device_id=None, user_key=None, config=None,
                level=None, window=None, timeout=None):
        self.actions.extend(actions)
        action_result = {
            "number": 0,
            "action_type": actions[0]["action_type"],
            "status": "success",
            "duration_ms": 5,
            "output": '{"exists": true}',
        }
        if self.screenshot:
            action_result["screenshot"] = self.screenshot
        return {"status": "success", "actions": [action_result]}


class _ProbeAW(BaseAW):
    """被测 AW：直接使用 BaseAW 的原子方法。"""

    PLATFORM = "windows"


def _user(user_key="userA"):
    """构造最小用户对象。"""
    return SimpleNamespace(
        user_key=user_key,
        platform="windows",
        account="account",
        password="password",
        name="测试用户",
        ip="127.0.0.1",
        device_id="",
        _get_ui_platform=lambda: "windows",
    )


def _set_debug(monkeypatch, enabled):
    """直接替换运行时配置单例，模拟 config.yaml / exeParam 里的 debug 取值。"""
    monkeypatch.setattr(runtime, "_config", {"debug": enabled})


def _aw_call_logs():
    return [log for log in ReportLogger.get_current().get_logs() if log.get("type") == "aw_call"]


@pytest.fixture(autouse=True)
def _reset_logger():
    ReportLogger.reset()


def test_is_debug_mode_reads_config(monkeypatch):
    _set_debug(monkeypatch, True)
    assert runtime.is_debug_mode() is True

    _set_debug(monkeypatch, False)
    assert runtime.is_debug_mode() is False

    # 未配置时默认关闭
    monkeypatch.setattr(runtime, "_config", {})
    assert runtime.is_debug_mode() is False


def test_debug_on_marks_every_action(monkeypatch):
    """debug 开启：_exec 与 _exec_bool 两条路径发出的动作都带 screenshot 标志。"""
    _set_debug(monkeypatch, True)
    client = _FakeClient()
    aw = _ProbeAW(client, _user())

    aw.ocr_click("登录")
    aw.ocr_exist("首页")

    assert [action["screenshot"] for action in client.actions] == [True, True]


def test_debug_off_keeps_request_unchanged(monkeypatch):
    """debug 关闭：请求体不带 screenshot 键。"""
    _set_debug(monkeypatch, False)
    client = _FakeClient()
    aw = _ProbeAW(client, _user())

    aw.ocr_click("登录")
    aw.ocr_exist("首页")

    assert all("screenshot" not in action for action in client.actions)


def test_debug_flag_does_not_touch_caller_dict(monkeypatch):
    """标志加在副本上，调用方传入的参数字典不被修改。"""
    _set_debug(monkeypatch, True)
    client = _FakeClient()
    aw = _ProbeAW(client, _user())
    action_data = {"value": "登录"}

    aw._exec("ocr_click", action_data, {"text": "登录"})

    assert client.actions[0]["screenshot"] is True
    assert "screenshot" not in action_data


def test_worker_screenshot_lands_in_report_log(monkeypatch):
    """Worker 返回的截图随原始 action 结果进入日志，分步报告从这里取图。"""
    _set_debug(monkeypatch, True)
    aw = _ProbeAW(_FakeClient(screenshot=_SHOT), _user())

    aw.ocr_click("登录")
    aw.ocr_exist("首页")

    logs = _aw_call_logs()
    assert len(logs) == 2
    for log in logs:
        assert log["result"]["actions"][0]["screenshot"] == _SHOT
