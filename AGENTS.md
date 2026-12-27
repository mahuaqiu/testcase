# AGENTS.md — 测试用例工程项目规范

多端自动化测试工程：testcases 层用 pytest 编写用例，AW 层封装业务操作，
通过 HTTP 调用 testagent Worker 服务在 Web/Windows/Mac/iOS/Android 等多端执行。

本文档是项目规范的唯一完整来源；CLAUDE.md 仅保留速查要点并链接至此。
所有 Skill 生成的代码必须遵循本规范。

---

## 一、项目架构
 ```
┌─────────────────────────────────────────────┐
│            testcase 工程（本工程）            │
│  ┌─────────────┐     ┌─────────────────┐    │
│  │ testcase 层 │ ──▶ │     AW 层       │    │
│  └─────────────┘     └────────┬────────┘    │
└───────────────────────────────┼─────────────┘
                                │ HTTP API
                                ▼
┌─────────────────────────────────────────────┐
│           testagent 工程（已封装）            │
│   Web / Win / Mac / iOS / Android 操作      │
└─────────────────────────────────────────────┘
```
### 1.1 两层架构

| 层级 | 目录 | 职责 |
|------|------|------|
| AW 层 | `aw/{平台}/` | 封装业务流程，继承 BaseAW |
| testcases 层 | `testcases/{平台}/` | 测试用例，通过 User 调用 AW 方法 |

**核心原则**：
- 测试用例通过 User 实例调用 AW 方法（`user.do_login()`）
- AW 类继承 BaseAW，使用便捷方法（`self.ocr_click(text)`）
- API 平台独立：`users["userA_api"]` 提供 HTTP API 能力

### 1.2 目录结构

```
conftest.py                 # 根 fixture：申请用户资源、执行 hooks、生成报告
config.yaml                 # 全局配置：resource_manager、hooks、报告等
common/                     # 框架支撑：runtime、hooks 解析、并行、报告生成
tests/                      # 框架自身的单元测试

testcases/
├── {平台}/
│   └── {业务模块}/
│       └── test_*.py
├── common/                 # 跨平台公共用例
└── integration/

aw/
├── base_aw.py               # UI 操作 AW 基类
├── api/base_api_aw.py       # API 操作 AW 基类
├── common/                  # 公共 AW
├── api/                     # API 平台 AW
└── {平台}/                   # windows/web/mac/ios/android
    └── {业务模块}_aw.py
```

---

## 二、命名规范

| 类型 | 命名规则 | 示例 |
|------|----------|------|
| AW 文件 | `{业务名}_aw.py` | `login_aw.py` |
| AW 类 | `{业务名}AW` | `LoginAW` |
| AW 业务方法 | `do_{动作}` | `do_login()` |
| AW 断言方法 | `should_{期望}` | `should_login_success()` |
| 测试文件 | `test_{功能}_{场景}_{编号}.py` | `test_login_success_001.py` |
| 测试类 | `TestClass` | 固定名称 |
| 测试方法 | `test_{文件名}` | `test_login_success_001` |

**核心原则：一个测试文件 = 一条测试用例**

---

## 三、AW 层编码规范

### 3.1 AW 类结构

```python
"""
{业务名}业务操作封装。
"""

from aw.base_aw import BaseAW


class XxxAW(BaseAW):
    """{业务中文名}业务操作封装。"""

    PLATFORM = "{端}"  # windows / web / mac / ios / android

    # ── 业务流程方法 ─────────────────────────────────────────

    def do_xxx(self, param: str) -> None:
        """执行{业务动作}。

        步骤: 步骤1 → 步骤2 → 步骤3。

        Args:
            param: 参数说明。
        """
        # 使用 BaseAW 便捷方法，无需传 platform
        self.ocr_input("用户名", param)
        self.ocr_click("提交")

    # ── 断言方法 ─────────────────────────────────────────────

    def should_xxx_success(self) -> None:
        """断言{期望结果}。"""
        self.ocr_wait("成功", timeout=5000)
```

### 3.2 AW 方法规范

1. **业务方法以 `do_` 开头**：表示执行一个业务动作
2. **断言方法以 `should_` 开头**：表示验证一个期望结果
3. **每个方法必须有中文 docstring**：说明步骤和参数。**docstring 首行会自动作为 HTML 报告的业务步骤标题**，必须是简短中文动作描述（如"执行登录操作。"、"断言在等候室。"），新增 AW 无需在报告生成器中登记任何映射
4. **使用 `self.PLATFORM` 常量**：避免硬编码平台名
5. **使用 BaseAW 便捷方法**：`self.ocr_click(text)` 而非 `self.client.ocr_click(self.PLATFORM, text)`

### 3.3 BaseAW 便捷方法

BaseAW 封装了 testagent_client 调用，自动传入 platform，失败时抛出 AWError：

| 方法 | 说明 |
|------|------|
| `ocr_click(text, **kwargs)` | OCR 识别并点击 |
| `ocr_input(label, content, **kwargs)` | OCR 定位后输入 |
| `ocr_wait(text, **kwargs)` | 等待文字出现 |
| `ocr_assert(text, **kwargs)` | 断言文字存在 |
| `ocr_get_text(**kwargs)` | 获取屏幕所有文字 |
| `ocr_paste(text, content, **kwargs)` | OCR 定位后粘贴 |
| `image_click(image_path, **kwargs)` | 图像识别点击 |
| `image_wait(image_path, **kwargs)` | 等待图像出现 |
| `image_click_near_text(image_path, text, **kwargs)` | 点击文本附近图像 |
| `click(x, y)` | 坐标点击 |
| `swipe(from_x, from_y, to_x, to_y, **kwargs)` | 滑动操作 |
| `input_text(x, y, text)` | 在指定坐标输入 |
| `press(key)` | 按键操作 |
| `wait(duration_ms)` | 固定等待 |
| `screenshot()` | 截图（返回 base64） |
| `start_app(app_id)` | 启动应用 |
| `stop_app(app_id)` | 关闭应用 |
| `navigate(url)` | 导航 URL（Web） |

**图像匹配的颜色校验**：所有图像类方法（`image_*`、`ocr_*_same_row_image`）支持 `check_color` 参数，
默认 `True`（灰度相似度和颜色相似度都达标才命中）。模板形状固定但颜色会随状态/主题变化时传
`check_color=False`，只用灰度相似度判断；`confidence`（灰度阈值）照常生效：

```python
self.image_exist("images/muted.png", check_color=False)
```

---

## 四、testcase 层编码规范

### 4.1 测试类结构

```python
"""
{用例标题}测试用例。

测试场景: {场景描述}
"""

import pytest


@pytest.mark.users({"userA": "{平台}"})
class TestClass:
    """{用例标题}测试。"""

    def test_{文件名}(self, users):
        """执行测试：{操作}，应{结果}。"""
        # 获取用户资源
        userA = users["userA"]

        # 测试步骤
        userA.do_xxx()
        userA.should_xxx_success()

        # 清理步骤（hooks 自动处理）
```

### 4.2 测试方法规范

1. **测试类命名**：固定使用 `TestClass`
2. **测试方法命名**：`test_{文件名}`，如 `test_login_success_001`
3. **docstring 格式**：`执行测试：{操作}，应{结果}`
4. **测试方法只调用 AW 层**：不直接调用 testagent_client
5. **每个测试文件独立**：一个文件对应一条用例

### 4.3 assert 失败时报告如何关联到 AW 调用

`ocr_exist` / `image_exist` / `ocr_get_text` / `ocr_get_position` / `ocr_*_same_row_*` 这类检查、取值方法
无论找没找到都算执行成功（未命中时结果为空 / False），Worker 侧没有失败记录。断言失败时报告会按
**失败的 assert 语句所在源码行**把断言关联到它求值的 AW 调用，并将这些行改判为失败：
行变红并自动展开，显示未命中原因（最高相似度 / 颜色相似度 / 阈值）、屏幕实际识别到的文字、
失败截图和模板图片，所在分组标记为失败。

关联逻辑在 `common/assert_correlation.py`：每次 AW 调用都记录发起调用的源码位置（`call_site`，
用例层调用为用例行，业务方法内部调用为 AW 文件里那一行），失败时从 traceback 定位 assert 语句，
在它的行范围内（含为它求值的赋值语句）反查调用。

适用写法：

- 用例里直接断言原子方法：`assert userA.image_exist("x.png")`、`assert not userA.ocr_exist("弹窗")`
- 先赋值再断言：`text = userA.ocr_get_text()` 之后 `assert "静音" in text`（只回溯同一代码块内最近的赋值语句）
- AW 方法内部直接写 `assert self.ocr_exist(...)`：步骤的错误说明显示断言源码
  （`断言失败：assert self.ocr_exist("首页")`），方法内部被断言的原子操作同样改判为失败
- 断言业务方法的返回值：`assert userA.should_xxx()` / `ok = userA.do_xxx()` 后 `assert ok`，
  业务方法本身没有失败步骤时，把该业务步骤标记为失败
- `with parallel():` 块内业务方法的 assert 失败：只关联该用户的调用，不受其它用户交错写入的日志影响

边界：

- `assert a() and b()`：只标记返回值不符合预期的那个（返回 True 的 `a` 不会被标红）；
  条件里含比较、运算等无法静态判断的结构时（`assert x() == 3`），行范围内的调用全部标记
- 断言与之前的检查无关时不做关联，避免误标
- 检查未命中但用例没有因此失败时（如 `if not userA.image_exist(...)`），该行保持成功，
  行内直接显示未命中原因摘要（`get_text` / `get_position` / `same_row` 未命中同样显示）

其它失败证据的展示约定：

- 业务方法自己失败、但它发起的原子操作都成功时（方法体内 assert、HTTP 200 后响应体不是 JSON 等），
  报告默认展开该步骤最后一条原子操作，让它的响应 / 识别结果直接可见
- API AW 的响应体不是合法 JSON 时抛 `ApiError`（`GET 失败 [200]: 响应不是合法 JSON: …`），
  不再是难懂的 `JSONDecodeError`
- `exist` 类检查遇到传输异常 / Worker 失败时返回 False，报告里的失败行与普通原子操作一致
  （用户信息、request_id、失败截图）

---

## 五、用户资源管理

### 5.1 User 代理转发

User 实例自动加载对应平台的 AW，通过 `__getattr__` 代理转发方法调用：

```python
@pytest.mark.users({"userA": "web"})
class TestClass:
    def test_login_success_001(self, users):
        userA = users["userA"]

        # User 属性
        userA.account    # 账号
        userA.password   # 密码
        userA.ip         # Worker IP

        # 直接调用 AW 方法
        userA.do_login()
        userA.should_login_success()
```

**User 常用属性**：

| 属性 | 说明 |
|------|------|
| `user_key` | 用户键，如 userA。不叫 `user_id`：平台下发的用户属性可能自带 `user_id`（会落到 `extra`，用 `user.user_id` 访问） |
| `platform` | 平台类型，如 web、windows |
| `ip` / `port` | Worker 地址 |
| `device_id` | 设备序列号（iOS/Android/鸿蒙设备） |
| `account` / `password` | 登录账号密码 |
| `name` | 与会者姓名 |
| 其它资源字段 | 通过 `extra` 透传 |

### 5.2 多用户场景

```python
@pytest.mark.users({"userA": "web", "userB": "windows"})
class TestClass:
    def test_cross_platform_call_001(self, users):
        userA = users["userA"]  # Web 端
        userB = users["userB"]  # Windows 端

        userA.do_call(userB.account)
        userB.should_receive_call()
```

### 5.3 API 用户自动创建

声明 UI 用户时自动创建对应的 API 用户：

```python
@pytest.mark.users({"userA": "web"})
class TestClass:
    def test_meeting_001(self, users):
        userA = users["userA"]         # UI 用户
        userA_api = users["userA_api"] # API 用户（自动创建）

        # API 用户用于数据准备/清理
        userA_api.do_create_meeting("test")
```

### 5.4 资源命名空间（namespace）

申请资源使用的命名空间按以下优先级取值：

```
① 用例标记 @pytest.mark.namespace(...)   ← 优先级最高
② 目录 conftest 的 get_namespace()        ← 就近取一层
③ config.yaml resource_manager.namespace  ← 默认 "default"
```

```python
@pytest.mark.namespace("project_a")
@pytest.mark.users({"userA": "web"})
class TestClass:
    ...
```

```python
# testcases/web/conftest.py —— 该目录（及子目录）下所有用例共用
def get_namespace():
    return "project_a"
```

### 5.5 运行参数（exeParam）

命令行以 JSON 注入运行参数并覆盖全局配置：

```bash
pytest --exeParam='{"namespace": "project_b", "log_level": "DEBUG"}'
```

覆盖规则：

- `namespace` / `env_auth`：顶层短写，等价于写入 `resource_manager`
- `resource_manager`：嵌套字典与全局配置深度合并
- 其它键：直接覆盖 config.yaml 同名顶层配置
- 用例 / AW / 目录 conftest 中通过 `common.runtime.get_exe_param()` 读取，
  全局配置用 `common.runtime.get_config()`。**不要 `from conftest import`**：
  目录 conftest 与根 conftest 模块同名，会解析到错误对象。

### 5.6 伴生平台（web+windows）

同一账号需要同时操作 web 端与 windows 端时，用 `"{主平台}+{伴生平台}"` 声明：

```python
@pytest.mark.users({"userA": "web+windows"})
class TestClass:
    def test_xxx(self, users):
        userA = users["userA"]            # web 端（主平台）
        userA_windows = users["userA_windows"]  # windows 端（伴生，同账号）
        userA_api = users["userA_api"]    # API 端（同账号，自动创建）
```

规则：

- **资源**：只向平台申请主平台（web）一台机器；伴生端复用同一台机器、
  同一个 worker 端口、同一账号。申请、释放、keepalive 只涉及主平台机器
- **hooks**：伴生用户沿用其平台默认 hooks（可按平台/用户键分层覆盖），
  但 setup 懒触发 —— 用例首次调用 `userA_windows` 的 AW 方法时才执行；
  用例未涉及伴生端则 setup/teardown 全程不执行，客户端不拉起
- **不生成** `userA_windows_api`（`userA_api` 已覆盖同账号 API 操作）
- **报告**：失败截图只取主用户（同机器一张即可）；未使用的伴生用户不进报告
- 校验失败（主平台为 api、伴生平台无 AW 目录、键冲突）在申请资源前直接报错

### 5.7 debug 模式（分步截图报告）

debug 模式用于本地调试时查看**完整操作流程**：开启后每个原子操作成功时让 Worker
补一张整屏截图，用例结束时在正常报告旁额外生成一份分步截图报告。正常报告不变，
debug 报告只在本地，不上传平台。

开启方式（二选一）：

```bash
# 临时开启
pytest testcases/web/login/test_login_success_001.py --exeParam='{"debug": true}'
# 长期开启：config.yaml 里改 debug: true
```

产物（与正常报告同一目录 `report/<时间戳>/`）：

```
test_login_success_001.html          正常报告
test_login_success_001.debug.html    分步截图报告
test_login_success_001.debug/        每步截图原图（NNN_<用户>_<方法>.jpg）
```

报告内容：

- 按业务步骤分卡片，分组与正常报告一致；卡片封面是该步骤的**最后一张截图**，
  下方是每个原子操作的缩略图，失败的步骤红框并显示错误
- 点击缩略图放大，`←` `→` 逐步切换，`Esc` 关闭；顶部可按用户筛选
- 没有截图的步骤（旧版 Worker、API 操作）显示占位块

注意事项：

- **依赖 Worker 版本**：Worker 需支持动作的 `screenshot` 标志，旧版 Worker 会忽略它，
  报告里只有占位块
- 每步多一次截图（桌面端约 0.1~0.5 秒，iOS 约 1 秒），只用于本地调试，不要带进日常执行
- 图片是相对路径引用的文件，debug HTML 离开同名文件夹打不开
- 模型辅助调试用例时，直接读 `<用例名>.debug/` 目录里的截图逐步核对

---

## 六、并行执行模式

### 6.1 概述

通过 `parallel()` 上下文管理器实现多用户并行执行：

```python
from common.parallel import parallel

with parallel():
    userA.do_login()
    userB.do_login()
    userC.do_login()
```

**适用场景**：任意 AW 方法（含取值、分支、循环逻辑）在不同用户间并行，
如多用户同时登录、同时入会、同时呼叫，以及 API 用户与 UI 用户混合并发。

### 6.2 工作原理

1. **收集调用**：进入 `with parallel()` 时，块内的 AW 调用（业务方法或
   原子操作）不立即执行，包装为调用任务加入队列
2. **分组执行**：退出上下文时按用户分组，每个用户一个线程完整同步执行
   其调用链——AW 方法内的 `ocr_exist` 判断、`ocr_get_text` 取值等
   Python 逻辑在执行期真实运行，与顺序执行行为一致
3. **结果汇总**：所有用户执行完成后汇总，有失败抛 `ParallelExecutionError`

### 6.3 使用规范

```python
# ✅ 任意 AW 方法可并行，方法内部逻辑自由
with parallel():
    userA.do_login()
    userB.do_check_and_join()   # 内部 if self.ocr_exist(...) 完全可用

# ❌ 唯一禁止点：块内顶层调用的返回值不能在块内消费
with parallel():
    text = userA.ocr_get_text()   # text 此刻不存在，使用时报错

# ✅ 取值逻辑封装进 AW 方法
with parallel():
    userA.do_check_main_page()
```

**规范要点**：
- 并行块内只调用 `do_*/should_` 前缀方法——并行拦截仅对这两类方法生效，其它命名的方法在块内会立即执行，含取值/分支逻辑会报错
- 并行操作不应有跨用户数据依赖（A 的结果作 B 的输入时分两个块或块外顺序执行）
- 同一用户的多个调用按声明顺序执行
- `parallel()` 块内不可再写 `parallel()` 块，进入内层即抛 `ParallelNestingError`
- `parallel()` 仅在用例层使用，AW 方法内部不要使用
- 同一 `user_key` 的多端调用会串行执行且失败耦合（平台按 `user_key`
  分配唯一设备，正常场景不会出现）；需要多端并行时使用不同 `user_key`
- 合理设置并发数（默认 max_workers=10）与预算（默认 timeout=300 秒）
- 预算耗尽时：未开始的调用跳过，正在执行的操作由 Worker 任务级超时终止

### 6.4 API 说明

```python
from common.parallel import parallel, is_collecting

with parallel(max_workers=5, timeout=60):
    ...
```

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| max_workers | int | 10 | 最大并发线程数 |
| timeout | float | 300 | 总预算（秒），传导为每个请求的 Worker 任务级超时 |

### 6.5 基础设施边界

- 每个原子操作独立调用 `/task/execute`，请求携带剩余预算
  （`config.timeout`）；Worker 在预算耗尽处终止任务，未开始的调用跳过
- Worker 对同步任务的总超时有 125 秒硬上限（动作的 `timeout`、请求的
  `config.timeout` 更大时一律按 125 秒执行）。并行预算超过 125 秒时只把上限值
  传给 Worker；单个原子操作的等待时间不会超过 125 秒，需要更长的操作拆成多步
- 客户端默认读超时 130 秒（`testagent.read_timeout`），比 Worker 的硬上限多 5 秒：
  Worker 到点强制结束任务后的超时响应能先于客户端断连返回，报告里拿到的是
  Worker 的失败结果和截图，而不是客户端自己的"读取超时"
- 同一 Worker 上不同设备（SN）天然并行（设备级资源租约）；
  windows/mac 本机任务互斥；`cmd_exec` 走独立命令域，与平台操作不可
  混在同一任务——并行模式下每次调用独立请求，天然满足
- Worker 的 `detail` 结构化错误由公共客户端解析为 `TestagentError`，
  包含 `code`、`message`、`retryable`、`details`、HTTP 状态码和 `request_id`
- 用例和 AW 不直接处理 Worker 任务生命周期，不根据业务错误的
  `retryable` 属性自动重放动作；传输层重试由基础设施统一处理
- `/ws/screen/{platform}/{device_id}` 的 H.264 推流首帧必须包含解码所需
  配置和可信真实 IDR；Worker 会过滤暖机黑帧/不可独立解码帧，RSM1
  二进制通道和兼容推流协议以 `api.yaml` 为准

### 6.6 异常处理

并行执行失败时抛出 `ParallelExecutionError`，包含所有失败的调用：

```python
from common.parallel import ParallelExecutionError

try:
    with parallel():
        userA.do_login()
        userB.do_login()  # 可能失败
except ParallelExecutionError as e:
    for error in e.errors:
        print(f"{error.action.user_key} 执行失败: {error.original_error}")
```

某用户失败不影响其它用户执行完毕；失败精确定位到用户、AW 类与
原子操作（`action.user_key / aw_name / method`）。

---

## 七、Hooks 配置

### 7.1 概述

Hooks 用于测试用例执行前后自动执行操作，如启动/关闭应用、登录/登出等。

**执行时机**：
- `setup` hooks：测试用例执行前
- `teardown` hooks：测试用例执行后（无论成功或失败）

**跨用户执行顺序**（setup 和 teardown 的每个阶段内都一样）：

1. API 用户先执行，多个 API 用户按声明顺序逐个执行（数据准备/清理）
2. 其它（UI）用户随后**并行**执行，每个用户一个线程

并行只发生在用户之间：单个用户内的多个 hooks 仍按声明顺序逐个执行，hook 里的
AW 原子操作也按顺序执行，与串行时一致。因此 UI 用户的 setup 不要依赖另一个
UI 用户 setup 的结果（需要依赖的放到 API 用户或用例正文里）。

失障处理：
- setup：API 用户失障时不再启动后面用户的 setup；UI 用户一旦并行启动都会
  执行完，全部结束后统一判定，失障的用户全部列出，随后执行 teardown 清理资源
- teardown：单个用户失障不阻断其它用户，所有失障用户汇总后用例判失败

### 7.2 全局配置

```yaml
# config.yaml
hooks:
  web:
    setup: ["start_app"]
    teardown: ["stop_app"]
  windows:
    setup: ["start_app"]
    teardown: ["stop_app"]
    # app_type: 分层解析后挂到 User 的 app_type 属性，AW 内通过
    # self.user.app_type 读取（目前仅 windows 配置）
    app_type: "TestAapp1"
  api:
    setup: []
    teardown: ["cancel_all_meetings"]
```

平台默认层还可直接配置 `teardown_priority: [...]` 列表（不常用，
通常用各层的 `+@hook` 增量写法）。

`app_type` 与 `setup` / `teardown` 同级。各层解析出的 `app_type` 在
fixture 中挂到 `User` 实例的 `app_type` 属性，所有 AW 方法（含
`do_{name}` hook 方法）通过 `self.user.app_type` 读取；未配置的平台
该属性为 `None`，方法签名无需声明 `app_type` 参数。

`app_type` 是标量（非空字符串）而非列表，不支持 `+`/`-` 前缀，按层
直接覆盖：用例标记层 > 目录 conftest 层 > config.yaml 平台默认；同层内
用户键 > 平台键 > 全局。conftest 的 `get_hooks()` 与用例标记中的全局键、
平台键、用户键均可声明 `app_type`。

### 7.3 用例级别覆盖

```python
# 完全覆盖
@pytest.mark.hooks(setup=["custom_hook"], teardown=["custom_teardown"])

# 增量增加
@pytest.mark.hooks(setup=["+custom_hook"])

# 增量移除
@pytest.mark.hooks(setup=["-start_app"])

# 组合
@pytest.mark.hooks(setup=["-start_app", "+custom_hook"])

# teardown 优先级（插队）：先于所有普通 teardown（含 API 用户）执行
@pytest.mark.hooks(teardown=["+@save_trace"])

# 带单个参数
@pytest.mark.hooks(setup=[{"start_app": "edge"}])

# 带多个参数（列表按位置参数展开）
@pytest.mark.hooks(setup=[{"set_waiting_room": ["cid", "pwd", True]}])
```

hook 项参数格式：

| 格式 | 调用方式 |
|------|----------|
| `"hook"` | `do_hook()` |
| `{"hook": "edge"}` | `do_hook("edge")` |
| `{"hook": ["a", "b", True]}` | `do_hook("a", "b", True)` |
| `{"hook": True}` | `do_hook()`（布尔标记，启用无参 hook） |

### 7.4 按用户 / 按平台控制（多用户场景）

多端或多用户时，可在 `@pytest.mark.hooks` 中按 **user_key** 或 **platform** 精细控制谁执行哪些 setup/teardown。

**合并优先级**（对每个用户独立计算，共五类层）：

```
① config.yaml 平台默认                    ← 优先级最低
② 用例目录 conftest 层（外层 → 内层）
③ 用例全局 setup / teardown
④ 用例平台键（如 windows=...）
⑤ 用例用户键（如 userA=...）              ← 优先级最高
```

所有层**全部叠加生效**：不重复的 hook 都会执行；重复声明的按上述顺序
覆盖（用例层 > 内层 conftest > 外层 conftest > config.yaml）。②③④⑤
每层的键结构与合并规则完全一致（`+` 增量、`-` 移除、无前缀覆盖、字典
参数），目录 conftest 层可理解为「写在 conftest 里的
@pytest.mark.hooks」。

**app_type 覆盖**：`app_type` 与 setup/teardown 同级声明（全局键、平台键、
用户键内均可），按同样的层级顺序直接覆盖，但它是标量而非列表——不走
`+`/`-` 合并，取声明该值的最具体一层。

**teardown 执行顺序**：优先级 hook 最先，之后普通 teardown 跨用户保持 API
用户优先，其它用户并行（跨用户规则见 7.1）；
同一用户内，**用例标记层（③④⑤）声明的 teardown 增量项先于 conftest
层/平台默认层的 teardown 执行**（前插且保持声明顺序），例如用例写
`teardown=["+leave"]` 时最终顺序为 `leave → stop_app`。conftest 各层与
平台默认之间按常规顺序执行（外层 conftest 先于内层）。setup 不前插，
按层顺序正常追加。

**优先级 teardown（`+@` 插队）**：teardown 增量项写 `"+@hook"`（字典
键同样支持，如 `{"+@upload_logs": ["bucket", "file"]}`）时，该 hook 脱离
普通 teardown 队列，**先于所有普通 teardown（含 API 用户的
cancel_all_meetings）执行**，用于「必须最先跑的收尾动作」（如保存
trace、上传日志）。整体顺序固定为：`+@` 优先级阶段（所有用户）→ API 用户的
普通 teardown → 其它用户的普通 teardown 并行；两个阶段内部都按"API 用户先、
其它用户并行"执行。规则：

- 各层（conftest 层 / 用例标记的全局、平台、用户键）均可声明，用例层
  声明的排在 conftest 层之前（同 teardown 前插语义）
- 同名 hook 已在普通 teardown 列表中时为**移动**（插队）而非重复执行，
  例如默认有 `stop_app` 时写 `+@stop_app` 则 `stop_app` 提到最前
- `"-hook"` 移除对普通和优先级两个列表同时生效（`-@hook` 亦可）
- setup 无插队语义，`+@hook` 按普通 `+hook` 处理
- 未使用的用户仍会跳过（与普通 teardown 的 `_used` 过滤一致）

```python
@pytest.mark.users({"userA": "windows", "userB": "mac"})
@pytest.mark.hooks(
    # 可选：所有用户共用
    setup=["+login"],

    # 仅 userA
    userA={"setup": ["+login"], "teardown": ["+leave"]},

    # 仅 userB
    userB={"teardown": ["-stop_app"]},

    # 可选：该平台下所有 UI 用户
    # windows={"setup": ["+login"]},
    # mac={"teardown": ["-stop_app"]},
)
```

**规则要点**：

| 规则 | 说明 |
|------|------|
| 仅写 user 键 | 允许；其它用户只吃平台默认 |
| API 用户独立 | `userA` 不影响 `userA_api`；改 API 需写 `userA_api=...` 或 `api=...` |
| 未知 user 键 | 直接 fail（必须在 `users` 中声明，conftest 层同样校验） |
| hook 项格式 | 与全局相同：`"+x"` / `"-x"` / `"+@x"`（仅 teardown，插队最前）/ `{"x": arg}` / `{"x": [a, b]}` |

### 7.5 目录级 conftest hooks（可选的公共层）

用例目录下可放一个 `conftest.py`，定义 `get_hooks()`，为该目录下所有
用例提供一层公共 hooks，避免每个用例重复声明。用法与用例标记完全一致：

```python
# testcases/web/waitingroom/conftest.py
def get_hooks():
    return {
        "setup": ["+prepare_env"],          # 全局层
        "web": {"teardown": ["+cleanup_env"]},  # 平台键
        # userA={"setup": ["+login"]},      # 用户键同样支持
        # "app_type": "TestAapp1",          # app_type 同样支持（标量覆盖）
    }
```

规则：

- **多级全部生效**：用例目录到工程根之间所有定义了 `get_hooks()` 的
  conftest 层全部叠加，由外到内依次应用，内层优先级高于外层
  （不重复的都执行，重复的按层级覆盖）
- 未定义 `get_hooks()` 或返回非字典的层跳过，不影响其它层
- 与 `get_namespace()`（见 5.4）可在同一目录 conftest 中共存：
  namespace 就近只取一层，get_hooks() 则多级全部叠加
- 不需要目录 conftest 时不用建；仅当需要公共层时自行添加

### 7.6 自定义 Hook 方法

在 AW 层创建 `do_{hook_name}` 方法：

```python
# aw/web/init_aw.py
class InitAW(BaseAW):
    PLATFORM = "web"

    def do_start_app(self, browser: str = "chrome") -> None:
        """启动浏览器。"""
        self.start_app(browser)

    def do_stop_app(self, browser: str = "chrome") -> None:
        """关闭浏览器。"""
        self.stop_app(browser)

    # 需要 app_type 时直接读取 self.user.app_type
    # （config.yaml / 目录 conftest / 用例标记分层覆盖后的最终值）
    def do_start_with_type(self) -> None:
        """按 app_type 启动应用。"""
        app_type = self.user.app_type
        ...
```

配置中使用不带前缀的名称：`start_app` → 调用 `do_start_app()`

---

## 八、API AW 模块

### 8.1 概述

API AW 通过直接调用 HTTP API 完成数据准备和清理，无需 UI 操作。

**典型场景**：
- 用例前置条件：API 预约会议
- 用例后置清理：API 取消会议
- 数据验证：API 查询状态

### 8.2 API AW 基类

```python
from aw.api.base_api_aw import BaseApiAW


class MeetingManageAW(BaseApiAW):
    _LOGIN_URL = "https://api.example.com/auth"

    def do_create_meeting(self, subject: str) -> dict:
        """创建会议。"""
        # Token 自动管理，过期自动重新登录
        result = self._post(CONFERENCE_URL, data={"subject": subject})
        return result

    def do_cancel_meeting(self, meeting_id: str) -> None:
        """取消会议。"""
        self._delete(f"{CONFERENCE_URL}/{meeting_id}")
```

**BaseApiAW 关键方法**：

| 方法 | 说明 |
|------|------|
| `_get(url, params)` | GET 请求 |
| `_post(url, data)` | POST 请求 |
| `_delete(url, params)` | DELETE 请求 |
| `_put(url, data)` | PUT 请求 |
| `_ensure_token()` | 确保 token 有效 |

### 8.3 UI 与 API 用户协同

声明 `@pytest.mark.users({"userA": "web"})` 时：

| 用户 ID | 平台 | 用途 |
|---------|------|------|
| `userA` | web | UI 操作 |
| `userA_api` | api | API 操作（同一账号，独立 token） |

```python
@pytest.mark.users({"userA": "web"})
class TestClass:
    def test_meeting_001(self, users):
        userA = users["userA"]
        userA_api = users["userA_api"]

        # API 数据准备
        userA_api.do_create_meeting("test")

        # UI 操作
        userA.do_login()
        userA.should_see_meeting("test")

        # API 数据清理（通过 hooks 自动执行）
```

### 8.4 与 UI AW 的区别

| 特性 | UI AW | API AW |
|------|-------|--------|
| 基类 | BaseAW | BaseApiAW |
| 依赖 | TestagentClient | requests.Session |
| 操作方式 | OCR/图像/坐标 | HTTP 请求 |
| Token | 无 | 自动管理 |
| 截图 | 支持 | 不支持 |

---

## 九、Skill 生成代码检查清单

当 testcase-coder Skill 生成代码时，必须确保：

- [ ] AW 文件命名符合 `{业务名}_aw.py` 格式
- [ ] AW 类命名符合 `{业务名}AW` 格式
- [ ] AW 方法以 `do_` 或 `should_` 开头
- [ ] AW 类继承 BaseAW，使用便捷方法
- [ ] 测试文件命名符合 `test_{功能}_{场景}_{编号}.py` 格式
- [ ] 测试类命名使用 `TestClass`
- [ ] 测试方法使用 `test_{文件名}`
- [ ] 所有类和方法有中文 docstring
- [ ] 测试方法通过 User 实例调用 AW 方法
- [ ] 测试用例使用 `@pytest.mark.users()` 标记声明用户需求

---

## 十、完整示例

### 10.1 AW 示例

```python
"""登录业务操作封装。"""

from aw.base_aw import BaseAW


class LoginAW(BaseAW):
    """登录业务操作封装。"""

    PLATFORM = "web"

    def do_navigate_to_login(self, url: str) -> None:
        """导航到登录页面。"""
        self.navigate(url)

    def do_login(self, username: str = None, password: str = None) -> None:
        """执行登录操作。

        步骤: 输入账号 → 输入密码 → 点击登录 → 同意隐私政策。

        Args:
            username: 用户名（可选，默认使用 user.account）。
            password: 密码（可选，默认使用 user.password）。
        """
        account = username or self.user.account
        pwd = password or self.user.password

        if not account or not pwd:
            raise ValueError("未提供账号密码")

        self.ocr_input("账号", account)
        self.ocr_input("密码", pwd)
        self.ocr_click("登录")
        self.ocr_click("同意")

    def should_login_success(self) -> None:
        """断言登录成功。"""
        self.ocr_wait("我的会议", timeout=5000)

    def should_show_error(self, error_msg: str) -> None:
        """断言显示错误提示。

        Args:
            error_msg: 期望的错误信息。
        """
        self.ocr_wait(error_msg, timeout=5000)
```

### 10.2 测试用例示例

```python
"""Web端登录成功测试用例。"""

import pytest


@pytest.mark.users({"userA": "web"})
class TestClass:
    """Web端登录成功测试。"""

    def test_login_success_001(self, users):
        """执行测试：正确账号密码登录，应登录成功。"""
        userA = users["userA"]

        # 直接通过 User 实例调用 AW 方法
        userA.do_login()
        userA.should_login_success()
```

### 10.3 多用户 + API 示例

```python
"""跨平台通话测试用例。"""

import pytest


@pytest.mark.users({"userA": "web", "userB": "windows"})
class TestClass:
    """跨平台通话测试。"""

    def test_cross_platform_call_001(self, users):
        """执行测试：Web呼叫Windows，应通话成功。"""
        userA = users["userA"]
        userB = users["userB"]
        userA_api = users["userA_api"]

        # API 数据准备
        userA_api.do_create_meeting("test")

        # UI 操作
        userA.do_login()
        userA.do_call(userB.account)

        userB.do_login()
        userB.should_receive_call()

        # API 数据清理（通过 hooks 自动执行）
```
