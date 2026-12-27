"""debug 模式分步截图报告测试。"""

import base64

from common.debug_report import generate_debug_report


def _shot(tag: str) -> str:
    """一段超过最短长度判定的"截图" base64。"""
    return tag * 120


def _aw_log(user, method, parent, shot="", fail=False, duration=100):
    """构造一条原子操作日志；shot 给值时按成功/失败分别放到动作结果或失败截图。"""
    result = {"status": "failed" if fail else "success", "actions": [{"action_type": method}]}
    if shot:
        if fail:
            result["error_screenshot"] = shot
        else:
            result["actions"][0]["screenshot"] = shot
    if fail:
        result["error"] = "Text not found: 会议"
    return {
        "time": "10:00:00.000",
        "type": "aw_call",
        "aw_name": "LoginAW",
        "method": method,
        "args": {"user_key": user, "user_name": "张三", "user_ip": "127.0.0.1", "text": method},
        "success": not fail,
        "result": result,
        "duration_ms": duration,
        "parent_call_id": parent,
        "parent_aw": "LoginAW.do_login",
        "parent_display": "执行登录",
    }


def _biz_log(call_id, method, display):
    """构造一条业务方法日志（分组头）。"""
    return {
        "time": "10:00:00.000",
        "type": "aw_call",
        "aw_name": "LoginAW",
        "method": method,
        "display_name": display,
        "is_business_method": True,
        "call_id": call_id,
        "args": {"user_key": "userA", "user_name": "张三", "user_ip": "127.0.0.1"},
        "success": True,
        "result": {},
        "duration_ms": 300,
    }


_LOGS = [
    {"time": "09:59:59.000", "type": "step", "step": "申请用户资源", "detail": '{"userA": {"ip": "127.0.0.1"}}'},
    _biz_log("c1", "do_login", "执行登录"),
    _aw_log("userA", "ocr_wait", "c1", shot=_shot("a")),
    _aw_log("userA", "ocr_input", "c1", shot=_shot("b")),
    # 没有截图的步骤（如旧版 Worker）显示占位块
    _aw_log("userA", "ocr_click", "c1"),
    # parallel 成功场景：没有组头日志，靠子操作的父级信息归组
    _aw_log("userA", "ocr_wait", "c2", shot=_shot("c"), fail=True),
    # worker_call / screenshot 日志不进时间线
    {"time": "10:00:05.000", "type": "worker_call", "api": "task/execute", "params": {}, "response": {}},
    {"time": "10:00:06.000", "type": "screenshot", "user_key": "userB", "base64": _shot("z")},
]

_USER_DETAILS = {
    "userA": {"name": "张三", "ip": "127.0.0.1", "account": "acc", "device_sn": "",
              "platform": "windows", "display_platform": "windows", "is_api": False},
}


def _generate(tmp_path, logs=None, **kwargs):
    return generate_debug_report(
        report_dir=tmp_path,
        case_name="test_debug_001",
        case_title="调试报告示例",
        logs=_LOGS if logs is None else logs,
        duration_ms=2345,
        status=kwargs.pop("status", "failed"),
        error_msg=kwargs.pop("error_msg", "ocr_wait 执行失败"),
        user_details=_USER_DETAILS,
        **kwargs,
    )


def test_writes_html_and_shot_files(tmp_path):
    """截图落盘为 jpg，HTML 用相对路径引用，返回 HTML 路径。"""
    report_path = _generate(tmp_path)

    assert report_path == tmp_path / "test_debug_001.debug.html"
    assert report_path.exists()
    shots_dir = tmp_path / "test_debug_001.debug"
    assert sorted(p.name for p in shots_dir.iterdir()) == [
        "001_userA_ocr_wait.jpg",
        "002_userA_ocr_input.jpg",
        "003_userA_ocr_wait.jpg",
    ]
    # 文件内容就是解码后的截图
    assert (shots_dir / "001_userA_ocr_wait.jpg").read_bytes() == base64.b64decode(_shot("a"))

    html = report_path.read_text(encoding="utf-8")
    assert "test_debug_001.debug/001_userA_ocr_wait.jpg" in html
    assert "test_debug_001.debug/002_userA_ocr_input.jpg" in html
    assert "test_debug_001.debug/003_userA_ocr_wait.jpg" in html


def test_steps_without_screenshot_show_placeholder(tmp_path):
    html = _generate(tmp_path).read_text(encoding="utf-8")

    assert html.count('class="noshot"') == 1
    # 4 条原子操作、3 张截图
    assert "步骤 4" in html and "截图 3" in html


def test_group_cover_is_last_shot_of_step(tmp_path):
    """每个业务步骤的封面取该步骤最后一张截图。"""
    html = _generate(tmp_path).read_text(encoding="utf-8")

    assert html.count('class="cover"') == 2
    # c1 组最后一张是 ocr_input；c2 组只有失败截图那一张
    assert 'class="cover" href="test_debug_001.debug/002_userA_ocr_input.jpg"' in html
    assert 'class="cover" href="test_debug_001.debug/003_userA_ocr_wait.jpg"' in html


def test_failed_step_is_marked_with_error(tmp_path):
    html = _generate(tmp_path).read_text(encoding="utf-8")

    assert html.count('class="tile fail"') == 1
    assert "Text not found: 会议" in html
    assert html.count('<section class="card fail"') == 1


def test_header_and_user_chips(tmp_path):
    html = _generate(tmp_path).read_text(encoding="utf-8")

    assert '<span class="badge failed">失败</span>' in html
    assert '<h1>调试报告示例</h1>' in html
    assert "耗时 2.3s" in html
    assert '<div class="errbox">ocr_wait 执行失败</div>' in html
    assert 'data-user="userA"' in html and "userA · 张三 · Windows" in html
    assert '<button class="chip on" data-user="">全部</button>' in html


def test_passed_report_has_no_error_box(tmp_path):
    html = _generate(tmp_path, status="passed", error_msg="").read_text(encoding="utf-8")

    assert '<span class="badge passed">通过</span>' in html
    assert '<div class="errbox">' not in html


def test_phase_and_non_timeline_logs(tmp_path):
    """阶段分隔条显示步骤名；worker_call / screenshot 日志不产生任何内容。"""
    html = _generate(tmp_path).read_text(encoding="utf-8")

    assert '<div class="phase"' in html and "申请用户资源" in html
    assert "_shot" not in html
    assert "userB" not in html


def test_invalid_base64_is_treated_as_no_screenshot(tmp_path):
    """解不出图片的记录按无截图处理，不中断报告生成。"""
    logs = [_aw_log("userA", "ocr_wait", "c1", shot="这不是base64" * 20)]

    report_path = _generate(tmp_path, logs=logs)

    html = report_path.read_text(encoding="utf-8")
    assert html.count('class="noshot"') == 1
    assert "截图 0" in html
    assert not (tmp_path / "test_debug_001.debug").exists()


def test_empty_logs(tmp_path):
    html = _generate(tmp_path, logs=[]).read_text(encoding="utf-8")

    assert "步骤 0" in html and "截图 0" in html
    assert not (tmp_path / "test_debug_001.debug").exists()


def test_non_ascii_case_name_is_quoted_in_urls(tmp_path):
    """中文用例名：目录与文件名保持原样，页面里的引用做 URL 编码。"""
    report_path = generate_debug_report(
        report_dir=tmp_path,
        case_name="测试_登录_001",
        logs=[_aw_log("userA", "ocr_wait", "c1", shot=_shot("a"))],
    )

    assert report_path == tmp_path / "测试_登录_001.debug.html"
    assert (tmp_path / "测试_登录_001.debug" / "001_userA_ocr_wait.jpg").exists()
    html = report_path.read_text(encoding="utf-8")
    assert "%E6%B5%8B%E8%AF%95_%E7%99%BB%E5%BD%95_001.debug/001_userA_ocr_wait.jpg" in html


def test_user_data_is_escaped(tmp_path):
    """用户数据里的 HTML 片段必须转义。"""
    logs = [_biz_log("c1", "do_login", "<img src=x onerror=alert(1)>")]
    logs[0]["args"]["user_key"] = 'userA"><script>'

    html = _generate(tmp_path, logs=logs).read_text(encoding="utf-8")

    assert "<img src=x onerror=alert(1)>" not in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html
    assert "<script>alert" not in html
