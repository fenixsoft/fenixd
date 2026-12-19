"""core.dashboard.data.artifacts — 验证产物解析（artifacts 组）。

refactor-dashboard-data-module D3 分组：本模块承载验证产物职责域。
verify-progress / 验证报告 / 测试场景 / 截图 / 裁决与 bug 解析。
"""

import json
import logging
import os
import re
from pathlib import Path

# 目录级枚举失败的降级可观测出口（同组 project_files/command_center 同款
# std logging 命名口径；本模块此前无 logger）
logger = logging.getLogger("fenixd.dashboard.data.artifacts")

# ── 验证产物（容错解析） ──────────────────────────────────────────

# 空值/占位标记排除表（小写比较）：值命中即视为「未知/不展示」忽略不计。
# 表格折叠（_fold_summary）与兜底计数（parse_verdict 兜底搜索）两路必须
# 同源引用本常量，防止词表演进时出现同一报告两种计数口径。
_EMPTY_VALUE_MARKERS = ("n/a", "-", "--", "—")


def _is_empty_value(val: str) -> bool:
    """两路共用的占位值判定：字面排除表 + 连字符/em dash 占位串。

    连字符形态不逐一枚举（md 表格占位常写 "---" 及任意长），统一 fullmatch
    判定，避免排除表演进时出现「三连字符透传进计数」的遗漏面。
    """
    v = val.strip().lower()
    return v in _EMPTY_VALUE_MARKERS or bool(re.fullmatch(r"[-—]+", v))


def _is_count_value(val: str) -> bool:
    """纯计数门（表格折叠与兜底计数两路共用，code-review item 4da126735812）。

    值须为纯数字（容一个加号前缀，对齐行内计数字符类 [＋+]；小数容之无害）。
    兜底搜索捕获组字符类含字母 N/A 与分隔符、且无行尾锚定（「通过：NA」
    「通过：A/」可命中），命中值须过本门再入桶，防非计数形态折进 summary。
    """
    return bool(re.fullmatch(r"[＋+]?[0-9]+(?:[.][0-9]+)?", val.strip()))


# fix-deferred-findings CYC-1：parse_verify_progress 已迁入中性模块
# core.signals（pm_engine 侧消费点不再反向 import dashboard.data），
# 此处 re-export 保住既有门面导入路径。
from core.timelib import from_epoch
from core.signals import parse_verify_progress  # noqa: E402,F401
from core.spec_naming import validate_spec_name  # noqa: E402


def parse_report(project_root, spec_name) -> dict:
    """解析 .fenix/verify-progress/<spec>/report.json（逐场景断言结果）。"""
    # 读侧形态白名单（code-review item 87200f11aa7a）：spec_name 直接拼进
    # verify-progress 读路径，与写路径（reset_verification /
    # revise_scenario_reverify）同源 kebab-case 校验；非法名按「无产物」
    # fail-closed，不越目录读取同名后缀文件。
    if validate_spec_name(spec_name):
        return {"exists": False}
    rp = Path(project_root) / ".fenix" / "verify-progress" / spec_name / "report.json"
    # exists() 同 is_dir() 只吞存在性 errno：EACCES/EIO 上抛按「不存在」降级（同 list_screenshots 入口口径）
    try:
        if not rp.exists():
            return {"exists": False}
    except OSError:
        return {"exists": False}
    try:
        data = json.loads(rp.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"exists": True, "error": "corrupt"}
        # 哨兵键不可被 report.json 自带同名字段覆盖：error 哨兵被 parse_bugs/
        # parse_filtered_failures/timeline/spec_detail 当 corrupt 判据消费
        data.pop("exists", None)
        data.pop("error", None)
        return {"exists": True, **data}
    # RecursionError 非 ValueError 子类：超深嵌套产物 JSON 会使 loads 递归
    # 爆栈直穿本兜底（同目录 quality_gates.py 同款口径，item 8ad1caf46b38）
    except (json.JSONDecodeError, OSError, TypeError, UnicodeDecodeError, RecursionError):
        return {"exists": True, "error": "corrupt"}


def parse_run_result_scenarios(project_root, spec_name) -> list:
    """读取裁决 .fenix-run-result.json 中的场景明细（report.json 缺失/无场景时兜底）。

    合成报告（verify_report.py 兜底）场景下 report.json 可能不存在，而逐场景明细
    只存在于 .fenix-run-result.json（verify-progress 优先，项目根回退且需 spec 匹配）。
    full 模式 tester 结果场景在顶层 ``scenarios``；fast-track 结果（fast_track_result.py
    schema）嵌套在 ``verification.scenarios``——顶层缺失时回退读嵌套键，否则
    fast-track spec 的 Dashboard「场景结果」页签恒空（数据在专属副本里并不缺）。
    返回场景 dict 列表（已归一化截图字段），不可得返回 []。
    """
    # 读侧形态白名单（item 87200f11aa7a，同 parse_report 口径）
    if validate_spec_name(spec_name):
        return []
    # 候选读取（verify-progress 优先，项目根共享文件需 spec 匹配，损坏/非对象
    # fail-closed）复用 _load_run_result 单点封装，避免两处读取口径漂移
    data = _load_run_result(project_root, spec_name)
    if data is None:
        return []
    scenarios = data.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios:
        # fast-track 格式回退：场景嵌套在 verification.scenarios
        ver = data.get("verification")
        scenarios = ver.get("scenarios") if isinstance(ver, dict) else None
    if not isinstance(scenarios, list) or not scenarios:
        return []
    out = []
    for sc in scenarios:
        if not isinstance(sc, dict):
            continue
        norm = dict(sc)
        shots = sc.get("screenshots")
        if not isinstance(shots, list):
            shots = []
        norm["screenshots"] = [
            os.path.basename(s)
            for s in shots
            if isinstance(s, str) and s.strip()
        ]
        out.append(norm)
    # 场景结果缺 kind（契约补 kind 前的存量 run-result）时按 scenario_id
    # 从出题定义 test_scenarios.json 映射补齐；定义同样缺 kind 的旧 spec
    # 维持缺失（前端按缺省 web 渲染）。fail-open：读取异常不影响主数据。
    if any(not sc.get("kind") for sc in out):
        kind_by_id = {}
        try:
            ts_path = (
                Path(project_root)
                / ".fenix"
                / "verify-progress"
                / spec_name
                / "test_scenarios.json"
            )
            ts_data = json.loads(ts_path.read_text(encoding="utf-8"))
            ts_scenarios = ts_data.get("scenarios") if isinstance(ts_data, dict) else ts_data
            if isinstance(ts_scenarios, list):
                kind_by_id = {
                    str(sid): s.get("kind")
                    for s in ts_scenarios
                    if isinstance(s, dict)
                    and s.get("kind")
                    # 仅真值 ID 入表：id 与 scenario_id 皆缺时不再折算成
                    # 字面量 "None" 键，避免与缺 ID 的场景条目互相误配
                    and (sid := s.get("id") or s.get("scenario_id"))
                }
        # RecursionError 非 ValueError 子类：超深嵌套 test_scenarios.json 会使
        # loads 递归爆栈直穿本兜底（同目录 quality_gates.py 同款口径）
        except (json.JSONDecodeError, OSError, AttributeError, UnicodeDecodeError, RecursionError):
            kind_by_id = {}
        if kind_by_id:
            for sc in out:
                # 查询侧同样要求 scenario_id 为真值，防止命中 "None" 字面键
                if not sc.get("kind") and sc.get("scenario_id"):
                    k = kind_by_id.get(str(sc["scenario_id"]))
                    if k:
                        sc["kind"] = k
    return out


def list_screenshots(project_root, spec_name) -> list:
    """列出 .fenix/verify-progress/<spec>/screenshots/ 下的截图文件。"""
    # 读侧形态白名单（item 87200f11aa7a，同 parse_report 口径）
    if validate_spec_name(spec_name):
        return []
    ss_dir = Path(project_root) / ".fenix" / "verify-progress" / spec_name / "screenshots"
    # 入口 is_dir() 探测包 OSError（item 5d38324a51a3，对齐 tasks.py
    # find_implementer_worktree 同口径）：pathlib 的 is_dir 只吞存在性 errno，
    # EACCES/EIO 会直接上抛把本应降级为空清单的读取放大成整接口 500。
    try:
        if not ss_dir.is_dir():
            return []
    except OSError:
        return []
    out = []
    try:
        for p in sorted(ss_dir.iterdir()):
            if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
                # 单文件容错：并发写/清理间隙下单文件不可 stat 只跳过该文件，
                # 不中断整表（原先整表落入外层 except 静默截断且无降级标记）
                try:
                    st = p.stat()
                except OSError:
                    continue
                out.append(
                    {
                        "file": p.name,
                        "size": st.st_size,
                        "mtime": from_epoch(st.st_mtime).isoformat(),  # SPEC-B 批④收拢
                    }
                )
    except OSError as exc:
        # 目录级枚举失败（截图目录被并发清理/重组中途消失）与上方单文件 stat
        # 容错（逐文件跳过不中断整表）不同：iterdir 中途抛错整表截断，部分清单
        # 无标记会被前端渲染成「无截图」——至少留日志使降级方向与 parse_report
        # 的 corrupt 哨兵可观测口径对齐（code-review item 83f77aab799a）；
        # 截断清单本身仍返回，消费方（summary.py 详情组装直接透传）不改形状。
        logger.warning("list_screenshots enumerate truncated: %s: %s", ss_dir, exc)
    return out


def _fold_summary(summary: dict, key: str, val: str) -> dict:
    """把表格/行内的计数键值折进汇总字典；非计数键/非计数值忽略。

    键名先剥离括号别名（如「通过 (PASS)」「产品缺陷 (BUG)」，v3 验证报告方言）
    再匹配；全角/半角括号均支持。
    """
    if _is_empty_value(val):
        return summary
    # 纯计数门（code-review item 24ad9cfaf1d7）：表格正则（parse_verdict m3）对
    # md 内任意两列表格行生效、不限「结论」章节，非汇总表的明细行（如 bug 清单
    # 「| 错误 | 页面白屏 |」）首列恰与计数键同名时，第二列自由文本会被原样折进
    # summary 污染契约。收紧为「键 | 计数」形态才入桶：值须为纯数字（容一个
    # 加号前缀，对齐行内计数字符类 [＋+]；小数容之无害）；占位空值已由上方
    # 排除表先行放行（保持 None=「未知/不展示」语义）。门体单源在
    # _is_count_value（code-review item 4da126735812），兜底路同过此门——
    # 其捕获组字符类含字母 N/A 与分隔符，「兜底路仅是冗余防线」的原表述
    # 与实现不符，已废弃。
    if not _is_count_value(val):
        return summary
    k = key.lower()
    k = re.sub(r"[（(][^（）)]*[）)]", "", k)
    # 「数」尾缀在此归一剥除（如「通过数」→「通过」），下方词表不再列数尾缀变体
    k = k.replace(" ", "").replace("数", "")
    if k in ("产品bug", "产品", "bug", "产品缺陷", "缺陷"):
        summary["product_bugs"] = val
    elif k in ("环境问题", "环境"):
        summary["env_issues"] = val
    elif k in ("通过", "passed"):
        summary["passed"] = val
    elif k in ("失败", "failed"):
        summary["failed"] = val
    elif k in ("错误", "error", "errors"):
        summary["errors"] = val
    return summary


def _load_run_result(project_root, spec_name) -> dict | None:
    """读取裁决结果文件（三路候选，不可得返回 None）。

    优先级：
    1. 私有裁决 .fenix/verify-progress/<spec>/.fenix-run-result.json（full
       模式机械裁决专属副本，路径本身已含 spec 名，免归属校验）；
    2. fast-track 快照 .fenix/verify-progress/<spec>/impl-result.json
       （fast-track 收口经 _write_impl_result_snapshot 整体落盘，裁决段在
       verification 嵌套内）；优先级居中理由：fast-track 升级 full 后新裁决
       落候选 1，必须压过 fast-track 期旧快照，故快照只能插在两者之间；
    3. 共享 .fenix/.fenix-run-result.json（跨候选垫底）。

    候选 2/3 须显式携带与当前 spec 一致的 spec 字段，缺失或不符均视为
    其它 spec 残留忽略（fail-closed）；损坏/非对象同样跳过继续下一路，
    全部候选不可得返回 None（fail-closed）。
    """
    # 读侧形态白名单（item 87200f11aa7a，同 parse_report 口径）
    if validate_spec_name(spec_name):
        return None
    # (路径, 须 spec 字段严格归属校验) 逐项内联声明归属要求（code-review item
    # dcf801f87e9a），消除「须校验候选集」用枚举索引 {1, 2} 与列表书写顺序的
    # 隐式耦合——重排/插队候选时归属校验覆盖面不再静默漂移：fast-track 快照
    # （写侧整体落盘收口 dict，spec 键在）与项目根共享文件须校验；首个专属
    # 副本路径本身已含 spec 名免校验
    candidates = [
        (
            Path(project_root) / ".fenix" / "verify-progress" / spec_name / ".fenix-run-result.json",
            False,
        ),
        (
            Path(project_root) / ".fenix" / "verify-progress" / spec_name / "impl-result.json",
            True,
        ),
        (
            Path(project_root) / ".fenix" / ".fenix-run-result.json",
            True,
        ),
    ]
    for path, needs_spec_check in candidates:
        try:
            if not path.exists():
                continue
        except OSError:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        # RecursionError 非 ValueError 子类：超深嵌套 run-result JSON 会使
        # loads 递归爆栈直穿本兜底（同目录 quality_gates.py 同款口径）
        except (json.JSONDecodeError, OSError, TypeError, UnicodeDecodeError, RecursionError):
            continue
        if not isinstance(data, dict):
            continue
        # 归属校验候选必须显式携带匹配的 spec 字段：缺字段（旧格式/写侧异常）
        # 时无法证明归属，直接放弃该候选（当前处拿不到场景 ID 集做归属推断，
        # 不为弱校验重排调用方签名），避免他 spec 残留被误合成进当前 spec 详情页
        if needs_spec_check and data.get("spec") != spec_name:
            continue
        return data
    return None


def _run_result_verdict_and_bugs(data: dict) -> tuple:
    """从 run-result dict 提取（裁决值, bugs 清单）；无合法裁决返回 ("", [])。

    fast-track：裁决嵌套在 verification.verdict、bugs 在 verification.bugs
    （fast_track_result.py 契约）；full 模式：顶层 status 即裁决值、顶层 bugs
    （agents/verifier.md schema）。verdict 非法取值一律 fail-closed 拒收。
    """
    ver = data.get("verification")
    if isinstance(ver, dict) and ver.get("verdict") in ("verified", "bug-found"):
        bugs = ver.get("bugs")
        return ver["verdict"], bugs if isinstance(bugs, list) else []
    if data.get("status") in ("verified", "bug-found"):
        bugs = data.get("bugs")
        return data["status"], bugs if isinstance(bugs, list) else []
    return "", []


def _verdict_from_run_result(project_root, spec_name) -> dict:
    """从 .fenix-run-result.json 的裁决段合成 verdict（verification-report.md 缺失时兜底）。

    fast-track 单 agent 全包不产 verification-report.md，裁决结论只存在于
    .fenix-run-result.json 的 verification 段（fast_track_result.py 契约）；
    full 模式 md 缺失时结果文件顶层 status 也可能是裁决值。缺失/非法一律
    fail-closed 返回 exists: False（维持空态，不伪造结论）。

    summary 类型契约：本合成路径三桶计数为 int（含 0）、product_bugs=len(bugs)、
    env_issues 恒 None；与 md 解析路径（parse_verdict）的 str/None 形态不同源
    （同键跨路径 str|int|None 三态，消费方须容忍，详见 parse_verdict docstring）。
    """
    data = _load_run_result(project_root, spec_name)
    if data is not None:
        verdict_value, _bugs = _run_result_verdict_and_bugs(data)
        if verdict_value:
            scenarios = (
                data.get("verification", {}).get("scenarios")
                if isinstance(data.get("verification"), dict)
                else None
            )
            if not isinstance(scenarios, list):
                scenarios = data.get("scenarios")
            summary = {
                "passed": 0,
                "failed": 0,
                "errors": 0,
                "product_bugs": len(_bugs),
                "env_issues": None,
            }
            if isinstance(scenarios, list):
                for sc in scenarios:
                    status = sc.get("status") if isinstance(sc, dict) else None
                    if status in ("pass", "passed"):
                        summary["passed"] += 1
                    elif status in ("fail", "failed"):
                        summary["failed"] += 1
                    elif status == "error":
                        summary["errors"] += 1
                    # warning/exempt 豁免类不入三桶（与裁决链豁免语义一致）
            return {
                "exists": True,
                "status": (
                    "✅ 验证通过（verified）"
                    if verdict_value == "verified"
                    else "❌ 未通过（Bug Found）"
                ),
                "status_detail": f"裁决: {verdict_value}",
                "conclusion": "",
                "summary": summary,
            }
    return {"exists": False, "status": "", "status_detail": "", "conclusion": "", "summary": {}}


def parse_verdict(project_root, spec_name) -> dict:
    """解析 verification-report.md 的验证结论，供 Dashboard 直接展示。

    返回: {"exists", "status", "status_detail", "conclusion", "summary"}
    - status: 结论标题（如 "环境不可达，无法验证" / "❌ 未通过（Bug Found）"）
    - status_detail: **状态:** 行（如 "环境问题 — Dashboard 服务未启动"）
    - conclusion: 结论段落（人类可读，避免用户只看 "0通过, 31失败"）
    - summary: {"passed","failed","errors","product_bugs","env_issues"} 尽力解析。
      类型契约（随产物路径漂移，消费方须按 str|int|None 三态容忍）：
      md 解析路径各值为 str（正则捕获组原样，如 "10"）或 None（未解析到，
      语义=「未知/不展示」，勿与 0 混做算术或严格相等）；run-result 合成路径
      （_verdict_from_run_result）为 int（含 0 计数），env_issues 恒 None。
      前端（detail.tsx verdictTone/VerdictPanel）以 parseInt + 模板串插值渲染，
      对 str/int 均兼容，仅以 != null 判「是否展示」；两路径形态分别被
      test_verify_report_gate / test_dashboard_data 断言钉死，勿单侧归一。

    md 文件缺失时回退 .fenix-run-result.json 的裁决段（_verdict_from_run_result）：
    fast-track 模式不产 verification-report.md，原先 verdict.exists 恒 False，
    列表「验证」列 Popover 与详情页 VerdictPanel 对 fast-track spec 恒隐。
    md 在盘但解析全空（status/conclusion 空串且 summary 五键全 None）时走同一
    兜底，命中后返回值附可选标记 unparsable_report=True（结论实来自 run-result，
    消费方未读该键不受影响）。
    """
    # 读侧形态白名单（item 87200f11aa7a）：spec_name 拼进 spec/changes/ 读
    # 路径，同 parse_report 口径 fail-closed（不走 run-result 兜底，防兜底
    # 读取同样吃非法名）。
    if validate_spec_name(spec_name):
        return {"exists": False, "status": "", "status_detail": "", "conclusion": "", "summary": {}}
    path = Path(project_root) / "spec" / "changes" / spec_name / "verification-report.md"
    try:
        if not path.exists():
            return _verdict_from_run_result(project_root, spec_name)
    except OSError:
        return _verdict_from_run_result(project_root, spec_name)
    try:
        content = path.read_text(encoding="utf-8")
    except Exception:
        # 读取/解码失败（权限抖动、编码异常、并发截断窗口）与「md 缺失」共用
        # 同一兜底（code-review item 409a469e4156）：置空串照常解析会返回
        # exists=True 且 status/summary 全空的结论（前端空面板），而 run-result
        # 里明明有可用裁决数据——读失败的降级方向不能比缺失更差。
        return _verdict_from_run_result(project_root, spec_name)

    summary = {
        "passed": None,
        "failed": None,
        "errors": None,
        "product_bugs": None,
        "env_issues": None,
    }
    status = ""
    status_detail = ""
    conclusion = ""
    conclusion_mode = False

    for raw in content.split("\n"):
        s = raw.strip()
        # 结论标题：## 结论[: 内联] / ## 结论摘要 / ## 判定结论[: 内联]。
        # 收紧为「结论(摘要)?」后仅接受冒号内联或行尾：尾随无冒号文本的变体
        # 标题（如「结论与建议」「结论说明」）不命中，避免尾文本被误并入
        # status 且后续正文被持续折进 conclusion
        m = re.match(r"^#{2,4}\s*(?:判定)?结论(摘要)?\s*(?:[：:]\s*(.*))?$", s)
        if m:
            status = (m.group(2) or "").strip() or status
            conclusion_mode = True
            continue
        if conclusion_mode:
            if re.match(r"^#{2,4}\s+", s):
                conclusion_mode = False
            elif s.startswith("**状态"):
                # 权威写侧「**状态：detail**」由前缀/行尾两分支清洗干净；
                # 非规范变体「**状态:** detail」（粗体在冒号前闭合）会残留
                # 行中部「**」，strip 前再补一次行首粗体闭合符清洗
                status_detail = re.sub(
                    r"^\*+\s*", "", re.sub(r"^.*?状态\s*[：:]\s*|\*\*\s*$", "", s)
                ).strip()
            elif s.startswith(("|", "---", "-", "**", ">")):
                pass
            elif s:
                # 行间用 \n 衔接、空行落为段落分隔（\n\n），保住 markdown 段落结构供前端渲染
                conclusion += ("\n" if conclusion else "") + s
            elif conclusion:
                conclusion += "\n"
        # 备选状态：**验证结果**：❌ 未通过（Bug Found）
        m2 = re.match(r"^\*\*\s*验证结果\s*\*\*\s*[：:]\s*(.+)$", s)
        if m2 and not status:
            status = m2.group(1).strip()
        # 表格行：| 通过 | 0 |
        m3 = re.match(r"^\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|", s)
        if m3:
            summary = _fold_summary(summary, m3.group(1), m3.group(2).strip())
            continue
        # 行内计数：通过：0
        # 值字符类含小数点段（code-review item 17a904d213df）：与 _fold_summary
        # 纯计数门「小数容之无害」口径对齐，行内小数计数（如「通过：12.5」）
        # 不再因字符类缺「.」漏捕；捕获值仍经同一计数门过滤
        m4 = re.match(r"^([^|#]{1,12})\s*[：:]\s*([\dN/A\-＋+.]+)\s*$", s)
        if m4:
            summary = _fold_summary(summary, m4.group(1), m4.group(2).strip())

    # 兜底：全文搜索计数（处理 "通过：0 | 失败：0 | 错误：10" 行内连写）
    if any(v is None for v in summary.values()):
        for pat, field in [
            # 前缀环视同 failed/errors 口径：紧邻 CJK 的动宾叙事（未通过/冒烟用例通过：N）不命中
            # [fenix-ignore:35c45d919fae] 「通过率/失败率/错误率：N」形态中「率」隔断关键词与冒号，兜底正则要求关键词后紧跟 [：:]（\s* 仅吃空白）故永不命中，_fold_summary 键表亦无率形键，passed/failed/errors 保持 None，所述误折桶不可复现（实测正则三率形态均 None）
            (r"(?<![一-鿿])通过", "passed"),
            # failed/errors 补同类否定环视（code-review item 3d6dcce58d8e），
            # 防叙事文本误折进失败计数：① 前缀——「重试失败：3」「登录失败：2」
            # 动宾叙事关键词紧邻 CJK 汉字不命中，真计数行关键词总在行首或分隔符
            # （|、空格、粗体星号、冒号）之后（未/不 前缀同被此环视覆盖）；
            # ② 紧邻后缀——「失败率/失败次数/错误码/错误数」本由下方冒号紧邻要求
            # 结构性排除（关键词后仅吃空白），lookahead 显式钉死防词表或邻接
            # 规则演进时静默复活
            (r"(?<![一-鿿])失败(?![率次码数])", "failed"),
            (r"(?<![一-鿿])错误(?![率次码数])", "errors"),
            (r"产品\s*Bug", "product_bugs"),
            ("环境问题", "env_issues"),
        ]:
            if summary[field] is not None:
                continue
            # f-string 拼接：% 格式化与正则里的 % 字面量混用会在词表演进时抛 ValueError
            # 字符类含 em dash「—」：与 _EMPTY_VALUE_MARKERS 同源覆盖，em dash 占位值
            # 捕获后由下方共享排除表过滤（原字符类不含时该项在兜底路不可达）
            mm = re.search(rf"{pat}\s*[：:]\s*([\dN/A\-＋+—.]+)", content, re.I)
            if mm and not _is_empty_value(mm.group(1)):
                # 兜底命中同过 _fold_summary 纯计数门（code-review item
                # 4da126735812）：捕获字符类含字母 N/A 与分隔符且无行尾锚定，
                # 「通过：NA」等非计数形态原样折进 summary 会让前端
                # parseInt 得 NaN。
                _val = mm.group(1).strip()
                if _is_count_value(_val):
                    summary[field] = _val

    # 解析全空兜底（code-review item cbb6ceca33da）：md 在盘且可读但内容为
    # 空/截断/方言不符（写侧崩溃留下的半截文件）时，status 空串、conclusion
    # 空串且 summary 五键全 None——对前端与读失败是同一种空面板，而
    # .fenix-run-result.json 里可能有完整可用裁决。对齐 409a469e4156 原则
    # （降级方向不能比缺失更差），走同一兜底；兜底也无裁决（无 run-result 或
    # 其无裁决段）时维持现状空结论，exists=True 继续保留「md 在盘」信号。
    # conclusion 非空不触发：此时面板并非全空，兜底会丢已解析出的人类可读
    # 结论正文，降级方向反而变差。
    if not status and not conclusion and all(v is None for v in summary.values()):
        fallback = _verdict_from_run_result(project_root, spec_name)
        if fallback and fallback.get("exists"):
            # 标记来源：结论实来自 run-result 而非盘上报告（后者不可解析）
            fallback["unparsable_report"] = True
            return fallback

    return {
        "exists": True,
        "status": status,
        "status_detail": status_detail,
        "conclusion": conclusion.strip()[:600],
        "summary": summary,
    }


def _iter_failure_scenarios(report, *, only_non_product):
    """parse_bugs / parse_filtered_failures 共享的失败场景枚举骨架（单点）。

    链路：scenarios 非 list 防护（对齐 parse_run_result_scenarios 防护口径）→
    非 dict 条目跳过 → status 三值枚举过滤（引擎写 "fail"，裁决链
    enforce_status_mapping 与裁决 Agent 产 "failed"，"error" 同档；warning
    不入）→ classification 方向过滤（only_non_product=True 仅收非 product-bug
    分类，旧格式无分类不产条目；False 收 product-bug、无分类与未知值，fail-open）
    → screenshots basename 归一（report.json 存服务器本地绝对路径，前端拼
    /screenshots/<project>/<spec>/<file> 路由，只取 basename）。

    产出 (sc, status, classification, screenshots)；产出字段组装（bugs 逐断言
    展开 / filtered_failures 场景级摘要）仍归各调用方——两函数仅共享此防护
    骨架，差异面留在各自循环体内。
    """
    from core.verdict_check import VERDICT_CLASSES

    non_product_classes = tuple(c for c in VERDICT_CLASSES if c != "product-bug")
    scenarios = report.get("scenarios")
    # scenarios 为非可迭代标量（部分写入/手改）时按空处理
    if not isinstance(scenarios, list):
        scenarios = []
    for sc in scenarios:
        if not isinstance(sc, dict):
            continue
        status = sc.get("status")
        if status not in ("fail", "failed", "error"):
            continue
        classification = sc.get("classification")
        if only_non_product:
            if classification not in non_product_classes:
                continue
        elif classification in non_product_classes:
            continue
        shots = sc.get("screenshots")
        if not isinstance(shots, list):
            shots = []
        screenshots = [
            os.path.basename(s)
            for s in shots
            if isinstance(s, str) and s.strip()
        ]
        yield sc, status, classification, screenshots


def parse_bugs(project_root, spec_name) -> list:
    """聚合 bug 列表：来自 report.json 的失败/错误场景。

    返回: [{"source": "report", "severity", "scenario_ids", "assertion_type",
            "description", "evidence", "screenshots"}]

    bug 只从结构化的 report.json 提取（每条失败/错误场景 + 失败断言 + 截图）。
    不再从 verification-report.md 逐行正则猜测——Markdown 是人读文档，逐行抓
    「bug/缺陷/失败」关键词会把「环境失败」「被修复缺陷的背景描述」「通过型报告」
    误判为产品缺陷（add-parallelism、fix-worktree-agent-cwd、fix-add-parallelism 等
    均因此产生过大量虚假 bug）。

    状态枚举对齐写入侧（裁决后失败场景不再消失）：引擎写 "fail"（engine.py
    _determine_scenario_status），裁决链 enforce_status_mapping（verdict_check.py）
    与裁决 Agent 自写报告产 "failed"——两族取值都算失败场景；warning 保持不记
    Bug（合规报告禁止 product-bug 挂 warning，会被强制 failed）。
    分类过滤（add-verdict-evidence-taxonomy）：test-defect/flaky/env 归类 =
    非产品缺陷，不进 Bug 列表（与报告「产品 Bug」计数同语义）；product-bug、
    旧格式无分类（向后兼容）及未知取值（fail-open）照常收录。

    回退（第五读侧缺口）：report.json 缺失/损坏时从 .fenix-run-result.json 的
    bugs 清单收录（fast-track 嵌套 verification.bugs，full 模式 verifier 顶层
    bugs；裁决段由 _run_result_verdict_and_bugs 单点解析）——fast-track 不产
    report.json，原先详情页 Bug 列表对其恒空（source 标记 "run-result"）。
    条目统一携带 scenario/assertion 兼容字段（前端 dashboard.ts 类型为单数
    bug.scenario / bug.assertion，后端原先只给 scenario_ids/assertion_type，
    「关联场景」「断言类型」两行因此从未渲染过）。
    """
    bugs = []
    report = parse_report(project_root, spec_name)
    if not report.get("exists") or report.get("error"):
        # report.json 缺失/损坏：run-result bugs 清单回退（fail-closed 无数据返回 []）
        data = _load_run_result(project_root, spec_name)
        if data is None:
            return bugs
        _verdict, rt_bugs = _run_result_verdict_and_bugs(data)
        # severity 归一：fast-track.md 模板是 critical|major|minor，verifier 自由
        # 产出实测漂移为 high|medium|low（agents/verifier.md 步骤 8 未定义条目
        # schema）——读取端统一映射到前端三档色系，未知值原样透传由前端兜底。
        severity_map = {
            "critical": "critical",
            "high": "major",
            "major": "major",
            "medium": "major",
            "minor": "minor",
            "low": "minor",
        }
        # verifier 自由 schema 字符串字段归一（code-review c60282f03d11）：
        # description/title/location 兜底 str() 归一，与同分支 evidence 归一
        # 口径对齐，防止 dict/list 直透前端渲染异常。
        def _norm_bug_text(v):
            if isinstance(v, dict):
                return json.dumps(v, ensure_ascii=False)
            if isinstance(v, str):
                return v
            return str(v) if v is not None else ""

        for bug in rt_bugs:
            if not isinstance(bug, dict):
                continue
            ev = bug.get("evidence")
            if isinstance(ev, dict):
                ev = json.dumps(ev, ensure_ascii=False)
            elif not isinstance(ev, str):
                ev = ""
            # root_cause 复用 evidence 同款归一（dict → JSON 串，非 str → ""）
            rc = bug.get("root_cause")
            if isinstance(rc, dict):
                rc = json.dumps(rc, ensure_ascii=False)
            elif not isinstance(rc, str):
                rc = ""
            scenario_ids = bug.get("scenario_ids")
            if not isinstance(scenario_ids, list):
                scenario_ids = []
            assertion_type = bug.get("assertion_type") or ""
            # severity 查表前收敛为 str（同段字段归一口径）：dict/list 等不可哈希
            # 真值直接 severity_map.get() 会抛 TypeError 使本端点 500，非 str 一律
            # 按未知档位回 "major"。
            raw_severity = bug.get("severity")
            if not isinstance(raw_severity, str):
                raw_severity = ""
            bugs.append(
                {
                    "source": "run-result",
                    "severity": severity_map.get(raw_severity, raw_severity) or "major",
                    "scenario_ids": scenario_ids,
                    "assertion_type": assertion_type,
                    "description": _norm_bug_text(
                        bug.get("description") or bug.get("title") or ""
                    ),
                    "evidence": ev or rc,
                    "root_cause": rc,
                    "classification": None,
                    "status_corrected": False,
                    "screenshots": [],
                    # verifier 自由 schema 透传（id/title/location），fast-track 无则缺省
                    "id": bug.get("id") or "",
                    "title": _norm_bug_text(bug.get("title")),
                    "location": _norm_bug_text(bug.get("location")),
                    # 前端卡片渲染兼容字段（bug.scenario / bug.assertion）
                    "scenario": ", ".join(str(s) for s in scenario_ids),
                    "assertion": assertion_type,
                }
            )
        return bugs
    for sc, status, classification, screenshots in _iter_failure_scenarios(
        report, only_non_product=False
    ):
        # assertion_results 为 null（部分写入/手改）时按空处理，对齐 _iter_failure_scenarios 防护口径
        assertion_results = sc.get("assertion_results")
        if not isinstance(assertion_results, list):
            assertion_results = []
        failed_assertions = [
            a
            for a in assertion_results
            if isinstance(a, dict) and not a.get("pass", True)
        ]
        # 裁决分类与证据（add-verdict-evidence-taxonomy 3.1）：从场景条目摘取；
        # 旧格式 report.json 无 classification/evidence 字段时为空/缺省，向后兼容。
        # 断言级证据优先（message/detail/actual，沿用分类化改造前的既有展示口径）；
        # 场景级结构化 evidence（judge 增强产出）仅在断言证据全空时兜底，
        # 保证旧数据/断言结果为空的失败场景仍有证据可见。
        # 与 parse_filtered_failures 的 evidence_summary 链（first_failed_step →
        # failed_assertions 首项 actual）口径不同：那边无断言级逐条字段，
        # 只从场景结构化 evidence 摘要。
        sc_evidence = sc.get("evidence")
        if isinstance(sc_evidence, dict):
            sc_evidence = json.dumps(sc_evidence, ensure_ascii=False)
        elif not isinstance(sc_evidence, str):
            sc_evidence = ""
        for a in failed_assertions or [{}]:
            bugs.append(
                {
                    "source": "report",
                    "severity": "major" if status in ("fail", "failed") else "critical",
                    "scenario_ids": [sc.get("scenario_id") or "?"],
                    "assertion_type": a.get("type", "step"),
                    # or 链空值口径（对齐 run-result 回退分支）：description 显式为
                    # null 时也回落「未命名场景」，None 不直透前端（code-review 25e03b18223f）
                    "description": sc.get("description") or "未命名场景",
                    "evidence": (a.get("message") or a.get("detail") or a.get("actual") or "")
                    or sc_evidence,
                    "classification": classification,
                    "status_corrected": sc.get("status_corrected", False),
                    "screenshots": screenshots,
                    # 前端卡片渲染兼容字段（bug.scenario / bug.assertion，类型单复数漂移）
                    "scenario": str(sc.get("scenario_id") or "?"),
                    "assertion": a.get("type", "step"),
                }
            )
    return bugs


def parse_filtered_failures(project_root, spec_name) -> list:
    """提取被分类过滤（非 product-bug）的失败/错误场景摘要（fix-verify-verdict-visibility）。

    返回: [{"scenario_id", "classification", "evidence_summary", "screenshots",
            "status_corrected", "status"}]

    与 parse_bugs 互为互补面（同一过滤语义的互补侧）：bugs 收录 product-bug 与
    旧格式无分类（fail-open）；filtered_failures 仅收录 test-defect/flaky/env 分类
    的失败/错误场景——二者过滤条件互斥，不双计。旧格式 report.json 无
    classification 字段 → 不产生条目（fail-open 语义，向后兼容）。

    evidence_summary 回退链（对齐设计 Decision 3）：evidence.first_failed_step
    （裁决 Agent 产出的人类可读理由）→ evidence.failed_assertions 首项 actual →
    空串；缺字段不抛错。
    """
    out = []
    report = parse_report(project_root, spec_name)
    if not report.get("exists") or report.get("error"):
        return out
    for sc, status, classification, screenshots in _iter_failure_scenarios(
        report, only_non_product=True
    ):
        # evidence 摘要：first_failed_step → failed_assertions 首项 actual → 空串
        evidence_summary = ""
        sc_evidence = sc.get("evidence")
        if isinstance(sc_evidence, dict):
            ffs = sc_evidence.get("first_failed_step")
            if isinstance(ffs, str) and ffs.strip():
                evidence_summary = ffs
            else:
                failed_assertions = sc_evidence.get("failed_assertions")
                if isinstance(failed_assertions, list) and failed_assertions:
                    first = failed_assertions[0]
                    if isinstance(first, dict):
                        actual = first.get("actual")
                        if isinstance(actual, str) and actual.strip():
                            evidence_summary = actual
        out.append(
            {
                # 空值归一与 parse_bugs 同口径（code-review item f885ca178d53）：
                # or 兜底使显式 null 与缺失同归 "?"，None 不直透前端
                "scenario_id": sc.get("scenario_id") or "?",
                "classification": classification,
                "evidence_summary": evidence_summary,
                "screenshots": screenshots,
                "status_corrected": sc.get("status_corrected", False),
                "status": status,
            }
        )
    return out
