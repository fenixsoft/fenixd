"""help_routes.py — H8 help docs。

原为 DashboardHandler 的路由方法（`core/dashboard/server.py`），
原样搬移为 mixin（方法体零改动）。

D5 约定：各组方法采用 mixin 模式，DashboardHandler 继承各组 mixin。
"""

from __future__ import annotations

import errno
import json
import logging
import re
import threading
from pathlib import Path

logger = logging.getLogger("fenixd.dashboard.routes.help_routes")

# 反馈结论枚举（expand-help-docs-coverage-ux 3.4 / design D3）：白名单外的
# verdict 一律 400，不做模糊接受
HELP_FEEDBACK_VERDICTS = ("useful", "useless")
# 可选文字长度上限（字符数，超长 400 不截断——截断会让读者以为写全了）
HELP_FEEDBACK_COMMENT_MAX = 500

# 图片响应体积上限（code-review 170ca14b5de0：read_bytes 全量读入内存前的
# 防御性上限——docs/help 误放超大图片或被软链到超大文件时不至于一次性占满
# 内存；正常帮助图片远低于此量级）。超限 413，不读不写。
HELP_IMAGE_MAX_BYTES = 10 * 1024 * 1024

# 反馈 jsonl 机会性轮转阈值（code-review f5cee87cf224：追加写无消费面也无
# 容量约束，长期使用会无限膨胀；写入前超限则改名 .1 单代保留——旧 .1 直接
# 覆盖，轮转失败不阻塞本次反馈落盘）。
HELP_FEEDBACK_ROTATE_BYTES = 5 * 1024 * 1024

# 反馈文件追加写互斥锁：多 HTTP 线程并发提交时行内容不得交织（jsonl 单行
# 完整性靠「整行一次 write + 进程内锁串行」保证；跨进程不互斥——反馈只有
# dashboard 单写者，与 admin_alerts 等运行时面惯例一致）
_FEEDBACK_WRITE_LOCK = threading.Lock()


class H8HelpRoutesMixin:
    """H8 help docs。"""

    @staticmethod
    def _help_doc_title(content: str) -> str:
        """从 Markdown 原文解析首个一级标题（# 行）作为文档标题。

        兼容「#标题」「#\t标题」等无空格 ATX 变体（code-review fcff933f40ad）；
        ## 及更深层级不视为一级标题。围栏代码块（```/~~~，行首或缩进≤3 空格，
        开头可带语言标注）内的行不参与标题匹配，避免 `# install` 之类代码注释
        被误认为文档标题（code-review 69c2b5524b13）。缩进代码块（缩进≥4 空格的
        非空行）同样不参与匹配（code-review 1aed8324cfe7）。无一级标题时回退为
        去后缀文件名，保证清单端点始终有可展示标题。
        """
        in_fence = False
        fence_marker = ""
        in_indented_code = False
        for line in content.splitlines():
            # 围栏判定（常见形态，非完整 CommonMark）：缩进≤3 空格的 ``` / ~~~ 行；
            # 围栏内仅同符号围栏行可闭合，异符号行视为代码内容
            # 行首 tab 按 4 空格折算（CommonMark 口径，code-review
            # b8e98b7e9e25）：lstrip(" ") 不剥 tab，tab 缩进的代码注释行
            # indent 恒 0，绕过缩进代码态被下方正则误判为文档一级标题
            expanded = line.expandtabs(4)
            bare = expanded.lstrip(" ")
            indent = len(expanded) - len(bare)
            if indent <= 3 and bare.startswith(("```", "~~~")):
                marker = bare[:3]
                if not in_fence:
                    in_fence, fence_marker = True, marker
                elif marker == fence_marker:
                    in_fence, fence_marker = False, ""
                continue
            if in_fence:
                continue
            # 缩进代码块判定（code-review 1aed8324cfe7）：缩进≥4 空格的非空行
            # 进入代码态，首个非缩进（<4）非空行退出；简化处理（非完整
            # CommonMark）：空行不打断代码态。态内行不参与标题匹配，避免
            # 「    # install foo」之类缩进代码注释被误认为文档标题
            if bare.strip():
                in_indented_code = indent >= 4
            if in_indented_code:
                continue
            # code-review fcff933f40ad：#(?!#) 排除 ## 及更深层级，\s* 兼容无空格写法
            m = re.match(r"#(?!#)\s*(.+)", line.strip())
            if m:
                return m.group(1).strip()
        return ""


    def _api_help_docs(self) -> dict:
        """GET /api/help/docs

        列出框架仓库 docs/help/ 下全部合法 .md 文档（根级与一层组目录；超深
        路径跳过，与 _api_help_doc 段数上限一致），返回 [{name, title, group}]。
        - name 为相对 docs/help/ 的 POSIX 路径（如 guides/07-governance-safeguards.md）
        - group 取路径首段目录名；根级文档（README.md / install.md）为空字符串
        - 按 HELP_DOC_ORDER 显式顺序（阅读动线，与文件名字典序无关）；
          未列入清单的文档按相对路径字典序追加在末尾（README.md 在顺序表首位）
        - 目录缺失 / 为空 → 空列表（前端空态）
        - 非 .md 文件跳过不计入清单
        """
        from core.dashboard import server as _server_mod  # noqa: E402 — D3
        help_dir = _server_mod.HELP_DOCS_DIR.resolve()
        if not help_dir.is_dir():
            return {"docs": []}
        try:
            files = sorted(p for p in help_dir.rglob("*.md") if p.is_file())
        except OSError as exc:
            # 枚举失败可达：pathlib 的 is_file() 只吞 ENOENT/ENOTDIR/EBADF/
            # ELOOP，EACCES/EIO 会直接上抛（同 watcher._is_dir 固化的结论）。
            # 仍按空清单降级（「暂无帮助文档」空态契约不变），但留痕以便从
            # 日志反推，对齐 knowledge_routes 的枚举容错口径
            logger.warning("help docs 目录枚举失败: %s", exc)
            return {"docs": []}
        docs = []
        # code-review b32643bc6058：循环体内唯一 OSError 源（read_text）已在内层
        # 捕获并回退空标题，包住循环收集段的 except OSError 不可达，且一旦命中
        # 会把已收集的 docs 吞成空列表，与「目录缺失/为空才返回空列表」契约
        # 不符，故不设。（上方枚举段的 except OSError 是另一回事：EACCES/EIO
        # 等会穿透 is_file 的吞错白名单，该分支可达，见其降级留痕注释）
        for f in files:
            rel = f.relative_to(help_dir).as_posix()
            if not _server_mod.HELP_DOC_NAME_RE.match(rel):
                continue
            # code-review b4c3a8421e64：段数上限与 _api_help_doc 对齐（非 en 覆盖层
            # 最多两段），跳过超深路径，避免列入清单却读取恒 400
            if len(rel.split("/")) > 2:
                continue
            # 英文覆盖层 docs/help/en/<同名路径>（bilingual-help-docs）：不进清单（清单只
            # 登记基础路径，前端按界面语言取 en/ 前缀内容），其 H1 以 title_en 随基础条目下发
            if rel.split("/", 1)[0] == "en":
                continue
            # code-review f167bd17ac98：归属校验与 _api_help_doc 对齐——rglob/
            # is_file() 跟随软链，指向 docs/help 外的软链文档会被 fetch 端点
            # 400 拒绝，不得出现在清单里（否则标题泄露外部文件首行且清单/读取
            # 行为不一致）。resolve 失败的条目（如悬空/环软链）同样跳过。
            try:
                resolved = f.resolve()
            except OSError:
                continue
            if not resolved.is_relative_to(help_dir):
                continue
            title = ""
            try:
                title = self._help_doc_title(f.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                title = ""
            # 组标识取路径首段目录名（restructure-help-docs-ia D5）；根级文档为空串
            group = rel.split("/", 1)[0] if "/" in rel else ""
            entry = {"name": rel, "title": title or rel[:-3], "group": group}
            en_file = help_dir / "en" / rel
            if en_file.is_file():
                try:
                    entry["title_en"] = self._help_doc_title(
                        en_file.read_text(encoding="utf-8", errors="replace")) or (title or rel[:-3])
                except OSError:
                    entry["title_en"] = title or rel[:-3]
            docs.append(entry)
        order = {name: i for i, name in enumerate(_server_mod.HELP_DOC_ORDER)}
        docs.sort(key=lambda d: (order.get(d["name"], len(order)), d["name"]))
        return {"docs": docs}


    def _api_help_doc(self, query):
        r"""GET /api/help/doc?name=<file>

        返回单篇帮助文档 Markdown 原文 {name, content, title}。
        - 名字不匹配白名单（[A-Za-z0-9._/-]+\.md，允许一层组目录）→ 400
          （防穿越，不泄露信息）
        - 路径段含 `..` / `.` / 空段（`//`、首尾斜杠）或超过一层组目录（英文覆盖层
          `en/<组>/<文件>.md` 三段除外）→ 400：
          正则的字符类含 `.` 与 `/`，`getting-started/../README.md` 这类片段
          能通过字符面初筛且 resolve 后仍在 docs/help 内，故须在归属校验前
          显式拒绝 `..` 片段（restructure-help-docs-ia D5 契约）
        - 解析后 real path 不在 docs/help/ 内 → 400
        - 目录缺失 / 文件不存在 → 404
        - 存在但读取失败（权限/IO）→ 500，不与「不存在」混淆
        """
        from core.dashboard import server as _server_mod  # noqa: E402 — D3
        name = query.get("name", [None])[0] or ""
        if not name or not _server_mod.HELP_DOC_NAME_RE.match(name):
            self._error(400, "invalid help doc name")
            return
        parts = name.split("/")
        # 一层组目录上限 + 拒绝 `..`/`.`/空段（见 docstring 防穿越说明）；英文覆盖层允许
        # `en/<组>/<文件>.md` 三段（bilingual-help-docs），其余仍按两段上限
        is_en_overlay = len(parts) == 3 and parts[0] == "en"
        if (len(parts) > 2 and not is_en_overlay) or any(p in ("", ".", "..") for p in parts):
            self._error(400, "invalid help doc name")
            return
        help_dir = _server_mod.HELP_DOCS_DIR.resolve()
        target = (help_dir / name).resolve()
        # 防穿越：解析后必须仍位于 docs/help/ 内（dirs 缺省，不会跑到 docs 其它处）
        if not target.is_relative_to(help_dir):
            self._error(400, "invalid help doc name")
            return
        if not target.is_file():
            self._error(404, "help doc not found")
            return
        try:
            content = target.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            # code-review 4c1dd43dbfbd：is_file() 已通过后的 OSError 多为
            # 权限/IO 故障，与「不存在」同报 404 会让排查失焦（对齐
            # settings_routes._api_prompts_get 读失败转可读 500 的惯例）；
            # 仅 ENOENT/ENOTDIR（检查与读取之间被删的竞态）仍按 404。
            if exc.errno in (errno.ENOENT, errno.ENOTDIR):
                self._error(404, "help doc not found")
            else:
                # code-review e22ab64135ac：OSError 文本含 errno 与服务器
                # 绝对路径，不得内嵌进响应体——详情 logger.warning 留痕，
                # 响应只给泛化文案（对齐 settings_routes._api_prompts_get）
                logger.warning("help doc read failed (%s): %s", name, exc)
                self._error(500, "help doc read failed")
            return
        self._json(
            {
                "name": name,
                "title": self._help_doc_title(content) or name[:-3],
                "content": content,
            }
        )

    def _api_help_image(self, query):
        r"""GET /api/help/image?name=<相对路径>（fix-help-center-delivery 1.1）

        返回 docs/help/ 内文档引用的本地图片文件字节（当前消费方：帮助页
        markdown img 渲染——前端把相对 src 锚定 docs/help 根目录转成本端点）。
        安全口径与 _api_help_doc 同构（D1）：
        - 相对路径不匹配白名单 ^[A-Za-z0-9._/-]+\.(png|jpg|jpeg|gif|webp|svg)$
          → 400（扩展名显式枚举 6 种，未知扩展名拒绝而非猜测 Content-Type）
        - resolve() 后不落在 docs/help/ 内 → 400（`..` 穿越字符全在字符类内，
          归属校验是安全兜底的第二道防线）
        - 目录缺失 / 文件不存在 → 404
        - is_file() 通过后读取遇 ENOENT/ENOTDIR（检查与读取之间被删的竞态）
          仍按 404；其余 OSError → 500，响应体只给泛化文案，errno 与绝对路径
          仅 logger.warning 留痕（对齐 _api_help_doc 既有惯例：code-review
          4c1dd43dbfbd / e22ab64135ac）
        - 读取前 stat 体积超 HELP_IMAGE_MAX_BYTES（10MB）→ 413 不读入内存
          （code-review 170ca14b5de0）
        """
        from core.dashboard import server as _server_mod  # noqa: E402 — D3
        name = query.get("name", [None])[0] or ""
        if not name or not _server_mod.HELP_IMAGE_NAME_RE.match(name):
            self._error(400, "invalid help image name")
            return
        mime = _server_mod.HELP_IMAGE_MIME.get(Path(name).suffix)
        # 白名单正则限定小写扩展名 ∈ MIME 表键集，此处兜底防御未来两表脱钩
        if mime is None:
            self._error(400, "invalid help image name")
            return
        help_dir = _server_mod.HELP_DOCS_DIR.resolve()
        target = (help_dir / name).resolve()
        # 防穿越同 _api_help_doc：解析后必须仍位于 docs/help/ 内
        if not target.is_relative_to(help_dir):
            self._error(400, "invalid help image name")
            return
        if not target.is_file():
            self._error(404, "help image not found")
            return
        try:
            # 防御性体积上限（code-review 170ca14b5de0）：超限 413 不读入
            # 内存；stat 与 read 之间文件被替换的竞态由下方 OSError 分支
            # 兜底，读入的 data 与 Content-Length 同源于一次 read_bytes。
            if target.stat().st_size > HELP_IMAGE_MAX_BYTES:
                self._error(413, "help image too large")
                return
            data = target.read_bytes()
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ENOTDIR):
                self._error(404, "help image not found")
            else:
                # OSError 文本含 errno 与服务器绝对路径，不得内嵌进响应体——
                # 详情 logger.warning 留痕，响应只给泛化文案
                logger.warning("help image read failed (%s): %s", name, exc)
                self._error(500, "help image read failed")
            return
        # 二进制成功响应：不经 _json/_maybe_gzip（图片字节压缩无收益）。手工
        # 对齐 _json 的响应纪律——_mark_response_started / Content-Length /
        # close_connection 声明 / HEAD 分支不写体（keep-alive 失步防护同源）
        self._mark_response_started()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        # code-review 951d5709e323：SVG 是可执行文档，浏览器直接导航打开时
        # 内嵌脚本以 dashboard 同源身份运行，得以调用各未鉴权管理 API——与
        # _api_architecture_diagram 先例（item 9e7b4eb16804）同款处置：CSP
        # ``sandbox allow-scripts`` 使文档以不透明源运行，同源 fetch/XHR/
        # 表单调用被浏览器隔离阻断。仅对 svg 加头（png/jpg 等位图无脚本面）；
        # 经 <img> 嵌入渲染时本就不执行脚本，帮助页展示不受影响。
        if mime == "image/svg+xml":
            self.send_header("Content-Security-Policy", "sandbox allow-scripts")
        # 实时读盘口径与文档端点一致：编辑图片后刷新即生效，关闭中介缓存
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(data)))
        if getattr(self, "close_connection", False):
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _api_help_feedback_post(self, query):
        r"""POST /api/help/feedback（expand-help-docs-coverage-ux 3.4）

        帮助文档反馈落盘：body JSON ``{"doc", "verdict", "comment"?}`` 追加写
        框架根 ``.fenix/help_feedback.jsonl``（每行含 doc/verdict/comment/ts，
        不含用户身份信息——帮助中心无登录态；消费与告警面归 Non-Goal，
        本期只落盘，design D3）。
        - doc 不在 HELP_DOC_ORDER 清单内 / 缺键 → 400（防清单外路径借道落盘）
        - verdict ∉ {useful, useless} → 400
        - comment 超长（>500 字符）或非字符串 → 400
        - 落盘目录创建或追加写失败 → 500（泛化文案，不泄露路径与 errno）
        - 成功 → 200 + {ok: true}
        """
        from core.dashboard import server as _server_mod  # noqa: E402 — D3
        body = self._read_json_body()
        if body is None:
            return
        if not isinstance(body, dict):
            self._error(400, "invalid feedback payload")
            return
        doc = body.get("doc")
        verdict = body.get("verdict")
        comment = body.get("comment", "")
        if not isinstance(doc, str) or not doc or doc not in _server_mod.HELP_DOC_ORDER:
            self._error(400, "unknown help doc")
            return
        if verdict not in HELP_FEEDBACK_VERDICTS:
            self._error(400, "verdict must be useful or useless")
            return
        if not isinstance(comment, str) or len(comment) > HELP_FEEDBACK_COMMENT_MAX:
            self._error(400, "comment must be a string of at most 500 characters")
            return
        from core.timelib import now_utc, to_storage  # noqa: E402 — D3
        record = {
            "doc": doc,
            "verdict": verdict,
            "comment": comment,
            "ts": to_storage(now_utc()),
        }
        feedback_path = _server_mod.FRAMEWORK_ROOT / ".fenix" / "help_feedback.jsonl"
        try:
            feedback_path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(record, ensure_ascii=False)
            with _FEEDBACK_WRITE_LOCK:
                # 机会性轮转（code-review f5cee87cf224）：无消费面也无上限的
                # 追加写会无限膨胀；超阈值改名 .1 单代保留。轮转失败不阻塞
                # 本次反馈写入（容量约束只为防失控增长，非功能语义）。
                try:
                    if feedback_path.stat().st_size >= HELP_FEEDBACK_ROTATE_BYTES:
                        feedback_path.replace(
                            feedback_path.with_name(feedback_path.name + ".1")
                        )
                except OSError:
                    pass
                with open(feedback_path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
        except OSError as exc:
            # OSError 文本含 errno 与绝对路径，不得内嵌进响应体——详情
            # logger.warning 留痕，响应只给泛化文案（对齐图片端点惯例）
            logger.warning("help feedback write failed (%s): %s", doc, exc)
            self._error(500, "help feedback write failed")
            return
        self._json({"ok": True})

