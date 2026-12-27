"""debug 模式的分步截图报告。

用例以 debug 模式执行时，每个原子操作成功后 Worker 补一张整屏截图（见
BaseAW._mark_debug_screenshot）。本模块在用例结束后把这些截图落盘，并生成一份按
业务步骤分组的报告，用来看完整的操作流程。

产物：<用例名>.debug.html + 同名目录 <用例名>.debug/（原图）。页面用相对路径引用
图片、不内嵌 base64：几十张全尺寸截图内嵌会让 HTML 膨胀到十几 MB，而调试报告只在
本地看。正常报告不受影响，这是额外生成的一份。

分组复用正常报告的 HTMLReportGenerator._build_timeline：业务步骤卡片 → 原子操作，
无归属的原子操作归入"直接操作"组，与正常报告看到的分组一致。
"""

import base64
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from common.report_generator import HTMLReportGenerator, _esc

# 截图 base64 的最短长度：低于它视为没有截图（与正常报告的判定一致）
_MIN_IMAGE_LEN = 100

# 文件名里只保留这些字符，其余（中文、空格、符号）统一替换成下划线
_UNSAFE_FILENAME_CHARS = re.compile(r"[^A-Za-z0-9_-]+")


def _is_image(value: Any) -> bool:
    """判断值是否是一段截图 base64。"""
    return isinstance(value, str) and len(value) > _MIN_IMAGE_LEN


def _row_shot(result: Any) -> str:
    """取一条原子操作记录上的截图：优先动作后截图，其次失败截图；没有返回空串。"""
    if not isinstance(result, dict):
        return ""
    actions = result.get("actions")
    if isinstance(actions, list):
        for action in reversed(actions):
            if isinstance(action, dict) and _is_image(action.get("screenshot")):
                return action["screenshot"]
    error_screenshot = result.get("error_screenshot")
    return error_screenshot if _is_image(error_screenshot) else ""


class _DebugReportBuilder:
    """遍历时间线：截图落盘、编号，拼出报告正文。"""

    def __init__(self, report_dir: Path, case_name: str) -> None:
        self.shots_dir = report_dir / f"{case_name}.debug"
        self.shots_dir_name = f"{case_name}.debug"
        # 已渲染的原子操作数
        self.step_no = 0
        # 灯箱导航顺序：[(图片下标, 相对路径, 说明)]，图片下标即写入顺序
        self.gallery: List[Tuple[int, str, str]] = []

    # ── 截图落盘 ─────────────────────────────────────────

    def _write_shot(self, row: Dict[str, Any]) -> Optional[str]:
        """把记录上的截图写成文件，返回页面可用的相对路径；没有截图或写失败返回 None。"""
        data = _row_shot(row.get("result"))
        if not data:
            return None
        try:
            image_bytes = base64.b64decode(data)
        except (ValueError, TypeError):
            return None
        if not image_bytes:
            return None

        args = row.get("args") if isinstance(row.get("args"), dict) else {}
        stem = "_".join(
            _UNSAFE_FILENAME_CHARS.sub("_", str(part)).strip("_")
            for part in (args.get("user_key") or "user", row.get("method") or "step")
        )
        filename = f"{len(self.gallery) + 1:03d}_{stem}.jpg"
        try:
            self.shots_dir.mkdir(parents=True, exist_ok=True)
            (self.shots_dir / filename).write_bytes(image_bytes)
        except OSError:
            return None
        return f"{quote(self.shots_dir_name)}/{quote(filename)}"

    # ── 渲染 ─────────────────────────────────────────────

    def _shot_link(self, row: Dict[str, Any], caption: str, css_class: str) -> str:
        """截图落盘并生成可点击放大的链接；没有截图返回空串。"""
        rel = self._write_shot(row)
        if not rel:
            return ""
        index = len(self.gallery)
        self.gallery.append((index, rel, caption))
        return (
            f'<a class="{css_class}" href="{rel}" data-idx="{index}" data-cap="{_esc(caption)}">'
            f'<img src="{rel}" loading="lazy" alt=""></a>'
        )

    def render_tile(self, row: Dict[str, Any]) -> str:
        """一条记录 → 缩略图块（无截图时为占位块；AW 日志为一行提示）。"""
        if row.get("type") == "aw_log":
            message = str(row.get("message", ""))
            return f'<div class="log-note" title="{_esc(message)}">{_esc(message)}</div>'

        self.step_no += 1
        number = self.step_no
        result = row.get("result") if isinstance(row.get("result"), dict) else {}
        success = row.get("success", True)
        method = str(row.get("method", ""))
        if row.get("is_business_method") and row.get("display_name"):
            args_text = str(row["display_name"])
        else:
            args = row.get("args") if isinstance(row.get("args"), dict) else {}
            args_text = HTMLReportGenerator._format_args_inline(args)
        caption = f"#{number} {method} {args_text}".strip()

        parts = [f'<figure class="tile{"" if success else " fail"}">']
        shot = self._shot_link(row, caption, "shot")
        parts.append(shot if shot else '<div class="noshot">无截图</div>')
        parts.append(
            '<figcaption>'
            f'<span class="no">#{number}</span> {_esc(method)}'
            f'<span class="args">{_esc(args_text)}</span>'
            f'<span class="dur">{HTMLReportGenerator._format_duration(row.get("duration_ms", 0))}</span>'
            '</figcaption>'
        )
        error = str(result.get("error") or "")
        if not success and error:
            parts.append(f'<div class="terr" title="{_esc(error)}">{_esc(error)}</div>')
        parts.append("</figure>")
        return "".join(parts)

    def render_group(self, group: Dict[str, Any]) -> str:
        """业务步骤卡片：头部 + 封面（本步骤最后一张截图）+ 原子操作缩略图条 + 嵌套子步骤。"""
        user_key = str(group.get("user_key") or "")
        ok = bool(group.get("ok", True))
        shots_before = len(self.gallery)

        strip = "".join(self.render_tile(row) for row in group.get("rows", []))
        children = "".join(self.render_group(child) for child in group.get("children", []))

        # 封面取本组（含嵌套子组）最后一张截图
        cover = ""
        if len(self.gallery) > shots_before:
            index, rel, caption = self.gallery[-1]
            cover = (
                f'<a class="cover" href="{rel}" data-idx="{index}" data-cap="{_esc(caption)}">'
                f'<img src="{rel}" loading="lazy" alt=""></a>'
            )

        header = (
            '<header class="card-hd">'
            f'<span class="udot" style="background:{HTMLReportGenerator._get_user_color(user_key)}"></span>'
            f'<span class="utag">{_esc(user_key or "-")}</span>'
            f'<span class="gtitle">{_esc(group.get("title", ""))}</span>'
            f'<span class="gmethod">{_esc(group.get("method_label", ""))}</span>'
            f'<span class="gstat">{"✔" if ok else "✘"}</span>'
            f'<span class="gdur">{HTMLReportGenerator._format_duration(group.get("duration_ms", 0))}</span>'
            '</header>'
        )
        classes = "card" + ("" if ok else " fail") + (" nested" if group.get("nested") else "")
        return (
            f'<section class="{classes}" data-user="{_esc(user_key)}">'
            f'{header}{cover}<div class="strip">{strip}</div>{children}</section>'
        )

    def render_timeline(self, timeline: List[Dict[str, Any]]) -> str:
        """时间线条目：阶段分隔条 / 错误条 / 业务步骤卡片。"""
        parts: List[str] = []
        for entry in timeline:
            kind = entry.get("kind")
            if kind == "phase":
                log = entry.get("log", {})
                detail = str(log.get("detail") or "")[:300]
                parts.append(f'<div class="phase" title="{_esc(detail)}">{_esc(log.get("step", ""))}</div>')
            elif kind == "error":
                # 单行摘要，全文在悬停提示里（页面顶部的错误框已有完整内容）
                error = str(entry.get("log", {}).get("error", ""))
                parts.append(f'<div class="errbar" title="{_esc(error)}">{_esc(error)}</div>')
            elif kind == "group":
                parts.append(self.render_group(entry))
        return "".join(parts)


def _collect_users(timeline: List[Dict[str, Any]], user_details: Dict[str, Dict[str, Any]]) -> List[str]:
    """报告里出现的用户键：user_details 的顺序在前，卡片里出现而明细里没有的排在其后。"""
    users = list(user_details.keys())
    for group in timeline:
        if group.get("kind") != "group":
            continue
        for item in HTMLReportGenerator._iter_group_tree(group):
            user_key = str(item.get("user_key") or "")
            if user_key and user_key not in users:
                users.append(user_key)
    return users


def _user_chip(user_key: str, detail: Dict[str, Any]) -> str:
    """用户筛选按钮：userA · 姓名 · 设备类型。"""
    parts = [user_key]
    if detail.get("name"):
        parts.append(str(detail["name"]))
    if detail.get("display_platform"):
        parts.append(HTMLReportGenerator._format_platform(detail["display_platform"]))
    return (
        f'<button class="chip" data-user="{_esc(user_key)}" '
        f'style="--dot:{HTMLReportGenerator._get_user_color(user_key)}">{_esc(" · ".join(parts))}</button>'
    )


_CSS = """\
:root{--bg:#f6f7f9;--card:#fff;--line:#e5e7eb;--text:#111827;--muted:#6b7280;--fail:#dc2626;--ok:#16a34a}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.hd{position:sticky;top:0;z-index:5;background:#fff;border-bottom:1px solid var(--line);padding:12px 20px}
.hd-top{display:flex;align-items:center;gap:10px}
.badge{padding:2px 10px;border-radius:999px;font-weight:600;color:#fff}
.badge.passed{background:var(--ok)}.badge.failed{background:var(--fail)}
h1{font-size:18px;margin:0}
.meta{color:var(--muted);margin-top:4px}
.chips{margin-top:8px;display:flex;gap:6px;flex-wrap:wrap}
.chip{border:1px solid var(--line);background:#fff;border-radius:999px;padding:2px 10px 2px 8px;cursor:pointer;color:var(--text);font:inherit}
.chip::before{content:"";display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--dot,#9ca3af);margin-right:6px}
.chip.on{background:#111827;color:#fff;border-color:#111827}
.errbox{margin:12px 20px 0;border:1px solid #fecaca;background:#fef2f2;color:#991b1b;border-radius:8px;padding:10px 12px;white-space:pre-wrap;max-height:140px;overflow:auto}
main{padding:12px 20px 40px;display:flex;flex-direction:column;gap:10px}
.phase{color:var(--muted);font-size:12px;display:flex;align-items:center;gap:8px;margin-top:6px}
.phase::before,.phase::after{content:"";flex:1;border-top:1px dashed var(--line)}
.errbar{border:1px solid #fecaca;background:#fef2f2;color:#991b1b;border-radius:8px;padding:6px 12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px}
.card.fail{border-color:#fecaca}
.card.nested{margin-top:8px;margin-left:16px}
.card.dim{opacity:.25}
.card-hd{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.udot{width:10px;height:10px;border-radius:50%;display:inline-block;flex:none}
.utag{font-weight:600}
.gtitle{font-weight:600}
.gmethod{color:var(--muted);font-size:12px}
.gstat{margin-left:auto}
.card:not(.fail) .gstat{color:var(--ok)}.card.fail .gstat{color:var(--fail)}
.gdur{color:var(--muted);font-size:12px}
.cover{display:block;margin-top:8px;border-radius:8px;overflow:hidden;background:#111;max-width:640px}
.cover img{display:block;width:100%;max-height:360px;object-fit:contain}
.strip{display:flex;gap:8px;overflow-x:auto;padding-top:8px}
.tile{margin:0;flex:0 0 220px;border:1px solid var(--line);border-radius:8px;overflow:hidden;background:#fafafa}
.tile.fail{border-color:var(--fail)}
.shot{display:block;height:124px;background:#111}
.shot img{width:100%;height:100%;object-fit:contain;display:block}
.noshot{height:124px;display:flex;align-items:center;justify-content:center;color:var(--muted);font-size:12px;
background:repeating-linear-gradient(45deg,#f3f4f6,#f3f4f6 8px,#e5e7eb 8px,#e5e7eb 9px)}
figcaption{padding:6px 8px;font-size:12px;display:flex;gap:6px;align-items:baseline}
.no{color:var(--muted);font-weight:600}
.args{color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1}
.dur{color:var(--muted)}
.terr{padding:0 8px 6px;color:var(--fail);font-size:12px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.log-note{flex:0 0 220px;align-self:stretch;display:flex;align-items:center;padding:8px;border:1px dashed var(--line);
border-radius:8px;color:var(--muted);font-size:12px;overflow:hidden}
.lb{position:fixed;inset:0;z-index:20;background:rgba(0,0,0,.92);display:flex;flex-direction:column;align-items:center;justify-content:center}
.lb[hidden]{display:none}
.lb img{max-width:96vw;max-height:86vh;object-fit:contain}
.lb-cap{color:#e5e7eb;margin-top:8px}
.lb-hint{color:#9ca3af;font-size:12px;margin-top:4px}
.lb button{position:absolute;top:12px;right:12px;background:transparent;border:1px solid #6b7280;color:#e5e7eb;
border-radius:6px;padding:4px 10px;cursor:pointer;font:inherit}
"""

_JS = """\
(function () {
  var links = Array.prototype.slice.call(document.querySelectorAll('[data-idx]'));
  var byIdx = {};
  links.forEach(function (el) { byIdx[el.getAttribute('data-idx')] = el; });
  // 灯箱只在原子操作的缩略图之间切换（封面是其中某一张的放大入口）
  var order = links.filter(function (el) { return el.classList.contains('shot'); })
    .map(function (el) { return el.getAttribute('data-idx'); });
  var lb = document.getElementById('lb');
  var img = document.getElementById('lb-img');
  var cap = document.getElementById('lb-cap');
  var cur = -1;

  function show(i) {
    var el = byIdx[order[i]];
    if (!el) { return; }
    cur = i;
    img.src = el.getAttribute('href');
    cap.textContent = el.getAttribute('data-cap') || '';
  }
  function open(idx) {
    var i = order.indexOf(idx);
    if (i < 0) { return; }
    show(i);
    lb.hidden = false;
  }
  function close() { lb.hidden = true; }

  document.addEventListener('click', function (e) {
    var el = e.target.closest('[data-idx]');
    if (el) { e.preventDefault(); open(el.getAttribute('data-idx')); }
  });
  document.addEventListener('keydown', function (e) {
    if (lb.hidden) { return; }
    if (e.key === 'Escape') { close(); }
    else if (e.key === 'ArrowRight') { show((cur + 1) % order.length); }
    else if (e.key === 'ArrowLeft') { show((cur - 1 + order.length) % order.length); }
  });
  lb.addEventListener('click', function (e) {
    if (e.target === lb || e.target.id === 'lb-close') { close(); }
  });

  var chips = Array.prototype.slice.call(document.querySelectorAll('.chip'));
  var cards = Array.prototype.slice.call(document.querySelectorAll('.card'));
  chips.forEach(function (chip) {
    chip.addEventListener('click', function () {
      chips.forEach(function (c) { c.classList.remove('on'); });
      chip.classList.add('on');
      var user = chip.getAttribute('data-user');
      cards.forEach(function (card) {
        card.classList.toggle('dim', !!user && card.getAttribute('data-user') !== user);
      });
    });
  });
})();
"""


def generate_debug_report(
    report_dir: Path,
    case_name: str,
    case_title: str = "",
    logs: Optional[List[Dict[str, Any]]] = None,
    duration_ms: int = 0,
    status: str = "passed",
    error_msg: str = "",
    user_details: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Path:
    """生成分步截图报告，返回 HTML 文件路径。

    Args:
        report_dir: 报告目录（正常报告所在目录）。
        case_name: 用例名，用作报告文件名和图片目录名。
        case_title: 用例标题。
        logs: ReportLogger 收集的日志。
        duration_ms: 用例耗时。
        status: "passed" 或 "failed"。
        error_msg: 失败信息。
        user_details: 报告用户明细（conftest._build_report_user_details 的返回值）。
    """
    user_details = user_details or {}
    report_dir = Path(report_dir)
    builder = _DebugReportBuilder(report_dir, case_name)
    timeline = HTMLReportGenerator._build_timeline(list(logs or []))
    body = builder.render_timeline(timeline)

    passed = status == "passed"
    chips = ['<button class="chip on" data-user="">全部</button>']
    chips.extend(
        _user_chip(user_key, user_details.get(user_key, {}))
        for user_key in _collect_users(timeline, user_details)
    )
    error_box = f'<div class="errbox">{_esc(error_msg)}</div>' if error_msg else ""
    html = (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
        "<title>调试报告 · " + _esc(case_name) + "</title>\n"
        f"<style>{_CSS}</style>\n</head>\n<body>\n"
        '<header class="hd">\n'
        '<div class="hd-top">'
        f'<span class="badge {"passed" if passed else "failed"}">{"通过" if passed else "失败"}</span>'
        f"<h1>{_esc(case_title or case_name)}</h1></div>\n"
        '<div class="meta">分步截图报告 · 用例 <code>' + _esc(case_name) + "</code>"
        f" · 步骤 {builder.step_no} · 截图 {len(builder.gallery)}"
        f" · 耗时 {HTMLReportGenerator._format_total_duration(duration_ms)}</div>\n"
        '<div class="chips">' + "".join(chips) + "</div>\n"
        "</header>\n"
        f"{error_box}\n"
        f"<main>{body}</main>\n"
        '<div class="lb" id="lb" hidden>\n<img id="lb-img" alt="">\n'
        '<div class="lb-cap" id="lb-cap"></div>\n'
        '<div class="lb-hint">← → 切换步骤 · Esc 关闭</div>\n'
        '<button id="lb-close" type="button">关闭</button>\n</div>\n'
        f"<script>{_JS}</script>\n"
        "</body>\n</html>\n"
    )

    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / f"{case_name}.debug.html"
    report_path.write_text(html, encoding="utf-8")
    return report_path
