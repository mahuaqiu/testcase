"""Hooks 解析和执行测试。"""

from types import SimpleNamespace

import pytest

from common.hooks_resolver import HooksResolver
from conftest import (
    HookFailureError,
    _execute_hooks,
    _get_conftest_hook_layers,
    _resolve_final_hooks,
    _run_teardown_phase,
)


class _SilentLogger:
    """测试用日志对象。"""

    def log_step(self, message):
        pass

    def log_error(self, message, user_key=None):
        """兼容 log_error(user_key=...)"""
        pass


def test_mixed_dict_and_add_hooks_keep_all_items_in_declared_order():
    """混合字典和增量 hook 时，应保留所有项并按声明顺序排列。"""
    defaults = {"web": {"teardown": ["stop_app"]}}
    case_hooks = {
        "teardown": ["+stoprecordingdesktop", "+stop_app", {"leave": True}]
    }

    result = HooksResolver.resolve("web", defaults, case_hooks)

    assert result["teardown"] == [
        "stoprecordingdesktop",
        "stop_app",
        {"leave": True},
    ]


def test_mixed_hooks_keep_dict_position_when_dict_is_first():
    """字典 hook 放在第一项时，应按第一项执行。"""
    defaults = {"web": {"teardown": ["stop_app"]}}
    case_hooks = {
        "teardown": [{"leave": True}, "+stoprecordingdesktop", "+stop_app"]
    }

    result = HooksResolver.resolve("web", defaults, case_hooks)

    assert result["teardown"] == [
        {"leave": True},
        "stoprecordingdesktop",
        "stop_app",
    ]


def test_unprefixed_string_still_replaces_case_hooks():
    """无前缀字符串仍保持原有的完全覆盖语义。"""
    defaults = {"web": {"teardown": ["stop_app"]}}
    case_hooks = {"teardown": ["custom_hook", "+stoprecordingdesktop"]}

    result = HooksResolver.resolve("web", defaults, case_hooks)

    assert result["teardown"] == ["custom_hook"]


def test_unprefixed_dict_still_replaces_case_hooks():
    """纯字典 hook 列表仍保持原有的完全覆盖语义。"""
    defaults = {"web": {"teardown": ["stop_app"]}}
    case_hooks = {"teardown": [{"custom_hook": "value"}]}

    result = HooksResolver.resolve("web", defaults, case_hooks)

    assert result["teardown"] == [{"custom_hook": "value"}]


def test_execute_hooks_preserves_order_and_supports_boolean_flag_for_no_arg_hook(monkeypatch):
    """执行器应按列表顺序调用，并兼容无参 hook 的布尔标记。"""
    calls = []

    class Logger:
        """测试用日志对象。"""

        def log_step(self, message):
            pass

        def log_error(self, message, user_key=None):
            """兼容 log_error(user_key=...)"""
            pass

    class User:
        """测试用用户对象。"""

        def do_leave(self):
            calls.append("leave")

        def do_stoprecordingdesktop(self):
            calls.append("stoprecordingdesktop")

        def do_stop_app(self):
            calls.append("stop_app")

    monkeypatch.setattr("conftest.ReportLogger.get_current", lambda: Logger())

    _execute_hooks(
        User(),
        [
            {"leave": True},
            "stoprecordingdesktop",
            "stop_app",
        ],
        hook_type="teardown",
    )

    assert calls == ["leave", "stoprecordingdesktop", "stop_app"]


# ── 按用户/平台分层 hooks 测试 ─────────────────────────────────────────


def test_only_user_key_applies_to_that_user():
    """仅 userA 键：userA 增量，userB 仅默认。"""
    defaults = {
        "windows": {"setup": ["start_app"], "teardown": ["stop_app"]},
        "mac": {"setup": ["start_app"], "teardown": ["stop_app"]},
    }
    case_hooks = {
        "userA": {"setup": ["+login"]},
    }

    result_a = HooksResolver.resolve("windows", defaults, case_hooks, user_key="userA")
    result_b = HooksResolver.resolve("mac", defaults, case_hooks, user_key="userB")

    assert result_a["setup"] == ["start_app", "login"]
    assert result_b["setup"] == ["start_app"]
    assert result_a["teardown"] == ["stop_app"]
    assert result_b["teardown"] == ["stop_app"]


def test_global_plus_user_layer_priority():
    """全局 + user 叠加：用户键优先。"""
    defaults = {
        "web": {"setup": ["start_app"], "teardown": ["stop_app"]},
    }
    case_hooks = {
        "setup": ["+login"],
        "userA": {"setup": ["+extra_login"], "teardown": ["-stop_app"]},
    }

    result_a = HooksResolver.resolve("web", defaults, case_hooks, user_key="userA")
    result_b = HooksResolver.resolve("web", defaults, case_hooks, user_key="userB")

    assert result_a["setup"] == ["start_app", "login", "extra_login"]
    assert result_a["teardown"] == []
    assert result_b["setup"] == ["start_app", "login"]
    assert result_b["teardown"] == ["stop_app"]


def test_platform_key_affects_only_that_platform():
    """平台键 windows 只影响 windows 用户，不影响 mac。"""
    defaults = {
        "windows": {"setup": ["start_app"], "teardown": ["stop_app"]},
        "mac": {"setup": ["start_app"], "teardown": ["stop_app"]},
    }
    case_hooks = {
        "windows": {"setup": ["+login"]},
        "mac": {"teardown": ["-stop_app"]},
    }

    result_win = HooksResolver.resolve("windows", defaults, case_hooks, user_key="userA")
    result_mac = HooksResolver.resolve("mac", defaults, case_hooks, user_key="userB")

    assert result_win["setup"] == ["start_app", "login"]
    assert result_win["teardown"] == ["stop_app"]
    assert result_mac["setup"] == ["start_app"]
    assert result_mac["teardown"] == []


def test_user_key_overrides_platform_key():
    """用户键优先于平台键。"""
    defaults = {
        "windows": {"setup": ["start_app"], "teardown": ["stop_app"]},
    }
    case_hooks = {
        "windows": {"setup": ["+login"]},
        "userA": {"setup": ["+extra"], "teardown": ["-stop_app"]},
    }

    result = HooksResolver.resolve("windows", defaults, case_hooks, user_key="userA")

    assert result["setup"] == ["start_app", "login", "extra"]
    assert result["teardown"] == []


def test_user_a_does_not_affect_user_a_api():
    """userA 不影响 userA_api；userA_api 显式覆盖生效。"""
    defaults = {
        "web": {"setup": ["start_app"], "teardown": ["stop_app"]},
        "api": {"setup": [], "teardown": ["cancel_all_meetings"]},
    }
    case_hooks = {
        "userA": {"setup": ["+login"]},
        "userA_api": {"teardown": ["-cancel_all_meetings"]},
    }

    result_ui = HooksResolver.resolve("web", defaults, case_hooks, user_key="userA")
    result_api = HooksResolver.resolve("api", defaults, case_hooks, user_key="userA_api")

    assert result_ui["setup"] == ["start_app", "login"]
    assert result_api["setup"] == []
    assert result_api["teardown"] == []


def test_validate_user_keys_raises_on_unknown_user():
    """未知 user 键应直接抛错。"""
    case_hooks = {
        "userC": {"setup": ["+login"]},
    }
    known_users = ["userA", "userB", "userA_api", "userB_api"]
    known_platforms = ["web", "windows", "mac", "api"]

    try:
        HooksResolver.validate_user_keys(case_hooks, known_users, known_platforms)
        assert False, "应抛出 ValueError"
    except ValueError as e:
        assert "userC" in str(e)
        assert "合法用户" in str(e)


def test_validate_user_keys_passes_for_valid_users():
    """合法用户键应通过校验。"""
    case_hooks = {
        "userA": {"setup": ["+login"]},
        "userB_api": {"teardown": ["-cancel_all_meetings"]},
    }
    known_users = ["userA", "userB", "userA_api", "userB_api"]
    known_platforms = ["web", "windows", "mac", "api"]

    # 不应抛错
    HooksResolver.validate_user_keys(case_hooks, known_users, known_platforms)


def test_mixed_plus_minus_dict_in_user_layer():
    """用户层混合 +/−/字典格式仍按既有规则工作。"""
    defaults = {
        "web": {"teardown": ["stop_app"]},
    }
    case_hooks = {
        "userA": {
            "teardown": ["+stoprecordingdesktop", "+stop_app", {"leave": True}]
        },
    }

    result = HooksResolver.resolve("web", defaults, case_hooks, user_key="userA")

    assert result["teardown"] == [
        "stoprecordingdesktop",
        "stop_app",
        {"leave": True},
    ]


# ── 多参数 hook（List 参数）测试 ─────────────────────────────────────────


def test_execute_hooks_supports_list_args_for_multi_param_hook(monkeypatch):
    """列表参数应按位置参数展开，支持多参数函数。"""
    calls = []

    class User:
        """测试用用户对象。"""

        def do_set_waiting_room(self, conference_id, chair_password, enable):
            calls.append((conference_id, chair_password, enable))

    monkeypatch.setattr("conftest.ReportLogger.get_current", lambda: _SilentLogger())

    _execute_hooks(
        User(),
        [{"set_waiting_room": ["cid-001", "pwd", True]}],
        hook_type="setup",
    )

    assert calls == [("cid-001", "pwd", True)]


def test_execute_hooks_list_args_mismatch_raises(monkeypatch):
    """列表参数与目标方法签名不匹配时应抛 HookFailureError，不静默降级。"""
    class User:
        """测试用用户对象。"""

        def do_login(self):
            pass  # 无参方法，收到 2 个位置参数必然失败

    monkeypatch.setattr("conftest.ReportLogger.get_current", lambda: _SilentLogger())

    with pytest.raises(HookFailureError):
        _execute_hooks(User(), [{"login": ["a", "b"]}], hook_type="setup")


def test_execute_hooks_single_arg_still_falls_back_to_no_arg(monkeypatch):
    """单值参数绑定失败时仍降级为无参调用（布尔标记写法）。"""
    calls = []

    class User:
        """测试用用户对象。"""

        def do_leave(self):
            calls.append("leave")

    monkeypatch.setattr("conftest.ReportLogger.get_current", lambda: _SilentLogger())

    _execute_hooks(User(), [{"leave": True}], hook_type="teardown")

    assert calls == ["leave"]


# ── app_type 挂载到 User 属性测试 ─────────────────────────────────────────


def test_hook_method_reads_app_type_from_user(monkeypatch):
    """hook 方法通过 self.app_type / user.app_type 读取分层解析出的 app_type。"""
    calls = []

    class User:
        """测试用用户对象。"""

        app_type = "TestAapp1"

        def do_start_app(self):
            calls.append(self.app_type)

    monkeypatch.setattr("conftest.ReportLogger.get_current", lambda: _SilentLogger())

    _execute_hooks(User(), ["start_app"], hook_type="setup")

    assert calls == ["TestAapp1"]


def test_execute_hooks_no_longer_injects_app_type_kwargs(monkeypatch):
    """执行器不再按方法签名注入 app_type kwarg，需要时方法自行读 user.app_type。"""
    calls = []

    class User:
        """测试用用户对象。"""

        app_type = "TestAapp1"

        def do_start_app(self, app_type=None):
            calls.append(app_type)

    monkeypatch.setattr("conftest.ReportLogger.get_current", lambda: _SilentLogger())

    _execute_hooks(User(), ["start_app"], hook_type="setup")

    assert calls == [None]


def test_app_type_passthrough_from_platform_defaults():
    """resolve 结果应透传平台默认层的 app_type；未配置的平台无该键。"""
    defaults = {
        "windows": {
            "setup": ["start_app"],
            "teardown": ["stop_app"],
            "app_type": "TestAapp1",
        },
        "web": {"setup": ["start_app"], "teardown": ["stop_app"]},
    }
    case_hooks = {"setup": ["+login"]}

    result_win = HooksResolver.resolve("windows", defaults, case_hooks)
    result_web = HooksResolver.resolve("web", defaults, case_hooks)

    assert result_win["app_type"] == "TestAapp1"
    assert "app_type" not in result_web


# ── 目录 conftest hooks 层测试 ─────────────────────────────────────────


def test_conftest_layer_merges_between_defaults_and_marker():
    """目录 conftest 层位于平台默认与用例标记层之间。

    setup 全部按层顺序尾插；teardown 用例标记层前插（先执行），
    conftest 层与平台默认合并后按顺序执行。
    """
    defaults = {"web": {"setup": ["start_app"], "teardown": ["stop_app"]}}
    conftest_hooks = {"setup": ["+prepare_env"], "teardown": ["+cleanup_env"]}
    case_hooks = {"setup": ["+login"], "teardown": ["+leave"]}
    user = SimpleNamespace(platform="web")

    result = _resolve_final_hooks(user, "userA", defaults, [conftest_hooks], case_hooks)

    assert result["setup"] == ["start_app", "prepare_env", "login"]
    assert result["teardown"] == ["leave", "stop_app", "cleanup_env"]


def test_marker_teardown_additions_keep_declared_order_when_prepended():
    """用例标记层多个 teardown 增量前插时保持声明顺序。"""
    defaults = {"web": {"teardown": ["stop_app"]}}
    case_hooks = {"teardown": ["+leave", "+stoprecordingdesktop"]}
    user = SimpleNamespace(platform="web")

    result = _resolve_final_hooks(user, "userA", defaults, [], case_hooks)

    assert result["teardown"] == ["leave", "stoprecordingdesktop", "stop_app"]


def test_marker_user_layer_teardown_prepends_before_global_layer():
    """用例标记层内，用户键 teardown 增量前插到全局层增量之前。"""
    defaults = {"web": {"teardown": ["stop_app"]}}
    case_hooks = {
        "teardown": ["+global_cleanup"],
        "userA": {"teardown": ["+user_cleanup"]},
    }
    user = SimpleNamespace(platform="web")

    result = _resolve_final_hooks(user, "userA", defaults, [], case_hooks)

    assert result["teardown"] == ["user_cleanup", "global_cleanup", "stop_app"]


def test_conftest_layer_supports_user_and_platform_keys():
    """目录 conftest 层支持与用例标记同构的键结构（用户/平台键）。"""
    defaults = {
        "web": {"setup": ["start_app"], "teardown": ["stop_app"]},
        "mac": {"setup": ["start_app"], "teardown": ["stop_app"]},
    }
    conftest_hooks = {
        "web": {"setup": ["+conftest_platform"]},
        "userA": {"setup": ["+conftest_user"]},
    }
    case_hooks = {"userA": {"setup": ["+case_user"]}}

    user_a = SimpleNamespace(platform="web")
    user_b = SimpleNamespace(platform="web")

    result_a = _resolve_final_hooks(user_a, "userA", defaults, [conftest_hooks], case_hooks)
    result_b = _resolve_final_hooks(user_b, "userB", defaults, [conftest_hooks], case_hooks)
    result_mac = _resolve_final_hooks(
        SimpleNamespace(platform="mac"), "userA", defaults, [conftest_hooks], case_hooks
    )

    assert result_a["setup"] == ["start_app", "conftest_platform", "conftest_user", "case_user"]
    assert result_b["setup"] == ["start_app", "conftest_platform"]
    # 用户键跨平台生效（与用例标记层语义一致），仅平台键受平台限制
    assert result_mac["setup"] == ["start_app", "conftest_user", "case_user"]


def test_conftest_layer_teardown_removal_applies_to_base():
    """目录 conftest 层的 - 移除作用于平台默认，而非前插。"""
    defaults = {"web": {"teardown": ["stop_app"]}}
    conftest_hooks = {"teardown": ["-stop_app"]}
    user = SimpleNamespace(platform="web")

    result = _resolve_final_hooks(user, "userA", defaults, [conftest_hooks], {})

    assert result["teardown"] == []


def test_app_type_survives_two_pass_compose():
    """两遍合并后 app_type 仍从平台默认透传到最终结果。"""
    defaults = {
        "windows": {
            "setup": ["start_app"],
            "teardown": ["stop_app"],
            "app_type": "TestAapp1",
        },
    }
    conftest_hooks = {"setup": ["+prepare_env"]}
    case_hooks = {"userA": {"teardown": ["+leave"]}}
    user = SimpleNamespace(platform="windows")

    result = _resolve_final_hooks(user, "userA", defaults, [conftest_hooks], case_hooks)

    assert result["app_type"] == "TestAapp1"
    assert result["teardown"] == ["leave", "stop_app"]


# ── app_type 分层覆盖测试 ─────────────────────────────────────────


def test_case_marker_app_type_overrides_platform_default():
    """用例标记层全局 app_type 覆盖平台默认配置。"""
    defaults = {"windows": {"app_type": "FromConfig"}}
    case_hooks = {"app_type": "FromCase"}

    result = HooksResolver.resolve("windows", defaults, case_hooks, user_key="userA")

    assert result["app_type"] == "FromCase"


def test_case_app_type_without_platform_default():
    """平台默认未配置 app_type 时，用例层声明同样生效。"""
    defaults = {"web": {"setup": ["start_app"]}}

    result = HooksResolver.resolve("web", defaults, {"app_type": "FromCase"})

    assert result["app_type"] == "FromCase"


def test_case_app_type_none_keeps_base():
    """用例层 app_type 为 None 视为未声明，不覆盖平台默认。"""
    defaults = {"windows": {"app_type": "FromConfig"}}

    result = HooksResolver.resolve("windows", defaults, {"app_type": None})

    assert result["app_type"] == "FromConfig"


def test_case_platform_key_app_type_scoped_and_beats_global():
    """平台键 app_type 只对该平台生效，且覆盖同层全局值。"""
    defaults = {"windows": {}, "web": {}}
    case_hooks = {"app_type": "FromGlobal", "windows": {"app_type": "FromWindows"}}

    result_win = HooksResolver.resolve("windows", defaults, case_hooks, user_key="userA")
    result_web = HooksResolver.resolve("web", defaults, case_hooks, user_key="userA")

    assert result_win["app_type"] == "FromWindows"
    assert result_web["app_type"] == "FromGlobal"


def test_case_user_key_app_type_beats_platform_key():
    """app_type 作用域优先级：用户键 > 平台键 > 全局。"""
    defaults = {"windows": {}}
    case_hooks = {
        "app_type": "FromGlobal",
        "windows": {"app_type": "FromWindows"},
        "userA": {"app_type": "FromUser"},
    }

    result_a = HooksResolver.resolve("windows", defaults, case_hooks, user_key="userA")
    result_b = HooksResolver.resolve("windows", defaults, case_hooks, user_key="userB")

    assert result_a["app_type"] == "FromUser"
    assert result_b["app_type"] == "FromWindows"


def test_app_type_layered_override_across_layers():
    """app_type 分层覆盖：config.yaml 平台默认 < conftest 层 < 用例标记层。"""
    defaults = {"windows": {"app_type": "FromConfig"}}
    conftest_hooks = {"app_type": "FromConftest"}
    user = SimpleNamespace(platform="windows")

    result_conftest = _resolve_final_hooks(user, "userA", defaults, [conftest_hooks], {})
    result_case = _resolve_final_hooks(
        user, "userA", defaults, [conftest_hooks], {"app_type": "FromCase"}
    )
    result_no_conftest = _resolve_final_hooks(user, "userA", defaults, [], {})

    assert result_conftest["app_type"] == "FromConftest"
    assert result_case["app_type"] == "FromCase"
    assert result_no_conftest["app_type"] == "FromConfig"


def test_conftest_platform_key_app_type_applies_to_platform_users():
    """conftest 层平台键中的 app_type 只作用于对应平台用户。"""
    defaults = {"windows": {"app_type": "FromConfig"}, "mac": {}}
    conftest_hooks = {"windows": {"app_type": "FromConftest"}}

    result_win = _resolve_final_hooks(
        SimpleNamespace(platform="windows"), "userA", defaults, [conftest_hooks], {}
    )
    result_mac = _resolve_final_hooks(
        SimpleNamespace(platform="mac"), "userA", defaults, [conftest_hooks], {}
    )

    assert result_win["app_type"] == "FromConftest"
    assert "app_type" not in result_mac


def test_validate_user_keys_allows_app_type_key():
    """app_type 是标量配置键而非用户键，校验时不应报未声明用户。"""
    HooksResolver.validate_user_keys(
        {"app_type": "FromCase", "userA": {"teardown": ["+leave"]}},
        known_user_keys=["userA"],
        known_platforms=["windows"],
    )


def test_split_case_hooks_returns_app_type_separately():
    """split_case_hooks 应单独返回 app_type，不混入用户键。"""
    global_hooks, platform_hooks, user_hooks, app_type = HooksResolver.split_case_hooks(
        {"app_type": "FromCase", "setup": ["+login"], "windows": {"app_type": "FromWindows"}},
        known_platforms=["windows"],
    )

    assert app_type == "FromCase"
    assert global_hooks == {"setup": ["+login"]}
    assert user_hooks == {}
    assert platform_hooks["windows"]["app_type"] == "FromWindows"


def test_get_conftest_hook_layers_collects_all_levels(tmp_path):
    """应收集所有层级目录 conftest 的 hooks，按从外到内排序。"""
    outer = tmp_path / "outer"
    inner = outer / "inner"
    inner.mkdir(parents=True)
    (outer / "conftest.py").write_text(
        "def get_hooks():\n"
        "    return {'setup': ['+from_outer']}\n",
        encoding="utf-8",
    )
    (inner / "conftest.py").write_text(
        "def get_hooks():\n"
        "    return {'setup': ['+from_inner']}\n",
        encoding="utf-8",
    )
    node = SimpleNamespace(fspath=str(inner / "test_x.py"))

    layers = _get_conftest_hook_layers(node)

    assert layers == [{"setup": ["+from_outer"]}, {"setup": ["+from_inner"]}]


def test_get_conftest_hook_layers_skips_non_dict_result(tmp_path):
    """get_hooks 返回非字典的层按空处理，不影响其它层。"""
    (tmp_path / "conftest.py").write_text(
        "def get_hooks():\n"
        "    return ['not', 'a', 'dict']\n",
        encoding="utf-8",
    )
    node = SimpleNamespace(fspath=str(tmp_path / "test_x.py"))

    assert _get_conftest_hook_layers(node) == []


def test_get_conftest_hook_layers_empty_when_not_defined(tmp_path):
    """目录 conftest 未定义 get_hooks 时返回空层列表。"""
    (tmp_path / "conftest.py").write_text(
        "def get_namespace():\n"
        "    return 'web_public'\n",
        encoding="utf-8",
    )
    node = SimpleNamespace(fspath=str(tmp_path / "test_x.py"))

    assert _get_conftest_hook_layers(node) == []


def test_multi_level_conftest_layers_merge_inner_overrides_outer():
    """多级 conftest 全部生效：不重复的都执行，重复的按 外层 < 内层 < 用例 覆盖。

    - setup：外层增量 +outer_hook 全部保留，内层无前缀覆盖字符串只覆盖
      到此前累积的 setup；用例层再增量追加。
    - teardown：内层 - 移除外层声明的 hook。
    """
    defaults = {
        "web": {"setup": ["start_app"], "teardown": ["stop_app", "report"]},
    }
    outer_layer = {"setup": ["+outer_hook"], "teardown": ["+outer_cleanup"]}
    inner_layer = {"teardown": ["-outer_cleanup"]}
    case_hooks = {"setup": ["+case_hook"]}
    user = SimpleNamespace(platform="web")

    result = _resolve_final_hooks(user, "userA", defaults, [outer_layer, inner_layer], case_hooks)

    # 不重复的全部执行：平台默认 + 外层 + 内层 + 用例层
    assert result["setup"] == ["start_app", "outer_hook", "case_hook"]
    # 内层 - 移除外层增量
    assert result["teardown"] == ["stop_app", "report"]


def test_multi_level_conftest_prefix_override_priority():
    """重复声明时优先级：用例层 > 内层 conftest > 外层 conftest > config.yaml。

    以无前缀字符串完全覆盖为手段验证：内层覆盖掉外层与平台默认的 setup，
    用例层再覆盖内层。
    """
    defaults = {
        "web": {"setup": ["start_app"], "teardown": ["stop_app"]},
    }
    outer_layer = {"setup": ["+outer_extra"]}
    inner_layer = {"setup": ["inner_setup"]}
    case_hooks = {"setup": ["case_setup"]}
    user = SimpleNamespace(platform="web")

    result = _resolve_final_hooks(user, "userA", defaults, [outer_layer, inner_layer], case_hooks)

    # 内层无前缀覆盖：只留 inner_setup；用例层无前缀覆盖：只留 case_setup
    assert result["setup"] == ["case_setup"]


def test_multi_level_conftest_teardown_order_with_marker_prepend():
    """多级 conftest teardown 按外→内顺序执行，用例层 teardown 增量仍最前。"""
    defaults = {"web": {"teardown": ["stop_app"]}}
    outer_layer = {"teardown": ["+outer_cleanup"]}
    inner_layer = {"teardown": ["+inner_cleanup"]}
    case_hooks = {"teardown": ["+leave"]}
    user = SimpleNamespace(platform="web")

    result = _resolve_final_hooks(user, "userA", defaults, [outer_layer, inner_layer], case_hooks)

    assert result["teardown"] == ["leave", "stop_app", "outer_cleanup", "inner_cleanup"]


# ── 优先级 teardown（+@ 插队）测试 ─────────────────────────────────────────


def test_priority_teardown_addition_routes_to_priority_list():
    """teardown 增量 "+@save_trace" 进入优先级列表，普通列表保持不变。"""
    defaults = {"web": {"teardown": ["stop_app"]}}
    case_hooks = {"teardown": ["+@save_trace"]}

    result = HooksResolver.resolve("web", defaults, case_hooks)

    assert result["teardown_priority"] == ["save_trace"]
    assert result["teardown"] == ["stop_app"]


def test_priority_teardown_dict_form_keeps_args():
    """"+@hook" 的字典写法应保留参数并去掉优先级标记。"""
    defaults = {"web": {"teardown": ["stop_app"]}}
    case_hooks = {"teardown": [{"+@upload_logs": ["bucket", "trace.zip"]}]}

    result = HooksResolver.resolve("web", defaults, case_hooks)

    assert result["teardown_priority"] == [{"upload_logs": ["bucket", "trace.zip"]}]
    assert result["teardown"] == ["stop_app"]


def test_priority_teardown_moves_existing_hook_from_normal_list():
    """普通列表已有的 hook 用 +@ 声明时为移动（插队）而非重复执行。"""
    defaults = {"web": {"teardown": ["stop_app"]}}
    case_hooks = {"teardown": ["+@stop_app"]}

    result = HooksResolver.resolve("web", defaults, case_hooks)

    assert result["teardown_priority"] == ["stop_app"]
    assert result["teardown"] == []


def test_priority_teardown_marker_layer_runs_before_conftest_layer():
    """conftest 层与用例层都声明优先级 hook 时，用例层在前（同 teardown 前插语义）。"""
    defaults = {"web": {"teardown": ["stop_app"]}}
    conftest_hooks = {"teardown": ["+@cleanup_env"]}
    case_hooks = {"teardown": ["+@save_trace"]}
    user = SimpleNamespace(platform="web")

    result = _resolve_final_hooks(user, "userA", defaults, [conftest_hooks], case_hooks)

    assert result["teardown_priority"] == ["save_trace", "cleanup_env"]
    assert result["teardown"] == ["stop_app"]


def test_minus_hook_also_removes_from_priority_list():
    """"-x" 同时从普通列表和优先级列表移除。"""
    defaults = {"web": {"teardown": ["stop_app"]}}
    conftest_hooks = {"teardown": ["+@cleanup_env"]}
    case_hooks = {"teardown": ["-cleanup_env"]}
    user = SimpleNamespace(platform="web")

    result = _resolve_final_hooks(user, "userA", defaults, [conftest_hooks], case_hooks)

    assert result["teardown_priority"] == []
    assert result["teardown"] == ["stop_app"]


def test_setup_at_marker_degrades_to_normal_addition():
    """setup 无插队语义，"+@warmup" 按普通 "+warmup" 处理。"""
    defaults = {"web": {"setup": ["start_app"], "teardown": ["stop_app"]}}
    case_hooks = {"setup": ["+@warmup"]}

    result = HooksResolver.resolve("web", defaults, case_hooks)

    assert result["setup"] == ["start_app", "warmup"]


def test_user_key_supports_priority_teardown():
    """用户键同样支持 +@ 优先级语法，且只作用于该用户。"""
    defaults = {"web": {"teardown": ["stop_app"]}}
    case_hooks = {"userA": {"teardown": ["+@save_trace"]}}

    result_a = HooksResolver.resolve("web", defaults, case_hooks, user_key="userA")
    result_b = HooksResolver.resolve("web", defaults, case_hooks, user_key="userB")

    assert result_a["teardown_priority"] == ["save_trace"]
    assert result_b["teardown_priority"] == []


def test_no_priority_syntax_keeps_empty_priority_list():
    """未使用 +@ 时优先级列表为空列表，普通行为不变。"""
    defaults = {"web": {"teardown": ["stop_app"]}}
    case_hooks = {"teardown": ["+leave"]}

    result = HooksResolver.resolve("web", defaults, case_hooks)

    assert result["teardown_priority"] == []
    # resolve 本身不前插（前插发生在 _resolve_final_hooks 的用例标记层）
    assert result["teardown"] == ["stop_app", "leave"]


def _make_phase_user(user_key, platform, used, method_names, calls, fail_on=None):
    """构造带 do_* 方法的假 User，记录调用顺序。"""

    class FakeUser:
        """测试用用户对象。"""

        def __init__(self):
            self.user_key = user_key
            self.platform = platform
            self._used = used

    for name in method_names:

        def make(n):
            def hook(self):
                calls.append(f"{user_key}:{n}")
                if fail_on and n == fail_on:
                    raise ValueError(f"{n} 失障")

            return hook

        setattr(FakeUser, f"do_{name}", make(name))
    return FakeUser()


def test_run_teardown_phase_priority_runs_before_api_normal(monkeypatch):
    """优先级 hook 先于所有普通 teardown（含 API 用户）执行。"""
    calls = []
    user_a = _make_phase_user("userA", "web", True, ["save_trace", "stop_app"], calls)
    user_api = _make_phase_user("userA_api", "api", True, ["cancel_all_meetings"], calls)
    users = {"userA": user_a, "userA_api": user_api}
    hooks_map = {
        "userA": {"teardown_priority": ["save_trace"], "teardown": ["stop_app"]},
        "userA_api": {"teardown": ["cancel_all_meetings"]},
    }

    monkeypatch.setattr("conftest.ReportLogger.get_current", lambda: _SilentLogger())

    priority_error = _run_teardown_phase(users, hooks_map, "teardown_priority")
    normal_error = _run_teardown_phase(users, hooks_map, "teardown")

    assert priority_error is None
    assert normal_error is None
    assert calls == ["userA:save_trace", "userA_api:cancel_all_meetings", "userA:stop_app"]


def test_run_teardown_phase_skips_unused_users(monkeypatch):
    """普通阶段跳过未使用过的用户；未使用用户的优先级 hook 同样跳过。"""
    calls = []
    user_a = _make_phase_user("userA", "web", True, ["stop_app"], calls)
    user_b = _make_phase_user("userB", "web", False, ["save_trace", "stop_app"], calls)
    users = {"userA": user_a, "userB": user_b}
    hooks_map = {
        "userA": {"teardown": ["stop_app"]},
        "userB": {"teardown_priority": ["save_trace"], "teardown": ["stop_app"]},
    }

    monkeypatch.setattr("conftest.ReportLogger.get_current", lambda: _SilentLogger())

    _run_teardown_phase(users, hooks_map, "teardown_priority")
    _run_teardown_phase(users, hooks_map, "teardown")

    assert calls == ["userA:stop_app"]


def test_run_teardown_phase_continues_after_hook_failure(monkeypatch):
    """单个用户 teardown 失障不阻断其它用户，并返回失障错误。"""
    calls = []
    user_a = _make_phase_user(
        "userA", "web", True, ["stop_app"], calls, fail_on="stop_app"
    )
    user_b = _make_phase_user("userB", "web", True, ["leave"], calls)
    users = {"userA": user_a, "userB": user_b}
    hooks_map = {
        "userA": {"teardown": ["stop_app"]},
        "userB": {"teardown": ["leave"]},
    }

    monkeypatch.setattr("conftest.ReportLogger.get_current", lambda: _SilentLogger())

    error = _run_teardown_phase(users, hooks_map, "teardown")

    assert isinstance(error, HookFailureError)
    assert calls == ["userA:stop_app", "userB:leave"]
