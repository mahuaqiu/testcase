"""报告日志收集器。"""

import sys
import threading
from datetime import datetime
from typing import Dict, List, Any, Optional


class ReportLogger:
    """报告日志收集器。

    收集用例执行过程中的所有日志，用于生成 HTML 报告。
    每个用例一个实例，通过线程本地存储保证多线程安全。
    """

    _local = threading.local()

    # 需要显示的参数名（有意义的关键参数）
    _DISPLAY_ARGS = {
        "text", "label", "content", "image_path", "key", "url",
        "app_id", "x", "y", "from_x", "from_y", "to_x", "to_y",
        "duration_ms", "timeout", "index", "confidence"
    }

    # 不显示的参数名（内部参数或 base64）
    _HIDDEN_ARGS = {
        "platform", "user_key", "user_account", "user_name",
        "target_image", "image_base64", "screenshot"
    }

    @classmethod
    def get_current(cls) -> "ReportLogger":
        """获取当前线程的日志收集器。"""
        if not hasattr(cls._local, "logger"):
            cls._local.logger = cls()
        return cls._local.logger

    @classmethod
    def reset(cls) -> None:
        """重置当前线程的日志收集器。"""
        cls._local.logger = cls()

    @classmethod
    def set_current(cls, logger: "ReportLogger") -> None:
        """将指定日志收集器绑定到当前线程。

        并行执行线程通过此方法注入主线程的 logger，
        使子线程的 AW 日志写入同一份报告。

        Args:
            logger: 要绑定的日志收集器实例。
        """
        cls._local.logger = logger

    def __init__(self):
        self._logs: List[Dict[str, Any]] = []
        self._start_time = datetime.now()
        self._lock = threading.Lock()
        self._last_failed_aw: Optional[Dict[str, Any]] = None  # 追踪最后失败的 AW

    def _filter_display_args(self, args: dict) -> dict:
        """过滤参数，只保留需要显示的。

        Args:
            args: 原始参数字典。

        Returns:
            过滤后的参数字典，只包含需要显示的参数。
        """
        return {
            k: v for k, v in args.items()
            if k in self._DISPLAY_ARGS and k not in self._HIDDEN_ARGS
        }

    def _format_args(self, args: dict) -> str:
        """格式化参数为字符串。

        Args:
            args: 参数字典。

        Returns:
            格式化后的参数字符串，如 "text=\"登录\", timeout=5"。
        """
        if not args:
            return ""
        parts = []
        for k, v in args.items():
            # 字符串值加引号，其他值直接显示
            if isinstance(v, str):
                parts.append(f'{k}="{v}"')
            else:
                parts.append(f"{k}={v}")
        return ", ".join(parts)

    def log_step(self, step: str, detail: str = "") -> None:
        """记录测试步骤。

        Args:
            step: 步骤名称。
            detail: 步骤详情（可选）。
        """
        with self._lock:
            self._logs.append({
                "time": datetime.now().strftime("%H:%M:%S.%f")[:-3],
                "type": "step",
                "step": step,
                "detail": detail
            })
        # 控制台输出（使用 stderr 绕过 pytest 输出捕获，实时显示）
        time_str = datetime.now().strftime('%H:%M:%S.%f')[:-3]
        if detail:
            # 有详情时，打印详情（如资源申请的 JSON）
            sys.stderr.write(f"{time_str} 步骤: {step}\n{detail}\n")
        else:
            sys.stderr.write(f"{time_str} 步骤: {step}\n")
        sys.stderr.flush()

    def log_aw_message(
        self,
        message: str,
        aw_name: str = "",
        user_key: str = "",
        user_account: str = "",
        user_name: str = "",
        user_ip: str = "",
        user_platform: str = "",
        parent_aw: str = "",
        parent_call_id: str = "",
        parent_display: str = "",
        level: str = "info",
    ) -> None:
        """记录 AW 内的自定义日志，并归入当前业务方法步骤。

        Args:
            message: 要展示的日志内容。
            aw_name: 当前 AW 类名。
            user_key: 用户标识。
            user_account: 用户账号。
            user_name: 用户姓名。
            user_ip: Worker IP 地址。
            user_platform: 用户实际设备类型。
            parent_aw: 当前业务方法标识。
            parent_call_id: 当前业务方法调用 ID。
            parent_display: 当前业务方法显示名。
            level: 日志级别，info / warning / error，默认 info。
                在 HTML 报告中按级别用不同颜色展示。
        """
        log_entry = {
            "time": datetime.now().strftime("%H:%M:%S.%f")[:-3],
            "type": "aw_log",
            "aw_name": aw_name,
            "method": parent_aw.rsplit(".", 1)[-1] if parent_aw else "log",
            "message": str(message),
            "level": level if level in ("info", "warning", "error") else "info",
            "args": {
                "user_key": user_key,
                "user_account": user_account,
                "user_name": user_name,
                "user_ip": user_ip,
                "user_platform": user_platform,
            },
            "success": True,
            "parent_aw": parent_aw,
            "parent_call_id": parent_call_id,
            "parent_display": parent_display,
        }
        with self._lock:
            self._logs.append(log_entry)

        # 保留实时控制台输出，便于定位正在执行的用例。
        time_str = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        prefix = f"{aw_name} 日志" if aw_name else "日志"
        sys.stderr.write(f"{time_str} {prefix}: {message}\n")
        sys.stderr.flush()

    def log_aw_call(
        self,
        aw_name: str,
        method: str,
        args: dict,
        success: bool,
        result: dict,
        duration_ms: int,
        target_image: str = "",
        target_image_path: str = "",
        parent_aw: str = "",  # 父级 AW 标识
        is_business_method: bool = False,  # 是否是业务方法日志
        request_id: str = "",  # worker action 的 request_id
        call_id: str = "",  # 业务方法本次调用的唯一 ID
        parent_call_id: str = "",  # 所属父级业务方法调用的唯一 ID
        display_name: str = "",  # 业务方法显示名（docstring 首行）
        parent_display: str = "",  # 父级业务方法显示名
        call_site: Optional[tuple] = None,  # 用例层直接调用的源码位置 (文件路径, 行号)
    ) -> None:
        """记录 AW 方法调用。

        Args:
            aw_name: AW 类名。
            method: 方法名。
            args: 调用参数。
            success: 是否成功。
            result: 执行结果。
            duration_ms: 执行耗时（毫秒）。
            target_image: 目标图片的 base64 编码（仅 image_* 操作失败时有值）。
            target_image_path: 目标图片路径（仅 image_* 操作失败时有值）。
            parent_aw: 父级 AW 标识，格式为 "LoginAW.do_login"，表示该原子操作属于哪个业务方法。
            is_business_method: 是否是业务方法日志（用于区分业务方法和原子操作）。
            request_id: worker action 的请求 ID，用于定位问题。
            call_id: 业务方法本次调用的唯一 ID，同名方法多次调用可区分。
            parent_call_id: 所属父级业务方法调用的唯一 ID，报告据此精确分组。
            display_name: 业务方法显示名（docstring 首行），报告标题自动使用。
            parent_display: 父级业务方法显示名，用于缺失父日志时重建分组标题。
            call_site: 发起本次调用的源码位置 (文件路径, 行号)：用例层调用为用例行，
                业务方法内部调用为 AW 文件里发起调用的那一行；调用来自 hooks 等没有
                用户代码栈帧的场景时为 None。assert 失败时据此关联到具体调用。
        """
        with self._lock:
            log_entry = {
                "time": datetime.now().strftime("%H:%M:%S.%f")[:-3],
                "type": "aw_call",
                "aw_name": aw_name,
                "method": method,
                "args": args,
                "success": success,
                "result": result,
                "duration_ms": duration_ms,
                "target_image": target_image,
                "target_image_path": target_image_path,
                "parent_aw": parent_aw,
                "is_business_method": is_business_method,  # 新增
                "request_id": request_id,  # 新增
                "call_id": call_id,
                "parent_call_id": parent_call_id,
                "display_name": display_name,
                "parent_display": parent_display,
                "call_site": call_site,
            }
            self._logs.append(log_entry)
            # 追踪失败的 AW 调用
            if not success:
                self._last_failed_aw = log_entry

        # 控制台输出（使用 stderr 绕过 pytest 输出捕获，实时显示）
        # 业务方法日志不输出（避免重复）
        if not is_business_method:
            display_args = self._filter_display_args(args)
            args_str = self._format_args(display_args)
            status_icon = "✓" if success else "✗"
            time_str = datetime.now().strftime("%H:%M:%S.%f")[:-3]
            if args_str:
                sys.stderr.write(f"{time_str} {aw_name}.{method}({args_str}) {status_icon} {duration_ms}ms\n")
            else:
                sys.stderr.write(f"{time_str} {aw_name}.{method}() {status_icon} {duration_ms}ms\n")
            sys.stderr.flush()

    def mark_calls_failed(
        self,
        filename: str,
        line_ranges: List[tuple],
        error: str,
        user_key: str = "",
        falsy_ranges: Optional[List[tuple]] = None,
    ) -> List[Dict[str, Any]]:
        """把 assert 失败关联到它求值的 AW 调用，并将这些调用标记为失败。

        从日志末尾向前找源码行落在给定范围内的调用：
        - 原子操作：Worker 对 exist / get_text 这类检查返回的是 success，报告里原本是一行
          绿色且折叠的记录，断言失败后看不出"为什么没找到"。这里把它们改判为失败行，
          补上断言说明和该用户的失败截图，让报告按失败样式展开相似度、OCR 识别结果和截图。
        - 业务方法：`assert userA.should_xxx()` 断言的是业务方法的返回值，它内部的原子操作
          行号不在断言语句上；没有原子操作可标记时，把最近一条业务方法标记为失败。

        Args:
            filename: assert 语句所在文件（用例文件或 AW 文件）的路径。
            line_ranges: 断言语句（及为其求值的赋值语句）的行范围列表 [(首行, 末行)]。
            error: 断言失败说明，写入被标记记录的错误信息。
            user_key: 只关联该用户的调用。并行执行时多个用户的调用交错写日志，
                assert 写在 AW 方法内部或来自并行块时据此限定范围；空串表示不限制。
            falsy_ranges: 断言条件里期望为假的调用的行范围；None 表示条件无法静态判定。
                给出时 exist 类检查的结果符合断言预期（如 `assert a() and b()` 里返回 True 的 a）
                不标记，只标记真正让断言失败的那些。

        Returns:
            被标记的日志列表（时间正序）。
        """
        marked: List[Dict[str, Any]] = []
        business_rows: List[Dict[str, Any]] = []  # 范围内的业务方法日志（时间倒序）
        with self._lock:
            screenshots = {
                log.get("user_key"): log.get("base64")
                for log in self._logs
                if log.get("type") == "screenshot"
            }
            # 失败调用里 Worker 返回的截图同样可用
            for log in self._logs:
                if log.get("type") != "aw_call":
                    continue
                shot = (log.get("result") or {}).get("error_screenshot")
                if shot and len(shot) > 100:
                    screenshots.setdefault((log.get("args") or {}).get("user_key"), shot)

            def _mark_failed(log: Dict[str, Any]) -> None:
                log["success"] = False
                log["assert_failed"] = True
                result = log.setdefault("result", {})
                result["error"] = error
                shot = screenshots.get((log.get("args") or {}).get("user_key"))
                if shot and len(shot) > 100 and not result.get("error_screenshot"):
                    result["error_screenshot"] = shot
                self._last_failed_aw = log
                marked.append(log)

            parents: set = set()  # 断言求值的业务方法的 call_id，其内部调用不按断言行匹配
            for log in reversed(self._logs):
                if log.get("type") != "aw_call":
                    continue  # worker_call / step / screenshot 等非 AW 调用日志
                args = log.get("args") or {}
                if user_key and args.get("user_key") and args["user_key"] != user_key:
                    continue  # 其它用户的调用与本次断言无关（并行交错写入）
                if log.get("parent_call_id") in parents:
                    continue
                site = log.get("call_site")
                in_range = bool(site) and site[0] == filename and any(
                    first <= site[1] <= last for first, last in line_ranges
                )
                if log.get("is_business_method"):
                    if not log.get("success"):
                        # AW 方法内部的 assert 抛出时业务方法已失败，继续找它内部的原子操作
                        continue
                    if not in_range:
                        break
                    business_rows.append(log)
                    if log.get("call_id"):
                        parents.add(log["call_id"])
                    continue
                if not in_range:
                    break  # 已越过本次断言求值的调用区间
                exists = (log.get("result") or {}).get("exists")
                if falsy_ranges is not None and exists is not None:
                    expected_falsy = any(
                        first <= site[1] <= last for first, last in falsy_ranges
                    )
                    if bool(exists) != expected_falsy:
                        continue  # 该检查的结果符合断言预期，不是让断言失败的那一个
                _mark_failed(log)

            if not marked and business_rows:
                # and / or 链里最后求值的那个就是让断言失败的那个
                _mark_failed(business_rows[0])
        marked.reverse()
        return marked

    def log_worker_call(
        self,
        api: str,
        params: dict,
        success: bool,
        response: dict,
        duration_ms: int
    ) -> None:
        """记录 Worker HTTP 调用。"""
        with self._lock:
            self._logs.append({
                "time": datetime.now().strftime("%H:%M:%S.%f")[:-3],
                "type": "worker_call",
                "api": api,
                "params": params,
                "success": success,
                "response": response,
                "duration_ms": duration_ms
            })

    def log_screenshot(self, user_key: str, base64_data: str) -> None:
        """记录失败截图（base64）。"""
        with self._lock:
            self._logs.append({
                "time": datetime.now().strftime("%H:%M:%S.%f")[:-3],
                "type": "screenshot",
                "user_key": user_key,
                "base64": base64_data
            })

    def log_error(self, error: str, user_key: Optional[str] = None) -> None:
        """记录错误信息。

        Args:
            error: 错误信息。
            user_key: 报错用户键（可选，用于报告跟随用户显示）。
        """
        with self._lock:
            log_entry = {
                "time": datetime.now().strftime("%H:%M:%S.%f")[:-3],
                "type": "error",
                "error": error
            }
            if user_key:
                log_entry["user_key"] = user_key
            self._logs.append(log_entry)

    def get_logs(self) -> List[Dict[str, Any]]:
        """获取所有日志。"""
        with self._lock:
            return self._logs.copy()

    def get_duration(self) -> int:
        """获取执行时长（毫秒）。"""
        return int((datetime.now() - self._start_time).total_seconds() * 1000)

    def get_last_failed_aw(self) -> Optional[Dict[str, Any]]:
        """获取最后失败的 AW 调用信息。"""
        with self._lock:
            return self._last_failed_aw

    def is_api_failure(self) -> bool:
        """判断失败是否来自 API AW。

        通过检查失败 AW 调用的 user_key 是否以 _api 结尾来判断。

        Returns:
            True 表示 API AW 失败，False 表示普通 AW 失败或无失败。
        """
        with self._lock:
            if not self._last_failed_aw:
                return False
            args = self._last_failed_aw.get("args", {})
            user_key = args.get("user_key", "")
            return user_key.endswith("_api")
