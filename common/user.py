"""User 用户资源类。"""

from typing import Any, Dict, Optional

from common.config_loader import ConfigLoader
from common.testagent_client import DEFAULT_READ_TIMEOUT, TestagentClient

# 需要 device_id 的平台（worker 端通过 device_id 定位设备）
PLATFORMS_NEED_DEVICE_ID = ("ios", "android", "harmony_pc", "harmony_mobile")


class User:
    """用户资源类，代理转发 AW 方法。

    自动加载公共 AW 和对应平台的 AW 实例，
    通过 __getattr__ 实现方法调用的代理转发。

    Attributes:
        user_key: 用户键，如 userA、userB。
        platform: 平台类型，如 web、windows。
        ip: Worker IP 地址。
        port: Worker 端口。
        device_id: 设备 ID（iOS/Android 设备的 UDID/序列号）。
        account: 登录账号。
        password: 登录密码。
        name: 与会者姓名。
        app_type: hooks 各层解析出的应用类型（未配置为 None），
            AW 方法通过 self.user.app_type 读取。
        extra: 扩展信息（平台下发的用户属性，经 __getattr__ 直接访问）。

    用户键命名为 user_key 而非 user_id：平台下发的用户属性 JSON 可能
    自带 user_id，若框架也占用这个名字，会在 **extra 展开时冲突；
    改名后平台的 user_id 落在 extra 中，通过 user.user_id 访问。
    """

    def __init__(
        self,
        user_key: str,
        platform: str,
        ip: str,
        port: int,
        device_id: str = "",  # iOS/Android 设备 ID
        account: str = "",
        password: str = "",
        name: str = "",
        _ui_user_key: Optional[str] = None,  # API User 关联的 UI 用户键
        **extra: Any
    ):
        """初始化用户资源。

        Args:
            user_key: 用户键，如 userA、userB。
            platform: 平台类型。
            ip: Worker IP 地址。
            port: Worker 端口。
            device_id: 设备 ID（iOS/Android 设备的 UDID/序列号）。
            account: 登录账号。
            password: 登录密码。
            name: 与会者姓名。
            _ui_user_key: API User 关联的 UI 用户键。
            **extra: 扩展信息。
        """
        self.user_key = user_key
        self.platform = platform
        self.ip = ip
        self.port = port
        self.device_id = device_id
        self.account = account
        self.password = password
        self.name = name
        self.app_type: Optional[str] = None  # hooks 各层解析出的 app_type，conftest fixture 中填充
        self.extra = extra
        self._ui_user_key = _ui_user_key  # 独立属性，不存入 extra
        self._user_instances_ref: Optional[Dict[str, "User"]] = None  # 新增：user_instances 引用
        self._used = False  # 新增：用户是否被实际使用
        self._is_companion = False  # 伴生平台用户（web+windows 的 windows 端），fixture 中置 True
        self._deferred_setup = None  # 伴生用户 setup hooks 懒执行回调（users fixture 注入）

        # API 平台不需要 TestagentClient
        if platform == "api":
            self.client = None
        else:
            # 初始化 TestagentClient，从配置读取超时设置
            base_url = f"http://{ip}:{port}"
            config = ConfigLoader().load()
            testagent_config = config.get("testagent", {})
            connect_timeout = testagent_config.get("connect_timeout", 30)
            read_timeout = testagent_config.get("read_timeout", DEFAULT_READ_TIMEOUT)
            self.client = TestagentClient(base_url, connect_timeout, read_timeout)

        # 加载 AW 实例
        self._aw_instances: Dict[str, Any] = {}
        self._load_aw_modules()

    def _load_aw_modules(self) -> None:
        """加载公共 AW 和对应平台的 AW。"""
        from aw import get_platform_aw_classes

        # 1. 加载公共 AW
        for aw_class in get_platform_aw_classes("common"):
            instance = aw_class(self.client, self)
            self._aw_instances[aw_class.__name__] = instance

        # 2. 加载平台 AW（包括 api）
        if self.platform == "api":
            # API 平台加载 api 目录下的 AW，client 传 None
            for aw_class in get_platform_aw_classes("api"):
                instance = aw_class(None, self)
                self._aw_instances[aw_class.__name__] = instance
        else:
            # 其他平台加载对应平台的 AW
            for aw_class in get_platform_aw_classes(self.platform):
                instance = aw_class(self.client, self)
                self._aw_instances[aw_class.__name__] = instance

    def __getattr__(self, name: str) -> Any:
        """代理转发 AW 方法调用和 extra 字段访问。

        查找优先级：
        1. AW 方法
        2. extra 字段（支持动态扩展）

        Args:
            name: 方法名或属性名。

        Returns:
            AW 方法或 extra 字段值。

        Raises:
            AttributeError: 方法或属性不存在。
        """
        # 1. 查找 AW 方法
        for aw_instance in self._aw_instances.values():
            if hasattr(aw_instance, name):
                attr = getattr(aw_instance, name)
                # 如果是可调用方法，标记用户已使用
                if callable(attr):
                    self._used = True
                    # 伴生用户 setup hooks 懒执行：首次取 AW 方法时触发
                    self._run_deferred_setup()
                return attr

        # 2. 查找 extra 字段（支持动态扩展）
        # 使用 object.__getattribute__ 安全访问 extra
        try:
            extra = object.__getattribute__(self, "extra")
            if name in extra:
                return extra[name]
        except AttributeError:
            pass

        raise AttributeError(
            f"'{type(self).__name__}' 对象没有属性 '{name}'"
        )

    def mark_used(self) -> None:
        """显式标记用户为已使用，确保 teardown hooks 会执行。

        适用场景：用例中虽未直接调用 API AW 方法，但仍需要 API 用户
        执行 teardown（如 cancel_all_meetings）时，在用例中调用：

            users["userA_api"].mark_used()
        """
        self._used = True

    def set_deferred_setup(self, callback) -> None:
        """注册伴生用户 setup hooks 懒执行回调（由 users fixture 注入）。

        Args:
            callback: 无参回调，首次取 AW 方法时执行一次。
        """
        self._deferred_setup = callback

    def _run_deferred_setup(self) -> None:
        """触发并清空待执行的 setup hooks（仅伴生用户会注册回调）。"""
        try:
            callback = object.__getattribute__(self, "_deferred_setup")
        except AttributeError:
            return
        if callback is None:
            return
        # 先清空再执行：避免 hooks 内部再取 AW 方法导致重复触发
        object.__setattr__(self, "_deferred_setup", None)
        callback()

    def screenshot(self, level: Optional[str] = None) -> str:
        """截图并返回 base64。

        Args:
            level: 执行层级（仅 Web 平台，browser/system）。

        Returns:
            截图的 base64 编码。API 平台返回空字符串。
        """
        if self.platform == "api" or self.client is None:
            return ""

        # 需要 device_id 的平台才透传
        device_id = self.device_id if self.platform in PLATFORMS_NEED_DEVICE_ID else None
        result = self.client.screenshot(self.platform, device_id=device_id, level=level)
        # 从结果中提取 base64 数据
        if result.get("status") == "success" and result.get("actions"):
            action = result["actions"][0]
            # 优先取 screenshot 字段，其次取 output 字段
            return action.get("screenshot") or action.get("output", "")
        return ""

    def _get_ui_user(self) -> Optional["User"]:
        """获取关联的 UI User 实例。

        Returns:
            UI User 实例，如果没有关联则返回 None。
        """
        if not self._ui_user_key:
            return None
        if not self._user_instances_ref:
            return None
        return self._user_instances_ref.get(self._ui_user_key)

    def _get_ui_client(self) -> Optional["TestagentClient"]:
        """获取关联 UI User 的 TestagentClient。

        Returns:
            UI User 的 TestagentClient，如果没有关联则返回 None。
        """
        ui_user = self._get_ui_user()
        return ui_user.client if ui_user else None

    def _get_ui_platform(self) -> Optional[str]:
        """获取关联 UI User 的平台类型。

        Returns:
            UI User 的平台类型，如果没有关联则返回 None。
        """
        ui_user = self._get_ui_user()
        return ui_user.platform if ui_user else None