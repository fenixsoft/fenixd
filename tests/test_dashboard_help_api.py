"""
Tests for Dashboard help documentation API (add-dashboard-help-center D1/D2).

覆盖：
- GET /api/help/docs 清单正常路径（README 置顶、编号有序、标题解析）
- GET /api/help/doc  单篇正文正常路径
- 目录穿越（`..`）/ 非 .md / 不存在文档 → 拒绝（400/404）
- docs/help/ 缺失 → 清单空列表 / 单篇 404
- 目录为空 → 清单空列表
- GET /api/help/image 图片端点（fix-help-center-delivery 1.4）：
  合法 200+MIME+字节、白名单外/穿越 400（两道防线形态分别覆盖）、
  不存在 404、读失败 500（泛化文案，不泄露 errno/绝对路径）
"""
import base64
import errno
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.dashboard import server as server_mod
from core.dashboard.registry import Registry
from core.dashboard.server import HELP_DOC_NAME_RE

# _TestServer 已收敛至 tests/conftest.py（get 接口签名一致）
from conftest import _TestServer


@pytest.fixture()
def server_fx(tmp_path, monkeypatch):
    from core.dashboard.server import STATIC_DIR
    proot = tmp_path / "proj-a"
    (proot / ".fenix").mkdir(parents=True, exist_ok=True)
    reg = Registry(config_path=tmp_path / "dashboard.yaml")
    reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
              "scan_dirs": []})
    srv = _TestServer(reg, STATIC_DIR)
    yield proot, srv
    srv.stop()


@pytest.fixture()
def help_dir(tmp_path):
    """临时帮助文档目录（分组 IA 形态），monkeypatch 掉模块常量 HELP_DOCS_DIR。"""
    d = tmp_path / "help-ct"
    (d / "getting-started").mkdir(parents=True)
    (d / "reference").mkdir(parents=True)
    (d / "README.md").write_text(
        "# 帮助中心\n\n指向 [快速上手](getting-started/01-quick-start.md)。\n",
        encoding="utf-8",
    )
    (d / "install.md").write_text(
        "# 全新环境部署\n\n附录正文。\n",
        encoding="utf-8",
    )
    (d / "getting-started" / "01-quick-start.md").write_text(
        "# 快速上手\n\n正文内容。\n",
        encoding="utf-8",
    )
    (d / "getting-started" / "02-concepts.md").write_text(
        "先写一段无标题说明再加标题\n\n# 核心概念\n\n内容。\n",
        encoding="utf-8",
    )
    (d / "getting-started" / "03-lifecycle.md").write_text(
        "# SPEC 生命周期\n\n## 状态\n\n",
        encoding="utf-8",
    )
    (d / "reference" / "09-config.md").write_text(
        "# 配置参考\n\n正文。\n",
        encoding="utf-8",
    )
    (d / "notes.txt").write_text("非 md 文件，应被清单跳过", encoding="utf-8")
    return d


@pytest.fixture(autouse=True)
def _point_help_dir(tmp_path, monkeypatch):
    """autouse：默认把 HELP_DOCS_DIR 指向临时目录。

    显式传 help_dir 的用例在原 fixture 基础上再覆盖；其它用例沿用 tmp_path 下
    一个空的 help 目录（模拟 docs/help/ 存在但为空 → 空清单）。
    """
    d = tmp_path / "help"
    d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", d)
    return d


# ── 清单端点 GET /api/help/docs ─────────────────────────────────────

class TestHelpDocsList:
    def test_list_normal(self, server_fx, help_dir, monkeypatch):
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        _, srv = server_fx
        status, data = srv.get("/api/help/docs")
        assert status == 200
        names = [d["name"] for d in data["docs"]]
        # README 置顶，其余按 HELP_DOC_ORDER 阅读动线；未登记项字典序追加
        assert names[0] == "README.md"
        assert names[1:] == [
            "getting-started/01-quick-start.md",
            "getting-started/02-concepts.md",
            "getting-started/03-lifecycle.md",
            "reference/09-config.md",
            "install.md",
        ]
        # 非 .md 文件不进入清单
        assert "notes.txt" not in names

    def test_list_group_field(self, server_fx, help_dir, monkeypatch):
        # 组标识取路径首段目录名；根级文档为空字符串（restructure-help-docs-ia D5）
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        _, srv = server_fx
        status, data = srv.get("/api/help/docs")
        assert status == 200
        by_name = {d["name"]: d["group"] for d in data["docs"]}
        assert by_name["README.md"] == ""
        assert by_name["install.md"] == ""
        assert by_name["getting-started/01-quick-start.md"] == "getting-started"
        assert by_name["reference/09-config.md"] == "reference"

    def test_titles_parsed_from_first_h1(self, server_fx, help_dir, monkeypatch):
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        _, srv = server_fx
        status, data = srv.get("/api/help/docs")
        assert status == 200
        by_name = {d["name"]: d["title"] for d in data["docs"]}
        assert by_name["README.md"] == "帮助中心"
        assert by_name["install.md"] == "全新环境部署"
        assert by_name["getting-started/01-quick-start.md"] == "快速上手"
        # 02 文档首个 H1 前有普通文字 → 仍取首个 H1
        assert by_name["getting-started/02-concepts.md"] == "核心概念"
        assert by_name["getting-started/03-lifecycle.md"] == "SPEC 生命周期"

    def test_list_explicit_order_and_unknown_append(self, server_fx, help_dir, monkeypatch):
        # 显式顺序表（HELP_DOC_ORDER）优先于路径字典序；未列入的文档
        # 按相对路径字典序追加在有序文档之后
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        monkeypatch.setattr(server_mod, "HELP_DOC_ORDER", [
            "getting-started/03-lifecycle.md", "README.md", "getting-started/01-quick-start.md",
        ])
        _, srv = server_fx
        status, data = srv.get("/api/help/docs")
        assert status == 200
        names = [d["name"] for d in data["docs"]]
        # 顺序表内按表序；未列入者 → 追加在末尾（相对路径字典序）
        assert names == [
            "getting-started/03-lifecycle.md", "README.md",
            "getting-started/01-quick-start.md",
            "getting-started/02-concepts.md", "install.md", "reference/09-config.md",
        ]

    def test_list_missing_dir_empty(self, server_fx, tmp_path, monkeypatch):
        missing = tmp_path / "no-such-help"
        assert not missing.exists()
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", missing)
        _, srv = server_fx
        status, data = srv.get("/api/help/docs")
        assert status == 200
        assert data["docs"] == []

    def test_list_empty_dir_empty(self, server_fx, _point_help_dir):
        _, srv = server_fx
        status, data = srv.get("/api/help/docs")
        assert status == 200
        assert data["docs"] == []

    def test_list_doc_without_title_falls_back_to_name(self, server_fx, help_dir, monkeypatch):
        # 03 文档只含 H1，标题正常；补一个无 H1 的文件验证回退
        (help_dir / "04-no-title.md").write_text("只有正文没有标题", encoding="utf-8")
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        _, srv = server_fx
        status, data = srv.get("/api/help/docs")
        assert status == 200
        by_name = {d["name"]: d["title"] for d in data["docs"]}
        assert by_name["04-no-title.md"] == "04-no-title"


# ── 单篇正文 GET /api/help/doc?name=<file> ───────────────────────────

class TestHelpDocContent:
    def test_doc_normal(self, server_fx, help_dir, monkeypatch):
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        _, srv = server_fx
        status, data = srv.get("/api/help/doc?name=getting-started/01-quick-start.md")
        assert status == 200
        assert data["name"] == "getting-started/01-quick-start.md"
        assert data["title"] == "快速上手"
        assert "正文内容" in data["content"]

    def test_doc_root_appendix_readable(self, server_fx, help_dir, monkeypatch):
        # 根级 README / install 与组内文档同口径可达
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        _, srv = server_fx
        for name in ["README.md", "install.md"]:
            status, data = srv.get(f"/api/help/doc?name={name}")
            assert status == 200, f"{name} 应可读取，got {status} {data}"

    def test_doc_traversal_rejected(self, server_fx, help_dir, monkeypatch):
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        _, srv = server_fx
        for bad in [
            "../README.md",
            "..%2FREADME.md",
            "getting-started/../README.md",
            "getting-started/../../outside.md",
            "getting-started/01-quick-start.md/..",
            "",
        ]:
            status, data = srv.get(f"/api/help/doc?name={bad}")
            assert status == 400, f"{bad!r} should be rejected, got {status} {data}"

    def test_doc_non_md_rejected(self, server_fx, help_dir, monkeypatch):
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        _, srv = server_fx
        for bad in ["notes.txt", "README", "README.md.bak", "a.b", "x.md.exe",
                    "getting-started/notes.txt"]:
            status, data = srv.get(f"/api/help/doc?name={bad}")
            assert status == 400, f"{bad!r} should be rejected, got {status} {data}"

    def test_doc_not_found(self, server_fx, help_dir, monkeypatch):
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        _, srv = server_fx
        # 白名单内但文件不存在 → 404（根级与组内同口径）
        for missing in ["99-missing.md", "getting-started/99-missing.md"]:
            status, data = srv.get(f"/api/help/doc?name={missing}")
            assert status == 404
            assert "not found" in data["error"].lower()

    def test_doc_missing_dir_404(self, server_fx, tmp_path, monkeypatch):
        missing = tmp_path / "no-such-help"
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", missing)
        _, srv = server_fx
        status, data = srv.get("/api/help/doc?name=README.md")
        assert status == 404

    def test_doc_urlencoded_name_ok(self, server_fx, help_dir, monkeypatch):
        import urllib.parse
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        _, srv = server_fx
        # 组内相对路径（含 /）按 URL 编码后仍正常读取
        rel = "getting-started/01-quick-start.md"
        status, data = srv.get(f"/api/help/doc?name={urllib.parse.quote(rel)}")
        assert status == 200
        assert data["name"] == rel


# ── 白名单正则（HELP_DOC_NAME_RE）───

class TestNameWhitelist:
    def test_valid_names(self):
        for name in ["README.md", "install.md", "a_b-c.d.md", "10-faq.md",
                     "getting-started/01-quick-start.md",
                     "reference/14-knowledge-atlas.md"]:
            assert HELP_DOC_NAME_RE.match(name), name

    def test_invalid_names(self):
        # 组目录已获准（/ 在字符类内），归属安全由 resolve() 归属校验兜底；
        # 此处只断言字符面与后缀不合法的名字被正则直接拒绝
        for name in ["x.txt", ".md", "README", "x.md.exe",
                     "a\nb.md", "x%2Fy.md", "", "a b.md"]:
            assert not HELP_DOC_NAME_RE.match(name), name


# ── 图片端点 GET /api/help/image?name=<相对路径>（fix-help-center-delivery 1.4）───

# 最小合法 PNG（1x1 透明，base64 解码）——断言响应字节逐位一致
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)
assert PNG_BYTES[:8] == b"\x89PNG\r\n\x1a\n"


class TestHelpImage:
    @staticmethod
    def _seed_image(help_dir, rel="images/16-proto.png"):
        p = help_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(PNG_BYTES)
        return rel

    def test_image_normal(self, server_fx, help_dir, monkeypatch):
        rel = self._seed_image(help_dir)
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        _, srv = server_fx
        status, ctype, body = srv.get(f"/api/help/image?name={rel}", raw=True)
        assert status == 200
        assert ctype == "image/png"
        assert body == PNG_BYTES

    def test_image_svg_mime(self, server_fx, help_dir, monkeypatch):
        self._seed_image(help_dir, "images/logo.svg")
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        _, srv = server_fx
        status, ctype, body = srv.get("/api/help/image?name=images/logo.svg", raw=True)
        assert status == 200
        assert ctype == "image/svg+xml"

    def test_image_whitelist_rejected(self, server_fx, help_dir, monkeypatch):
        # 扩展名白名单直接拒绝形态（正则不匹配，不读任何文件内容）
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        _, srv = server_fx
        for bad in ["secret.py", "../README.md", "images/x.txt",
                    "images/y.png.bak", "images/z", ""]:
            status, data = srv.get(f"/api/help/image?name={bad}")
            assert status == 400, f"{bad!r} should be rejected, got {status} {data}"

    def test_image_traversal_blocked_by_resolve(self, server_fx, help_dir, monkeypatch):
        # 「匹配白名单正则、仅 resolve 归属校验拦截」形态：`..` 字符全在
        # 字符类内，第二道防线（resolve 归属）必须兜住
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        _, srv = server_fx
        for bad in ["../images/x.png", "images/../../16-proto.png",
                    "images/../../core/config.py"]:
            status, data = srv.get(f"/api/help/image?name={bad}")
            assert status == 400, f"{bad!r} should be rejected, got {status} {data}"

    def test_image_not_found(self, server_fx, help_dir, monkeypatch):
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        _, srv = server_fx
        status, data = srv.get("/api/help/image?name=images/missing.png")
        assert status == 404
        assert "not found" in data["error"].lower()

    def test_image_missing_dir_404(self, server_fx, tmp_path, monkeypatch):
        missing = tmp_path / "no-such-help"
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", missing)
        _, srv = server_fx
        status, data = srv.get("/api/help/image?name=images/missing.png")
        assert status == 404

    @staticmethod
    def _patch_read_bytes(monkeypatch, exc):
        def _raise(_self):
            raise exc
        monkeypatch.setattr(Path, "read_bytes", _raise)

    def test_image_read_failed_500_generalized(self, server_fx, help_dir, monkeypatch):
        # is_file() 通过后读取遇权限/IO 故障 → 500；响应体为泛化文案，
        # errno 与绝对路径仅 logger.warning 留痕、不进响应体
        self._seed_image(help_dir)
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        self._patch_read_bytes(
            monkeypatch,
            PermissionError(errno.EACCES, "Permission denied", "/leaked/abs/path.png"),
        )
        _, srv = server_fx
        status, data = srv.get("/api/help/image?name=images/16-proto.png")
        assert status == 500
        assert data["error"] == "help image read failed"
        dumped = json.dumps(data, ensure_ascii=False)
        assert "/leaked" not in dumped
        assert str(help_dir) not in dumped
        assert "eaccs" not in dumped.lower()

    def test_image_read_enoent_race_404(self, server_fx, help_dir, monkeypatch):
        # is_file() 通过后文件被删的竞态（ENOENT/ENOTDIR）仍按 404，
        # 对齐 _api_help_doc 既有惯例
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        self._patch_read_bytes(
            monkeypatch,
            FileNotFoundError(errno.ENOENT, "No such file", "/leaked/abs/gone.png"),
        )
        _, srv = server_fx
        status, data = srv.get("/api/help/image?name=images/16-proto.png")
        assert status == 404
        assert "not found" in data["error"].lower()

# ── 反馈端点 POST /api/help/feedback（expand-help-docs-coverage-ux 3.4）───

class TestHelpFeedback:
    @pytest.fixture()
    def feedback_env(self, server_fx, tmp_path, monkeypatch):
        """清单指向真实 HELP_DOC_ORDER 的子集，FRAMEWORK_ROOT 指向 tmp_path
        （反馈落盘 <tmp>/.fenix/help_feedback.jsonl，不污染真实框架根）。"""
        monkeypatch.setattr(server_mod, "FRAMEWORK_ROOT", tmp_path)
        monkeypatch.setattr(server_mod, "HELP_DOC_ORDER", [
            "README.md", "guides/05-verification.md",
        ])
        _, srv = server_fx
        return tmp_path, srv

    def _read_lines(self, tmp_path):
        p = tmp_path / ".fenix" / "help_feedback.jsonl"
        if not p.exists():
            return None
        return p.read_text(encoding="utf-8").splitlines()

    def test_feedback_useful_with_comment(self, feedback_env):
        tmp_path, srv = feedback_env
        status, data = srv.post_json("/api/help/feedback", {
            "doc": "guides/05-verification.md", "verdict": "useful",
            "comment": "第 3 节讲得很清楚",
        })
        assert status == 200
        assert data == {"ok": True}
        lines = self._read_lines(tmp_path)
        assert lines is not None and len(lines) == 1
        rec = json.loads(lines[0])
        assert rec["doc"] == "guides/05-verification.md"
        assert rec["verdict"] == "useful"
        assert rec["comment"] == "第 3 节讲得很清楚"
        assert rec["ts"]  # 时间戳在场（aware UTC 存储形态）

    def test_feedback_useless_comment_optional(self, feedback_env):
        tmp_path, srv = feedback_env
        status, data = srv.post_json("/api/help/feedback", {
            "doc": "README.md", "verdict": "useless",
        })
        assert status == 200
        rec = json.loads(self._read_lines(tmp_path)[0])
        assert rec["comment"] == ""

    def test_feedback_appends_not_overwrites(self, feedback_env):
        tmp_path, srv = feedback_env
        for verdict in ("useful", "useless"):
            status, _ = srv.post_json("/api/help/feedback", {
                "doc": "README.md", "verdict": verdict,
            })
            assert status == 200
        lines = self._read_lines(tmp_path)
        assert len(lines) == 2
        assert [json.loads(l)["verdict"] for l in lines] == ["useful", "useless"]

    def test_feedback_doc_not_in_order_400_no_write(self, feedback_env):
        tmp_path, srv = feedback_env
        for bad in ["99-not-registered.md", "", "README", "../README.md"]:
            status, data = srv.post_json("/api/help/feedback", {
                "doc": bad, "verdict": "useful",
            })
            assert status == 400, f"{bad!r} should be rejected, got {status} {data}"
        assert self._read_lines(tmp_path) is None  # 拒绝不落盘

    def test_feedback_invalid_verdict_400(self, feedback_env):
        tmp_path, srv = feedback_env
        for bad in ["good", "USEFUL", None, 1]:
            status, data = srv.post_json("/api/help/feedback", {
                "doc": "README.md", "verdict": bad,
            })
            assert status == 400, f"{bad!r} should be rejected, got {status} {data}"
        assert self._read_lines(tmp_path) is None

    def test_feedback_comment_too_long_400(self, feedback_env):
        tmp_path, srv = feedback_env
        status, data = srv.post_json("/api/help/feedback", {
            "doc": "README.md", "verdict": "useful", "comment": "字" * 501,
        })
        assert status == 400
        assert self._read_lines(tmp_path) is None

    def test_feedback_comment_non_string_400(self, feedback_env):
        tmp_path, srv = feedback_env
        status, data = srv.post_json("/api/help/feedback", {
            "doc": "README.md", "verdict": "useful", "comment": 123,
        })
        assert status == 400
        assert self._read_lines(tmp_path) is None

    def test_feedback_missing_verdict_400(self, feedback_env):
        tmp_path, srv = feedback_env
        status, data = srv.post_json("/api/help/feedback", {"doc": "README.md"})
        assert status == 400
        assert self._read_lines(tmp_path) is None

    def test_feedback_write_failed_500_generalized(self, server_fx, tmp_path, monkeypatch):
        # 落点父目录不可创建（FRAMEWORK_ROOT 指向普通文件）→ 500 泛化文案，
        # errno 与绝对路径仅日志留痕不进响应体
        blocker = tmp_path / "not-a-dir"
        blocker.write_text("block", encoding="utf-8")
        monkeypatch.setattr(server_mod, "FRAMEWORK_ROOT", blocker)
        monkeypatch.setattr(server_mod, "HELP_DOC_ORDER", ["README.md"])
        _, srv = server_fx
        status, data = srv.post_json("/api/help/feedback", {
            "doc": "README.md", "verdict": "useful",
        })
        assert status == 500
        assert data["error"] == "help feedback write failed"
        dumped = json.dumps(data, ensure_ascii=False)
        assert str(blocker) not in dumped
        assert "eaccs" not in dumped.lower() or "notadir" not in dumped.lower()


class TestHelpImageDiagrams:
    """diagrams/*.svg 经图片端点可达（rewrite-help-docs-for-users 2.8）。"""

    def test_diagram_svg_served(self, server_fx, help_dir, monkeypatch):
        svg = b'<svg class="fenix-diagram" role="img" xmlns="http://www.w3.org/2000/svg"></svg>'
        p = help_dir / "diagrams" / "test.svg"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(svg)
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        _, srv = server_fx
        status, ctype, body = srv.get("/api/help/image?name=diagrams/test.svg", raw=True)
        assert status == 200
        assert "image/svg+xml" in ctype
        assert body == svg

    def test_diagram_bad_name_400(self, server_fx, help_dir, monkeypatch):
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        _, srv = server_fx
        for bad in ["diagrams/../../x.svg", "diagrams/x.txt"]:
            status, data = srv.get(f"/api/help/image?name={bad}")
            assert status == 400, f"{bad!r} should be rejected, got {status} {data}"


class TestHelpEnglishOverlay:
    """英文覆盖层 docs/help/en/<同名路径>（bilingual-help-docs）：
    - 清单不列 en/ 条目，基础条目附带 title_en（英文版 H1）
    - 单篇端点放行 en/<组>/<文件>.md 三段路径并返回英文正文；更深层级仍 400
    - 无英文版的文档不附 title_en
    """

    def test_listing_skips_en_and_carries_title_en(self, server_fx, help_dir, monkeypatch):
        (help_dir / "en" / "getting-started").mkdir(parents=True)
        (help_dir / "en" / "README.md").write_text("# Help Center\n\nEnglish README.\n", encoding="utf-8")
        (help_dir / "en" / "getting-started" / "01-quick-start.md").write_text(
            "# Quick start\n\nEnglish quick start.\n", encoding="utf-8"
        )
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        monkeypatch.setattr(server_mod, "HELP_DOC_ORDER", [
            "README.md", "getting-started/01-quick-start.md", "install.md",
        ])
        _, srv = server_fx
        status, data = srv.get("/api/help/docs")
        assert status == 200
        docs = data["docs"]
        names = [d["name"] for d in docs]
        assert not any(n.startswith("en/") for n in names), names
        by = {d["name"]: d for d in docs}
        assert by["README.md"]["title_en"] == "Help Center"
        assert by["getting-started/01-quick-start.md"]["title_en"] == "Quick start"
        assert "title_en" not in by["install.md"]  # 无英文版：不附字段

    def test_doc_endpoint_serves_en_overlay(self, server_fx, help_dir, monkeypatch):
        (help_dir / "en" / "getting-started").mkdir(parents=True)
        (help_dir / "en" / "getting-started" / "01-quick-start.md").write_text(
            "# Quick start\n\nEnglish body.\n", encoding="utf-8"
        )
        monkeypatch.setattr(server_mod, "HELP_DOCS_DIR", help_dir)
        _, srv = server_fx
        status, data = srv.get("/api/help/doc?name=en/getting-started/01-quick-start.md")
        assert status == 200
        assert data["title"] == "Quick start"
        assert "English body." in data["content"]
        # 更深层级仍拒绝；en/ 下不存在 → 404
        status, _ = srv.get("/api/help/doc?name=en/a/b/c.md")
        assert status == 400
        status, _ = srv.get("/api/help/doc?name=en/getting-started/missing.md")
        assert status == 404
        status, _ = srv.get("/api/help/doc?name=en/../README.md")
        assert status == 400
