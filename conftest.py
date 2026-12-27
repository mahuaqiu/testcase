"""
全局 pytest 配置。

提供用户资源管理、hooks 执行、失败截图、报告生成等功能。
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest
import json

from common.config_loader import ConfigLoader
from common.runtime import get_config, get_exe_param, is_debug_mode, set_exe_param
from common.testagent_client import is_retryable_transport_error
from common.user_manager import UserManager
from common.user import User
from common.users_marker import parse_users_requirement, validate_companion_platforms
from common.hooks_resolver import HooksResolver
from common.keepalive import KeepAliveManager
from common.assert_correlation import assert_description, failing_assert, failing_user_key
from common.report_logger import ReportLogger
from common.report_generator import HTMLReportGenerator
from common.debug_report import generate_debug_report
from common.utils import load_image_as_base64


# ── Hook 异障类 ─────────────────────────────────────────

class HookFailureError(Exception):
    """Hook 执行失障异常。

    用于区分 hook 失障和普通测试失障，便于 fixture 中正确处理流程。
    """
    def __init__(self, hook_name: str, original_error: Exception, hook_type: str, user_key: str = ""):
        self.hook_name = hook_name
        self.original_error = original_error
        self.hook_type = hook_type  # "setup" 或 "teardown"
        self.user_key = user_key  # 失障用户键，多个用户并行失障时用于区分
        super().__init__(f"Hook [{hook_type}/{hook_name}] 执行失障: {original_error}")


# ── 全局状态 ─────────────────────────────────────────

_keepalive_managers: Dict[str, KeepAliveManager] = {}
_test_results: Dict[str, Dict[str, Any]] = {}  # 存储测试结果


# ── 命令行参数注册 ─────────────────────────────────────────

def pytest_addoption(parser):
    """注册自定义命令行参数。"""
    parser.addoption(
        "--exeParam",
        action="store",
        default="{}",
        help="执行参数，JSON 字符串格式，如 --exeParam='{\"key\": \"value\"}'"
    )


# ── 标记注册 ─────────────────────────────────────────

def pytest_configure(config):
    """注册自定义标记，解析命令行参数。"""
    # 注册自定义标记
    config.addinivalue_line(
        "markers", "users: 用户资源需求标记，如 @pytest.mark.users({'userA': 'web'})"
    )
    config.addinivalue_line(
        "markers",
        "hooks: 用例级 hooks，支持全局/平台/用户。"
        "如 @pytest.mark.hooks(setup=['+login'], userA={'teardown': ['+leave']})；"
        "teardown 增量支持 '+@hook' 优先级写法，先于所有普通 teardown 执行。",
    )
    config.addinivalue_line(
        "markers", "namespace: namespace 标记，如 @pytest.mark.namespace('web_public')"
    )

    # 解析 exeParam 参数
    exe_param_str = config.getoption("--exeParam", default="{}")
    try:
        exe_param = json.loads(exe_param_str) if exe_param_str else {}
    except json.JSONDecodeError as e:
        print(f"[警告] exeParam 参数解析失败，将使用空字典: {e}")
        exe_param = {}

    set_exe_param(exe_param)

    # exeParam 参数更新全局配置；namespace/env_auth 支持顶层短写。
    if exe_param:
        cfg = get_config()  # 先加载配置
        _apply_exe_param_overrides(cfg, exe_param)


# ── 用户资源 Fixture ─────────────────────────────────

@pytest.fixture(scope="function")
def users(request) -> Dict[str, User]:
    """用户资源 fixture。

    自动申请用户资源、执行 hooks、启动保活、生成报告。

    Returns:
        用户资源字典，key 为 userA/userB，value 为 User 实例。
    """
    marker = request.node.get_closest_marker("users")
    if not marker:
        return {}

    users_requirement = marker.args[0] if marker.args else marker.kwargs
    if not users_requirement:
        return {}

    # 解析伴生平台声明（如 "web+windows"），申请体只保留主平台
    try:
        platform_requests, companions = parse_users_requirement(users_requirement)
        validate_companion_platforms(companions)
    except ValueError as e:
        pytest.fail(f"users 标记解析失败: {e}")

    # 重置日志收集器
    ReportLogger.reset()
    logger = ReportLogger.get_current()

    config = get_config()
    raw_resources: Dict[str, Any] = {}
    user_instances: Dict[str, User] = {}

    # 获取 namespace（优先级：用例标记 > 目录 conftest > 全局配置）
    namespace = _get_namespace(request.node, config)

    # 获取当前测试方法名作为 testcase_id
    testcase_id = request.node.name

    with UserManager(config, namespace=namespace) as manager:
        resources = manager.apply(platform_requests, testcase_id=testcase_id)
        raw_resources = manager.get_raw_resources()

        # 记录申请到的机器资源信息
        logger.log_step("申请用户资源", json.dumps(raw_resources, indent=2, ensure_ascii=False))

        # 创建 User 实例
        for user_key, resource in resources.items():
            user = User(
                user_key=user_key,
                platform=resource.platform,
                ip=resource.ip,
                port=resource.port,
                device_id=resource.device_id,  # iOS/Android 设备 ID
                account=resource.account,
                password=resource.password,
                name=resource.name,
                **resource.extra
            )
            user_instances[user_key] = user

            # 支持 _api 后缀：创建同一账号的 API 实例
            api_user_key = f"{user_key}_api"
            api_user = User(
                user_key=api_user_key,
                platform="api",
                ip=resource.ip,
                port=resource.port,
                device_id=resource.device_id,  # API 用户也保留设备信息
                account=resource.account,
                password=resource.password,
                name=resource.name,
                _ui_user_key=user_key,  # 关联 UI User
                **resource.extra
            )
            user_instances[api_user_key] = api_user

        # 创建伴生平台 User：复用主用户资源（同机器同 worker 同账号），
        # 不额外申请机器、不生成 _api 用户
        for main_user_key, companion_platform in companions.items():
            resource = resources[main_user_key]
            companion_id = f"{main_user_key}_{companion_platform}"
            companion = User(
                user_key=companion_id,
                platform=companion_platform,
                ip=resource.ip,
                port=resource.port,
                device_id=resource.device_id,
                account=resource.account,
                password=resource.password,
                name=resource.name,
                **resource.extra
            )
            companion._is_companion = True
            user_instances[companion_id] = companion

        # 设置 API User 的 user_instances 引用
        for user_key, user in user_instances.items():
            if user_key.endswith("_api"):
                user._user_instances_ref = user_instances

        # 启动保活（远程模式）——只对平台实际返回的机器；
        # 伴生用户未申请机器，天然不在 raw_resources 中
        rm_config = config.get("resource_manager", {})
        base_url = rm_config.get("base_url", "")
        if base_url:
            for user_key, resource_data in _build_keepalive_resources(user_instances, raw_resources).items():
                keepalive = KeepAliveManager(base_url, rm_config.get("timeout", 30))
                keepalive.start({user_key: resource_data})
                _keepalive_managers[user_key] = keepalive

        # 执行 setup hooks
        hooks_config = config.get("hooks", {})
        case_hooks = _get_case_hooks(request.node)
        conftest_hook_layers = _get_conftest_hook_layers(request.node)
        if conftest_hook_layers:
            logger.log_step("加载目录 conftest hooks", json.dumps(conftest_hook_layers, ensure_ascii=False))

        # 校验用户键合法性（引用未声明用户时直接 fail，各层 hooks 都校验）
        try:
            for hooks_src in (*conftest_hook_layers, case_hooks):
                HooksResolver.validate_user_keys(
                    hooks_src,
                    user_instances.keys(),
                    list(hooks_config.keys()),
                )
        except ValueError as e:
            pytest.fail(str(e))

        # 逐用户解析最终 hooks；解析出的 app_type 挂到 User 属性，
        # 用例与 AW（含 hook 方法）均通过 user.app_type 读取
        final_hooks_map: Dict[str, Dict[str, Any]] = {}
        for user_key, user in user_instances.items():
            final_hooks = _resolve_final_hooks(user, user_key, hooks_config, conftest_hook_layers, case_hooks)
            final_hooks_map[user_key] = final_hooks
            user.app_type = final_hooks.get("app_type")

        # 伴生用户 setup hooks 懒执行：首次取 AW 方法时才触发，
        # 用例未涉及伴生端则全程不执行
        setup_targets: List[Tuple[str, User]] = []
        for user_key, user in user_instances.items():
            if user._is_companion:
                setup_hooks = final_hooks_map[user_key].get("setup", [])
                if setup_hooks:
                    user.set_deferred_setup(
                        lambda u=user, hooks=setup_hooks, uid=user_key:
                            _execute_deferred_setup(u, hooks, uid)
                    )
                continue
            setup_targets.append((user_key, user))

        # 执行 setup hooks：API 用户先逐个执行（数据准备），其它用户随后并行执行；
        # 并行启动后各用户的 setup 都会跑完，全部结束后统一判定失障
        setup_errors = _run_hooks_by_user(
            setup_targets, final_hooks_map, "setup", "setup", stop_on_api_failure=True
        )

        if setup_errors:
            setup_error_text = _format_hook_failures(setup_errors)
            # 判断是否是连接类错误（连不上 worker）
            # 全部是连接错误时没必要执行 teardown，只会再等超时；
            # 只要有用户不是连接错误，仍执行 teardown 清理资源
            is_connection_error = all(
                bool(e.original_error) and is_retryable_transport_error(e.original_error)
                for e in setup_errors
            )

            if not is_connection_error:
                # 非连接错误时，执行 teardown 清理资源；
                # 优先级（+@）hook 最先，之后每个阶段内 API 用户先执行、其它用户并行
                _run_teardown_phase(
                    user_instances, final_hooks_map, "teardown_priority", only_used=False
                )
                _run_teardown_phase(
                    user_instances, final_hooks_map, "teardown", only_used=False
                )

            # 停止保活
            for user_key, keepalive in _keepalive_managers.items():
                keepalive.stop()
            _keepalive_managers.clear()

            _generate_report(request, logger, user_instances, force_failed=True, error_msg=setup_error_text)

            # 标记用例失障
            pytest.fail(f"Setup hook 失障: {setup_error_text}")

        yield user_instances

        # 执行 teardown hooks - 只对实际使用过的用户
        # teardown 顺序：优先级（+@）hook 最先，之后每个阶段内 API 用户先逐个执行
        # （数据清理），其它用户并行执行；所有失障用户汇总上报
        teardown_errors = (
            _run_teardown_phase(user_instances, final_hooks_map, "teardown_priority")
            + _run_teardown_phase(user_instances, final_hooks_map, "teardown")
        )
        teardown_failed = bool(teardown_errors)

        # 停止保活
        for user_key, keepalive in _keepalive_managers.items():
            keepalive.stop()
        _keepalive_managers.clear()

        if teardown_failed:
            teardown_error_text = _format_hook_failures(teardown_errors)
            _generate_report(request, logger, user_instances, force_failed=True, error_msg=teardown_error_text)
            pytest.fail(f"Teardown hook 失障: {teardown_error_text}")
        else:
            _generate_report(request, logger, user_instances)


# ── 报告生成 Hook ─────────────────────────────────

@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """测试结束后记录结果，用于后续报告生成。"""
    outcome = yield
    report = outcome.get_result()

    if report.when == "call":
        logger = ReportLogger.get_current()

        # 保存测试结果供 fixture teardown 使用
        _test_results[item.nodeid] = {
            "passed": report.passed,
            "failed": report.failed,
            "error_msg": str(report.longrepr) if report.failed else "",
            "error_user_key": "",
            "suppress_error_box": False,
        }

        # 失败时截图
        if report.failed and "users" in item.funcargs:
            users = item.funcargs["users"]

            # 获取已记录截图的用户（避免重复截图）
            users_with_screenshot = set()
            for log_entry in logger.get_logs():
                if log_entry.get("type") == "aw_call" and not log_entry.get("success"):
                    # 检查 result 中的 error_screenshot
                    result = log_entry.get("result", {})
                    error_screenshot = result.get("error_screenshot", "")
                    if error_screenshot and len(error_screenshot) > 100:
                        args = log_entry.get("args", {})
                        user_key = args.get("user_key", "")
                        if user_key:
                            users_with_screenshot.add(user_key)

            # 只对没有截图的用户补充截图
            for user_key, user in users.items():
                if user_key.endswith("_api"):
                    continue
                # 伴生用户与主用户同一台机器，主用户截图已覆盖同一桌面
                if getattr(user, "_is_companion", False):
                    continue
                if user_key in users_with_screenshot:
                    continue  # 已有失败截图，跳过

                try:
                    # Web 平台需要 system 级别截图
                    screenshot_kwargs = {}
                    if user.platform == "web":
                        screenshot_kwargs["level"] = "system"
                    base64_data = user.screenshot(**screenshot_kwargs)
                    if base64_data:
                        logger.log_screenshot(user_key, base64_data)
                except Exception:
                    pass

        if report.failed:
            raised = call.excinfo.value if call.excinfo else None
            _test_results[item.nodeid].update(
                _record_test_failure(logger, str(report.longrepr), raised)
            )


# ── 辅助函数 ─────────────────────────────────────────

def _attach_target_image(log: Dict[str, Any]) -> None:
    """给被标记的 image_* 原子操作补上模板图片，报告里与屏幕截图并排展示。"""
    image_path = (log.get("args") or {}).get("image_path")
    if not image_path or log.get("target_image"):
        return
    log["target_image_path"] = image_path
    log["target_image"] = load_image_as_base64(image_path) or ""


def _correlate_assert(logger: ReportLogger, raised: BaseException, user_key: str = "") -> str:
    """把 assert 失败关联到它求值的 AW 调用，并在报告中把这些调用标记为失败。

    `assert userA.image_exist("x.png")`、AW 方法内部的 `assert self.ocr_exist(...)` 这类断言
    失败时，被断言的 AW 调用本身返回 success，报告里只有绿色记录，看不出失败的相似度 /
    OCR 识别结果。这里定位失败的 assert 语句，把它（及其依赖的赋值语句）行范围内发起的
    AW 调用标记为失败，报告据此按失败样式展开诊断信息。

    Args:
        logger: 当前用例的报告日志收集器。
        raised: 抛出的 AssertionError。
        user_key: 并行执行时失败调用所属的用户键；其它场景按 assert 所在的 AW 实例推断。

    Returns:
        被标记调用所属的用户键；未关联到或涉及多个用户时返回空串。
    """
    site = failing_assert(raised)
    if site is None:
        return ""
    marked = logger.mark_calls_failed(
        site.filename,
        site.line_ranges,
        error=assert_description(raised, site.source),
        user_key=user_key or failing_user_key(raised),
        falsy_ranges=site.falsy_ranges,
    )
    for log in marked:
        _attach_target_image(log)
    user_keys = {(log.get("args") or {}).get("user_key", "") for log in marked}
    return user_keys.pop() if len(user_keys) == 1 else ""


def _record_test_failure(
    logger: ReportLogger,
    error_text: str,
    raised: Optional[BaseException] = None,
) -> Dict[str, Any]:
    """记录测试调用阶段的失败，并尽量关联到实际报错用户。

    并行异常按 action 分别记录，避免把包含全部用户错误的 traceback
    随机归到最后完成的用户；块内业务方法的 assert 失败同样关联到具体原子操作。
    测试方法中的直接 assert 等无 AW 归属错误作为全局错误记录，用户过滤时仍然可见；
    若能按源码行关联到具体 AW 调用，则沿用该调用的用户归属，并在报告中标记为失败。

    Args:
        logger: 当前用例的报告日志收集器。
        error_text: pytest 生成的完整错误文本。
        raised: 测试调用阶段抛出的原始异常。

    Returns:
        错误框展示范围，包括用户归属和是否抑制聚合错误框。
    """
    parallel_errors = getattr(raised, "errors", None)
    if parallel_errors:
        for error in parallel_errors:
            action = getattr(error, "action", None)
            user_key = getattr(action, "user_key", "") if action else ""
            original_error = getattr(error, "original_error", None)
            if isinstance(original_error, AssertionError):
                _correlate_assert(logger, original_error, user_key=user_key)
            logger.log_error(str(error), user_key=user_key or None)
        return {"error_user_key": "", "suppress_error_box": True}

    # 只有当前异常确实从 AW 包装器抛出时，才沿用失败 AW 的用户归属。
    # 避免测试先捕获 AW 异常、随后直接 assert 时误绑到历史失败用户。
    traceback = raised.__traceback__ if raised else None
    originates_from_aw = False
    while traceback:
        frame = traceback.tb_frame
        if (
            frame.f_globals.get("__name__") == "aw.base_aw"
            and frame.f_code.co_name == "wrapper"
        ):
            originates_from_aw = True
            break
        traceback = traceback.tb_next

    last_failed = logger.get_last_failed_aw() if originates_from_aw else None
    error_user_key = (
        last_failed.get("args", {}).get("user_key", "") if last_failed else ""
    )
    if isinstance(raised, AssertionError):
        # 用例里直接 assert 原子方法 / 业务方法返回值，或 AW 方法内部 assert：
        # 把失败关联到具体 AW 调用，报告展开其诊断信息
        marked_user = _correlate_assert(logger, raised)
        if marked_user:
            error_user_key = marked_user
    logger.log_error(error_text, user_key=error_user_key or None)
    return {
        "error_user_key": error_user_key,
        "suppress_error_box": False,
    }


def _get_case_hooks(node) -> Dict[str, Any]:
    """获取用例级别的 hooks 标记。"""
    marker = node.get_closest_marker("hooks")
    if not marker:
        return {}
    return marker.args[0] if marker.args else marker.kwargs


def _load_dir_conftest_modules(node, attr_name: str) -> list:
    """收集用例目录到工程根之间所有定义了指定属性的目录级 conftest 模块。

    从用例文件所在目录逐级向上（排除工程根 conftest），通过 importlib
    加载。某个 conftest 加载失败时跳过继续向上，与 pytest 自身的
    conftest 加载互不影响。

    Args:
        node: pytest node 对象。
        attr_name: 需要的属性名，如 "get_namespace" / "get_hooks"。

    Returns:
        定义了该属性的模块列表，按从近到远排序。
    """
    import importlib.util

    modules = []
    test_file_path = Path(node.fspath) if hasattr(node, "fspath") else Path(node.path)
    for parent in test_file_path.parents:
        conftest_path = parent / "conftest.py"
        if conftest_path.exists() and conftest_path != Path(__file__):
            try:
                spec = importlib.util.spec_from_file_location(
                    "dir_conftest", conftest_path
                )
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                if hasattr(module, attr_name):
                    modules.append(module)
            except Exception:
                # 目录 conftest 加载失败，继续向上查找
                continue
    return modules


def _get_namespace_dir_conftest(node):
    """获取最近一个定义了 get_namespace 的目录 conftest 模块。"""
    modules = _load_dir_conftest_modules(node, "get_namespace")
    return modules[0] if modules else None


def _get_conftest_hook_layers(node) -> list:
    """收集目录级 conftest 定义的 hooks 层（多级全部生效）。

    目录 conftest.py 中定义 `get_hooks()`，返回与 @pytest.mark.hooks
    同构的字典（setup/teardown/平台键/用户键）。

    Returns:
        hooks 层列表，按从外到内（远→近）排序，内层优先级更高；
        无目录 conftest 或均未定义 get_hooks 时为 []。
    """
    modules = _load_dir_conftest_modules(node, "get_hooks")
    layers = []
    for module in reversed(modules):
        try:
            hooks = module.get_hooks()
        except Exception:
            continue
        if isinstance(hooks, dict):
            layers.append(hooks)
    return layers


def _resolve_final_hooks(
    user: User,
    user_key: str,
    hooks_config: Dict[str, Any],
    conftest_hook_layers: list,
    case_hooks: Dict[str, Any],
) -> Dict[str, Any]:
    """逐层合并出用户最终 hooks。

    合并顺序（优先级从低到高，重复项按此顺序覆盖，不重复的全部执行）：

    config.yaml 平台默认 → 最外层 conftest → … → 最内层 conftest
    → 用例标记（全局 → 平台键 → 用户键）。

    conftest 各层之间按正常顺序合并（teardown 外层先执行）；用例标记层
    的 teardown 增量前插，保证用例里写的 teardown 优先执行。teardown
    增量项写 "+@hook" 时进入 teardown_priority 列表，由 fixture 在所有
    普通 teardown（含 API 用户）之前执行。

    Args:
        user: User 实例。
        user_key: 用户键。
        hooks_config: config.yaml 的 hooks 段。
        conftest_hook_layers: 目录 conftest hooks 层列表（远→近）。
        case_hooks: 用例 @pytest.mark.hooks 标记。

    Returns:
        最终的 hooks 字典: {"setup": [...], "teardown": [...],
        "teardown_priority": [...], "app_type": ...}
    """
    known_platforms = list(hooks_config.keys())
    base = HooksResolver.resolve(user.platform, hooks_config)
    for layer in conftest_hook_layers:
        base = HooksResolver.apply_case(
            base, layer, known_platforms, platform=user.platform, user_key=user_key
        )
    return HooksResolver.apply_case(
        base, case_hooks, known_platforms,
        platform=user.platform, user_key=user_key, teardown_prepend=True,
    )


def _apply_exe_param_overrides(config: Dict[str, Any], exe_param: Dict[str, Any]) -> None:
    """将 exeParam 覆盖到全局配置。

    ``namespace`` 和 ``env_auth`` 是资源管理配置的常用短参数，支持直接以
    顶层字段传入；同时支持 ``resource_manager`` 嵌套写法。其它字段保持
    原有顶层覆盖行为，嵌套字典使用深度合并，避免覆盖同级默认配置。
    """
    resource_manager = config.setdefault("resource_manager", {})
    for key in ("namespace", "env_auth"):
        if key in exe_param:
            resource_manager[key] = exe_param[key]

    nested_resource_manager = exe_param.get("resource_manager")
    if isinstance(nested_resource_manager, dict):
        ConfigLoader()._deep_merge(resource_manager, nested_resource_manager)

    for key, value in exe_param.items():
        if key not in {"namespace", "env_auth", "resource_manager"}:
            config[key] = value


def _get_namespace(node, config) -> str:
    """获取 namespace，优先级：用例标记 > 目录 conftest > 全局配置。

    Args:
        node: pytest node 对象。
        config: 全局配置字典。

    Returns:
        namespace 字符串。
    """
    # 1. 用例级标记
    marker = node.get_closest_marker("namespace")
    if marker:
        return marker.args[0] if marker.args else marker.kwargs.get("value")

    # 2. 目录级 conftest（向上查找最近定义 get_namespace 的 conftest）
    module = _get_namespace_dir_conftest(node)
    if module is not None:
        return module.get_namespace()

    # 3. 全局配置
    return config.get("resource_manager", {}).get("namespace", "default")


def _build_report_user_details(user_instances: Dict[str, User]) -> Dict[str, Dict[str, Any]]:
    """构建报告用户明细，过滤未使用的 api 用户与伴生用户。

    Args:
        user_instances: 用户键到 User 实例的映射。

    Returns:
        报告 user_details 字典。
    """
    report_user_details = {}
    for user_key, user in user_instances.items():
        is_api = user.platform == "api"
        is_companion = getattr(user, "_is_companion", False)
        if (is_api or is_companion) and not user._used:
            continue
        report_user_details[user_key] = {
            "name": user.name,
            "ip": user.ip,
            "account": user.account,
            "device_sn": user.device_id,
            "platform": user.platform,
            # API 用户只用于 HTTP 数据操作，不展示关联 UI 用户的设备类型。
            "display_platform": "" if is_api else user.platform,
            "is_api": is_api,
        }
    return report_user_details


def _build_keepalive_resources(
    user_instances: Dict[str, User], raw_resources: Dict[str, Any]
) -> Dict[str, Any]:
    """构建 keepalive 资源映射，只保留平台实际返回的机器。

    伴生用户未申请机器、api 用户不在申请响应中，天然被排除。

    Args:
        user_instances: 用户键到 User 实例的映射。
        raw_resources: 平台申请响应的原始资源字典。

    Returns:
        {user_key: 原始机器资源} 字典。
    """
    return {
        user_key: raw_resources[user_key]
        for user_key in user_instances
        if user_key in raw_resources
    }


def _execute_deferred_setup(user: User, hooks: list, user_key: str) -> None:
    """伴生用户 setup hooks 懒执行入口（User 首次取 AW 方法时触发）。

    执行失败记录到报告日志（跟随伴生用户显示）后原样抛出，
    由用例调用点失败终结本用例。

    Args:
        user: 伴生 User 实例。
        hooks: 解析后的 setup hooks 列表。
        user_key: 伴生用户键，用于日志归属。
    """
    logger = ReportLogger.get_current()
    try:
        _execute_hooks(user, hooks, hook_type="setup", user_key=user_key)
    except HookFailureError as e:
        logger.log_error(f"伴生用户 setup hook 失败: {e}", user_key=user_key)
        raise


def _generate_report(
    request,
    logger: ReportLogger,
    user_instances: Dict[str, User],
    force_failed: bool = False,
    error_msg: str = ""
) -> None:
    """生成测试报告。

    在 fixture teardown 阶段调用，确保 teardown hooks 日志被记录。

    Args:
        request: pytest request 对象。
        logger: 日志收集器。
        user_instances: 用户资源字典。
        force_failed: 强制标记为失障（用于 hook 失障）。
        error_msg: 错误信息（用于 hook 失障）。
    """
    # 获取测试结果
    result = _test_results.get(
        request.node.nodeid,
        {
            "passed": True,
            "failed": False,
            "error_msg": "",
            "error_user_key": "",
            "suppress_error_box": False,
        },
    )

    # hook 失障时，保留原始测试错误，追加 hook 错误
    if force_failed:
        original_error = result.get("error_msg", "")
        if original_error:
            # 有原始测试错误，追加 hook 错误
            result = {
                **result,
                "passed": False,
                "failed": True,
                "error_msg": original_error + "\n\n--- Hook 错误 ---\n" + error_msg,
            }
        else:
            # 无原始错误（如 setup 失障），直接显示 hook 错误
            result = {
                "passed": False,
                "failed": True,
                "error_msg": error_msg,
                "error_user_key": "",
                "suppress_error_box": False,
            }

    # 生成报告（始终在项目根目录下）
    timestamp = datetime.now().strftime("%Y_%m_%d_%H_%M_%S")
    project_root = Path(__file__).parent  # conftest.py 所在目录即项目根目录
    report_dir = project_root / "report" / timestamp
    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / f"{request.node.name}.html"

    # 将申请到的用户设备类型传给报告，避免仅依赖 AW 日志推断用户平台。
    # API 用户仅在实际使用过时才写入报告，避免出现“未调用的 userB_api”。
    report_user_details = _build_report_user_details(user_instances)
    case_title = request.instance.__doc__ or "" if hasattr(request, "instance") and request.instance else ""
    report_status = "passed" if result["passed"] else "failed"

    HTMLReportGenerator.generate(
        report_path=report_path,
        case_name=request.node.name,
        case_title=case_title,
        logs=logger.get_logs(),
        duration_ms=logger.get_duration(),
        status=report_status,
        error_msg=result["error_msg"],
        is_api_failure=logger.is_api_failure(),
        user_details=report_user_details,
        error_user_key=result.get("error_user_key", ""),
        suppress_error_box=result.get("suppress_error_box", False),
    )

    # debug 模式：额外生成分步截图报告。它只是调试辅助，失败只提示，不影响正常报告
    if is_debug_mode():
        try:
            debug_path = generate_debug_report(
                report_dir=report_dir,
                case_name=request.node.name,
                case_title=case_title,
                logs=logger.get_logs(),
                duration_ms=logger.get_duration(),
                status=report_status,
                error_msg=result["error_msg"],
                user_details=report_user_details,
            )
            print(f"\n[debug] 分步截图报告: {debug_path}")
        except Exception as e:
            print(f"\n[警告] debug 报告生成失败: {e}")

    # 清理测试结果
    _test_results.pop(request.node.nodeid, None)


def _run_teardown_phase(
    user_instances: Dict[str, User],
    final_hooks_map: Dict[str, Dict[str, Any]],
    hooks_key: str,
    only_used: bool = True,
) -> List[HookFailureError]:
    """执行一个 teardown 阶段（teardown_priority 或 teardown）。

    优先级阶段（"+@hook" 解析结果）先于普通阶段调用，使优先级 hook
    插队到包括 API 用户在内的所有普通 teardown 之前。阶段内 API 用户先
    逐个执行，其它用户并行执行；单个用户 hook 失障不阻断其它用户。

    API 用户通常负责数据清理（如 cancel_all_meetings），需先于 UI 用户的
    stop_app 执行，避免先关闭应用再做数据清理的不合理顺序。

    Args:
        user_instances: 用户资源字典。
        final_hooks_map: 用户键到最终 hooks 的映射。
        hooks_key: "teardown_priority" 或 "teardown"。
        only_used: True 时跳过未被使用过的用户（setup 失障清理路径不过滤）。

    Returns:
        全部 HookFailureError，按用户声明顺序；全部成功时为空列表。
    """
    targets: List[Tuple[str, User]] = []
    for user_key, user in user_instances.items():
        # only_used：普通路径只执行使用过的用户；伴生用户额外收紧：
        # 未使用的伴生端全程不动作（含 setup 失障清理路径）
        if not user._used and (only_used or user._is_companion):
            continue
        targets.append((user_key, user))
    return _run_hooks_by_user(targets, final_hooks_map, hooks_key, "teardown", stop_on_api_failure=False)


def _run_hooks_by_user(
    targets: List[Tuple[str, User]],
    final_hooks_map: Dict[str, Dict[str, Any]],
    hooks_key: str,
    hook_type: str,
    *,
    stop_on_api_failure: bool,
) -> List[HookFailureError]:
    """执行一批用户的同名 hooks：API 用户先逐个执行，其它用户随后并行执行。

    并行只发生在用户之间：每个用户一个线程，线程内该用户的 hooks 按声明
    顺序逐个执行，与串行时一致。

    API 用户在当前线程按顺序执行。stop_on_api_failure=True（setup）时任一
    API 用户失障即返回，不再启动后面的 hooks；False（teardown）时单个用户
    失障不阻断其它用户。其它用户一旦并行启动都会执行完毕，结束后汇总全部
    失障错误再统一判定。

    Args:
        targets: 待执行的 (user_key, user) 列表。
        final_hooks_map: 用户键到最终 hooks 的映射。
        hooks_key: "setup" / "teardown_priority" / "teardown"。
        hook_type: hook 类型（"setup" 或 "teardown"），用于异常信息。
        stop_on_api_failure: API 用户失障时是否立即返回。

    Returns:
        全部 HookFailureError，按用户声明顺序；全部成功时为空列表。
    """
    api_targets: List[Tuple[str, User]] = []
    other_targets: List[Tuple[str, User]] = []
    for user_key, user in targets:
        if not final_hooks_map.get(user_key, {}).get(hooks_key, []):
            continue
        if user.platform == "api":
            api_targets.append((user_key, user))
        else:
            other_targets.append((user_key, user))

    errors: List[HookFailureError] = []
    for user_key, user in api_targets:
        error = _run_user_hooks(user_key, user, final_hooks_map, hooks_key, hook_type)
        if error is not None:
            errors.append(error)
            if stop_on_api_failure:
                return errors
    errors.extend(_run_hooks_parallel(other_targets, final_hooks_map, hooks_key, hook_type))
    return errors


def _run_hooks_parallel(
    targets: List[Tuple[str, User]],
    final_hooks_map: Dict[str, Dict[str, Any]],
    hooks_key: str,
    hook_type: str,
) -> List[HookFailureError]:
    """多个用户的 hooks 并行执行，每个用户一个线程。

    单个用户失障不影响其它用户；所有用户结束后返回全部失障错误
    （按用户声明顺序）。只有一个用户时直接在当前线程执行。
    """
    if not targets:
        return []
    if len(targets) == 1:
        user_key, user = targets[0]
        error = _run_user_hooks(user_key, user, final_hooks_map, hooks_key, hook_type)
        return [error] if error is not None else []

    # 并行线程没有主线程的日志收集器，显式绑定到各线程让 AW 日志写进同一份报告
    logger = ReportLogger.get_current()
    errors: Dict[str, HookFailureError] = {}
    with ThreadPoolExecutor(max_workers=len(targets), thread_name_prefix="hooks-parallel") as executor:
        futures = [
            (
                user_key,
                executor.submit(
                    _run_user_hooks, user_key, user, final_hooks_map, hooks_key, hook_type, logger
                ),
            )
            for user_key, user in targets
        ]
        for user_key, future in futures:
            error = future.result()
            if error is not None:
                errors[user_key] = error
    return [errors[user_key] for user_key, _ in targets if user_key in errors]


def _run_user_hooks(
    user_key: str,
    user: User,
    final_hooks_map: Dict[str, Dict[str, Any]],
    hooks_key: str,
    hook_type: str,
    logger: Optional[ReportLogger] = None,
) -> Optional[HookFailureError]:
    """在当前线程按顺序执行单个用户的 hooks，失障时返回错误而不抛出。"""
    if logger is not None:
        ReportLogger.set_current(logger)
    hooks = final_hooks_map.get(user_key, {}).get(hooks_key, [])
    try:
        _execute_hooks(user, hooks, hook_type=hook_type, user_key=user_key)
    except HookFailureError as e:
        return e
    return None


def _format_hook_failures(errors: List[HookFailureError]) -> str:
    """把 hooks 失障错误拼成用例失败信息：单个保持原文，多个逐条编号并标出用户。"""
    if len(errors) <= 1:
        return "\n".join(str(error) for error in errors)
    return "\n".join(
        f"({index + 1}/{len(errors)}) 用户 {error.user_key}: {error}"
        for index, error in enumerate(errors)
    )


def _execute_hooks(
    user: User,
    hooks: list,
    hook_type: str = "setup",
    user_key: Optional[str] = None,
) -> None:
    """执行 hooks 方法。

    支持两种格式：
    - 字符串: "start_app" - 使用默认参数
    - 字典: {"start_app": "edge"} - 传入单个参数
    - 字典: {"create_meeting": ["a", "b"]} - 列表按位置参数展开（多参数）

    hook 方法需要 app_type 时直接读取 self.user.app_type（框架已把
    各层解析出的 app_type 挂到 User 属性上）。

    Args:
        user: User 实例。
        hooks: hooks 列表。
        hook_type: hook 类型 ("setup" 或 "teardown")，用于异常信息。
        user_key: 用户键，用于错误日志跟随用户显示。

    Raises:
        HookFailureError: hook 执行失障时抛出。
    """
    logger = ReportLogger.get_current()
    for hook_item in hooks:
        # 解析 hook 名称和参数
        if isinstance(hook_item, dict):
            hook_name, hook_arg = next(iter(hook_item.items()))
        else:
            hook_name = hook_item
            hook_arg = None

        method_name = f"do_{hook_name}"
        if hasattr(user, method_name):
            logger.log_step(f"执行 hook: {hook_name}" + (f"({hook_arg})" if hook_arg else ""))
            method = getattr(user, method_name)

            # 执行 hook，最多重试 1 次（连接关闭时）
            max_retries = 1
            last_error = None

            for attempt in range(max_retries + 1):
                try:
                    _invoke_hook(method, hook_arg)
                    break  # 成功则跳出循环
                except Exception as e:
                    import errno
                    error_msg = str(e)
                    last_error = e

                    # Broken pipe - 不影响功能，不重试
                    if isinstance(e, OSError) and e.errno == errno.EPIPE:
                        break

                    # 传输层连接异常最多重试一次，业务错误不自动重放。
                    is_connection_closed = is_retryable_transport_error(e)

                    if is_connection_closed and attempt < max_retries:
                        # 重试一次，打印日志便于排查
                        logger.log_error(f"Hook [{hook_name}] 连接关闭，正在重试 (attempt {attempt + 1}/{max_retries}): {e}", user_key=user_key)
                        continue

                    # 重试失败或其他错误
                    if is_connection_closed:
                        # 重试后仍失败，记录但不算失障（worker 可能已关闭）
                        logger.log_error(f"Hook [{hook_name}] 连接重试失败: {e}", user_key=user_key)
                        break
                    else:
                        logger.log_error(f"Hook 执行失障 [{hook_name}]: {e}", user_key=user_key)
                        raise HookFailureError(hook_name, e, hook_type, user_key or "")


def _invoke_hook(method, hook_arg) -> None:
    """调用 hook 方法。

    hook_arg 支持三种形式：
    - None: 无参调用
    - list/tuple: 按位置参数展开（多参数函数）；绑定失败直接抛错，不降级
    - 其它单值: 单个位置参数；绑定失败时降级为无参调用（兼容
      {"hook": True} 布尔标记写法）

    hook 方法需要 app_type 时直接读取 self.user.app_type，框架不再
    按方法签名注入 app_type 参数。
    """
    if hook_arg is None:
        method()
        return

    if isinstance(hook_arg, (list, tuple)):
        method(*hook_arg)
        return

    # 字典格式通常表示一个位置参数；若目标 hook 本身是无参方法，
    # 允许使用 {"hook_name": True} 表示启用该 hook。
    import inspect

    try:
        inspect.signature(method).bind(hook_arg)
    except (TypeError, ValueError):
        method()
    else:
        method(hook_arg)
