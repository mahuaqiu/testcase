"""users fixture 的 hooks 编排：API 用户先执行，其它用户并行，失障汇总。

用假的资源管理器和 User 驱动 fixture 本体，验证 setup / teardown 的整体顺序
（单步执行逻辑的测试见 test_hooks.py）。
"""

import threading
from types import SimpleNamespace

import pytest

import conftest
from conftest import users


HOOKS_CONFIG = {
    "web": {"setup": ["login"], "teardown_priority": ["save_trace"], "teardown": ["stop_app"]},
    "windows": {"setup": ["login"], "teardown_priority": ["save_trace"], "teardown": ["stop_app"]},
    "api": {"setup": ["create_meeting"], "teardown": ["cancel_all_meetings"]},
}
_HOOK_NAMES = ("create_meeting", "login", "save_trace", "cancel_all_meetings", "stop_app")
_TWO_USERS = {"userA": "web", "userB": "windows"}


class _Harness:
    """记录 hooks 调用；可指定哪些 (用户, hook) 失障、哪些 hook 由两个 UI 用户互等。"""

    def __init__(self, fail=(), parallel_hooks=()):
        self.calls = []
        self.fail = set(fail)
        self.barriers = {name: threading.Barrier(2, timeout=5) for name in parallel_hooks}
        self.reports = []
        harness = self

        class FakeUser:
            """fixture 用的假 User：do_* 方法按 hook 名记录调用。"""

            def __init__(self, user_key, platform, **kwargs):
                self.user_key = user_key
                self.platform = platform
                self.app_type = None
                self._used = False
                self._is_companion = False
                self._deferred_setup = None

            def set_deferred_setup(self, callback):
                self._deferred_setup = callback

            def _hook(self, hook_name):
                harness.calls.append(f"{self.user_key}:{hook_name}")
                if hook_name in harness.barriers:
                    # 两个 UI 用户在这里互等：串行执行时超时
                    harness.barriers[hook_name].wait()
                if (self.user_key, hook_name) in harness.fail:
                    raise ValueError(f"{hook_name} 失障")

        for name in _HOOK_NAMES:
            setattr(FakeUser, f"do_{name}", lambda self, n=name: self._hook(n))
        self.user_class = FakeUser

    def start(self, monkeypatch, requirement=_TWO_USERS):
        """装上替身并返回 fixture 生成器。"""
        harness = self

        class FakeManager:
            """资源管理器替身：每个用户 key 发一台对应平台的机器。"""

            def __init__(self, config, namespace=None):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                return False

            def apply(self, platform_requests, testcase_id=""):
                return {
                    user_key: SimpleNamespace(
                        platform=platform, ip="127.0.0.1", port=8080, device_id="",
                        account=f"acc_{user_key}", password="pwd", name=user_key, extra={},
                    )
                    for user_key, platform in platform_requests.items()
                }

            def get_raw_resources(self):
                return {}

        marker = SimpleNamespace(args=[requirement], kwargs={})
        request = SimpleNamespace(
            node=SimpleNamespace(name="test_hooks_order", get_closest_marker=lambda name: marker)
        )
        monkeypatch.setattr(
            conftest, "get_config", lambda: {"resource_manager": {}, "hooks": HOOKS_CONFIG}
        )
        monkeypatch.setattr(conftest, "UserManager", FakeManager)
        monkeypatch.setattr(conftest, "User", self.user_class)
        monkeypatch.setattr(conftest, "_get_namespace", lambda node, config: "ns")
        monkeypatch.setattr(conftest, "_get_case_hooks", lambda node: {})
        monkeypatch.setattr(conftest, "_get_conftest_hook_layers", lambda node: [])
        monkeypatch.setattr(conftest, "_generate_report", lambda *args, **kwargs: harness.reports.append(kwargs))
        return users.__wrapped__(request)


def _start(monkeypatch, fail=(), parallel_hooks=("login", "stop_app")):
    """启动 fixture 到 setup 执行完：两个 UI 用户的 login / stop_app 用互等证明并行。"""
    harness = _Harness(fail=fail, parallel_hooks=parallel_hooks)
    fixture = harness.start(monkeypatch)
    return harness, fixture


def _mark_all_used(user_instances):
    """模拟用例正文使用了每个用户（teardown 只对使用过的用户执行）。"""
    for user in user_instances.values():
        user._used = True


def test_fixture_runs_api_first_then_ui_in_parallel(monkeypatch):
    harness, fixture = _start(monkeypatch)

    _mark_all_used(next(fixture))  # setup 执行到 yield
    with pytest.raises(StopIteration):
        next(fixture)  # teardown 正常结束

    calls = harness.calls
    # setup：API 用户按声明顺序先执行，两个 UI 用户并行
    assert calls[:2] == ["userA_api:create_meeting", "userB_api:create_meeting"]
    assert sorted(calls[2:4]) == ["userA:login", "userB:login"]
    # teardown：+@ 优先级 hook → API 用户 → 其它用户并行
    assert sorted(calls[4:6]) == ["userA:save_trace", "userB:save_trace"]
    assert calls[6:8] == ["userA_api:cancel_all_meetings", "userB_api:cancel_all_meetings"]
    assert sorted(calls[8:]) == ["userA:stop_app", "userB:stop_app"]
    assert harness.reports and harness.reports[-1].get("force_failed") is not True


def test_fixture_aggregates_teardown_failures_of_all_users(monkeypatch):
    harness, fixture = _start(
        monkeypatch, fail={("userA", "stop_app"), ("userB", "stop_app")}, parallel_hooks=()
    )

    _mark_all_used(next(fixture))
    with pytest.raises(pytest.fail.Exception) as exc_info:
        next(fixture)

    message = str(exc_info.value)
    assert "Teardown hook 失障" in message
    assert "用户 userA" in message and "用户 userB" in message
    # 报告按失败生成，错误信息里同样汇总了两个用户
    report = harness.reports[-1]
    assert report["force_failed"] is True
    assert "用户 userA" in report["error_msg"] and "用户 userB" in report["error_msg"]


def test_fixture_aggregates_setup_failures_and_still_cleans_up(monkeypatch):
    """UI 用户并行 setup 全部跑完后统一判定失障，再执行 teardown 清理资源。"""
    harness, fixture = _start(
        monkeypatch, fail={("userA", "login"), ("userB", "login")}, parallel_hooks=()
    )

    with pytest.raises(pytest.fail.Exception) as exc_info:
        next(fixture)

    message = str(exc_info.value)
    assert "Setup hook 失障" in message
    assert "用户 userA" in message and "用户 userB" in message
    assert sorted(harness.calls[2:4]) == ["userA:login", "userB:login"]
    assert "userA_api:cancel_all_meetings" in harness.calls
    assert "userA:save_trace" in harness.calls and "userA:stop_app" in harness.calls
    assert harness.reports[-1]["force_failed"] is True


def test_fixture_setup_api_failure_skips_ui_setup(monkeypatch):
    """API 用户 setup 失障：后面用户的 setup 都不再启动。"""
    harness, fixture = _start(
        monkeypatch, fail={("userA_api", "create_meeting")}, parallel_hooks=()
    )

    with pytest.raises(pytest.fail.Exception) as exc_info:
        next(fixture)

    assert "Setup hook 失障" in str(exc_info.value)
    assert harness.calls[0] == "userA_api:create_meeting"
    assert "userB_api:create_meeting" not in harness.calls
    assert not any(call.endswith(":login") for call in harness.calls)
