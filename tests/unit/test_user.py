"""User 用户键与平台用户属性共存测试。

背景：平台下发的用户属性 JSON 可能自带 user_id。框架的用户键曾也叫
user_id，构造 User 时 **extra 展开会与之冲突（multiple values for
keyword argument 'user_id'）。框架改用 user_key 后，两者必须能同时存在。
"""

from common.user import User
from common.user_manager import UserManager


def test_platform_user_id_attribute_does_not_conflict():
    """平台属性带 user_id 时，用户键与平台 user_id 互不覆盖。"""
    user = User(
        user_key="userA",
        platform="api",
        ip="127.0.0.1",
        port=8080,
        account="acc-1",
        **{"user_id": "p-10086", "email": "a@b.c"},
    )

    assert user.user_key == "userA"
    assert user.user_id == "p-10086"  # 平台属性，经 extra 透传
    assert user.email == "a@b.c"


def test_platform_user_id_in_apply_response_goes_to_extra():
    """资源申请响应里的 user_id 收进 extra，不占用用户键。"""
    manager = UserManager(config={"resource_manager": {}})

    resources = manager._parse_response(
        {
            "data": {
                "userA": {
                    "id": "m-1",
                    "ip": "1.2.3.4",
                    "port": 8080,
                    "device_type": "web",
                    "user_id": "p-10086",
                }
            }
        },
        {"userA": "web"},
    )

    assert resources["userA"].user_key == "userA"
    assert resources["userA"].extra["user_id"] == "p-10086"
