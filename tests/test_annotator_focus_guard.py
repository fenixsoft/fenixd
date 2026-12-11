"""annotator.js 焦点护栏回归：宿主页弹窗的 focus trap 不得夺走批注面板的输入焦点。

背景（fenix-ui-debug，2026-12-11 批注会话 dashboard-spec-detail）：dashboard
集成验证「打开完整视图」弹窗（antd 6 Modal）打开后，右下角批注面板 textarea
无法输入。根因：@rc-component/dialog 的 Panel 在弹窗可见时启用 focus trap
（@rc-component/util useLockFocus）——window 级 focusin 监听，焦点一旦落到
弹窗外就被拉回弹窗首个可聚焦元素。批注面板 textarea 获得焦点时 focusin 从
shadow tree 冒泡到 window，trap 立即夺走焦点，按键永远进不了 textarea。

本文件用真实浏览器（Chromium）复现 trap 的多种注册形态并钉死护栏行为：

  bubble   —— window 冒泡阶段 focusin（antd / @rc-component/util lockFocus）
  capture  —— document 捕获阶段 focusin（Radix FocusScope 形态：捕获监听
              先于事件到达面板，面板边界上的冒泡拦截拦不住）
  early    —— trap 监听先于批注器注册（页面 head 脚本即注册）
  delayed  —— document 冒泡阶段 focusout 后延时复查 activeElement、焦点在
              弹窗外即拉回（react-focus-lock 形态：只截面板自己的 focusin
              拦不住——焦点从弹窗元素移入面板时弹窗的 focusout 仍会触发复查）

并含两条边界：护栏只保护批注面板自身——页面自己的 trap 对面板外的页面元素
依然生效；attachShadow 不可用的光 DOM 降级形态同样受保护。

Playwright / Chromium 缺失时整文件 skip（不给无浏览器的回归环境引入硬依赖）；
浏览器与夹具服务器在模块内各复用一个实例（仓级单用例 10s 硬门，逐用例启动
浏览器会撞线）。
"""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
ANNOTATOR_JS = REPO_ROOT / "skills" / "fenix-prototype" / "assets" / "annotator.js"

# 夹具页对齐 uidebug 代理注入形态（uidebug_proxy.inject_into_html）：head 内
# 先设模式全局量，annotator.js 以 defer 注入。弹窗默认隐藏，__openDialog()
# 模拟用户点击打开弹窗——真实页面里 trap 在弹窗打开时才注册，晚于批注器
# 初始化；early 形态改为 head 脚本内立即注册。
#
# trap 脚本移植 @rc-component/util es/Dom/focus.js 的 lockFocus 核心：
# focusin 到达监听节点时，若 document.activeElement 不在弹窗内，就聚焦弹窗
# 可聚焦元素的首个（或此前记住的焦点元素）。容器 tabIndex=-1 按库内
# focusable() 口径不可聚焦，故首个可聚焦元素是弹窗内的关闭按钮。
FIXTURE_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<script>
window.__FENIX_ANNOTATOR_MODE__ = "uidebug";
window.__PROTO_FEEDBACK_ROUND__ = 1;
</script>
<script>
(function () {
  var MODE = "__MODE__";
  function syncFocus() {
    var dialog = document.getElementById("dialog");
    var active = document.activeElement;
    if (dialog === active || dialog.contains(active)) {
      window.__lastFocus = active;
      return;
    }
    var nodes = [dialog].concat([].slice.call(
      dialog.querySelectorAll("button,input,select,textarea,a[href]")));
    var list = nodes.filter(function (n) { return n.tabIndex >= 0; });
    var target = list.indexOf(window.__lastFocus) >= 0 ? window.__lastFocus : list[0];
    if (target) target.focus({ preventScroll: true });
  }
  window.__installTrap = function () {
    if (window.__trapInstalled) return;
    window.__trapInstalled = true;
    if (MODE === "bubble" || MODE === "early") window.addEventListener("focusin", syncFocus);
    if (MODE === "capture") document.addEventListener("focusin", syncFocus, true);
    if (MODE === "delayed") {
      document.addEventListener("focusout", function () { setTimeout(syncFocus, 0); });
    }
  };
  window.__openDialog = function () {
    document.getElementById("dialog").style.display = "block";
    window.__installTrap();
    syncFocus();
  };
  if (MODE === "early") window.__installTrap();
})();
</script>
<script src="/annotator.js" defer></script>
</head><body>
<input id="page-input" placeholder="page input outside dialog">
<div id="dialog" role="dialog" tabindex="-1"
     style="display:none;position:fixed;top:40px;left:40px;width:320px;height:160px;background:#eee">
  <button id="dlg-close" type="button">close</button>
  <input id="dlg-input">
</div>
</body></html>
"""

_TRAP_MODES = ("bubble", "capture", "early", "delayed")


class _FixtureHandler(BaseHTTPRequestHandler):
    """夹具伺服：annotator.js 实时读盘（每次用例取当前资产）、trap 夹具页、空批注列表。"""

    def do_GET(self):  # noqa: N802 — http.server 约定命名
        path = self.path.split("?", 1)[0]
        if path == "/annotator.js":
            self._respond(ANNOTATOR_JS.read_bytes(),
                          "application/javascript; charset=utf-8")
        elif path.strip("/") in _TRAP_MODES:
            html = FIXTURE_HTML.replace("__MODE__", path.strip("/"))
            self._respond(html.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/feedback":
            # uidebug 模式面板挂载时 GET 批注列表；夹具页路径不匹配 /uidebug/
            # 前缀，annotator 回落根路径端点
            self._respond(b'{"ok": true, "count": 0, "feedback": []}',
                          "application/json")
        else:
            self._respond(b"not found", "text/plain", status=404)

    def _respond(self, body, ctype, status=200):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):  # noqa: A003 — http.server 约定签名
        return  # 夹具请求不进测试输出


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FixtureHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield "http://127.0.0.1:{}".format(httpd.server_address[1])
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)


@pytest.fixture(scope="module")
def browser():
    if not ANNOTATOR_JS.is_file():
        pytest.skip("annotator.js 资产缺失：{}".format(ANNOTATOR_JS))
    sync_api = pytest.importorskip(
        "playwright.sync_api", reason="Playwright 未安装，跳过浏览器回归")
    try:
        manager = sync_api.sync_playwright().start()
        chromium = manager.chromium.launch()
    except Exception as exc:  # noqa: BLE001 — 缺浏览器/驱动一律降级 skip
        pytest.skip("Chromium 不可用，跳过浏览器回归：{}".format(exc))
    yield chromium
    chromium.close()
    manager.stop()


@pytest.fixture
def page(browser):
    context = browser.new_context()
    tab = context.new_page()
    # 仓级单用例 10s 硬门：Playwright 默认 30s 等待会让定位失败表现为超时
    # 转储而非断言失败，收紧到 5s 让失败以可读的定位错误浮出
    tab.set_default_timeout(5000)
    yield tab
    context.close()


def _open_dialog_under_trap(page, server, mode,
                            panel_selector="#fpa-root textarea.fpa-input"):
    """打开夹具页并弹出带 trap 的弹窗；panel_selector 区分 shadow / 光 DOM 形态
    （光 DOM 降级时 host 元素不挂载，面板直接挂 body）。"""
    page.goto("{}/{}/".format(server, mode))
    page.wait_for_selector(panel_selector)
    page.evaluate("window.__openDialog()")
    assert page.evaluate("!!window.__trapInstalled"), "夹具 trap 未注册"


def _type_into_panel(page, textarea_selector):
    textarea = page.locator(textarea_selector)
    textarea.click()
    textarea.press_sequentially("hello", delay=20)
    return textarea.input_value()


@pytest.mark.skipif(not ANNOTATOR_JS.is_file(), reason="annotator.js 资产缺失")
@pytest.mark.parametrize("mode", _TRAP_MODES)
def test_panel_textarea_keeps_input_under_focus_trap(page, server, mode):
    """弹窗 focus trap 生效时，批注面板 textarea 仍可输入且焦点留在面板内。"""
    _open_dialog_under_trap(page, server, mode)
    assert _type_into_panel(page, "#fpa-root textarea.fpa-input") == "hello"
    # shadow 形态下 activeElement 重定向为 host 元素
    assert page.evaluate("document.activeElement.id") == "fpa-root"


@pytest.mark.skipif(not ANNOTATOR_JS.is_file(), reason="annotator.js 资产缺失")
def test_light_dom_fallback_panel_keeps_input_under_focus_trap(page, server):
    """attachShadow 不可用时光 DOM 降级形态（面板直接挂 body）同样受保护。"""
    page.add_init_script(
        "Object.defineProperty(Element.prototype, 'attachShadow', "
        "{value: undefined, configurable: true});")
    _open_dialog_under_trap(page, server, "bubble",
                            panel_selector=".fpa-panel textarea.fpa-input")
    assert _type_into_panel(page, ".fpa-panel textarea.fpa-input") == "hello"
    assert page.evaluate(
        "document.activeElement.classList.contains('fpa-input')")


@pytest.mark.skipif(not ANNOTATOR_JS.is_file(), reason="annotator.js 资产缺失")
@pytest.mark.parametrize("mode", _TRAP_MODES)
def test_page_focus_trap_still_holds_for_non_panel_elements(page, server, mode):
    """护栏只保护批注面板：页面自己的 trap 对面板外的页面元素照常生效。"""
    _open_dialog_under_trap(page, server, mode)
    page.evaluate("document.getElementById('page-input').focus()")
    page.wait_for_timeout(100)  # 延时复查型 trap 在下一拍才拉回焦点
    assert page.evaluate("!!document.activeElement.closest('#dialog')"), \
        "页面 focus trap 被护栏误伤：弹窗外页面元素拿到了焦点"
