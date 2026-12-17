"""provider_circuit.py — ProviderCircuit：provider 熔断/切换冷却/探针/4xx 与当日 attempt 计数（refactor-core-packages 阶段 2）。

状态同迁（design D3 规则 1）：provider_circuits 与 per-provider 当日 attempt
计数随组件迁移；门面经 property 委托保持 `runner.provider_circuits` 等路径可用。
时间源 `self._pm._now()`、配置 `self._pm._get_config()` 经门面回引（规则 3）——
测试对 `runner._now` 的 monkeypatch 补丁缝保持有效。
"""

import json
import re
import threading
import time
from core.admin_store import AdminStore, ESCALATION
from core.agent_runner.run_files import append_run_line
from core.timelib import from_epoch, parse_ts
from datetime import datetime, timezone
from typing import Optional, Dict

# ── provider 熔断（fix-stashpop-deadlock：provider-fault-fuse） ──────────────
# 同一 provider 在滚动窗口内累计 HTTP 4xx（400/401/403/404）达阈值 → circuit_open，
# 冷却期内不再派发该 provider（直接失败、不启动 claude、不计入 spec 连续失败重试、
# 不触发状态机回退）。冷却结束后首个派发作半开探针，200 闭合、仍 4xx 重新冷却。
# 5xx/网络错误不计数（属瞬态，走既有 retry）。常量化便于调参，不落盘（见 design D3）。
PROVIDER_CIRCUIT_WINDOW_SECONDS = 300  # 滚动窗口 5 分钟
PROVIDER_CIRCUIT_THRESHOLD = 3  # 窗口内 4xx 达此次数 → 熔断
PROVIDER_CIRCUIT_COOLDOWN_SECONDS = 1800  # 冷却 30 分钟
# 计入熔断的 HTTP 4xx 状态码（401 与 400/404 一并计数：余额不足同样要防烧钱；
# 403 同为鉴权/订阅类——inferaiapi 实测「API Error: 403 No active subscription」
# 反复原地重试烧链预算，fix-403-auth-failover-blindspot 一并纳入）
PROVIDER_CIRCUIT_4XX = (400, 401, 403, 404)
# 熔断拦截 error 文案标记（code-review item 17e5cb41806e）：_circuit_open_error
# 生产源与全部消费点的子串匹配（pipeline.py 等）共用同一常量，防措辞调整使
# 消费点静默失配（与 runner.FROZEN_TERMINATED_ERROR_PREFIX 同一约定）。
PROVIDER_CIRCUIT_ERROR_MARKER = "provider circuit open"
# 半开探针成功判据：claude CLI 正常退出（视作网关 200）。解析不到 code 视为失败、不计数。
# （code-review item 8f7f04802d6b）原 PROVIDER_CIRCUIT_PROBE_SUCCESS_CODE 常量
# 全仓零引用——探针成败实际以 `_record_provider_probe(success=bool)` 的实参为准，
# 该常量是与真实逻辑脱节的死配置（可能静默漂移），已移除。

# ── provider 切换冷却（add-provider-failover：failover-dispatch） ──────────
# 与 4xx 熔断（provider-fault-fuse）独立的字段：切换类错误（unrecognized_model / 5xx /
# 网络错误）不计入 4xx 计数，而是把该 provider 推进到"switch 冷却"，链选择时跳过冷却中
# 候选；冷却到期主链自动复位优先（design D3：只触发链前进+短冷却，不永久拉黑）。
# 默认 300s，可配 pm.failover.switch_cooldown_seconds。
PROVIDER_SWITCH_COOLDOWN_SECONDS = 300
# 今日（2026-08-27）真实故障文本 fixture（inferaiapi / aliyun 各自拒绝 deepseek 变体）：
# claude CLI 经 SDK 包装时把 unrecognized_model 打到 stderr，形如下列；用于 classify_switch_error
# 文本匹配（design D2）。中央化便于日后新增网关报错形态。
# 网关「model not found」正文形态收窄正则（单源常量）：not found 前的 model
# 后缀只能是「空 / 引号模型名 / 含 - . / : 分隔符的模型 id」（真实模型名几乎
# 必带分隔符），「model file not found」等与网关无关的本地错误不命中。切换类
# 与拒模型两词表共用同一正则（同形态一判——2026-11-10 add-maintenance-lane-
# provider-failover 验证修复：拒模型记账 WARNING 须覆盖该正文形态，此前仅命中
# 切换类导致链前进但无记账、瞬断通道仍原地重试同一必拒模型）。
MODEL_NOT_FOUND_TEXT_PATTERN = (
    r"model[_\s]+(?:\"[^\"]*\"|'[^']*'|[\w.\-/:]*[\-./:][\w.\-/:]*)?[_\s]*not[_\s]{0,2}found"
)
SWITCH_ERROR_TEXT_PATTERNS = (
    r"unrecognized_model",
    r"unrecognized model",
    # 第三条收窄（code-review item 86524e70841b）：原先 model/not/found 三词以
    # . * 放宽连接，「model file not found」等与网关无关的本地错误也会被判切换类
    # （触发 provider switch 冷却并推进 failover 链 + classify_transient_error
    # 通道 1 瞬断记账）。收窄正则现单源化为上方 MODEL_NOT_FOUND_TEXT_PATTERN
    # （2026-11-10 add-maintenance-lane-provider-failover 验证修复起与拒模型
    # 词表共用），已登记网关样例（tests/test_provider_failover「model not
    # found: deepseek-v4-flash」、tests/test_harness_dsh_adapter
    # 「Model "x" not found」「Model not found」、OpenAI 错误码形态
    # model_not_found）保持命中；正/反例 fixture 断言见
    # tests/test_transient_backoff.py TestClassifyTransientError。
    MODEL_NOT_FOUND_TEXT_PATTERN,
)
# ── 429 限流分类与限流冷却（add-code-review-concurrency-and-429-resilience D3）──
# 2026-09-24 事故：bigmodel 网关 429（`API Error: Request rejected (429) ·
# [1302][您的账户已达到速率限制...]`）不在任何容错分类里，CLI 内部重试耗尽后
# 整 run terminal_reason=api_error 终态失败。本组常量把 429 限流纳入切换类
# 错误（驱动链前进），命中时 provider 进「限流冷却」——复用 switch 冷却通道
# （同字段 switch_cooldown_until / 同候选跳过语义）但用独立常量时长（便于
# 调参，本期不落配置键）；MUST NOT 计入 PROVIDER_CIRCUIT_4XX（限流是暂时性
# 配额压力，与配额/鉴权故障的 30min 熔断语义不同，双重计数会放大冷却）。
# 注意交叉效应（code-review item e3057419f61f）：瞬断判定 classify_transient_error
# 通道 1 复用 classify_switch_error——429 失败文本同样判瞬断、经 runner
# record_transient_break 计入**全局瞬断指纹熔断**（同指纹 600s 窗内达阈值即
# 全局冻结新派发，属纵深防御）；本组「与 4xx 熔断语义分账」仅指
# PROVIDER_CIRCUIT_4XX 计数通道，不豁免全局瞬断通道。
# 签名保守三选（任一命中即分类，design D3/风险节：签名集收敛于显式限流形态，
# 不做宽泛子串匹配——fixture 文本并不含全部三种签名，按「全匹配」则 fixture
# 自身无法分类）：
RATELIMIT_ERROR_TEXT_PATTERNS = (
    # 右数字边界 (?!\d)（code-review item e2a5e59e6cc4）：与 parse_api_error_status
    # 的同口径收口对齐——无边界时 "HTTP 4290"/"HTTP 4295" 等更长数字串被前缀
    # 命中、误判限流并推进 300s 冷却；合法 fixture（"HTTP 429 Too Many
    # Requests" / dsh "HTTP 429 rate limited: …"）后继非数字，不受影响。
    r"HTTP\s*429(?!\d)",  # HTTP 429 显式形态
    r"\[1302\]",       # bigmodel 网关限流错误码（2026-09-24 实测 fixture 命中）
    r"rate_limit",     # error type / SDK 文本形态（rate_limit_error 等）
)
# 限流冷却时长（秒）：与 switch 冷却同量级（300s），独立常量便于调参。
# 本期不落配置键（spec failover-dispatch delta：调参改常量）。
PROVIDER_RATELIMIT_COOLDOWN_SECONDS = 300
# ── 429 重置时间解析与配额冻结（evo-quota-reset-dispatch-freeze 1.1）──────
# 429 报文自带重置时间戳（2026-11-10 事件原文「限额将在 2026-11-10 10:43:04
# 重置」），命中限流分类时解析该时刻并把 provider 冷却到期取 max(既有固定冷却,
# 重置时刻)——重置窗口（小时级）远长于固定冷却（300s），按固定冷却反复重试
# 是纯浪费（12.5h 配额窗 13/13 连灭实证）。签名保守三选（任一命中即解析；
# 与 RATELIMIT_ERROR_TEXT_PATTERNS 同款「不做宽泛子串匹配」纪律），日期时间
# 为 naive 墙钟形态（实测无时区后缀），秒段可省略（默认 :00）。解析失败
# （格式变化/缺失/时刻已过期）回退既有固定冷却，行为不劣于现状。
QUOTA_RESET_TIME_PATTERNS = (
    r"限额将在\s*(\d{4}-\d{2}-\d{2})[T\s]+(\d{2}:\d{2}(?::\d{2})?)\s*重置",
    r"重置(?:时间|时刻)\s*[:：]?\s*(\d{4}-\d{2}-\d{2})[T\s]+(\d{2}:\d{2}(?::\d{2})?)",
    r"resets?(?:\s+(?:at|on))?\s*(\d{4}-\d{2}-\d{2})[T\s]+(\d{2}:\d{2}(?::\d{2})?)",
)
# 配额冻结归因标记（evo-quota-reset-dispatch-freeze 2.1）：chain_exhausted
# 归因注入配额冻结语义（provider/重置时刻清单），派发器读侧以子串识别该
# 归因。与 MODEL_CHAIN_UNAVAILABLE_MARKER 同一约定（标记自含语义、措辞调整
# 不会静默失配——消费点共用本常量）。
PROVIDER_QUOTA_FROZEN_MARKER = "[provider-quota-frozen]"
# 429 打死 run 的自动重派上限（design D4）：同一链条 429 终态后冷却到期自动
# 重派至多 1 次，重派仍 429 按既有失败路径收场升级人工，MUST NOT 无限重派
# （限流期重派风暴防线：上限 1 + provider 冷却期内不派发 + 既有预算守卫）。
RATELIMIT_REDISPATCH_MAX = 1
# ── 拒模型快速 failover（add-impl-selfcheck-model-probe 2.1）───────────────
# unrecognized_model 是 provider **明确返回**的确定性模型失败（非瞬态网关故障）：
# 同一 (provider, model) 再试必然再拒。既有 add-provider-failover 已把它纳入
# SWITCH_ERROR_TEXT_PATTERNS 驱动链前进，但既有 transient 判定（通道 1 全量
# stderr 匹配 switch patterns）同时让它落入瞬断通道——原地退避重试同一拒模型 +
# 记全局瞬断指纹，均为纯浪费（2026-09 实测 22 个 impl run 秒死、同因重派每
# 2-5 分钟一个）。本组常量把 unrecognized_model 从瞬态中**收窄**出来：识别命中
# 即记 WARNING 并沿链原地切换下一可用模型，不进原地重试、不递增 transient
# 熔断/同因重派计数。
UNRECOGNIZED_MODEL_TEXT_PATTERNS = (
    r"unrecognized_model",
    r"unrecognized model",
    # 第三条（2026-11-10 add-maintenance-lane-provider-failover 验证修复，
    # SPEC 场景「拒模型换候选并在链尾归因」）：网关「Model not found:
    # <model>」HTTP 400 正文（只进 result 事件 result 字段）同为 provider
    # 明确返回的确定性拒模型——此前仅命中切换类词表：车道候选环链前进但无
    # 记账 WARNING（_record_unrecognized_model 不触发），dispatch 侧
    # _record_4xx_or_transient 还会把该形态误入 4xx 熔断计数。与切换类第三条
    # 共用收窄正则，本地错误形态不命中；本判定是切换类的真子集关系保持。
    MODEL_NOT_FOUND_TEXT_PATTERN,
)
# ── CLI stderr 启动期诊断噪声行（reduce-cli-stderr-noise-attribution D1）────
# claude CLI 启动期对非 Anthropic 模型名打的固定 stderr 诊断（每 run 恰 1 条，
# 转录 line 4，出现与否由模型名唯一决定：glm/deepseek 链 run 全有、claude 链
# 零有），与失败/停滞零区分度——定噪。收口为**独立兄弟常量**供消费端（
# self_review 深扫 first_stderr、knowledge_backfill 失败归因）统一判别，新噪声
# 按具体 pattern 枚举追加即可。上方 UNRECOGNIZED_MODEL_TEXT_PATTERNS 原样保留，
# 仍是 classify_unrecognized_model_error（全仓唯一 pattern 引用点）的判据
# 源——两边语义有意不同、互不替代：那边是裸子串形态（供全量 error 文本匹配、
# 驱动瞬态收窄分类），这边是结构化行首形态（供逐行过滤），本常量 MUST NOT 反向
# 喂给瞬态分类作**正向信号**，也不得原地收窄上方的裸子串形态（会静默改变瞬态
# 分类行为）；classify_transient_error 通道 1 匹配前经 is_cli_stderr_noise
# 逐行剥离属 sanctioned 的过滤消费（code-review item a050b6923bb4）——只收窄
# 瞬断判定面，不改任何裸子串形态的语义。
# MUST NOT 裸 `[claude-code:` 前缀一刀切：诊断行可能携带真实错误语义，且
# classify_transient_error 通道 2 依赖该前缀作瞬断信号。
CLI_STDERR_NOISE_TEXT_PATTERNS = (
    r"^\[claude-code:unrecognized_model\]",
)
# 全链模型不可用语义标记（add-impl-selfcheck-model-probe 2.2）：链尾模型仍被拒
# 时注入失败归因，派发器读侧据此**跳过同因重派**（阻断「switch 冷却到期复位 →
# 重派再撞同一拒模型链」的 2-5 分钟循环）。摘除拒模型条目为人工运维步骤
# （docs/help/runbooks/12-faq.md）。
MODEL_CHAIN_UNAVAILABLE_MARKER = "[model-chain-unavailable]"
# 连接类异常关键字（网络错误 / DNS / 超时 / 连接拒绝）——属瞬态，驱动链前进
SWITCH_ERROR_CONN_PATTERNS = (
    r"connection.*(refused|reset|error|timeout)",
    r"connect.*(refused|reset|error|timeout)",
    r"failed to connect",
    r"name or service not known",  # DNS 解析失败
    r"temporarily unavailable",
    r"network is unreachable",
)
# ── code-fix 车道本地连接类词表（evo-add-codefix-conn-error-cooldown 1.1）──
# 2026-09-28 起 4 天实测：上游网关每日 UTC 20:31 前后约 100 秒连接性窗口烧毁
# code-fix 批（真实死因「API Error: Can't reach the API server (ENOTFOUND)」，
# result 终态 terminal_reason='api_error' + exit_code=1）。共享
# SWITCH_ERROR_CONN_PATTERNS 对该死因文本全部漏判（ENOTFOUND 形态不在其列）。
# 本词表是 **code-fix 车道本地** 常量：仅供连接类失败分类（runner 挂载
# conn_error 布尔，is_code_fix_conn_error 判别单源）消费。MUST NOT 扩充共享
# SWITCH_ERROR_CONN_PATTERNS——该词表被 classify_switch_error 消费、
# runner 以其判定驱动 spec/impl 车道切链与 provider switch 短冷却，扩充即改变
# spec/impl 车道既有切换行为（proposal Non-Goal）；且 ENOTFOUND 属本地 DNS
# 故障，切链无济于事只会烧尽链候选（design D1）。
# 不新增 stderr unrecognized_model 判据：该行是 CLI_STDERR_NOISE_TEXT_PATTERNS
# 登记的 glm/deepseek 链每 run 定噪（成功 run 同样在场），裸匹配 stderr 等价
# 于「exit 1 即命中」，语义与告警文案都会错（design D1）。
CODE_FIX_CONN_ERROR_PATTERNS = (
    r"can't reach the api server",  # 2026-09 实测死因形态（SDK 包装文本）
    r"ENOTFOUND",                   # 本地 DNS 解析失败（getaddrinfo 形态）
    # ── 既有连接类形态收纳（与共享词表同款、车道内独立枚举，非共享引用）──
    r"connection.*(refused|reset|error|timeout)",
    r"connect.*(refused|reset|error|timeout)",
    r"failed to connect",
    r"name or service not known",  # DNS 解析失败
    r"temporarily unavailable",
    r"network is unreachable",
)


def match_code_fix_conn_error_text(text: str) -> bool:
    """判断失败文本是否命中 code-fix 车道本地连接类词表（1.1）。

    纯函数（无副作用）；词表语义只定义在这一处。匹配忽略大小写
    （ENOTFOUND 实测以大写出现、SDK 文本大小写混排，与
    classify_switch_error 的 IGNORECASE 口径一致）。
    """
    if not text:
        return False
    for pat in CODE_FIX_CONN_ERROR_PATTERNS:
        if re.search(pat, text, re.IGNORECASE):
            return True
    return False


def is_code_fix_conn_error(last_result, exit_code) -> bool:
    """判别末次 result 事件是否 code-fix 车道「连接类 api_error」（1.1/1.2 判别单源）。

    三判据（spec R1，全部命中才判连接类）：
    - ``terminal_reason == "api_error"``（与 is_api_timeout_signature 第一分支
      同源——连接故障与单轮超时同落该宽判终态，靠文本词表二次区分）；
    - ``exit_code != 0``（连接故障 CLI 非零退出）；
    - result 文本命中车道本地 CODE_FIX_CONN_ERROR_PATTERNS。

    ``last_result`` 为空（崩溃/强杀路径无 result 事件）恒 False。与 api_timeout
    布尔的关系（design D2）：api_error 是 api_timeout 的宽判分支，两布尔可同时
    为真——api_timeout 保持「现场抢救」触发语义，conn_error 只驱动车道冷却，
    互不掣肘。
    """
    if not last_result:
        return False
    if str(last_result.get("terminal_reason") or "") != "api_error":
        return False
    if exit_code is None or exit_code == 0:
        return False
    return match_code_fix_conn_error_text(str(last_result.get("result") or ""))


# per-provider 当日 attempt 计数告警上限（design D5：防备备份 provider 悄悄烧贵）；
# 可配 pm.failover.daily_attempts_warn，默认 50。
PROVIDER_DAILY_ATTEMPTS_WARN = 50

# ── 全局瞬断错误指纹熔断（fix-provider-transient-backoff D4 / transient-dispatch-gating） ──
# 与 4xx/switch 冷却同构的进程内存态（重启清零）；同错误指纹在窗口内达阈值
# 触发全局派发冻结。
TRANSIENT_BREAK_WINDOW_SECONDS = 600  # 窗口时长（秒）
TRANSIENT_BREAK_THRESHOLD = 3  # 窗口内同指纹次数达此次数 → 触发熔断
TRANSIENT_BREAK_COOLDOWN_SECONDS = 600  # 触发后全局冻结时长（秒）
TRANSIENT_BREAK_ALERT_THROTTLE_MINUTES = 15  # major 告警节流（分钟）
# evo-transient-storm-alert-context（design D2）：触发全局熔断时注入告警上下文
# 的 attempt 聚合清单有界上限——冻结期内事件持续累积，清单 MUST 有界，避免
# description/evidence 与 admin_alerts.json 无界增长；截断时追加 truncated=<被略去条数>。
TRANSIENT_BREAK_ATTEMPT_LIST_LIMIT = 20
# 指纹归一出口长度上限（code-review item fc5697191906）：指纹源是 runner 拼接
# 的全量 stderr，超长文本（CLI 失控输出 / 网关回显大块 HTML 等）归一后原样成为
# _transient_break_events 字典键，并在触发熔断时被 _alert_transient_break 整段
# 内插进告警 description/evidence 与 ERROR 日志——AdminStore.append 只做条数
# 环形裁剪（MAX_RECORDS=150）、无单条体积上限，告警记录与日志体量随输入线性
# 膨胀。对齐本文件既有有界化纪律（TRANSIENT_BREAK_ATTEMPT_LIST_LIMIT）。
TRANSIENT_FINGERPRINT_MAX_LEN = 2000

# ── 解封渐进恢复（evo-fix-transient-break-unseal-backoff D2/D5）────────────
# 2026-09-22 两场瞬断风暴实证缺口：熔断到期分支清零后立即 _wake_dispatch_after_break
# 一次性放出全部积压——per-spec 600 秒重派延迟在冻结期内已耗完，积压在解封瞬间
# 天然同批并发重撞同一 provider（解封后 35.9 秒再吃失败、16 分 34 秒第二场）。
# 修复：解封后先进入 post-unseal hold（基数×解封次数、封顶），hold 期满只放一条
# 最高优先级派发作探针，观察窗内无同指纹新记账才按队列优先级错峰放行其余积压。
# 缺省值即 design D5 保守档（可配 agents.transient_unseal_*，core/config.py 规范化）；
# backoff_base=0 语义为禁用（回到既有到期即全量放行）。
TRANSIENT_UNSEAL_BACKOFF_BASE_SECONDS = 60  # post-unseal hold 基数秒
TRANSIENT_UNSEAL_BACKOFF_MAX_SECONDS = 600  # hold 封顶秒
TRANSIENT_UNSEAL_PROBE_WINDOW_SECONDS = 120  # 探针观察窗秒
TRANSIENT_UNSEAL_STABLE_WINDOW_SECONDS = 1800  # 解封次数稳定衰减窗秒（30 分钟）
TRANSIENT_UNSEAL_RELEASE_STAGGER_SECONDS = 30  # 错峰放行节拍秒

# ── 信号死法冷却（evo-sigterm-source-tracking-cooldown）────────────────
# CLI 子进程以信号死法结束（Exit 143 / 负信号 -9/-15 等）且非 daemon 关停、
# 非框架自身终止（cancel/supervision 超时/轮次上限强杀）时的 spec 维度冷却：
# 同 spec 连续信号死法达阈值 → 该 spec 冷却，期间其重派被跳过（不耗预算、
# 不起进程），冷却到期自动恢复。计数键 = spec 维度（爆炸半径限于该 spec，
# MUST NOT 写 record_transient_error / _transient_break_until 全局瞬断熔断）。
# 与既有秒挂冷却（runner._record_instant_fail）并存：同一事件双记仅允许累加，
# 冷却截止各自独立（dispatch 侧 OR 判定天然取更晚者生效），互不覆盖。
# 阈值/冷却量级沿用瞬断通道同量级常量；可配键沿用 agents.* 命名。
SIGNAL_KILL_COOLDOWN_AFTER = 3  # 同 spec 信号死法连续达此数 → 冷却
SIGNAL_KILL_COOLDOWN_SECONDS = 600  # 冷却时长（秒，与瞬断冷却同量级）
SIGNAL_KILL_ALERT_THROTTLE_MINUTES = 15  # major 告警节流（分钟）


def is_cli_stderr_noise(text: str) -> bool:
    """判断单行 stderr 文本是否为 CLI 启动期诊断噪声行（D1 收口判别入口）。

    消费端（self_review 深扫、knowledge_backfill 失败归因）统一经此判别，
    匹配语义只定义在这一处。逐行调用——pattern 以 ``^`` 行首锚定，整段多行
    文本一次匹配只锚首行，MUST NOT 这样用。
    """
    if not text:
        return False
    for pat in CLI_STDERR_NOISE_TEXT_PATTERNS:
        if re.match(pat, text):
            return True
    return False


# ── dsh 错误码 → claude 形状文本改写（add-dsh-adapter-integration 3.1）─────
# dsh headless 失败时 stderr 形如 ``dsh: <CODE>: <message>``（probe-findings
# 第二节）。design D2：不新增 per-adapter 分类器分派面，而是把 dsh 签名行
# 改写为 claude 形状文本后走既有分类器——``dsh: <CODE>:`` 签名在 claude 输出
# 中不可能出现，改写对 claude 通道是恒等映射（行为零变化），而 dsh 错误得以
# 复用既有熔断/瞬断/限流/拒模型全套治理（分类枚举零改动）。
#
# 探针重要结论：自定义 OpenAI 兼容端点的 HTTP 错误被 pi-ai 路由**一律粗化为
# TRANSPORT: Connection error.**（不区分 401/429/500/连接拒绝）；RATE_LIMIT /
# SERVER / AUTH 等细分码只在官方 deepseek 路由出现。故 TRANSPORT/NO_ADAPTER
# 保守渲染为连接类文本（transient + switch 前进），MUST NOT 伪造成 HTTP 5xx
# 或 4xx（会把未知死因误入错误治理桶——probe 建议「保守归 transient 并以
# 消息/状态旁路取证」）。MISSING_CREDENTIAL 是部署配置错误（非 provider 故
# 障），不改写 → 不命中任何分类器 → 不入熔断（generic 失败收场）。
_DSH_ERROR_LINE_RE = re.compile(r"^\s*dsh:\s*([A-Z][A-Z0-9_]*):\s*(.*)$")

#: 细分错误码 → claude 形状改写文本（``{message}`` 占位原始消息；改写文本
#: MUST 命中既有分类器签名：HTTP\s*429 / unrecognized model / 连接类 /
#: parse_api_error_status 的 HTTP <3位码> 形态）。未列出的码（含
#: MISSING_CREDENTIAL）不改写。
_DSH_ERROR_CODE_TEXT_MAP = {
    "UNKNOWN_MODEL": 'unrecognized model "{message}" (dsh UNKNOWN_MODEL)',
    "RATE_LIMIT": "HTTP 429 rate limited: {message} (dsh RATE_LIMIT)",
    "SERVER": "HTTP 500 server error: {message} (dsh SERVER)",
    "TIMEOUT": "HTTP 504 gateway timeout: {message} (dsh TIMEOUT)",
    "AUTH": "HTTP 401 authentication error: {message} (dsh AUTH)",
    "INVALID_CREDENTIAL": "HTTP 401 invalid credential: {message} (dsh INVALID_CREDENTIAL)",
    # 粗化族：保守按连接类处理（见上注释——不伪造 HTTP 状态码）
    "NO_ADAPTER": "connection error (dsh NO_ADAPTER): {message}",
    "TRANSPORT": "connection error (dsh TRANSPORT): {message}",
}


def translate_dsh_error_text(error_text: str) -> str:
    """把 dsh 错误码行改写为 claude 形状文本（非 dsh 签名原样返回）。

    消费方：ProviderCircuit 四个分类入口（parse_api_error_status /
    classify_switch_error / classify_ratelimit_error /
    classify_unrecognized_model_error）在判定前先过本函数——claude 文本
    不含 ``dsh: <CODE>:`` 签名恒等返回；DshAdapter.classify_stderr 同源
    消费。改写保留原始码与消息（括注形态）供失败归因取证。
    """
    if not error_text:
        return error_text
    # 逐行改写（多行错误块中仅 dsh 签名行被改写，其余行原样保留）
    lines = str(error_text).split("\n")
    out = []
    for line in lines:
        m = _DSH_ERROR_LINE_RE.match(line)
        if not m:
            out.append(line)
            continue
        code, message = m.group(1), m.group(2)
        # HTTP_<3位码> 泛型形态（HTTP_404/HTTP_502/…）按码值直译
        http_match = re.fullmatch(r"HTTP_(\d{3})", code)
        if http_match:
            status = http_match.group(1)
            rendered = f"HTTP {status}: {message} (dsh HTTP_{status})"
        else:
            template = _DSH_ERROR_CODE_TEXT_MAP.get(code)
            if template is None:
                out.append(line)  # 未列出的码不改写（保守：不入错误治理桶）
                continue
            rendered = template.format(message=message)
        out.append(rendered)
    return "\n".join(out)


def annotate_model_chain_unavailable(error_text: str, provider_name, model,
                                     rejected_count: int) -> str:
    """链尾模型仍被拒时给失败归因注入「全链模型不可用」语义（2.2）。

    幂等：归因已含 ``MODEL_CHAIN_UNAVAILABLE_MARKER`` 时原样返回（同一链尾
    反复撞拒不叠加标注）。派发器读侧（queue / fast_track）以标记子串识别该
    归因并跳过同因重派——这是阻断「冷却复位 → 再撞」循环的关键；标记后的
    归因仍走既有失败路径收场（终态记录/告警/keep-for-reuse 不变）。
    """
    if error_text and MODEL_CHAIN_UNAVAILABLE_MARKER in error_text:
        return error_text
    detail = (
        f"全链模型不可用：provider {provider_name!r} 拒绝模型 {model!r}"
        f"（unrecognized_model，链尾无更多候选；本 run 已有 {rejected_count} 个"
        f"链上候选被拒）——同因重派必然再撞同一拒模型链，摘除拒模型条目为"
        f"人工运维步骤（docs/help/runbooks/12-faq.md）"
    )
    if error_text:
        return f"{MODEL_CHAIN_UNAVAILABLE_MARKER} {detail} ｜ {error_text}"
    return f"{MODEL_CHAIN_UNAVAILABLE_MARKER} {detail}"


def _finite_float(value) -> float | None:
    """把配置值容错归一为有限浮点数；不可解析/bool/非有限 → None。

    code-review item ef88fcaa2f3f：bool 排除（item 76e7fc3007a0）、OverflowError
    兜底（item 413cec9ddf39，float 对数百位超大 int 抛 OverflowError）与 NaN/inf
    排除此前在 _positive_number / _nonneg_number / _positive_int_config /
    _record_daily_provider_attempt 内联块四处各手写一份（该重复已两次逼出
    7ff98f1589cd / 413cec9ddf39 的逐点补齐），收口至此单边维护；0 值语义与
    int 转换仍由各消费点自定。
    """
    if type(value) is bool:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if v != v or v in (float("inf"), float("-inf")):  # NaN / inf 兜底
        return None
    return v


class TransientAttempt:
    """一次瞬断失败 attempt 的元信息记账（evo-transient-storm-alert-context D1）。

    与既有时间戳列表同构：``at``（单调秒）用于滑窗剔除（行为不变）；spec/run_id/
    provider 供触发全局熔断时聚合注入告警上下文——对 fingerprint 归一化免疫（即使
    指纹只剩 ``<model>`` 占位，清单仍列出真实 provider/run_id）。元信息缺省为
    空串占位并正常记账，MUST NOT 阻断熔断记账。
    """

    __slots__ = ("spec", "run_id", "provider", "at", "at_wall")

    def __init__(self, spec: str = "", run_id: str = "", provider: str = "",
                 at: float = 0.0, at_wall: float | None = None):
        self.spec = spec or ""
        self.run_id = run_id or ""
        self.provider = provider or ""
        # at：单调秒，仅供滑窗剔除（now - t <= window）。
        # at_wall：墙钟秒，仅供告警上下文展示（code-review item cbaa42ed2281）——
        # 旧实现把单调时间戳直接 fromtimestamp 成「时钟时间」，得到 1970 年附近
        # 的无意义时刻，污染 escalation description/evidence 与 resolve_note。
        # 缺省回退 at（旧调用点未传墙钟时行为与既有测试一致）。
        self.at = at
        self.at_wall = at if at_wall is None else at_wall


class ProviderCircuit:
    """provider 熔断与切换冷却组件（门面 AgentRunner 的组合组件）。"""

    def __init__(self, pm):
        self._pm = pm  # 门面回引（design D3 规则 3：组件 → 门面 单向）

        # provider 熔断状态（fix-stashpop-deadlock：provider-fault-fuse）。
        # 进程内存、不落盘（design D3）：{provider_name: {
        #   "code": int,            # 触发熔断的 HTTP 4xx code
        #   "events": [ts, ...],     # 滚动窗口内 4xx 时间戳（单调秒）
        #   "count": int,           # 窗口内 4xx 次数
        #   "cooldown_until": float, # 冷却到期时间戳
        #   "switch_cooldown_until": float,  # add-provider-failover 切换类错误冷却到期
        # }}
        # （half_open 字段已删除，code-review item dff73c446d83：只写不读的死
        # 状态——探针结果实际由 runner 半开判据驱动 _record_provider_probe 承载）
        self.provider_circuits: Dict[str, dict] = {}

        # add-provider-failover（design D5 / spec failover-dispatch 4.2）：per-provider
        # 当日 attempt 计数与单次告警标记。进程内存、按 UTC 日期滚动重置；超过
        # pm.failover.daily_attempts_warn（默认 50）时打 WARNING 且当日只告警一次。
        self._daily_provider_attempts: Dict[str, int] = {}
        self._daily_provider_warned: Dict[str, bool] = {}
        # code-review item 1a87c117a688：UTC 日期源收敛为可注入属性（零参 callable）。
        # 门面 `_now()` 是单调钟（runner._now → time.monotonic），换不出墙钟日期
        # （fromtimestamp 单调值会得到 1970 年附近时刻，item cbaa42ed2281 同源教训）
        # ——日期语义属墙钟、滑窗/熔断属单调钟各司其职；跨天重置的两消费点
        # （本字段初始化与 _record_daily_provider_attempt 的滚动判定）同源经此读取，
        # 测试注入固定日期即可驱动当日计数滚动，不必真跨 UTC 零点。
        self._daily_date_source = lambda: datetime.now(timezone.utc).date()
        self._daily_reset_date = self._daily_date_source()
        # code-review item 8f5a6e6e02bf：provider 记账互斥锁。并发 run-worker 收尾
        # 会同时调 _record_provider_4xx / _record_provider_probe /
        # _record_daily_provider_attempt——4xx 滑窗是「读-过滤-整体回写」、daily
        # 计数是读改写，无锁交错会互相覆盖丢事件（熔断推迟/计数少记），与
        # _unseal_lock 护瞬断记账（code-review item 0e23519cd2d1）同款竞态。
        # _unseal_lock 语义限定解封状态机字段，此处状态不同族 → 专用锁隔离；
        # 三个记账方法互不调用、临界区内只读配置与打日志，与其他锁无嵌套、
        # 无锁序耦合。
        self._provider_circuit_lock = threading.Lock()

        # fix-provider-transient-backoff（D4 / transient-dispatch-gating）：全局
        # 瞬断错误指纹熔断态。进程内存、不落盘（与 4xx 熔断/switch 冷却同构，
        # daemon 重启清零可接受）。
        #   _transient_break_events: {指纹: [window 内失败 TransientAttempt, ...]}
        #     （at 单调秒供滑窗剔除；spec/run_id/provider 供触发时聚合注入
        #     告警上下文，design D1——两处记账点 MUST 同构经统一助手写入）
        #   _transient_break_until: 全局冻结到期单调秒（0 = 未冻结）
        self._transient_break_events: Dict[str, list] = {}
        self._transient_break_until: float = 0.0

        # evo-fix-transient-break-unseal-backoff：解封渐进恢复态（进程内存、
        # 不落盘，与熔断态同构——daemon 重启清零可接受，重启本身拉开了重试间隔）。
        #   _transient_unseal_counts: {指纹: 解封次数}（每次到期解封 +1、探针失败
        #     额外 +1 加速升级，design D2）
        #   _transient_unseal_hot_at: {指纹: 最近计数累加时刻单调秒}（稳定衰减窗锚点）
        #   _transient_hold_until: post-unseal hold 到期单调秒（0 = 无）
        #   _transient_probe_until: 探针观察窗到期单调秒（0 = 无）
        #   _transient_probe_fps: 观察窗内待判指纹集合（本次解封涉及指纹）
        #   _transient_probe_dispatched: 探针单条准入是否已消费
        #   _transient_probe_failed: 观察窗内同指纹新记账集合（探针判败依据，D4）
        #   _transient_release_next_at: 错峰放行下次准入单调秒（0 = 非错峰态）
        #   _transient_release_until: 错峰放行硬过期单调秒（防长驻拖慢常态吞吐）
        #   _unseal_wake_timer: 解封节奏唤醒定时器（单飞行，threading.Timer）
        self._transient_unseal_counts: Dict[str, int] = {}
        self._transient_unseal_hot_at: Dict[str, float] = {}
        self._transient_hold_until: float = 0.0
        self._transient_probe_until: float = 0.0
        self._transient_probe_fps: set = set()
        self._transient_probe_dispatched: bool = False
        self._transient_probe_failed: set = set()
        self._transient_release_next_at: float = 0.0
        self._transient_release_until: float = 0.0
        self._unseal_wake_timer: Optional[threading.Timer] = None
        # code-review item 62a1c4e3e71f：解封状态机跨线程互斥锁。上述解封字段
        # （hold/probe/错峰/probe_failed/probe_fps + 唤醒定时器）被至少三类线程
        # 无同步并发读写——run-worker 记账（record_transient_error →
        # _append_transient_event 探针判败标记）、派发/恢复/定时器线程推进态机
        # （transient_unseal_gate → is_probe_observation → _finish_probe）、
        # _on_unseal_wake 回调。RLock：内部调用链嵌套取锁（gate 原语 →
        # _finish_probe → _schedule_unseal_wake）需可重入。
        # 锁序纪律：持本锁 MUST NOT 调 _wake_dispatch_after_break /
        # _process_queue（其以 _queue_lock → 本锁顺序回入，反向嵌套即跨线程
        # ABBA 死锁）——is_global_transient_break 的到期副作用因此全部锁外执行。
        self._unseal_lock = threading.RLock()

        # evo-sigterm-source-tracking-cooldown：信号死法（143/-9）冷却态（spec 维度）。
        # 进程内存、不落盘（daemon 重启清零，重启即视为恢复）：
        #   {spec_name: {"count": int, "cooldown_until": float}}
        # count = 连续信号死法次数，cooldown_until = 冷却到期单调秒。
        # 冷却只作用于该 spec 的重派（跳过派发、不耗预算、不起进程），MUST NOT
        # 写 record_transient_error / _transient_break_until 全局瞬断熔断。
        self._signal_kill: Dict[str, dict] = {}
        # code-review item e31564a633e9：信号死法记账互斥锁。record_signal_kill 的
        # setdefault + count 读改写 + cooldown_until 置位是无锁读改写，同 spec 多个
        # run-worker 并发以信号死法收尾时交错会丢自增（两个 count=1 同写 2），达
        # SIGNAL_KILL_COOLDOWN_AFTER 阈值的冷却触发被推迟——与 _provider_circuit_lock
        # （item 8f5a6e6e02bf）/_unseal_lock（item 0e23519cd2d1）所护「并发记账丢
        # 事件」同族，_signal_kill 此前是漏网状态。照先例专用锁隔离：与既有两锁
        # 状态不同族；临界区内只建键/累加/置位与读配置、打日志，与其他锁无嵌套、
        # 无锁序耦合（告警的 AdminStore 文件 IO 留锁外）。
        self._signal_kill_lock = threading.Lock()

    @staticmethod
    def parse_api_error_status(error_text: str) -> Optional[int]:
        """从 claude CLI 错误输出解析网关返回的 HTTP 状态码（fix-stashpop-deadlock）。

        claude CLI 在 provider 网关 4xx 时把错误打到 stderr，典型形如
        ``HTTP 404`` / ``API error (404)`` / ``status code 401``；网关经 SDK 包装时
        也可能出现 ``unrecognized_model``（对应 404）等字样。这里只认明确解析出的数字
        状态码（design D4）；解析不到返回 None（视为非 4xx、不计数、探针失败也不计数——
        R2 防护：避免把偶发解析不出 code 的响应误判闭合）。

        返回解析出的 int 状态码（所有已识别的 3 位码，含 5xx——code-review
        item 6f50f872a842：旧 docstring 声称「非 4xx 返回 None」与实现不符，
        classify_switch_error 恰依赖 5xx 的返回值驱动链前进）；调用方 MUST 自行
        按 ``PROVIDER_CIRCUIT_4XX`` 成员检查区分 4xx 与其它码。
        """
        if not error_text:
            return None
        # dsh 错误码行先改写为 claude 形状（add-dsh-adapter-integration 3.1；
        # claude 文本恒等返回，行为零变化）
        error_text = translate_dsh_error_text(error_text)
        return ProviderCircuit._parse_api_error_status_normalized(error_text)

    @staticmethod
    def _parse_api_error_status_normalized(error_text: str) -> Optional[int]:
        """对已过 dsh 改写的错误文本解析 HTTP 状态码（内部消费变体）。

        code-review item dae13e3f2b18：classify_switch_error /
        classify_ratelimit_error 各自入口已改写一次后层层下传，内部消费点
        再过公共入口会把同一段文本重复改写（单次分类最多 4 遍）——改写幂
        等、判定不变，但属失败路径上的重复正则扫描；若日后改写逻辑引入非
        幂等变换（如追加计数型注记）还会被静默放大。内部消费点（文本已改
        写）MUST 走本变体保持「单次分类单次改写」；外部直调（含门面契约）
        仍经公共入口，dsh 改写契约不变。
        """
        if not error_text:
            return None
        # 顺序匹配：HTTP <code> / (404) / status code <code> / code <code> /
        # 「API Error: 403」（claude CLI 经 SDK 包装的鉴权错误实际形态，
        # fix-403-auth-failover-blindspot）
        # 右边界 (?!\d)（code-review item 5b805fc991a2）：\d{3} 不设右边界会对
        # 更长数字串截取前 3 位——"error 5001" 被截成 500、
        # "exit code 1432" 被截成 143，前者恰被 classify_switch_error 判成 5xx
        # 驱动链前进。(?!\d) 要求 3 位之后不再是数字才算命中；非数字后缀
        # （"500." / "500)" / 行尾）不受影响。
        # 裸 code 模式的左边界 (?<!exit[\s_:=-])（code-review item
        # 06f7547b214f / 64d799b21058）：恰好 3 位的进程退出码仍会命中——
        # "Exit code: 143"（runner 的 ``Exit code: {returncode}`` 回退形态，
        # 信号死法 Exit 143/-9 即此族）会被解析成 143；退出码数值一旦撞上
        # 400/401/403/404 或 5xx，就会把退出码当网关 HTTP 状态码误驱动 4xx
        # 熔断计数 / classify_switch_error 链前进。固定宽度回视（"exit" +
        # 单个分隔字符 = 5 字符，re.IGNORECASE 全局生效）实现「Exit code:
        # 前缀豁免」——覆盖空格/下划线/冒号/连字符/等号连写变体（"Exit
        # code: " / "exit_code: " / "exit-code: " 等）；新增错误拼装方须
        # 同步维护此处，不得假设任意退出码文案均已豁免。"status code 500"
        # 由更早的 status code 模式先行命中，不受该回视影响。
        for pat in (
            r"HTTP\s+(\d{3})(?!\d)",
            # 括号模式的语境约束（code-review item 279583edab07）：裸
            # "\((\d{3})\)" 对错误文本中任意「(三位数)」形态都命中——包裹退出码/
            # 信号号的括号文本、与 HTTP 无关的工具输出片段会误入 4xx 熔断计数或
            # 驱动链前进。要求括号前邻近 HTTP/status/error/reject 语境词（间隔
            # ≤24 字符、不跨行、不跨括号，与裸 code 模式的 (?<!exit ) 同为收窄
            # 口径）：「API error (404)」「Request rejected (429)」等既有合法
            # 形态仍命中；语境词随匹配消费，状态码仍取 group(1)。
            r"(?:HTTP|status|error|reject\w*)[^\n(]{0,24}\((\d{3})\)",
            r"status\s*code\s*[:=]?\s*(\d{3})(?!\d)",
            r"(?<!exit[\s_:=-])\bcode\s*[:=]?\s*(\d{3})(?!\d)",
            r"[Ee]rror:?\s*(\d{3})(?!\d)",
        ):
            m = re.search(pat, error_text, re.IGNORECASE)
            if m:
                try:
                    code = int(m.group(1))
                except (TypeError, ValueError):
                    return None
                return code
        return None

    @staticmethod
    def classify_switch_error(error_text: str) -> bool:
        """判断错误文本是否属于「切换类错误」（add-provider-failover：design D2）。

        切换类错误驱动 failover 链前进：unrecognized_model 文本 / HTTP 5xx /
        连接类异常 / **429 限流错误**（add-code-review-concurrency-and-429-
        resilience D3：HTTP 429 / 错误码 ``[1302]`` / ``rate_limit`` 任一签名，
        见 classify_ratelimit_error；命中时 provider 进限流冷却——复用 switch
        冷却通道与候选跳过语义，时长用 PROVIDER_RATELIMIT_COOLDOWN_SECONDS，
        由调用方区分记账）。
        以下情形**不**返回 True（维持既有 4xx 熔断语义、不纳入链前进）：
        - HTTP 4xx（配额/鉴权，parsed code ∈ PROVIDER_CIRCUIT_4XX；429 不在该
          元组内，由上方限流签名先行接住）——走 provider-fault-fuse
        - 空文本 / 解析不到 code 且不匹配任何切换文本

        返回 True 表示该 attempt 失败应以「链前进 + switch 短冷却」处理。

        Args:
            error_text: claude CLI 打到 stderr / 被 runner 转成 str 的错误文本。
        """
        if not error_text:
            return False
        # dsh 错误码行先改写为 claude 形状（add-dsh-adapter-integration 3.1；
        # claude 文本恒等返回，行为零变化）
        text = translate_dsh_error_text(error_text)
        # 1) unrecognized_model 文本（add-impl-selfcheck-model-probe 2.1：判定
        #    MUST 先于 4xx code 解析——拒模型几乎总伴随 404 形态，先走 code
        #    解析会命中「4xx 不切换」提前返回，链永远不前进，正是设计要修的
        #    「误入熔断计数且不切链」盲区。拒模型是确定性失败：唯一正确处置
        #    就是切下一链候选；今日真实故障：inferaiapi/aliyun 各自拒绝
        #    deepseek 变体）。命中即与 classify_unrecognized_model_error 同判
        #    （后者是本判定的真子集）。
        for pat in SWITCH_ERROR_TEXT_PATTERNS:
            if re.search(pat, text, re.IGNORECASE):
                return True
        # 1.5) 429 限流（add-code-review-concurrency-and-429-resilience D3）：
        #    判定同样先于 4xx code 解析——429 形态上可被 parse_api_error_status
        #    解析为 (429)，虽不在 PROVIDER_CIRCUIT_4XX 内不会被「4xx 不切换」
        #    提前拦截，但显式前置使分类意图可读、且不受未来 4xx 元组扩充误伤。
        if ProviderCircuit._classify_ratelimit_error_normalized(text):
            return True
        # 2) HTTP 5xx（5xx 属瞬态网关故障，驱动切换；5xx 的 code 解析不出也算失败但会被
        #    下方连接/文本兜底覆盖）。先排除明确 4xx（解析出的 4xx 不触发切换）。
        code = ProviderCircuit._parse_api_error_status_normalized(text)
        if code is not None:
            if code in PROVIDER_CIRCUIT_4XX:
                return False  # 4xx 配额/鉴权：交既有熔断，不切换
            if 500 <= code <= 599:
                return True  # 5xx：切换
        # 3) 连接类异常（网络错误 / DNS / 超时 / 连接拒绝）——瞬态，切换
        for pat in SWITCH_ERROR_CONN_PATTERNS:
            if re.search(pat, text, re.IGNORECASE):
                return True
        return False

    @staticmethod
    def classify_ratelimit_error(error_text: str) -> bool:
        """判断错误文本是否属于「429 限流错误」（add-code-review-concurrency-and-429-resilience D3）。

        签名保守三选**任一**命中即分类（design D3/风险节：不做宽泛子串匹配）：
        - HTTP 429 文本形态（``HTTP 429``；``(429)`` 括号形态经
          parse_api_error_status 解析 code==429 兜底——2026-09-24 实测
          bigmodel 文本 ``API Error: Request rejected (429) · [1302][...]``
          即靠 ``[1302]`` 签名与 code==429 兜底双路命中）
        - bigmodel 网关限流错误码 ``[1302]``
        - ``rate_limit`` 文本（error type / SDK 形态）

        判定为纯函数（无副作用）；provider 冷却/重派登记由调用方执行。
        429 MUST NOT 计入 PROVIDER_CIRCUIT_4XX（该判定独立于 4xx 计数通道，
        调用方 _record_4xx_or_transient 先于 4xx 分支消费本判定）。

        Args:
            error_text: claude CLI 打到 stderr / 被 runner 转成 str 的错误文本。
        """
        if not error_text:
            return False
        # dsh 错误码行先改写为 claude 形状（add-dsh-adapter-integration 3.1）
        text = translate_dsh_error_text(error_text)
        return ProviderCircuit._classify_ratelimit_error_normalized(text)

    @staticmethod
    def _classify_ratelimit_error_normalized(text: str) -> bool:
        """对已过 dsh 改写的错误文本判 429 限流（内部消费变体）。

        与 _parse_api_error_status_normalized 同动机（item dae13e3f2b18）：
        classify_switch_error 入口已改写一次后层层下传，内部消费点走本变体
        保持单次改写语义；公共入口（外部直调）dsh 改写契约不变。
        """
        if not text:
            return False
        for pat in RATELIMIT_ERROR_TEXT_PATTERNS:
            if re.search(pat, text, re.IGNORECASE):
                return True
        # 括号/前缀形态兜底：parse_api_error_status 解析出 429 亦判限流
        # （「Request rejected (429)」「status code 429」等网关包装形态）。
        # 文本已改写 → 走跳过改写的内部变体（item dae13e3f2b18）。
        return ProviderCircuit._parse_api_error_status_normalized(text) == 429

    @staticmethod
    def parse_quota_reset_epoch(error_text: str) -> float | None:
        """从限流错误文本解析配额重置时刻（evo-quota-reset-dispatch-freeze 1.1）。

        返回重置时刻的 epoch 秒（float）；解析失败（无匹配签名 / 日期非法 /
        时刻已过期）返回 None，调用方按解析失败回退既有固定冷却——过期时刻
        按解析失败同判（design 时钟口径：解读出的重置时刻已过期说明报文与
        实际窗口脱节，冻结到过去时刻无意义）。

        naive 时间戳按宿主本地时区解读为 aware 时刻（对齐仓库时区分层约定；
        ``datetime.astimezone()`` 对 naive 值即本地化），epoch 形态由调用方
        经「墙钟差值」换算为单调截止（同 runner._ratelimit_redispatch_on_terminal
        既有换算先例）。判定为纯函数（无副作用）。
        """
        if not error_text:
            return None
        # dsh 错误码行先改写为 claude 形状（与其它分类器同一预处理）
        text = translate_dsh_error_text(str(error_text))
        for pat in QUOTA_RESET_TIME_PATTERNS:
            m = re.search(pat, text, re.IGNORECASE)
            if not m:
                continue
            date_part, time_part = m.group(1), m.group(2)
            if time_part.count(":") == 1:
                time_part += ":00"  # 秒段可省略（默认 :00）
            try:
                naive = datetime.strptime(
                    f"{date_part} {time_part}", "%Y-%m-%d %H:%M:%S"
                )
            except ValueError:
                continue  # 签名命中但日期非法 → 试下一签名
            reset_epoch = naive.astimezone().timestamp()
            if reset_epoch <= time.time():
                continue  # 已过期 → 与非法日期同口径试下一签名，耗尽后返回 None
            return reset_epoch
        return None

    @staticmethod
    def classify_unrecognized_model_error(error_text: str) -> bool:
        """判断错误文本是否属于「拒模型」确定性失败（add-impl-selfcheck-model-probe 2.1）。

        匹配 unrecognized_model 结构化类别（stderr
        ``[claude-code:unrecognized_model]`` 或等价文本形态）与网关
        「Model not found」正文形态（收窄正则与切换类第三条共用单源，本地
        错误形态不命中——2026-11-10 add-maintenance-lane-provider-failover
        验证修复扩纳）。5xx / 超时 / 连接类 / 4xx 配额鉴权等其余错误 MUST NOT
        命中（处理路径行为不变，回归断言固化）——本判定是
        ``classify_switch_error`` 的**真子集**，独立存在的原因是拒模型要按
        确定性失败收窄处理（不进瞬断通道，
        见 UNRECOGNIZED_MODEL_TEXT_PATTERNS 注释）。

        Args:
            error_text: claude CLI 打到 stderr / 被 runner 转成 str 的错误文本。
        """
        if not error_text:
            return False
        # dsh 错误码行先改写为 claude 形状（add-dsh-adapter-integration 3.1）
        error_text = translate_dsh_error_text(error_text)
        for pat in UNRECOGNIZED_MODEL_TEXT_PATTERNS:
            if re.search(pat, error_text, re.IGNORECASE):
                return True
        return False

    def record_unrecognized_model(self, provider_name, model, run_id,
                                  spec_name: str = "") -> None:
        """拒模型识别命中即记 WARNING（add-impl-selfcheck-model-probe 2.1 ①）。

        含 provider / model / run_id（设计 D3 ①），供链摘除决策：同一
        (provider, model) 反复出现本告警即应人工摘除该链条目
        （docs/help/runbooks/12-faq.md）。仅告警留痕，不改变任何计数。
        """
        self._pm.logger.warning(
            "agent_runner",
            f"Unrecognized model rejected by provider "
            f"(add-impl-selfcheck-model-probe) — provider={provider_name!r} "
            f"model={model!r} run_id={run_id!r} spec={spec_name!r}: "
            f"deterministic model failure, advancing chain without "
            f"transient/same-cause counting; consider removing this chain entry "
            f"(see docs/help/runbooks/12-faq.md)",
        )

    @staticmethod
    def classify_transient_error(stderr_lines: list, exit_code: int, has_result: bool) -> bool:
        """瞬断判定（fix-provider-transient-backoff D2，与降噪解耦）。

        判定信号（任一命中即瞬断）：
        - 全量 stderr_lines 命中 switch 类 pattern（unrecognized_model / 5xx /
          连接类 / **429 限流**——限流三签名已由
          add-code-review-concurrency-and-429-resilience D3 纳入切换类，本通道
          经 classify_switch_error 复用连带判瞬断，交叉效应见下方通道 1 注释），
          从**全量** stderr 匹配而非末 5 行（末 5 行含 `[claude-code:...]`
          诊断噪音行的 run 会漏判）；匹配前先经 is_cli_stderr_noise 逐行剥离
          启动期诊断噪声行（code-review item a050b6923bb4）——glm/deepseek
          链每 run 恰 1 条 `[claude-code:unrecognized_model]` 定噪行，裸匹配
          会使本通道对这些链退化成「非干净退出即命中」；
        - 或（exit≠0 且本进程无 result 事件且 stderr 存在 `[claude-code:...]`
          诊断行）——CLI 实验实证：400 fatal / 500 耗尽 / 流断耗尽三种形态均为
          exit 1 + 无 result + stderr 仅剩诊断行。

        前置条件：exit=0 且 has_result=True 时直接返回 False（CLI 成功完成，
        不是瞬断——即使 stderr 含 switch pattern 诊断噪音行）。判定依赖**原始**
        stderr 信号与结构化信号（exit_code / has_result），不得读降噪后的 error
        字符串反推（D2：unrecognized_model 可能已被过滤）。

        Args:
            stderr_lines: 本进程 stderr 全量原始行（未降噪，jsonl 事件同源）。
            exit_code: 子进程退出码（≠0 表示非零退出）。
            has_result: 本进程流中是否出现 result 事件（无则说明 CLI 未走到终态）。
        """
        if not stderr_lines:
            return False
        # 前置：CLI 成功完成（exit=0 + 有 result 事件）→ 不是瞬断
        if exit_code == 0 and has_result:
            return False
        # 通道 1 匹配前逐行剥离 CLI 启动期诊断噪声行（code-review item
        # a050b6923bb4）：SWITCH_ERROR_TEXT_PATTERNS 首条即 unrecognized_model，
        # 噪声行在场会让通道 1 对 glm/deepseek 链的非干净退出恒真。剥离只作用于
        # 本通道匹配文本；通道 2 仍读原始行（`[claude-code:` 前缀族正是其信号）。
        signal_text = "\n".join(
            str(l) for l in stderr_lines if not is_cli_stderr_noise(str(l))
        )
        # 通道 1：全量 stderr（剥离噪声行后）命中 switch 类 pattern（复用
        # switch 文本匹配语义，4xx 配额/鉴权类自动排除——那属熔断面，不判瞬断）。
        # 429 限流文本经本复用**同样判瞬断**（classify_switch_error 1.5 分支已把
        # 限流三签名 + code==429 兜底纳入切换类）：限流风暴期 429 失败会经 runner
        # 的 record_transient_break 计入全局瞬断指纹熔断（同指纹 600s 窗内达阈值
        # 即全局冻结全部新派发），与 429 专属治理通道（per-provider 限流冷却、
        # RATELIMIT_REDISPATCH_MAX 重派上限、配额重置冻结）并存，属纵深防御而非
        # 429 治理豁免；「4xx 不判瞬断」的冷却面排除理由对 429 不成立——调参者
        # 推演 429 冷却语义时 MUST 把这层全局冻结放大一并计入
        # （code-review item e3057419f61f）。
        if signal_text and ProviderCircuit.classify_switch_error(signal_text):
            return True
        # 通道 2：非零退出 + 无 result 事件 + stderr 含 `[claude-code:` 诊断行。
        if exit_code != 0 and not has_result:
            if any(str(l).startswith("[claude-code:") for l in stderr_lines):
                return True
        return False

    def _circuit_state(self, provider_name: str) -> dict:
        """返回（惰性创建）某 provider 的熔断状态 dict。

        add-provider-failover：在既有 provider-fault-fuse 字段外新增 `switch_cooldown_until`
        （切换类错误冷却到期时间戳），与 4xx 熔断 `cooldown_until` 键隔离（design D3），
        避免两类计数互相污染。
        """
        st = self.provider_circuits.get(provider_name)
        if st is None:
            st = {
                "code": None,
                "events": [],
                "count": 0,
                "cooldown_until": 0.0,
                "switch_cooldown_until": 0.0,  # 切换类错误冷却到期时间戳（add-provider-failover）
            }
            self.provider_circuits[provider_name] = st
        return st

    def is_circuit_open(self, provider_name: str, now: float | None = None) -> bool:
        """判断某 provider 当前是否处于熔断拦截态（open 且冷却未到期）。

        冷却到期即放行（无单探针门控）：冷却到期后的每次派发都等价于探针——
        成功收工时 ``_record_provider_probe(success=True)`` 闭合（runner 收尾）、
        仍 4xx 时由 runner 的半开判据调 ``_record_provider_probe(success=False)``
        重新冷却（不计入窗口计数）。与本文件其余熔断字段的实现一致
        （code-review item dff73c446d83：旧 docstring 声称的「半开门控」并不存在）。
        """
        if not provider_name:
            return False
        # 读侧同纪律（code-review item 63ff3c6e0d87）：与 _record_provider_4xx /
        # _record_provider_probe / _record_switch_cooldown 的记账临界区互斥。
        # 全部调用点（runner 链选择/派发拦截）都在写临界区外，无同线程重入。
        with self._provider_circuit_lock:
            st = self.provider_circuits.get(provider_name)
            if st is None:
                return False
            now = self._pm._now() if now is None else now
            return st.get("cooldown_until", 0.0) > now

    def is_switch_cooldown(self, provider_name: str, now: float | None = None) -> bool:
        """判断某 provider 当前是否处于「切换类冷却」态（链路选择跳过）。

        与 is_circuit_open 键隔离：仅由 classify_switch_error 触发的短冷却，不读 4xx 熔断
        的 cooldown_until。冷却到期后该 provider 自动复位、链选择优先复用（design D3）。
        """
        if not provider_name:
            return False
        # 读侧同纪律（code-review item 63ff3c6e0d87）：与 _record_switch_cooldown
        # 的写临界区互斥；调用点（runner 链选择）在写临界区外，无同线程重入。
        with self._provider_circuit_lock:
            st = self.provider_circuits.get(provider_name)
            if st is None:
                return False
            now = self._pm._now() if now is None else now
            return st.get("switch_cooldown_until", 0.0) > now

    def switch_cooldown_until(self, provider_name: str) -> float:
        """返回某 provider 当前 switch/限流冷却的到期时刻（monotonic 单调秒，
        与 ``self._pm._now()`` 同钟；调用方如需 epoch 截止须自行按单调差值换算）。

        add-code-review-concurrency-and-429-resilience：``ratelimit_redispatch``
        重派意图须携带「最早冷却到期时刻」，消费侧据此延迟重投递（冷却期内
        MUST NOT 重派）。未在冷却中（无记录/已到期）返回 0.0。
        """
        if not provider_name:
            return 0.0
        # 读侧同纪律（code-review item 63ff3c6e0d87）：与 _record_switch_cooldown
        # 的写临界区互斥；调用点（ratelimit_redispatch 重派排程）在写临界区外，
        # 无同线程重入。
        with self._provider_circuit_lock:
            st = self.provider_circuits.get(provider_name)
            if st is None:
                return 0.0
            until = float(st.get("switch_cooldown_until", 0.0) or 0.0)
        if until <= self._pm._now():
            # 到期后不回写状态键（本读路径持锁只读，MUST NOT 在此回写），保留
            # 原时间戳供诊断；仅对本查询返回 0.0，使消费侧
            # delay = max(0, until - now) 归零、不拿到过期时间戳。
            return 0.0
        return until

    def _record_switch_cooldown(self, provider_name: str, now: float | None = None,
                                cooldown_seconds: float | None = None,
                                reset_epoch: float | None = None) -> None:
        """记录一次切换类错误：把该 provider 推进到 switch 短冷却（design D2/D3）。

        默认 300s（PROVIDER_SWITCH_COOLDOWN_SECONDS），可配 pm.failover.switch_cooldown_seconds。
        ``cooldown_seconds`` 显式传入时优先使用（429 限流冷却通道：独立常量
        PROVIDER_RATELIMIT_COOLDOWN_SECONDS，add-code-review-concurrency-and-
        429-resilience D3——复用本通道与候选跳过语义，仅时长分账便于调参）。
        与 4xx 熔断计数完全独立：仅设置 switch_cooldown_until，不动 4xx 的 events/count/
        cooldown_until。冷却到期后链选择自动复位优先。

        ``reset_epoch``（evo-quota-reset-dispatch-freeze 1.1）：限流报文解析出的
        配额重置时刻（epoch 秒，parse_quota_reset_epoch 产物）。提供且在未来时，
        冷却到期取 max(既有固定冷却, 重置时刻)——重置窗口（小时级）冻结该
        provider 派发至重置时刻；解析失败/已过期（None）回退固定冷却，行为
        不劣于现状。冻结状态沿用既有 switch_cooldown_until 字段（不新增存储
        形态）；``switch_cooldown_reset_wall`` 附记本次冻结携带的重置时刻
        （0.0=非配额冻结），供 chain_freeze_report / 派发闸门展示与判别
        ——后一次记账覆盖前值（origin 随最近一次失败事件走）。
        冷却截止不回退（code-review item 1fc977471d5c）：记账前与既有未到期
        截止取 max——无 reset_epoch 的记账（解析失败回退固定冷却、普通切换）
        不会把进行中的配额冻结覆盖缩短为 now+固定冷却；仅
        ``switch_cooldown_reset_wall`` 标签随最近一次失败覆盖/清零。
        """
        if not provider_name:
            return
        now = self._pm._now() if now is None else now
        # 数值钳制（code-review item 7729e93d1efe，与 _record_provider_4xx 同口径）：
        # 非数值配置会让 now + cooldown 抛 TypeError，0/负数静默禁用冷却。
        if cooldown_seconds is not None:
            cooldown = self._positive_number(cooldown_seconds, PROVIDER_SWITCH_COOLDOWN_SECONDS)
        else:
            cooldown = self._positive_number(
                self._pm._get_config(
                    "pm.failover.switch_cooldown_seconds", PROVIDER_SWITCH_COOLDOWN_SECONDS
                ),
                PROVIDER_SWITCH_COOLDOWN_SECONDS,
            )
        # 重置时刻换算（design 时钟口径）：switch_cooldown_until 为单调秒、
        # reset_epoch 为墙钟 epoch，两者不可直接 max——经「墙钟差值」把重置
        # 时刻换算为单调截止（同 _ratelimit_redispatch_on_terminal 既有换算
        # 先例）。parse_quota_reset_epoch 已保证传入值在未来（过期按解析失败
        # 返回 None），此处再验一次墙钟差值为正属防御性兜底（记账与解析间
        # 存在时间差）。bool 是 int 子类，显式排除。
        reset_wall = 0.0
        if reset_epoch is not None and type(reset_epoch) is not bool:
            try:
                remaining = float(reset_epoch) - time.time()
            except (TypeError, ValueError, OverflowError):
                remaining = 0.0
            if remaining > 0:
                reset_wall = float(reset_epoch)
        # 记账加锁（code-review item 02a9dfd319fc）：_circuit_state 的惰性建键与
        # switch_cooldown_until 写入须与 _record_provider_4xx / _record_provider_probe
        # 的记账临界区互斥（item 8f5a6e6e02bf 同款）——锁外惰性建键在并发首建时会以
        # 本线程的新 dict 回写覆盖锁内刚 append 的 4xx 事件（熔断被推迟），冷却标记
        # 同理可被建键竞态抹掉致链选择不跳过。临界区内只建键与写字段，无嵌套锁。
        with self._provider_circuit_lock:
            st = self._circuit_state(provider_name)
            until = now + cooldown
            if reset_wall > 0.0:
                until = max(until, now + (reset_wall - time.time()))
            # 与既有未到期冷却合并（code-review item 1fc977471d5c）：本字段为
            # 配额冻结（reset 换算，小时级）与固定切换/限流冷却（300s）共用，
            # 无 reset_epoch 的记账路径（429 报文解析失败回退固定冷却、普通
            # 切换/连接类错误）不得把进行中的长冻结覆盖缩短为 now+固定冷却。
            # 取 max 仅当既有截止晚于本次计算值时生效，而本次计算值恒
            # >= now（同单调钟），故被选中的既有截止必然未到期，过期残留
            # 不会被延长进新冷却。reset_wall 标签仍随最近一次失败覆盖/清零
            # （下方既有注释）。
            until = max(until, float(st.get("switch_cooldown_until", 0.0) or 0.0))
            st["switch_cooldown_until"] = until
            # 重置时刻附记（origin 随最近一次记账走；无重置时刻的普通切换
            # 冷却显式清零，防陈旧配额标签误标后续普通冻结）
            st["switch_cooldown_reset_wall"] = reset_wall
        if reset_wall > 0.0:
            freeze_total = int(reset_wall - time.time())
            self._pm.logger.info(
                "agent_runner",
                f"Provider quota freeze for '{provider_name}' "
                f"(evo-quota-reset-dispatch-freeze) — reset at "
                f"{from_epoch(reset_wall).isoformat()}（{freeze_total}s，"
                f"固定冷却 {int(cooldown)}s 取 max），advance chain",
            )
        else:
            self._pm.logger.info(
                "agent_runner",
                f"Provider switch-cooldown for '{provider_name}' "
                f"(add-provider-failover) — {int(cooldown)}s, advance chain",
            )

    def chain_freeze_report(self, chain, now: float | None = None) -> dict:
        """候选链冻结画像（evo-quota-reset-dispatch-freeze 2.1 共享判据）。

        返回::

            {
              "available": int,       # 未熔断且未在 switch 冷却的候选数
              "switch_frozen": [      # switch/限流冷却中的候选画像
                {"name", "until": <单调秒>, "reset_wall": <epoch 或 0.0>}, ...
              ],
              "circuit_open": [name, ...],  # 4xx 熔断中的候选名
            }

        链选择跳过语义（_select_chain_candidate）与派发闸门（queue /
        chain_exhausted 归因）共用本单源判据——available == 0 即「全链无可用
        候选」；reset_wall > 0 的条目即配额冻结（重置时刻已知）。只读查询，
        不产生到期副作用；加锁口径与 is_switch_cooldown 读侧一致。
        """
        available = 0
        switch_frozen = []
        circuit_open = []
        with self._provider_circuit_lock:
            now = self._pm._now() if now is None else now
            for entry in chain or []:
                # 形状门（code-review item a0b6bf415f1a / 05a7ad5a0583）：条目
                # 非二元组、非 dict 或缺 name 键一律按不可用候选处理（不计入
                # available）并 WARNING 留痕，不向调用方抛 ValueError/TypeError/
                # KeyError——形状判定 MUST 先于解包执行，否则裸 dict、单/三元素
                # 序列或长度≠2 的字符串会在解包处即抛异常冲出本方法，规避对
                # 闸门/归因调用点 fail-open 的依赖（可能已配额冻结的候选被误放行）。
                if not (
                    isinstance(entry, (tuple, list))
                    and len(entry) == 2
                    and isinstance(entry[0], dict)
                    and isinstance(entry[0].get("name"), str)
                    and entry[0].get("name")
                ):
                    # repr 先截断再落日志（item eca6e353c54d）：条目来自内部
                    # 配置装配，上游误传畸形大对象时日志行随条目线性膨胀，
                    # 对齐本文件 TRANSIENT_FINGERPRINT_MAX_LEN 等有界化口径。
                    self._pm.logger.warning(
                        "agent_runner",
                        f"chain_freeze_report 畸形链条目按不可用候选跳过: "
                        f"{repr(entry)[:500]}",
                    )
                    continue
                provider = entry[0]
                name = provider["name"]
                st = self.provider_circuits.get(name)
                if st is None:
                    available += 1
                    continue
                in_circuit = st.get("cooldown_until", 0.0) > now
                in_switch = st.get("switch_cooldown_until", 0.0) > now
                if not in_circuit and not in_switch:
                    available += 1
                    continue
                if in_circuit:
                    circuit_open.append(name)
                if in_switch:
                    switch_frozen.append({
                        "name": name,
                        "until": float(st.get("switch_cooldown_until", 0.0)),
                        "reset_wall": float(st.get("switch_cooldown_reset_wall", 0.0) or 0.0),
                    })
        return {
            "available": available,
            "switch_frozen": switch_frozen,
            "circuit_open": circuit_open,
        }

    def _write_provider_marker(
        self,
        run_id: str,
        spec_name: str,
        agent_type: str,
        provider_name: str,
        model: str,
        chain_index: int,
        chain_len: int,
        attempt: int | None = None,
    ) -> None:
        """向 run jsonl 写入 provider_marker 行（design D5 / spec failover-dispatch「产物可追溯」）。

        在 attempt 启动、进程派发前写入，供 Dashboard / 事后审计确认本次 run 实际使用的
        provider/model 与链内下标；三件套摘要（baseurl/apikey 不落盘，仅记 provider 名）。
        ``attempt`` 为 additive 可选序号（add-maintenance-lane-provider-failover
        D2：车道候选环多 attempt 共用同一 run jsonl，供读侧区分同 run 内的
        候选次序；None 时不落该键，读侧向后兼容）。
        """
        if not provider_name:
            return
        runs_dir = self._pm.project_root / ".fenix" / "runs"
        run_file = runs_dir / f"{run_id}.jsonl"
        marker: dict = {
            "type": "provider_marker",
            "spec": spec_name,
            "agent_type": agent_type,
            "provider": provider_name,
            "model": model,
            "chain_index": chain_index,
            "chain_len": chain_len,
        }
        if attempt is not None:
            marker["attempt"] = attempt
        try:
            # mkdir 移入 try（code-review item b42d9b865018）：旧实现 mkdir 在
            # try 外，权限/只读盘下的 OSError 会从标记写入中途逃逸，打断 attempt
            # 启动；且写失败被 `except OSError: pass` 静默吞掉，丢失 provider
            # 可追溯性而无任何痕迹。现 mkdir 一并守卫，失败记 WARNING。
            runs_dir.mkdir(parents=True, exist_ok=True)
            append_run_line(run_file, marker)
        # 守卫面放宽（code-review item 016d03665bd7）：append_run_line 内
        # json.dumps 对不可序列化值抛 TypeError / 循环引用抛 ValueError，均非
        # OSError（line 预清洗只挡 UnicodeEncodeError）；只接 OSError 会让这类
        # 异常从 try 逃逸、中止 attempt 启动，违背本方法「标记写失败不阻断
        # attempt」的 fail-open 契约。放宽为 Exception，WARNING 留痕口径不变。
        except Exception as e:
            self._pm.logger.warning(
                "agent_runner",
                f"provider_marker 写入失败 {run_file}（不阻断 attempt）: {e}",
            )

    def set_daily_reset_date(self, today) -> None:
        """跨组件写 daily reset 日期（code-review item 6d95c3d83fe1）。

        AgentRunner 的日限清零路径需改写本字段——经本方法自持
        ``_provider_circuit_lock`` 写入，与 ``_record_daily_provider_attempt``
        的跨天重置读改写互斥（此前 AgentRunner 在自己的 _daily_count_lock
        临界区内直写私有属性，两个写者分属两把锁不互斥，日期翻转窗口内可能
        双清零/丢清零）。调用方不持有本锁，无锁序耦合。

        日期变化时同步清空 per-provider 当日 attempt 计数与单次告警标记
        （code-review item 03e3e12c2164）：本方法在 dispatch 路径先于当日首个
        ``_record_daily_provider_attempt`` 执行（_check_daily_limit →
        _resolve_provider_candidate 时序），只翻日期会让后者的
        ``today != _daily_reset_date`` 跨天重置整天不再成立——昨日 attempt
        余量与 warned 标记泄漏进新的一天，daily_attempts_warn 告警被昨日余量
        提前误触发、或因 warned 残留整日漏报。重置体与
        ``_record_daily_provider_attempt`` 的跨天分支同形，同一把锁内读改写，
        无新增锁序。
        """
        with self._provider_circuit_lock:
            if today != self._daily_reset_date:
                self._daily_provider_attempts = {}
                self._daily_provider_warned = {}
                self._daily_reset_date = today

    def _record_daily_provider_attempt(self, provider_name: str) -> None:
        """per-provider 当日 attempt 计数 + 单次 WARNING 告警（design D5 / spec 4.2）。

        按 UTC 日期滚动：跨天自动重置计数与告警标记。当日计数超
        pm.failover.daily_attempts_warn（默认 50）时打 WARNING，且当日只告警一次（防备
        备份 provider 悄悄烧贵）。进程内存、不落盘。
        """
        if not provider_name:
            return
        # 计数读改写加锁（code-review item 8f5a6e6e02bf）：跨天重置判定与计数/
        # 告警标记的读改写同属无锁读改写家族（并发 attempt 交错会丢计数、
        # 重复或吞掉当日单次告警），与 4xx 记账同一把锁收口（仅影响告警计数）。
        with self._provider_circuit_lock:
            # 跨天判定经可注入日期源（code-review item 1a87c117a688）：不再直读
            # datetime.now，与 __init__ 的 _daily_reset_date 初始化同源可测。
            today = self._daily_date_source()
            if today != self._daily_reset_date:
                self._daily_provider_attempts = {}
                self._daily_provider_warned = {}
                self._daily_reset_date = today
            count = self._daily_provider_attempts.get(provider_name, 0) + 1
            self._daily_provider_attempts[provider_name] = count
            raw_warn = self._pm._get_config(
                "pm.failover.daily_attempts_warn", PROVIDER_DAILY_ATTEMPTS_WARN
            )
            # 防御转换（code-review item c945454d3b4d）：非数字配置（如 "50"）原样
            # 参与 count > warn 比较会在 attempt 记账时抛 TypeError 打断记账。数字
            # 字符串/浮点转 int；bool（int 子类）按畸形回默认；0/None 保留「禁用
            # 告警」语义，负值无意义同禁用——不走 _positive_number（其把 0 归一
            # 为默认值，会复活显式关闭的告警）。
            warn: int | None = None
            if raw_warn is not None and type(raw_warn) is not bool:
                # inf/NaN/超大 int 前置排除统一走 _finite_float（code-review item
                # ef88fcaa2f3f，接替 7ff98f1589cd / 413cec9ddf39 的逐处手写）：
                # 非法与非有限值按畸形回 PROVIDER_DAILY_ATTEMPTS_WARN，有限值
                # 仍走原 int() 转换（数字字符串/浮点/0 的既有口径不变）。
                if _finite_float(raw_warn) is None:
                    warn = PROVIDER_DAILY_ATTEMPTS_WARN
                else:
                    try:
                        warn = int(raw_warn)
                    except (TypeError, ValueError):
                        warn = PROVIDER_DAILY_ATTEMPTS_WARN
            elif type(raw_warn) is bool:
                # bool（int 子类）按畸形回默认而非禁用（code-review item
                # a2a84b360695）：原实现把布尔值整段跳过、warn 保持 None，命中
                # 「禁用告警」分支——yaml 误写 daily_attempts_warn: true 会让
                # 当日 attempt 超限的防烧钱 WARNING 整体静默失效，而非按上方
                # 注释声称的「bool 按畸形回默认」语义回退默认阈值。
                warn = PROVIDER_DAILY_ATTEMPTS_WARN
            if (
                warn is not None
                and warn > 0
                and count > warn
                and not self._daily_provider_warned.get(provider_name, False)
            ):
                self._daily_provider_warned[provider_name] = True
                self._pm.logger.warning(
                    "agent_runner",
                    f"Provider '{provider_name}' daily attempts ({count}) exceeded "
                    f"pm.failover.daily_attempts_warn ({warn}) — check for silent cost",
                )

    # ── 全局瞬断错误指纹熔断（fix-provider-transient-backoff D4 / transient-dispatch-gating）──
    # 全局维度的瞬断错误指纹计数：错误文本归一化（剥离 model 名/时间戳等可变字段）
    # 生成指纹，在窗口内同一指纹出现次数达阈值 → 触发全局派发冻结。计数与熔断
    # 状态保持进程内存（与既有 4xx 熔断同构，daemon 重启清零）。

    @staticmethod
    def normalize_transient_fingerprint(error_text: str) -> str:
        """把瞬断错误文本归一化为指纹（design D4）。

        归一化只剥离「可变字段」：HTTP 状态码之外的具体 model 标识、run 专属
        时间戳、会话 id 等。保留错误类别骨架（如 ``unrecognized_model``、
        ``HTTP 503`` 字样），使不同 spec 的同型瞬断收敛为同一指纹、真实缺陷型
        错误文本各异则指纹不同。

        实现要点：dsh 签名行先改写为 claude 形状（与四个分类入口同口径，
        非 dsh 文本恒等）→ 小写化 → 剥离 ``[claude-code:...]`` 诊断前缀 →
        剥已知非模型数字字段（exit code / http 状态码 / request id）→ 剥
        model 名（已知
        provider 前缀 + 数字版本痕迹的真实模型名，``deepseek-v4-flash`` /
        ``glm-5.3-flash`` / ``claude-sonnet-5`` 等形态；utf-8 / sha-1 等
        非模型「连字符+短数字」词不吞）→ 剥 ISO 时间戳与长数字串 → 压空白。
        """
        if not error_text:
            return ""
        # dsh 签名行先改写为 claude 形状再归一（item 5a1ed564f721）：与四个
        # 分类入口（parse_api_error_status 等）的预处理口径一致；非 dsh 文本
        # 逐行恒等返回，归一行为零变化。
        text = translate_dsh_error_text(error_text).lower()
        # 剥 [claude-code:...] 诊断前缀（v2.1.233+ 每请求写入的噪音）
        text = re.sub(r"\[claude-code:[^\]]*\]", "", text)
        # 先剥已知非模型数字字段（item 686d4a1b599f：必须先于 model 归一，否则
        # 「字母段-数字」形态会被下方模型 pattern 误吞成 <model>，不同退出码/
        # 状态码的异类失败被折进同一指纹）。exit code / http 状态码保留数值——
        # 异类失败指纹必须互异；连字符/下划线/空格三种书写形态统一为空格形态，
        # 同一错误收敛同一指纹（code-review item b2e5a3e6ea70：分隔类扩下划线
        # ——parse_api_error_status 的回视注释自证系统内存在「exit_code: 」拼装
        # 变体，旧 [\s-]+ 不认下划线，exit_code 形态不被归一、与「exit code <n>」
        # 形态拆成两个指纹各自计数）。request id 本身是可变字段，剥为骨架。
        text = re.sub(r"\bexit[\s_-]+code[\s_-]+(\d+)\b", r"exit code \1", text)
        text = re.sub(r"\bhttp[\s_-]+(\d{3})\b", r"http \1", text)
        text = re.sub(
            r"\brequest[\s_-]+id[\s_-]+[a-z0-9][a-z0-9-]*\b", "request id", text
        )
        # 剥 model 名：已知 provider 模型前缀（deepseek- / glm- / claude- /
        # gpt- / qwen- 等清单）且词内含数字版本痕迹的真实模型名（deepseek-v4 /
        # glm-5.3-flash / claude-3-5-haiku / claude-sonnet-5 / gpt-5 形态）
        # 统一替换为占位符，使不同模型变体的同型瞬断收敛为同一指纹。
        # 收窄（item ad4f49e45fd8）：旧 pattern 版本段接受「任意小写词 + 1-2
        # 位裸数字」，utf-8 / sha-1 / base-2 / error-1 等非模型「连字符+短数
        # 字」词被误吞成 <model>，同骨架不同根因的瞬断误收敛同一指纹。改为
        # 「已知模型前缀清单 + lookahead 数字版本痕迹」双条件：非清单词一律
        # 不吞；claude-code / claude-watchdog 等仓内大量存在的 claude- 前缀
        # 非模型词因不含数字同样不吞（宁可少吞不可多吞）；裸 3 位以上数字尾
        # 段（exit-code-143 / http-503 / request-id-88271）本就非清单词，不
        # 触发剥离（item 686d4a1b599f 语义不变）。
        text = re.sub(
            r"\b(?:deepseek|glm|claude|gpt|qwen|gemini|llama|mistral"
            r"|kimi|minimax|grok)"
            r"(?=[a-z0-9.-]*\d)"
            r"(?:-[a-z0-9.]+)+\b",
            "<model>",
            text,
        )
        # 剥 iso 时间戳（2026-09-07t10:40:03z 等）
        text = re.sub(r"\d{4}-\d{2}-\d{2}[t ]\d{2}:\d{2}:\d{2}(?:\.\d+)?z?", "", text)
        # 剥长数字串（unix 时间戳 / session id 碎片）。exit code / http 骨架
        # 后保留的数值豁免剥离（item b31beddde9a6）：异类失败指纹必须互异，
        # 4 位以上退出码（exit code 1432 / 1532 形态）不得被吞成同一骨架。
        # 保留组分隔类容冒号（item 806f55a297e8）：「exit_code: <n>」冒号拼装
        # 形态中保留组此前失配、数值被裸 \d{4,} 分支剥空，与「exit code <n>」
        # 形态拆成两个指纹各自计数。
        text = re.sub(
            r"(?P<kept>\b(?:exit[\s_-]+code|http)[\s_:-]*\d{4,})|\d{4,}",
            lambda m: m.group("kept") or "",
            text,
        )
        # 剥分隔符噪音与空白（item b2e5a3e6ea70：分隔类补下划线——994 归一
        # 覆盖不到的「exit_code: <n>」冒号拼装形态经此剥开下划线/冒号，与
        # 「exit code <n>」形态收敛同一指纹）
        text = re.sub(r"[\s:/.,()\"'_-]+", " ", text).strip()
        # 出口有界化（item fc5697191906）：超长归一结果会被字典键 / 告警正文 /
        # 日志原样消费（动机见 TRANSIENT_FINGERPRINT_MAX_LEN 注释）。截断+注记
        # 形态确定——同输入恒同结果，超长被统一剥去的同因错误仍收敛同一指纹，
        # 去重语义不变。注记 MUST 为与长度无关的固定形态（item c36f5834d8ca）：
        # 若携带被截字符数（依赖归一化全文长度），共享前 2000 字符但总长不同
        # 的同因错误会拿到不同后缀、拆进不同指纹各自独立计数，推迟全局瞬断
        # 熔断阈值触发。
        if len(text) > TRANSIENT_FINGERPRINT_MAX_LEN:
            text = text[:TRANSIENT_FINGERPRINT_MAX_LEN] + " …[truncated]"
        return text

    def record_transient_error(
        self,
        error_text: str,
        now: float | None = None,
        *,
        spec: str | None = None,
        run_id: str | None = None,
        provider: str | None = None,
    ) -> bool:
        """记录一次瞬断错误，窗口内同指纹累计 → 达阈值触发全局熔断。

        每次 attempt 除指纹时间戳外同时记账元信息（spec/run_id/provider/at，
        design D1）——触发熔断时聚合注入告警上下文，对指纹归一化免疫。
        spec/run_id/provider 为**可选关键字**参数（缺省 None → 空串占位并正常
        记账，MUST NOT 阻断熔断记账）；``now`` 保持第二位置参数（既有调用点以
        ``("…", now=…)`` 与 ``("x", 1)`` 两种形态调用，缺省 None → 既有调用点
        与既有测试零改动）。两处记账点（正常路径 / 已冻结早退分支）MUST 经
        同一内部助手 ``_append_transient_event`` 写入，保证元素结构一致。

        Returns:
            True 表示本次记录**触发了**全局熔断（首次达阈值）；False 表示未触发
            （未达阈值 / 已在熔断中 / 指纹为空）。
        """
        fingerprint = self.normalize_transient_fingerprint(error_text)
        if not fingerprint:
            return False
        if self.is_global_transient_break(now=now):
            # 已冻结中：只记账不重复触发/告警（冷却到期由查询侧清零重记）。
            # 早退分支 MUST 与正常路径同构经同一助手写入 TransientAttempt
            #（含同一份元信息），否则滑窗剔除对混合元素类型取值失败（design D1）。
            self._append_transient_event(
                fingerprint,
                now if now is not None else self._pm._now(),
                spec=spec,
                run_id=run_id,
                provider=provider,
            )
            return False
        now = self._pm._now() if now is None else now
        # 数值容错（item fe730ff5a36e，与 _record_provider_4xx/_unseal_cfg 既有
        # 钳制口径统一）：此前三处直接 int(config)，非数值/浮点字符串会在本
        # 记账失败路径抛 ValueError。window/threshold 走 _nonneg_number——显式
        # 0 = 禁用是 config 层文档契约（_normalize_transient_seconds，item
        # 5bfa7e1a80ca），必须保留；cooldown 走 _positive_number——0 归一回
        # 缺省，与下方既有 `cooldown or 缺省` 消费语义一致。
        window = int(
            self._nonneg_number(
                self._pm._get_config(
                    "agents.transient_break_window_seconds", TRANSIENT_BREAK_WINDOW_SECONDS
                ),
                TRANSIENT_BREAK_WINDOW_SECONDS,
            )
        )
        if window <= 0:
            # 窗口禁用早退仍须登记探针判败标记（code-review item c9d4edde67e7）：
            # 早退发生在 _append_transient_event 记账之前，不补登记则观察窗内
            # 同指纹探针失败不留判败标记、探针被空过放行。探针观察窗由独立的
            # transient_unseal_probe_window_seconds 驱动，与记账窗口键解耦，
            # 本语义不受 agents.transient_break_window_seconds 配置影响。
            self._mark_transient_probe_failed_if_observing(fingerprint, now)
            return False
        # 阈值判定消费记账助手锁内返回的快照（item f678576e5bd7）：此前锁外
        # 直读 _transient_break_events[fingerprint]，与并发到期 clear()（
        # is_global_transient_break 到期推进分支）竞态可抛 KeyError，len 快照
        # 也可能与本次记账跨代脱节。下方触发分支的冻结置位保持 _unseal_lock
        # 既有临界区边界不变。
        events = self._append_transient_event(
            fingerprint, now, spec=spec, run_id=run_id, provider=provider, window=window
        )
        threshold = int(
            self._nonneg_number(
                self._pm._get_config("agents.transient_break_threshold", TRANSIENT_BREAK_THRESHOLD),
                TRANSIENT_BREAK_THRESHOLD,
            )
        )
        if threshold <= 0:
            return False
        if len(events) >= threshold:
            cooldown = int(
                self._positive_number(
                    self._pm._get_config(
                        "agents.transient_break_cooldown_seconds",
                        TRANSIENT_BREAK_COOLDOWN_SECONDS,
                    ),
                    TRANSIENT_BREAK_COOLDOWN_SECONDS,
                )
            )
            # 解封中间态清零 MUST 与冻结置位原子（item 62a1c4e3e71f）：并发闸门
            # 查询不得观察到「已冻结但残留 hold/probe/错峰」的中间态。
            with self._unseal_lock:
                # 冻结置位前同临界区复检（code-review item d6a8683c3e53）：闸门
                # 检查（is_global_transient_break）到本分支之间无原子性，两线程
                # 可都通过闸门后各自记账达阈值同入本分支——他线程已置位（含
                # _finish_probe 探针判败重冻结）则本次记账并非首次触发，按
                # 「已在熔断中」返回 False，保证 True 只归首次达阈值者
                # （docstring 契约），冻结截止/ERROR 日志/告警单飞。记账本身已
                # 落窗不回滚。_unseal_lock 为 RLock，复检与置位同临界区即原子，
                # 不引入新锁序。
                if self._transient_break_until > 0:
                    return False
                # [fenix-ignore:c5a53c8e61c1] or 非死兜底：_positive_number 放行正小数、int() 截断可得 0（如配置 0.5），右支实际可达
                self._transient_break_until = now + (cooldown or TRANSIENT_BREAK_COOLDOWN_SECONDS)
                # 重新熔断 → 解封中间态全部作废（design D3：hold/观察窗期间在飞 run
                # 失败再次触发熔断时按冻结语义重计，闸门先查冻结即天然满足；此处
                # 显式清残留，防解封后陈旧 hold/probe/错峰态误拦）。
                self._transient_hold_until = 0.0
                self._transient_probe_until = 0.0
                self._transient_probe_dispatched = False
                self._transient_probe_failed = set()
                self._transient_probe_fps = set()
                self._transient_release_next_at = 0.0
                self._transient_release_until = 0.0
                # 冻结到期唤醒排程（evo-fix-transient-break-unseal-backoff：MUST NOT
                # 依赖外部触发点——惰性到期无人查询即停摆的既有缺口在冻结层同样存在，
                # 定时器链在到期时主动唤醒派发闸门）。
                self._schedule_unseal_wake(cooldown or TRANSIENT_BREAK_COOLDOWN_SECONDS)
                # 剩余冻结秒在临界区内先算好（code-review item 276d53d0c5dd）：
                # 锁外 f-string 内插读 _transient_break_until 会与并发解封线程
                # 或他线程重冻结交错——展示值可能为负或反映新一次冻结的截止
                # 时刻，与本次触发时的实际冻结窗口不符。仅日志/告警展示，
                # 不参与闸门判定。
                freeze_remaining_s = int(self._transient_break_until - now)
            # 触发时构建窗口内 attempt 聚合清单（design D2，对指纹归一化免疫）：
            # ERROR 日志与升级信号上下文并列注入，可定位风暴来源 provider/run。
            attempt_summary, truncated = self._build_attempt_summary(events)
            self._alert_transient_break(
                fingerprint, len(events), window, attempt_summary, truncated
            )
            self._pm.logger.error(
                "agent_runner",
                f"Global transient break TRIGGERED for fingerprint '{fingerprint}' "
                f"({len(events)} failures within {int(window)}s window) — "
                f"freezing all new run dispatch for "
                f"{freeze_remaining_s}s "
                f"(fix-provider-transient-backoff D4); failed attempts: "
                f"{json.dumps(attempt_summary, ensure_ascii=False)}"
                + (f"; truncated={truncated}" if truncated else ""),
            )
            return True
        return False

    def _mark_transient_probe_failed_if_observing(
        self, fingerprint: str, now: float
    ) -> None:
        """探针观察窗内同指纹记账 → 登记探针判败标记（D4）。

        独立成助手（code-review item c9d4edde67e7）：``record_transient_error``
        的 ``window <= 0`` 早退分支发生在 ``_append_transient_event`` 记账之前，
        若判败登记只内嵌在记账助手里，记账窗口被显式禁用（0，或 0.x 经
        ``int()`` 截断为 0）时观察窗内的探针失败将不留判败标记，探针被空过
        放行——「探针败即续冻」语义不应随记账窗口配置失效。本助手与判定方
        （``is_probe_observation`` → ``_finish_probe`` 的「读 passed → 清集」
        序列）同持 ``_unseal_lock`` 互斥（item 62a1c4e3e71f）；``_unseal_lock``
        为 RLock，从记账助手的既有临界区内调用可安全重入。
        """
        with self._unseal_lock:
            if (
                self._transient_probe_until > now
                and fingerprint in self._transient_probe_fps
            ):
                self._transient_probe_failed.add(fingerprint)

    def _append_transient_event(
        self,
        fingerprint: str,
        now: float,
        spec: str | None = None,
        run_id: str | None = None,
        provider: str | None = None,
        window: int | None = None,
    ) -> list:
        """统一经本助手写入一条瞬断事件（design D1：两处记账点 MUST 同构）。

        返回锁内记账完成后的该指纹事件列表：调用方的阈值判定消费此返回值，
        MUST NOT 锁外直读 ``_transient_break_events``（item f678576e5bd7——
        与并发到期 ``clear()`` 竞态可抛 KeyError，且锁外 len 快照可能与本次
        记账跨代脱节）。

        正常记账路径与已冻结早退路径都经本助手写入 TransientAttempt——任一处
        保留裸时间戳都会让滑窗剔除（``now - t.at``，同 _record_provider_4xx
        的滑窗口径）与 D2 聚合对混合元素类型报错/取值失败。window 非 None 时先滑出窗口外旧
        事件（按 ``at`` 时间戳剔除，行为不变；早退分支不剔除——与既有语义
        一致）。元信息缺省 None → 空串占位并正常记账，MUST NOT 阻断熔断记账。

        兼任探针判败记账（evo-fix-transient-break-unseal-backoff D4）：探针
        观察窗内同指纹新记账即探针失败标记——「探针是否通过」不引入新探测
        调用，天然复用本滑窗 funnel。
        """
        # 探针判败标记 MUST 与判定方（is_probe_observation → _finish_probe 的
        # 「读 passed → 清集」序列）互斥（item 62a1c4e3e71f）：标记落在判定读
        # 与清集之间会被静默丢弃，探针误判 PASSED → 错峰放行照常启动。
        # 收口单点助手（code-review item c9d4edde67e7）：window<=0 早退分支
        # 不经本记账助手，也须完成同一登记（见该助手 docstring）。
        with self._unseal_lock:
            self._mark_transient_probe_failed_if_observing(fingerprint, now)
            # 记账本体同锁保护（code-review item 0e23519cd2d1）：setdefault/
            # 滑窗过滤/append/回写 MUST 与探针标记段同一临界区——记账来自并发
            # run-worker 线程，锁外「读-过滤-回写」会以本线程的过滤版本覆盖
            # 并发线程刚追加的事件（瞬断计数少记、全局熔断触发被延迟）。
            # _unseal_lock 为 RLock，可重入，不影响既有嵌套持锁路径。
            events = self._transient_break_events.setdefault(fingerprint, [])
            if window is not None and window > 0:
                events = [t for t in events if now - t.at <= window]
                # 有界化（code-review item a6e9a4b5a328）：本字典此前的唯一回收点
                # 是 is_global_transient_break 到期分支的 clear()——而到期分支只在
                # 熔断曾触发后才运行，熔断从未触发的进程里未达阈值的指纹条目（含
                # 事件列表）按指纹只增不删、驻留到重启。到期临界区对本字典无增量
                # 可做（clear() 已整表清空），故照 item 67f98b3ae41d 在既有临界区
                # 内顺手回收的先例，落在本窗口化记账路径巡检：弹出空列表与「末位
                # 事件也已滑出窗口」的他指纹条目——事件按写入序追加、单调钟下 at
                # 递增，末位陈旧即整条陈旧（与既有滑窗剔除同口径）；本指纹刚
                # append 保温不会命中。已冻结早退分支（window=None）不做本回收，
                # 其「不剔除」是 design D1 有意契约（见本 docstring），冻结期残留
                # 由到期 clear() 整体承接。纯内存回收：被删条目全部事件本就在窗口
                # 外，阈值判定只消费本助手锁内返回的快照（item f678576e5bd7）、
                # 不锁外直读本字典；条目在回收后本就不在字典中，到期聚合口径
                # （不按窗口预过滤，item adb881074970）不受影响。
                stale_fps = [
                    fp
                    for fp, evs in self._transient_break_events.items()
                    if fp != fingerprint and (not evs or now - evs[-1].at > window)
                ]
                for fp in stale_fps:
                    self._transient_break_events.pop(fp, None)
            # 墙钟时刻与单调 now 一并固化：告警上下文展示用 at_wall（真实时钟），
            # 滑窗用 at（单调，防时钟回拨）。code-review item cbaa42ed2281。
            events.append(
                TransientAttempt(
                    spec=spec or "",
                    run_id=run_id or "",
                    provider=provider or "",
                    at=now,
                    at_wall=time.time(),
                )
            )
            self._transient_break_events[fingerprint] = events
            return events

    @staticmethod
    def _build_attempt_summary(events: list, limit: int = TRANSIENT_BREAK_ATTEMPT_LIST_LIMIT):
        """把窗口内 TransientAttempt 列表聚合为有界清单（design D2，纯函数）。

        返回 ``(summary, truncated)``：summary 为 ``[{"run_id", "spec",
        "provider", "at": <ISO>}]``（事件按写入序、最新在后，取最近 limit 条）；
        超出 limit 时 truncated = 被略去条数。聚合对指纹归一化免疫——即使指纹
        只剩 ``<model>`` 占位，清单仍列出真实 provider/run_id。
        """
        out = []
        truncated = 0
        if events:
            total = len(events)
            if total > limit:
                truncated = total - limit
            for ev in events[-limit:]:
                out.append(
                    {
                        "run_id": ev.run_id,
                        "spec": ev.spec,
                        "provider": ev.provider,
                        "at": from_epoch(getattr(ev, "at_wall", ev.at)).isoformat(),
                    }
                )
        return out, truncated

    def is_global_transient_break(self, now: float | None = None) -> bool:
        """全局是否处于瞬断熔断冻结期（派发闸门查询）。

        冷却到期自动解除并清零窗口内指纹计数（重新起算，与 is_instant_fail_cooled
        到期恢复语义一致）；无冻结 / 已到期返回 False（恢复派发）。

        到期分支内联自动核销对应 transient_break_storm 告警（design D3）——
        本代码库无到期事件分发机制，核销 MUST 复用本过期分支（幂等、可测），
        不做轮询/异步扫描。冻结到期后无人查询（如 dispatch 闸门的 shutting_down /
        已抑制条目早退分支先返回、跳过本方法）的路径不产生核销动作，由
        admin_alerts.json 的 MAX_RECORDS=150 环形裁剪（core/admin_store.py:34,
        193-194）与人工/Dashboard 处置承接——本仓库不存在按时间的告警清理机制。
        """
        # 首行无锁快读仅作快速否决（code-review item 86150c46223a）：float 属性读
        # 原子，他线程刚置位冻结的一瞬间至多漏判一次、随后查询自愈；锁内复检兜底，
        # 读写纪律仍以 _unseal_lock 临界区为准。
        if self._transient_break_until <= 0:
            return False
        now = self._pm._now() if now is None else now
        frozen = True
        did_expire = False  # 本线程完成到期推进（副作用由本线程执行一次）
        expired_summary: tuple = ([], 0)
        expired_involved: set = set()
        expired_hold = 0.0
        expired_unseal_snapshot = "-"
        # 到期推进的状态变更段持锁（item 62a1c4e3e71f）：并发闸门查询此前可
        # 双进到期分支（解封次数双计）或与记账线程的解封态读写交错。副作用
        # （唤醒派发/核销/排程）MUST 锁外执行——_wake_dispatch_after_break 经
        # _process_queue 以 _queue_lock → _unseal_lock 顺序回入，与派发路径
        # 持锁顺序相反，锁内调用引入跨线程 ABBA 死锁窗口。
        with self._unseal_lock:
            if self._transient_break_until <= 0:
                frozen = False  # 他线程已完成到期推进：副作用归他线程，本线程静默放行
            elif now >= self._transient_break_until:
                frozen = False
                did_expire = True
                # 核销摘要：清零前聚合窗口内全部 attempt（跨指纹扁平化，供
                # resolve_note 的「聚合清单摘要」留审计——design D3 第 2 点）。
                expired_summary = self._build_attempt_summary(
                    [ev for evs in self._transient_break_events.values() for ev in evs]
                )
                # 解封次数记忆 + post-unseal hold（evo-fix-transient-break-unseal-
                # backoff 1.1/D2）：到期解封该指纹次数 +1（稳定窗衰减后），hold =
                # 基数×解封后次数（多指纹取最大）、封顶；hold 期满只放单条探针。
                # [fenix-ignore:adb881074970] 到期聚合不按窗口滑出陈旧事件属现行有意保守
                # 行为（hold 偏长/摘要偏多方向）：预过滤会翻转
                # test_transient_unseal_backoff 的冻结契约（多用例断言超窗事件计入
                # unseal/hold），行为变更须随冻结测试同批调整，超出本组最小改动边界。
                expired_involved = {
                    fp for fp, evs in self._transient_break_events.items() if evs
                }
                expired_hold = self._apply_unseal_counts_and_hold(expired_involved, now)
                # 解封次数快照持锁先算（code-review item a271de6e1a40）：展示值
                # 与记账同临界区，锁外读会与并发 _bump_unseal_count（到期解封/
                # 探针判败两路均持锁）交错致日志偏旧——同款先例 freeze_remaining_s
                # 收锁内（item 276d53d0c5dd）。纯只读快照（无嵌套锁无回调），
                # 持锁合法、不违反下方锁序纪律。
                expired_unseal_snapshot = self._unseal_counts_snapshot(
                    now, expired_involved
                )
                self._transient_hold_until = (
                    (now + expired_hold) if expired_hold > 0 else 0.0
                )
                self._transient_break_until = 0.0
                self._transient_break_events.clear()
                # 有界化（code-review item 67f98b3ae41d）：解封记账两字典
                # （_transient_unseal_counts/_transient_unseal_hot_at）按指纹只增
                # 不删（_effective_unseal_count 仅读取时惰性衰减数值），长寿命
                # 进程遇大量不同瞬断指纹时无界慢增。照 is_signal_kill_cooldown
                # 到期 pop 先例，在本临界区内顺手回收已衰减归零的条目：计数>=1
                # 衰减到 0 蕴含距 hot_at 已满至少一个稳定窗（elapsed >=
                # count*stable）；本次 involved 指纹刚 _bump 保温（count>=1、
                # hot_at=now）不会命中。纯内存回收无行为变更：被删条目 effective
                # 本为 0，后续 _bump_unseal_count 自 0+1 起算等价（读侧一律走
                # effective 语义，无直读原始条目的判定）。
                stale_unseal_fps = [
                    fp
                    for fp in self._transient_unseal_counts
                    if self._effective_unseal_count(fp, now) <= 0
                ]
                for fp in stale_unseal_fps:
                    self._transient_unseal_counts.pop(fp, None)
                    self._transient_unseal_hot_at.pop(fp, None)
                # 解封瞬间不再全量放行：错峰/探针残留一并清零（新 hold 全新起算）。
                self._transient_release_next_at = 0.0
                self._transient_release_until = 0.0
                self._transient_probe_until = 0.0
                self._transient_probe_dispatched = False
                self._transient_probe_failed = set()
                # 探针观察窗待判指纹 = 本次解封涉及指纹（hold 期满后同指纹新记账
                # 即探针判败依据，D4）；禁用态（hold=0）下集合不参与任何判定。
                self._transient_probe_fps = set(expired_involved)
        if frozen:
            return True
        if not did_expire:
            return False  # 他线程已推进到期（或释放锁后已重新触发由其负责）
        if self._transient_break_until > 0:
            return True  # 锁外复查：他线程在释放锁后又重新触发熔断
        if expired_hold > 0:
            self._pm.logger.warning(
                "agent_runner",
                f"Global transient break expired — dispatch resume gated by "
                f"post-unseal hold {int(expired_hold)}s then single-probe release "
                f"(unseal counts={expired_unseal_snapshot}), "
                f"fingerprint window reset (evo-fix-transient-break-unseal-backoff)",
            )
        else:
            self._pm.logger.warning(
                "agent_runner",
                "Global transient break expired — dispatch resumed, "
                "fingerprint window reset",
            )
        # 熔断自然过期主动唤醒派发（见 _wake_dispatch_after_break 文档）。
        self._wake_dispatch_after_break()
        # 熔断自然过期自动核销（紧邻 WARNING 之后；异常静默不阻断闸门语义）
        self._auto_resolve_transient_storm(*expired_summary)
        # hold 期满唤醒排程（evo-fix-transient-break-unseal-backoff：hold
        # MUST NOT 依赖外部触发点才被发现——定时器到期主动唤醒派发闸门）。
        if expired_hold > 0:
            self._schedule_unseal_wake(expired_hold)
        return False

    def _wake_dispatch_after_break(self) -> None:
        """熔断自然过期后主动唤醒派发队列（最小改动缺口修复）。

        背景（2026-09-22 事故取证）：``_process_queue`` 的首道闸门
        （``core/pm_engine/dispatch/queue.py`` ``_global_transient_break_active``）
        在熔断期直接 return——解冻/恢复产生的 ``spec_ready`` 虽经 ``_on_spec_ready``
        入队成立，队列条目却出不来。而本组件是**惰性自清**的：仅在被查询时才检
        测到期。「熔断到期」与「有人查询队列」两个事件若彼此错开，被挡下的条目
        只能等下一个人为触发点（实测为 60s 一轮的 ``recover_orphan_ready``，最坏
        ~60s 额外延迟；本轮因解冻比到期早约 4 分钟，表现为「解冻后完全没派发」）。

        到期即在此处显式唤醒：经 PMEngine 门面触发一次 ``_process_queue``，把
        熔断期积压的队列条目立即放出。唤醒 MUST NOT 递归——``_process_queue``
        再次查询本方法时熔断已清零（上方赋值先于调用），返回 False 放行。

        fail-open：任何异常静默吞掉，绝不阻断「熔断到期 → 恢复派发」这一闸门
        语义（对齐既有 _auto_resolve 的异常处理取向）。无 PMEngine 回引
        （测试 / CLI 场景，``AgentRunner`` 以 ``__new__`` 构造）时零操作。
        """
        pm_engine = getattr(self._pm, "_pm_engine_ref", None)
        process_queue = getattr(pm_engine, "_process_queue", None)
        if not callable(process_queue):
            return
        try:
            process_queue()
        except Exception as e:
            self._pm.logger.warning(
                "agent_runner",
                f"熔断到期唤醒派发失败（不阻断恢复）: {e}",
            )

    # ── 解封渐进恢复态机（evo-fix-transient-break-unseal-backoff 1.1/1.2/1.3）──
    # 态序（design D3，短路顺序即优先级）：冻结 > post-unseal hold > 探针观察窗
    # > 错峰放行 > open。惰性自清 + threading.Timer 定时器链双驱动——到期推进
    # MUST NOT 依赖外部触发点（fix-provider-transient-backoff 之前「惰性到期
    # 无人查询即停摆，最坏约 4 分钟」的缺口在 hold/观察窗层同样致命）。

    @staticmethod
    def _nonneg_number(value, default) -> float:
        """把配置值容错归一为非负数（0 保留 = 禁用语义；负数/非法 → default）。

        与 _positive_number 同口径，差异仅在 0 的去向：解封节奏的 base/stagger
        以 0 表达「禁用」（回到到期即全量放行 / 错峰不节拍），必须保留 0 而非
        回缺省（_positive_number 把 0 归一为缺省会复活禁用的开关）。
        """
        # bool/OverflowError/NaN/inf 防御统一走 _finite_float（code-review item
        # ef88fcaa2f3f：原四处手写收口单边维护，item 76e7fc3007a0 / 413cec9ddf39
        # 的历史口径由该助手承接）；本助手只保留 0=禁用语义（0 保留，负数归缺省）。
        v = _finite_float(value)
        if v is None or v < 0:
            return float(default)
        return v

    def _unseal_cfg(self) -> dict:
        """解封节奏五键配置读取（agents.transient_unseal_*，数值容错钳制）。

        base/stagger 非负钳制（0 = 禁用语义保留）；cap/stable 正数钳制（0/负数
        无意义回缺省，与 _positive_number 既有口径一致）。每次读取即取当前
        配置——配置热更新即时生效（spec Scenario: 配置键生效）。
        """
        return {
            "base": self._nonneg_number(
                self._pm._get_config(
                    "agents.transient_unseal_backoff_base_seconds",
                    TRANSIENT_UNSEAL_BACKOFF_BASE_SECONDS,
                ),
                TRANSIENT_UNSEAL_BACKOFF_BASE_SECONDS,
            ),
            "cap": self._positive_number(
                self._pm._get_config(
                    "agents.transient_unseal_backoff_max_seconds",
                    TRANSIENT_UNSEAL_BACKOFF_MAX_SECONDS,
                ),
                TRANSIENT_UNSEAL_BACKOFF_MAX_SECONDS,
            ),
            "probe_window": self._nonneg_number(
                self._pm._get_config(
                    "agents.transient_unseal_probe_window_seconds",
                    TRANSIENT_UNSEAL_PROBE_WINDOW_SECONDS,
                ),
                TRANSIENT_UNSEAL_PROBE_WINDOW_SECONDS,
            ),
            "stable": self._positive_number(
                self._pm._get_config(
                    "agents.transient_unseal_stable_window_seconds",
                    TRANSIENT_UNSEAL_STABLE_WINDOW_SECONDS,
                ),
                TRANSIENT_UNSEAL_STABLE_WINDOW_SECONDS,
            ),
            "stagger": self._nonneg_number(
                self._pm._get_config(
                    "agents.transient_unseal_release_stagger_seconds",
                    TRANSIENT_UNSEAL_RELEASE_STAGGER_SECONDS,
                ),
                TRANSIENT_UNSEAL_RELEASE_STAGGER_SECONDS,
            ),
        }

    def _effective_unseal_count(
        self, fingerprint: str, now: float, stable: float | None = None
    ) -> int:
        """指纹当前生效解封次数（稳定衰减窗后按整窗数衰减，design D2）。

        计数只在累加时保温（hot_at）；距上次累加每满一个稳定窗衰减一次——
        减一而非直接清零（既防长期抖动升级又防一次性事故永久惩罚）。衰减在
        读取时惰性结算，不落盘、不回写。``stable`` 可选透传（item
        67b147662b82）：调用方已整读 _unseal_cfg 时传 cfg["stable"]，逐指纹
        循环内不重复支付五键配置读取；缺省 None 仍自读，既有调用点零改动。
        """
        count = int(self._transient_unseal_counts.get(fingerprint, 0) or 0)
        if count <= 0:
            return 0
        hot = float(self._transient_unseal_hot_at.get(fingerprint, 0.0) or 0.0)
        if stable is None:
            stable = self._unseal_cfg()["stable"]
        if stable > 0 and hot > 0 and now > hot:
            elapsed = now - hot
            if elapsed >= stable:
                count = max(0, count - int(elapsed // stable))
        return count

    def transient_unseal_count(self, fingerprint: str, now: float | None = None) -> int:
        """指纹当前解封次数（测试/观测辅助）。"""
        # 读侧同纪律（code-review item b2baf233e014）：同 signal_kill_counts，
        # 与 _bump_unseal_count 等记账临界区互斥——两字段无锁连读可与并发累加
        # 交错取到跨代快照；RLock 可重入，测试/观测调用点在临界区外，无同线程重入。
        now = self._pm._now() if now is None else now
        with self._unseal_lock:
            return self._effective_unseal_count(fingerprint, now)

    def _bump_unseal_count(
        self, fingerprint: str, now: float, stable: float | None = None
    ) -> None:
        """指纹解封次数 +1 并保温（到期解封与探针失败两条累加路径共用）。"""
        count = self._effective_unseal_count(fingerprint, now, stable) + 1
        self._transient_unseal_counts[fingerprint] = count
        self._transient_unseal_hot_at[fingerprint] = now

    def _unseal_counts_snapshot(self, now: float, fingerprints: set) -> str:
        """解封日志用的次数快照（involved 指纹 → 衰减后当前次数）。"""
        if not fingerprints:
            return "-"
        return ",".join(
            f"{fp[:24]}={self._effective_unseal_count(fp, now)}"
            for fp in sorted(fingerprints)
        )

    def _apply_unseal_counts_and_hold(self, involved: set, now: float) -> float:
        """到期解封：involved 指纹次数 +1，返回 post-unseal hold 秒数（1.1）。

        hold = 基数 × 解封后的当前次数（首场解封 hold=基数而非 0，design D2），
        多指纹并存取各指纹次数最大值（熔断/解封是全局单值，取最大避免按计数 0
        放空 hold）、封顶 cap。base<=0（禁用）返回 0——既有「到期即全量放行」
        语义，不记忆不 hold。
        """
        cfg = self._unseal_cfg()
        base = cfg["base"]
        if base <= 0:
            return 0.0
        max_count = 0
        for fp in involved:
            self._bump_unseal_count(fp, now, cfg["stable"])
            max_count = max(max_count, int(self._transient_unseal_counts.get(fp, 0)))
        if max_count <= 0:
            max_count = 1  # 防御：无 involved（理论不达）→ 基数水平
        return float(min(base * max_count, cfg["cap"]))

    def is_post_unseal_hold(self, now: float | None = None) -> bool:
        """post-unseal hold 判定 + 到期推进（hold → 探针观察，1.1）。

        到期推进在本查询内联完成：进入探针观察窗（首条派发=探针待准入）并
        排程观察窗到期唤醒。hold 期内返回 True（派发闸门整队持有）。
        """
        with self._unseal_lock:
            if self._transient_hold_until <= 0:
                return False
            now = self._pm._now() if now is None else now
            if now >= self._transient_hold_until:
                self._transient_hold_until = 0.0
                self._enter_probe_observation(now)
                return False
            return True

    def _enter_probe_observation(self, now: float) -> None:
        """hold 期满 → 探针观察窗（1.1）：先只放最高优先级单条派发作探针。"""
        probe_window = self._unseal_cfg()["probe_window"]
        self._transient_probe_until = now + probe_window
        self._transient_probe_dispatched = False
        self._transient_probe_failed = set()
        if probe_window <= 0:
            # 观察窗禁用：hold 期满直达错峰放行（探针语义退化为错峰首条）
            self._finish_probe(now, passed=True)
            return
        self._pm.logger.info(
            "agent_runner",
            f"Post-unseal hold expired — probe observation window "
            f"{int(probe_window)}s entered, next dispatch admitted as single "
            f"probe (evo-fix-transient-break-unseal-backoff)",
        )
        self._schedule_unseal_wake(probe_window)

    def is_probe_observation(self, now: float | None = None) -> bool:
        """探针观察窗判定 + 到期推进（探针判定：败=重熔断，过=错峰放行，1.3）。

        「读 passed → 判定 → 清集」序列持锁（item 62a1c4e3e71f）：与记账线程
        的探针判败标记（_append_transient_event）互斥，防标记落在读与清之间
        被静默丢弃、探针误判 PASSED。
        """
        with self._unseal_lock:
            if self._transient_probe_until <= 0:
                return False
            now = self._pm._now() if now is None else now
            if now >= self._transient_probe_until:
                self._finish_probe(now, passed=not self._transient_probe_failed)
                return False
            return True

    def _finish_probe(self, now: float, passed: bool) -> None:
        """观察窗期满探针判定（1.3/D4）。

        通过（观察窗内无同指纹新记账）→ 错峰放行态；失败 → 按现行规则重新
        熔断（cooldown 与触发路径同配置源）+ 该指纹解封次数额外 +1（加速升级，
        下一场 hold 相应加长，design D2）。告警链路照常：本路径不新增告警
        种类，阈值再达时既有 transient_break_storm 告警/核销链路自行运转。

        全程持锁（item 62a1c4e3e71f）：本方法是解封态机的判定与清集单点，
        与记账线程的探针判败标记互斥；调用方（is_probe_observation /
        _enter_probe_observation）已持锁，RLock 可重入。
        """
        with self._unseal_lock:
            cfg = self._unseal_cfg()
            self._transient_probe_until = 0.0
            self._transient_probe_dispatched = False
            if passed:
                stagger = cfg["stagger"]
                # 错峰放行：下次准入即刻、其后按 stagger 节拍单条放行；硬过期
                # 下限 600s（观察窗 10 倍），防积压长期未清时错峰态长驻拖慢常态吞吐。
                horizon = max(cfg["probe_window"] * 10.0, 600.0)
                self._transient_release_next_at = now
                self._transient_release_until = now + horizon
                # 待判指纹集合同步清空（code-review item f80b8b22c9cc）：仅失败
                # 分支清会让陈旧指纹集贯穿整个放行期——未来任何复挂观察窗却
                # 未重置该集的路径，会把旧指纹预标成探针失败。对称清理。
                self._transient_probe_fps = set()
                self._pm.logger.info(
                    "agent_runner",
                    f"Probe passed — staggered release of held backlog at "
                    f"{int(stagger)}s intervals (horizon {int(horizon)}s) "
                    f"(evo-fix-transient-break-unseal-backoff)",
                )
                if stagger > 0:
                    self._schedule_unseal_wake(max(0.5, stagger))
                return
            failed = sorted(self._transient_probe_failed)
            for fp in failed:
                # cfg 已在手（本方法开头整读 _unseal_cfg）：透传 stable 与
                # _apply_unseal_counts_and_hold 口径对齐，逐指纹循环内不重复
                # 支付五键配置整读（code-review item 86827a5d9f10）。
                self._bump_unseal_count(fp, now, cfg["stable"])
            self._transient_probe_failed = set()
            self._transient_probe_fps = set()
            self._transient_release_next_at = 0.0
            self._transient_release_until = 0.0
            # 与触发路径（record_transient_error）同口径（item 461b613e4951）：
            # int() 截断 + `or` 缺省兜底，防小数配置把探针判败重冻结缩成亚秒级
            # 即到期。
            cooldown = int(
                self._positive_number(
                    self._pm._get_config(
                        "agents.transient_break_cooldown_seconds",
                        TRANSIENT_BREAK_COOLDOWN_SECONDS,
                    ),
                    TRANSIENT_BREAK_COOLDOWN_SECONDS,
                )
            )
            # [fenix-ignore:c5a53c8e61c1] or 非死兜底：_positive_number 放行正小数、int() 截断可得 0（如配置 0.5），右支实际可达
            self._transient_break_until = now + (cooldown or TRANSIENT_BREAK_COOLDOWN_SECONDS)
            self._pm.logger.error(
                "agent_runner",
                f"Probe FAILED — same-fingerprint transient failure during "
                f"observation window (fingerprints={failed}); re-freezing all new "
                f"dispatch for {int(cooldown)}s, unseal count +1 (next hold "
                f"escalates) (evo-fix-transient-break-unseal-backoff)",
            )
            self._schedule_unseal_wake(cooldown or TRANSIENT_BREAK_COOLDOWN_SECONDS)

    def transient_unseal_gate(self, now: float | None = None) -> str:
        """解封节奏闸态单点查询（queue 首道闸消费，1.2）。

        返回当前闸态（短路顺序即优先级，design D3）：
        ``"frozen"``       全局熔断冻结期（含到期推进——解封+hold 设置在此发生）
        ``"hold"``         post-unseal hold（整队持有；含到期推进→探针观察）
        ``"probe"``        观察窗内探针待放行（仅单条准入，见 admit_unseal_dispatch）
        ``"observe"``      探针已放行、观察窗未期满（整队持有）
        ``"release"``      错峰放行且当拍准入开放（单条节拍准入）
        ``"release-wait"`` 错峰放行且当拍未到节拍（整队持有）
        ``"open"``         无解封节奏约束
        """
        now = self._pm._now() if now is None else now
        if self.is_global_transient_break(now=now):
            return "frozen"
        if self.is_post_unseal_hold(now=now):
            return "hold"
        # 闸态判定与探针名额读取收进同一 _unseal_lock 临界区（RLock 可重入，
        # is_probe_observation 内部持锁不受影响）：否则并发线程可在判定与读取
        # 之间完成观察窗到期推进（_finish_probe 复位 _transient_probe_dispatched
        # 并转入 release/重熔断），本线程会按过期闸态误返 "probe"。
        with self._unseal_lock:
            if self.is_probe_observation(now=now):
                return "observe" if self._transient_probe_dispatched else "probe"
        # 观察窗到期推进可能产生重熔断（探针判败，_finish_probe 内联置冻结）
        # ——重查冻结保持短路序（幂等：已解封时该查询早退 False，零副作用）。
        if self.is_global_transient_break(now=now):
            return "frozen"
        with self._unseal_lock:
            if self._transient_release_next_at > 0:
                if now >= self._transient_release_until:
                    self._exit_release(now)
                    return "open"
                return (
                    "release"
                    if now >= self._transient_release_next_at
                    else "release-wait"
                )
        return "open"

    def admit_unseal_dispatch(self, now: float | None = None) -> bool:
        """解封节奏单条派发准入（queue pop 前消费，1.2；调用方持 _queue_lock）。

        探针观察窗：仅首条派发准入（探针——扫描序天然取最高优先级条目），
        其余持有；错峰放行：按 stagger 节拍每次准入一条（错峰，MUST NOT 同拍
        全量放出）；其余态放行。消费即推进下一节拍并续排到期唤醒。

        全程持锁（item 62a1c4e3e71f）：探针名额置位/节拍锚点推进是「单条准入」
        语义的承载写点，无锁时并发准入可同拍双条放出。
        """
        now = self._pm._now() if now is None else now
        with self._unseal_lock:
            # 冻结态防御（code-review item 6843a5efe91c）：调用方「查闸态 →
            # pop 前调本方法」两步之间，record_transient_error 的重熔断分支
            # 会持 _unseal_lock 原子置位全局冻结并清零 hold/probe/错峰字段，
            # 彼时下方三分支全不命中、直落末尾 return True——该条目在冻结期
            # 内照常启动 run。与 transient_unseal_gate 的短路优先序（frozen
            # 最优先）对齐。
            if self._transient_break_until > now:
                return False  # 防御：全局冻结态不得经 admit 旁路放行
            if self._transient_hold_until > now:
                return False  # 防御：hold 态不得经 admit 旁路放行
            if self._transient_probe_until > now:
                if self._transient_probe_dispatched:
                    return False
                self._transient_probe_dispatched = True
                self._pm.logger.info(
                    "agent_runner",
                    "Probe dispatch admitted (single highest-priority entry) — "
                    "backlog held until observation window passes "
                    "(evo-fix-transient-break-unseal-backoff)",
                )
                return True
            if self._transient_release_next_at > 0:
                if now >= self._transient_release_until:
                    self._exit_release(now)
                    return True
                if now >= self._transient_release_next_at:
                    stagger = self._unseal_cfg()["stagger"]
                    self._transient_release_next_at = now + stagger
                    if stagger > 0:
                        self._schedule_unseal_wake(max(0.5, stagger))
                    return True
                return False
            return True

    def recredit_unseal_dispatch(self, now: float | None = None) -> None:
        """解封节奏准入退还（queue pop 后闸门回滚条目时消费，code-review item
        d2e6133109ff；调用方持 _queue_lock）。

        准入在 pop 前消费（``admit_unseal_dispatch``），但 pop 后的派发前闸门
        （同源草案收敛/守卫三/预算/内容完整性）可能回滚或丢弃条目、本轮零 run
        启动——不退还则：探针名额被空烧（观察窗零在飞零失败 → ``_finish_probe``
        空过放行，探针形同虚设）；或错峰节拍被空耗（队首条目反复被闸 → 每拍
        零派发，积压拖到硬过期）。按消费时的闸态对称退还：

        - 探针观察窗：清 ``_transient_probe_dispatched``（名额回到待放行）；
        - 错峰放行：节拍锚点回拨到当前时刻——本拍准入立即可再消费，节拍
          计量从实际 run 启动重新起算（一次消费只对应一次真实启动）。
        """
        now = self._pm._now() if now is None else now
        with self._unseal_lock:
            if self._transient_probe_until > now:
                self._transient_probe_dispatched = False
                self._pm.logger.info(
                    "agent_runner",
                    "Probe dispatch admission refunded (entry rolled back before "
                    "run start) — probe slot re-openable (evo-fix-transient-"
                    "break-unseal-backoff)",
                )
                return
            if self._transient_release_next_at > 0 and now < self._transient_release_until:
                # admit 消费后锚点已推进到未来（now_admit + stagger）——回拨到当前
                # 时刻使本拍准入立即可再消费（非 no-op 判据必须是仍在放行窗内）。
                self._transient_release_next_at = now
                self._pm.logger.info(
                    "agent_runner",
                    "Stagger beat refunded (entry rolled back before run start) — "
                    "admission re-openable this beat (evo-fix-transient-"
                    "break-unseal-backoff)",
                )

    def _exit_release(self, now: float) -> None:
        """退出错峰放行态（积压放完/硬过期），恢复常态派发节奏。"""
        self._transient_release_next_at = 0.0
        self._transient_release_until = 0.0
        self._pm.logger.info(
            "agent_runner",
            "Staggered release finished — dispatch back to normal cadence "
            "(evo-fix-transient-break-unseal-backoff)",
        )

    def note_release_drained(self) -> None:
        """积压放完回调（queue 读侧：release-wait 且队列空）——退出错峰态。"""
        with self._unseal_lock:
            if self._transient_release_next_at > 0:
                self._exit_release(self._pm._now())

    def _schedule_unseal_wake(self, delay: float) -> None:
        """解封节奏唤醒定时器（单飞行；复用 queue._schedule_backoff_retry 先例）。

        hold/观察窗/错峰到期 MUST 主动唤醒派发通道（design D3）：回调
        ``_on_unseal_wake`` 经 PMEngine 门面触发一次 ``_process_queue``（其
        首道闸查询即完成态机推进与准入），并按当前态续排下一锚点形成自驱链。
        单飞行：新排程先 cancel 旧定时器（已 fire 的 cancel 为无操作）。
        daemon=True 随进程消亡；无 PMEngine 回引（测试/CLI）时唤醒零操作，
        排程无害。

        「读旧引 → 造新 → 存新」持锁，cancel 旧/start 在锁外（item
        62a1c4e3e71f）：并发排程的交错此前可留下两活定时器只跟踪其一。
        锁外安全：cancel 已 fire 定时器为无操作；已知无害交错（item
        f7ad4efbd466）：旧定时器尚未 start 即被并发排程 cancel、本线程
        随后对同一实例 start 时 run() 的 finished.wait 立即放行——回调
        提前执行一次冗余唤醒，由 _on_unseal_wake 的身份比较（不误清并发
        新登记）与 _next_unseal_wake_delay 按当前态锚点重算兜底，仅多余
        一次 _process_queue。start 后回调线程经 _on_unseal_wake 再取锁，
        不持 _queue_lock，无锁序风险。start 失败
        （线程资源耗尽/解释器关停期可抛 RuntimeError）按身份清登记并
        WARNING 留痕（item fac3f4dfaeb4），交下一次状态迁移重新排程，
        自驱链不静默断裂。
        """
        with self._unseal_lock:
            prior = self._unseal_wake_timer
            # 闭包捕获自身 timer 引用：回调凭身份清登记，见 _on_unseal_wake。
            timer = threading.Timer(
                max(0.5, float(delay)), lambda: self._on_unseal_wake(timer)
            )
            timer.daemon = True
            self._unseal_wake_timer = timer
        if prior is not None:
            prior.cancel()
        try:
            timer.start()
        except Exception:
            # 死定时器不清会使登记表指向永不回调的引用且无痕（item
            # fac3f4dfaeb4）：按身份清登记（与 _on_unseal_wake 同款判别，避免
            # 抹掉并发新排程），先复位再留 WARNING 痕。
            with self._unseal_lock:
                if self._unseal_wake_timer is timer:
                    self._unseal_wake_timer = None
            self._pm.logger.warning(
                "agent_runner",
                "Unseal wake timer failed to start — registration cleared, "
                "wake chain resumes on next state transition "
                "(evo-fix-transient-break-unseal-backoff)",
            )

    def _on_unseal_wake(self, timer: threading.Timer) -> None:
        """解封节奏定时器回调：唤醒派发闸门 + 按当前态续排下一锚点。"""
        with self._unseal_lock:
            # 仅当仍是当前登记定时器才清（item 62a1c4e3e71f）：已 fire 旧回调
            # 与并发新排程竞态时，按身份比较清引用，避免抹掉新定时器（失联失控）。
            if self._unseal_wake_timer is timer:
                self._unseal_wake_timer = None
        self._wake_dispatch_after_break()
        # 唤醒推进（到期迁移/准入推进）完成后再取当前时刻续排——用推进前的
        # 旧时刻会把刚过期的锚点再排一遍（多一次空唤醒）。
        try:
            now = self._pm._now()
        except Exception:
            now = time.monotonic()
        delay = self._next_unseal_wake_delay(now)
        if delay is not None:
            self._schedule_unseal_wake(delay)

    def _next_unseal_wake_delay(self, now: float) -> Optional[float]:
        """当前态距下一到期锚点的秒数（无中间态返回 None，链条终止）。

        锚点统一 +0.05s 裕量：定时器按墙钟计时、闸门按单调 ``_now`` 判定，
        裕量保证回调里查询时边界已过（避免「差半拍→空唤醒→再排 0.5s」抖动）。

        五字段读取全程持锁（item 32a254d19ead）：与既有解封态读点同一纪律
        （transient_unseal_gate / is_probe_observation / admit_unseal_dispatch，
        item 62a1c4e3e71f）——并发状态迁移（如 record_transient_error 触发分支
        锁内置位新冻结并清空 hold/probe/错峰字段）穿插进无锁读序列可取到新旧
        混合快照（最坏多一次无害唤醒，或误返 None 终止本轮唤醒链）。纯只读
        临界区：无嵌套锁与回调，不违反「持本锁不得调
        _wake_dispatch_after_break/_process_queue」的锁序纪律；唯一调用方
        _on_unseal_wake 在其清登记临界区外调用本方法，无重复加锁。
        """
        with self._unseal_lock:
            if self._transient_break_until > now:
                return self._transient_break_until - now + 0.05
            if self._transient_hold_until > now:
                return self._transient_hold_until - now + 0.05
            if self._transient_probe_until > now:
                return self._transient_probe_until - now + 0.05
            if self._transient_release_next_at > 0:
                if now >= self._transient_release_until:
                    return None
                return max(0.5, self._transient_release_next_at - now + 0.05)
            return None

    def _alert_transient_break(
        self,
        fingerprint: str,
        count: int,
        window: int,
        attempt_summary: list | None = None,
        truncated: int = 0,
    ) -> None:
        """触发全局瞬断熔断时发 major 告警（15 分钟节流去重）。

        与 _alert_instant_fail_storm 同构：AdminStore.latest_signal 按
        (spec, signal_type) 在窗口内查重，窗口内已有同信号则不发第二条。
        attempt_summary（窗口内失败 attempt 聚合清单，design D2）注入
        description 与 evidence——对指纹归一化免疫（指纹只剩 <model> 时清单
        仍列出真实 provider/run_id）。清单有界（N=20，超出追加 truncated）。
        """
        try:
            store = AdminStore(self._pm.project_root, self._pm.logger)
            if (
                store.latest_signal(
                    "global-transient",
                    "transient_break_storm",
                    TRANSIENT_BREAK_ALERT_THROTTLE_MINUTES,
                )
                is not None
            ):
                self._pm.logger.debug(
                    "agent_runner",
                    f"transient_break_storm 告警已 throttle "
                    f"({TRANSIENT_BREAK_ALERT_THROTTLE_MINUTES} 分钟内已有)",
                )
                return
            summary_json = json.dumps(attempt_summary or [], ensure_ascii=False)
            truncated_suffix = f"; truncated={truncated}" if truncated else ""
            # cooldown_seconds 取配置冷却时长而非剩余秒数（code-review item
            # eaefb1d01701）：原写法是 _transient_break_until 与当前时刻的差——
            # 语义为「剩余秒数」却挂在 cooldown 字段名下，且为锁外直读，与并发
            # 解封/重冻结交错时可为负值或反映他线程刚置位的新冻结。与
            # _auto_resolve_transient_storm 同口径读配置钳制。
            cooldown_seconds = int(
                self._positive_number(
                    self._pm._get_config(
                        "agents.transient_break_cooldown_seconds",
                        TRANSIENT_BREAK_COOLDOWN_SECONDS,
                    ),
                    TRANSIENT_BREAK_COOLDOWN_SECONDS,
                )
            )
            store.append(
                {
                    "kind": ESCALATION,
                    "signal_type": "transient_break_storm",
                    "spec": "global-transient",
                    "severity": "major",
                    "description": (
                        f"全局瞬断风暴：错误指纹 '{fingerprint}' 在 {int(window)}s 窗口内 "
                        f"出现 {count} 次 — 已冻结全部新 run 派发，冷却期内不再启动新 run"
                        f"；窗口内失败 attempt：{summary_json}"
                        + (f"（截断 {truncated} 条）" if truncated else "")
                    ),
                    "evidence": (
                        f"fingerprint={fingerprint}; count={count}; "
                        f"window_seconds={int(window)}; "
                        f"cooldown_seconds={cooldown_seconds}; "
                        f"failed_attempts={summary_json}{truncated_suffix}"
                    ),
                    "recommended_action": (
                        "检查网关/默认 provider 瞬时故障（model 拒绝 / 5xx / 断连）；"
                        "熔断自动冷却到期后恢复派发，无需人工干预"
                    ),
                }
            )
        except Exception as e:
            self._pm.logger.error(
                "agent_runner",
                f"transient_break_storm 告警写入失败: {e}",
            )

    def _auto_resolve_transient_storm(
        self, attempt_summary: list | None = None, truncated: int = 0
    ) -> None:
        """熔断自然过期 → 自动核销 transient_break_storm 告警（design D3）。

        定位「窗口内最新**未处理**」告警（Requirement 4）：latest_signal 不做
        handled 过滤（core/admin_store.py:432-436），窗口内更新的已处理条目
        （人工/Dashboard 标记或上一轮熔断已自动核销）会抢先命中——候选已
        handled 时向前继续找窗口内更早的未处理者（spec 场景「最新同类告警已
        处理时核销仍生效」）；无未处理候选（含窗口内全部已处理）→ 零操作、
        零写回。

        核销经既有 AdminStore.auto_resolve 通道（core/admin_store.py:345-378）：
        handled=True + handled_by="auto-resolve" + resolve_note（核销原因=熔断
        自然过期 + 聚合清单摘要）留审计。不引入新告警 kind；MUST NOT 复用
        alert_lifecycle.find_resolvable（其判定输入为 spec 状态表，
        global-transient 不在 STATE.md 状态表中 → 该路径永不命中）。

        锚点口径（design D3）：latest_signal 窗口锚点取 created（escalation
        记录不带 last_seen，core/admin_store.py:443-455）；窗口下限 = 冻结时长
        （agents.transient_break_cooldown_seconds，与 record_transient_error
        记账处同一 ``_get_config`` 取用）换算分钟数 + 时钟域偏差裕量——冻结期
        以 ``time.monotonic`` 计、告警 created 为墙钟 ISO（_utcnow_iso），二者
        非同源，用严格等长窗口会因偏差漏配；MUST NOT 照抄既有 15 分钟节流
        口径（该锚点仅用于「近 15 分钟内是否已发同类告警」的查重，语义不同）。
        缺省不小于 60 分钟。

        异常静默（try/except 沿用告警写入风格）：MUST NOT 阻断
        is_global_transient_break 的闸门/fail-open 语义（该方法被 dispatch
        闸门查询路径调用，core/pm_engine/dispatch/queue.py:172）。
        """
        try:
            store = AdminStore(self._pm.project_root, self._pm.logger)
            # 数值容错（与同键既有消费点 record_transient_error/_finish_probe 的
            # _positive_number 钳制口径统一）：裸 int(... or 0) 遇非数值配置抛
            # ValueError，被外层 except 吞掉后告警自动核销整体静默失效。
            cooldown = int(
                self._positive_number(
                    self._pm._get_config(
                        "agents.transient_break_cooldown_seconds",
                        TRANSIENT_BREAK_COOLDOWN_SECONDS,
                    ),
                    TRANSIENT_BREAK_COOLDOWN_SECONDS,
                )
            )
            # 冻结时长分钟数 + 偏差裕量（时钟域偏差，见 docstring）；缺省不小于 60 分钟
            anchor_minutes = max(60, cooldown // 60 + 2)
            candidate = store.latest_signal(
                "global-transient", "transient_break_storm", anchor_minutes
            )
            if candidate is None:
                return  # 窗口内无对应告警：零操作、零写回
            if candidate.get("handled"):
                # truthy 口径与 _latest_unhandled_storm 对齐（item 1effd0b7bcda）：
                # 最新候选已处理——向前找窗口内更早的未处理者（Requirement 4
                # 场景）；找不到（含窗口内全部已处理）→ 零操作、零写回。
                candidate = self._latest_unhandled_storm(store, anchor_minutes)
                if candidate is None:
                    return
            note = (
                "熔断自然过期自动核销（dispatch resumed）："
                f"failed_attempts={json.dumps(attempt_summary or [], ensure_ascii=False)}"
                + (f"; truncated={truncated}" if truncated else "")
            )
            store.auto_resolve(
                [
                    {
                        "id": candidate.get("id"),
                        "spec": "global-transient",
                        "resolve_note": note,
                    }
                ]
            )
            self._pm.logger.info(
                "agent_runner",
                f"transient_break_storm 告警自动核销（熔断自然过期）: "
                f"id={candidate.get('id')}",
            )
        except Exception as e:
            self._pm.logger.error(
                "agent_runner",
                f"transient_break_storm 自动核销失败（不阻断过期解除）: {e}",
            )

    @staticmethod
    def _latest_unhandled_storm(store, anchor_minutes: int) -> Optional[dict]:
        """返回窗口内最新一条**未处理** transient_break_storm 告警（Requirement 4）。

        latest_signal 不做 handled 过滤，窗口内更新的已处理条目会抢先命中；
        本查询跳过已处理候选，直接选「窗口内最新未处理」者。read_all 按
        created 倒序返回，首个命中即最新。窗口边界与 latest_signal 同口径
        （created 锚点 + 分钟窗口）。无命中返回 None（零操作）。MUST NOT
        改写已处理条目。
        """
        if not anchor_minutes or anchor_minutes <= 0:
            return None
        cutoff = time.time() - anchor_minutes * 60
        for rec in store.read_all():
            if rec.get("kind") != ESCALATION:
                continue
            if rec.get("signal_type") != "transient_break_storm":
                continue
            if rec.get("spec") != "global-transient":
                continue
            if rec.get("handled"):
                continue
            # SPEC-B 批②：解析收拢 parse_ts（唯一入口，失败返回 None 不抛）
            created = parse_ts(rec.get("created") or "")
            if created is None or created.timestamp() < cutoff:
                continue
            return rec
        return None

    # ── 信号死法冷却（evo-sigterm-source-tracking-cooldown）────────────────
    # spec 维度的信号死法（143/-9）连续计数 → 达阈值触发该 spec 冷却。与秒挂
    # 冷却（runner._record_instant_fail）并存：同一事件双记仅累加（信号死法若
    # 同时是秒挂，两条通道各自计数），冷却截止各自独立——dispatch 侧 OR 判定
    # 使两条通道对同一事件互不覆盖冷却截止（取更晚者生效）。

    def _live_state_spec_names(self) -> set | None:
        """现存 STATE spec 名集合（信号死法条目回收巡检用）。

        fail-open：state_machine 缺失（脚本/stub 场景）或读取异常返回 None，
        调用方据此跳过回收、不影响记账主路径。本助手含 STATE.md 文件 IO，
        MUST 在 ``_signal_kill_lock`` 临界区外调用（与「告警 AdminStore 文件
        IO 留锁外」同一纪律）。
        """
        sm = getattr(self._pm, "state_machine", None)
        if sm is None:
            return None
        try:
            return set(sm.read_all().keys())
        except Exception as e:
            self._pm.logger.warning(
                "agent_runner",
                f"信号死法条目回收巡检读取 STATE 失败（跳过本轮回收）: {e}",
            )
            return None

    def record_signal_kill(self, spec_name: str, now: float | None = None) -> bool:
        """记录一次信号死法（143/-9），同 spec 连续计数 → 达阈值触发该 spec 冷却。

        只作用于该 spec 的重派（dispatch 跳过派发、不耗预算、不起进程），
        MUST NOT 写 record_transient_error / _transient_break_until 全局瞬断
        熔断（不得冻结全项目新派发）。触发时写 major 告警（15 分钟节流）。

        Returns:
            True 表示本次记录后该 spec 处于冷却期（本次触发或已在冷却）；
            False 表示未触发（未达阈值）。
        """
        if not spec_name:
            return False
        now = self._pm._now() if now is None else now
        # 有界化（code-review item a8b9a1eaca48）：_signal_kill 条目此前仅三条
        # 清理路径——reset_signal_kill（成功收尾）、is_signal_kill_cooldown 到期
        # 推进 pop（该 spec 被派发闸门查询）、record_signal_kill 的过期重置（该
        # spec 再次信号死法）——spec 被归档或从 STATE 删除后三条路径均不再触发，
        # 条目（count + cooldown_until）驻留到 daemon 重启。照 _transient_break_
        # events（item a6e9a4b5a328）/ _transient_unseal_counts（item 67f98b3ae41d）
        # 在既有记账临界区顺手回收的先例，本 rare 路径（仅信号死法收尾进入）
        # 顺手按现存 spec 集合裁剪：不在活跃冷却（cooldown_until <= now，含从未
        # 触发冷却的 0.0）且 spec 已不在 STATE 的条目直接 pop——spec 既已离开
        # 派发面，携带的连续计数与冷却态再无消费方；同名 spec 重建时经本方法
        # setdefault 从零起算即全新语义。活跃冷却中（cooldown_until > now）的
        # 条目不回收：冷却截止仍可能被恢复排程/观测读侧消费，保守不越界。
        # 现存集合快照锁外读取（state_machine.read_all 是 STATE.md 文件 IO），
        # 临界区内只做纯内存字典裁剪；快照不可得（None）跳过本轮回收。
        # 空表守卫（code-review item d1a910340471）：_signal_kill 无任何待巡检
        # 条目时直接以 None 跳过回收段，不在常态路径支付 STATE.md 整读与解析；
        # fail-open 语义不变。
        live_specs = (
            self._live_state_spec_names() if self._signal_kill else None
        )
        # 记账加锁（code-review item e31564a633e9）：setdefault + count 读改写 +
        # cooldown_until 置位收进 _signal_kill_lock，防同 spec 并发收尾交错丢自增；
        # 临界区内只记账与读配置、打日志，告警（AdminStore 文件 IO）留锁外。
        with self._signal_kill_lock:
            if live_specs is not None:
                for stale_spec, stale_st in list(self._signal_kill.items()):
                    if (stale_spec != spec_name
                            and stale_spec not in live_specs
                            and stale_st.get("cooldown_until", 0.0) <= now):
                        self._signal_kill.pop(stale_spec, None)
            st = self._signal_kill.setdefault(
                spec_name, {"count": 0, "cooldown_until": 0.0})
            # 冷却已到期（cooldown_until 已置位但 <= now）：与查询侧
            # is_signal_kill_cooldown 到期恢复（pop 条目 = 计数清零）语义对齐，
            # 先重置陈旧计数与冷却截止再记本次（code-review item 13e8a7c0ec5e）
            # ——到期后无人经查询侧 pop 时，沿用已达阈值的陈旧 count 会使首个
            # 新信号死法即满足阈值立即重进冷却。cooldown_until == 0（从未触发
            # 过冷却的未达阈值连续计数）不清零，保留连续计数语义。
            if 0.0 < st.get("cooldown_until", 0.0) <= now:
                st["count"] = 0
                st["cooldown_until"] = 0.0
            st["count"] = int(st.get("count", 0)) + 1
            if st.get("cooldown_until", 0.0) > now:
                # 已在冷却期内：仅累加计数，不重复触发/告警（冷却到期由查询侧恢复）。
                return True
            after = self._signal_kill_cooldown_after()
            if st["count"] < after:
                self._pm.logger.warning(
                    "agent_runner",
                    f"'{spec_name}' 信号死法 {st['count']}/{after} "
                    f"（evo-sigterm-source-tracking-cooldown 计数）",
                )
                return False
            # 达阈值：进入该 spec 冷却
            cooldown_seconds = self._signal_kill_cooldown_seconds()
            st["cooldown_until"] = now + cooldown_seconds
            self._pm.logger.error(
                "agent_runner",
                f"'{spec_name}' 连续 {st['count']} 次信号死法（阈值 {after}）— "
                f"进入 {cooldown_seconds}s 冷却，期间该 spec 重派被跳过；"
                f"冷却到期自动恢复（evo-sigterm-source-tracking-cooldown）",
            )
            count = st["count"]
        self._alert_signal_kill_storm(spec_name, count, cooldown_seconds)
        return True

    def is_signal_kill_cooldown(self, spec_name: str,
                                now: float | None = None) -> bool:
        """该 spec 是否处于信号死法冷却期（dispatch 派发前闸门调用）。

        冷却到期自动恢复并清零计数（与 is_instant_fail_cooldown 同构）；恢复时
        写一条 major 告警（15 分钟节流，signal_type=signal_kill_recovered）。
        无条目 / 未进入冷却返回 False。
        """
        if not spec_name:
            return False
        # 快路径读取同持记账锁（code-review item 4e12b266a7f3）：表项读取与
        # now < until 判定与 record_signal_kill / reset_signal_kill 的写侧
        # 临界区互斥——无锁读可与锁内写 cooldown_until / pop 交错，对刚置位
        # 的冷却漏拦一次派发查询，或对刚被 pop 的条目多返一次 True。临界区内
        # 只查表读字段，与 signal_kill_cooldown_until / signal_kill_counts
        # 的读侧纪律（code-review item 63ff3c6e0d87）对齐；调用点（dispatch
        # 闸门 / admin 巡检）在记账临界区外，无同线程重入。
        with self._signal_kill_lock:
            st = self._signal_kill.get(spec_name)
            if not st:
                return False
            until = st.get("cooldown_until") or 0.0
            if until <= 0:
                return False
            now = self._pm._now() if now is None else now
            if now < until:
                return True
        # 冷却到期自动恢复（code-review item 42a62f2fc5e4）：到期推进与
        # record_signal_kill 的记账同持 _signal_kill_lock——锁内二读
        # cooldown_until 确认仍过期才 pop。快路径临界区读到「已到期」后、
        # 本临界区加锁前，
        # 并发收尾的 run-worker 可能以信号死法达阈值在锁内写入新
        # cooldown_until，不二读直接 pop 会把刚建立的冷却整条抹掉（该 spec
        # 立即可重派）。临界区内只查表/弹条目，恢复告警的 AdminStore 文件 IO
        # 照既有纪律（record_signal_kill → _alert_signal_kill_storm）留锁外。
        with self._signal_kill_lock:
            st = self._signal_kill.get(spec_name)
            if st is None:
                return False
            until = st.get("cooldown_until") or 0.0
            if until <= 0:
                return False
            if now < until:
                # 二读发现冷却仍在（含被并发 record_signal_kill 重建）：不 pop。
                return True
            self._signal_kill.pop(spec_name, None)
        # 冷却到期自动恢复：清零计数，写恢复告警（节流抑制重复）。
        self._pm.logger.warning(
            "agent_runner",
            f"'{spec_name}' 信号死法冷却到期 — 自动恢复派发，计数清零"
            f"（evo-sigterm-source-tracking-cooldown）",
        )
        self._alert_signal_kill_recovered(spec_name)
        return False

    def signal_kill_cooldown_until(self, spec_name: str) -> float:
        """该 spec 信号死法冷却到期单调秒（未冷却/无条目返回 0；派发恢复排程用）。"""
        # 读侧同纪律（code-review item 63ff3c6e0d87）：与 record_signal_kill /
        # is_signal_kill_cooldown / reset_signal_kill 的记账临界区互斥；调用点
        # （backoff 恢复排程 / engine 委托）在记账临界区外，无同线程重入。
        with self._signal_kill_lock:
            st = self._signal_kill.get(spec_name)
            if not st:
                return 0.0
            try:
                until = float(st.get("cooldown_until") or 0.0)
            except (TypeError, ValueError):
                return 0.0
        if until <= self._pm._now():
            # 到期未回收（条目 pop 由查询闸门 is_signal_kill_cooldown 的到期
            # 推进负责，本读路径不清零不 pop）：与 switch_cooldown_until 同款
            # 口径（code-review item cf76b67ccb9a）——不回写状态键，保留原时间
            # 戳供诊断；仅对本查询返回 0.0，使按差值钳制的恢复排程消费侧
            # （backoff._cooldown_remaining）不拿到过期时间戳。
            return 0.0
        return until

    def signal_kill_counts(self, spec_name: str) -> int:
        """当前连续信号死法次数（测试/观测辅助）。"""
        # 读侧同纪律（code-review item 63ff3c6e0d87）：同 signal_kill_cooldown_until，
        # 与记账临界区互斥；测试/观测调用点在临界区外，无同线程重入。
        with self._signal_kill_lock:
            st = self._signal_kill.get(spec_name)
            return int(st.get("count", 0)) if st else 0

    def reset_signal_kill(self, spec_name: str) -> None:
        """成功 / 冷却到期：清除该 spec 的信号死法连续计数与冷却态。"""
        # pop 加锁（code-review item 9ac979221141）：与 record_signal_kill /
        # is_signal_kill_cooldown 的记账锁纪律对齐——无锁 pop 可把并发收尾
        # run 刚 setdefault 建立的计数（甚至刚写入的 cooldown_until）整条
        # 抹掉，冷却被提前解除、连续计数从头再算。
        with self._signal_kill_lock:
            self._signal_kill.pop(spec_name, None)

    def _positive_int_config(self, key, default) -> int:
        """读取整型配置并按「0 归缺省 + max(1) 下限」口径钳制（信号冷却键共用）。

        与 _positive_number / _nonneg_number 的参数化先例同思路（code-review
        item 9cd4f1ca9539）：bool 排除、字符串 "0" 归一、or 兜缺省、int 转换、
        max(1) 钳制五段此前在信号冷却两键各手写一份，收口到此处单边维护。
        """
        raw = self._pm._get_config(key, default)
        # bool 排除（code-review item ea68d5727ca3）：yaml 误写布尔 true 时
        # int(True)=1 会被当合法配置收成 1，bool 按畸形回缺省，其余兜底不变。
        if type(raw) is bool:
            return default
        # 字符串 "0" 归一（code-review item 0a1086a801e0）：yaml 引号写法 "0"
        # 为真值、绕过下方 or 兜缺省，int("0")=0 后被 max(1) 钳成 1——与数值
        # 0 的「兜缺省」语义分叉。显式 0 一律归缺省，两写法同口径；其余兜底
        # （负数钳 1/非法串兜缺省）不变。
        if raw == 0 or raw == "0":
            raw = 0
        # inf/NaN 前置排除（code-review item 9be89a3bb96d）与超大 int 排除
        # （item 413cec9ddf39）统一走 _finite_float（code-review item ef88fcaa2f3f：
        # 原四处手写收口单边维护）。bool/非有限值/超出 float 有限范围一律回缺省，
        # MUST NOT 落下方 int() 转换（int(超大 int) 合法，会把天文数字当合法配置
        # 收下）；有限值仍走原 int() 转换（如 "600.5" 串的 ValueError 兜缺省口径
        # 不变，字符串 "0" 归一与 0 值兜缺省语义不变）。
        if _finite_float(raw) is None:
            return default
        try:
            v = int(raw or default)
        except (TypeError, ValueError):
            v = default
        return max(1, v)

    def _signal_kill_cooldown_after(self) -> int:
        """信号冷却阈值（agents.signal_kill_cooldown_after，缺省 3）。"""
        return self._positive_int_config(
            "agents.signal_kill_cooldown_after", SIGNAL_KILL_COOLDOWN_AFTER)

    def _signal_kill_cooldown_seconds(self) -> int:
        """信号冷却时长（agents.signal_kill_cooldown_seconds，缺省 600）。"""
        return self._positive_int_config(
            "agents.signal_kill_cooldown_seconds", SIGNAL_KILL_COOLDOWN_SECONDS)

    def _alert_signal_kill_storm(self, spec_name: str, count: int,
                                 cooldown_seconds: int) -> None:
        """信号死法冷却触发时发 major 告警（signal_type=signal_kill_storm）。

        重复冷却由既有 15 分钟 throttle 抑制：AdminStore.latest_signal 按
        (spec, signal_type) 在窗口内查重，窗口内已有同信号则不发第二条。
        """
        try:
            store = AdminStore(self._pm.project_root, self._pm.logger)
            if store.latest_signal(spec_name, "signal_kill_storm",
                                   SIGNAL_KILL_ALERT_THROTTLE_MINUTES) is not None:
                self._pm.logger.debug(
                    "agent_runner",
                    f"signal_kill_storm 告警已 throttle "
                    f"({SIGNAL_KILL_ALERT_THROTTLE_MINUTES} 分钟内已有): '{spec_name}'",
                )
                return
            store.append({
                "kind": ESCALATION,
                "signal_type": "signal_kill_storm",
                "spec": spec_name,
                "severity": "major",
                "description": (
                    f"spec '{spec_name}' 连续 {count} 次信号死法（Exit 143/-9，"
                    f"来源待考）— 已进入 {cooldown_seconds}s 冷却，期间该 spec "
                    f"重派被跳过；冷却到期自动恢复"
                ),
                "evidence": (
                    f"spec={spec_name}; signal_kill_count={count}; "
                    f"cooldown_seconds={cooldown_seconds}"
                ),
                "recommended_action": (
                    "检查子进程被信号杀死的外部原因（资源回收/外部 kill/CLI 自身）；"
                    "冷却自动到期后恢复，无需人工干预；若反复触发请核对 daemon 关停"
                    "时序与 supervision 强杀路径是否被误归为外部信号"
                ),
            })
        except Exception as e:
            self._pm.logger.error(
                "agent_runner",
                f"signal_kill_storm 告警写入失败 '{spec_name}': {e}",
            )

    def _alert_signal_kill_recovered(self, spec_name: str) -> None:
        """信号死法冷却到期恢复时发 major 告警（signal_type=signal_kill_recovered）。

        与 _alert_signal_kill_storm 同构：15 分钟节流去重。
        """
        try:
            store = AdminStore(self._pm.project_root, self._pm.logger)
            if store.latest_signal(spec_name, "signal_kill_recovered",
                                   SIGNAL_KILL_ALERT_THROTTLE_MINUTES) is not None:
                self._pm.logger.debug(
                    "agent_runner",
                    f"signal_kill_recovered 告警已 throttle "
                    f"({SIGNAL_KILL_ALERT_THROTTLE_MINUTES} 分钟内已有): '{spec_name}'",
                )
                return
            store.append({
                "kind": ESCALATION,
                "signal_type": "signal_kill_recovered",
                "spec": spec_name,
                "severity": "major",
                "description": (
                    f"spec '{spec_name}' 信号死法冷却到期，重派已恢复"
                ),
                "evidence": f"spec={spec_name}",
                "recommended_action": (
                    "无需人工干预；若信号死法再次连发将重新冷却"
                ),
            })
        except Exception as e:
            self._pm.logger.error(
                "agent_runner",
                f"signal_kill_recovered 告警写入失败 '{spec_name}': {e}",
            )

    def _circuit_open_error(self, provider_name: str, now: float | None = None) -> str:
        """构造熔断拦截错误信息（design D5 / spec 故障可见性）。

        含 provider 名、HTTP code、次数与冷却剩余/到期信息，经 error → STATE.md /
        admin_monitor / dashboard 链路可见，便于区分「provider 故障」与「spec 自身问题」。
        """
        now = self._pm._now() if now is None else now
        # 读侧同纪律（code-review item 63ff3c6e0d87）：code/count/cooldown_until
        # 三连读收进与写路径同一把锁取同代快照；本方法仅构造拦截文案（展示用），
        # 调用点（runner 派发拦截）在记账临界区外，无同线程重入。
        with self._provider_circuit_lock:
            st = self.provider_circuits.get(provider_name) or {}
            code = st.get("code") or "?"
            count = st.get("count") or 0
            cooldown_until = st.get("cooldown_until") or 0.0
        remaining = max(0, int(cooldown_until - now))
        if remaining > 0:
            cooldown_info = f"cooldown {remaining}s remaining"
        else:
            cooldown_info = "cooldown expired (probing)"
        return (
            f"{PROVIDER_CIRCUIT_ERROR_MARKER}: {provider_name} "
            f"(HTTP {code} x {count}) — {cooldown_info}"
        )

    @staticmethod
    def _positive_number(value, default) -> float:
        """把配置值容错归一为正数（失败/非正 → default）。

        与 _signal_kill_cooldown_seconds 同口径（code-review item 12595e41e08f）：
        provider_circuit 的 window/threshold/cooldown 此前直接消费原始配置值，
        非数值（字符串）会让滑窗过滤在失败路径抛 TypeError，0/负数则让熔断瞬间
        失效。此处统一钳制——不可解析或 <= 0 时回落常量缺省，保证熔断语义始终成立。
        """
        # bool/OverflowError/NaN/inf 防御统一走 _finite_float（code-review item
        # ef88fcaa2f3f：原四处手写收口单边维护，item 76e7fc3007a0 / 413cec9ddf39
        # 的历史口径由该助手承接）；本助手只保留「非正数归缺省」语义。
        v = _finite_float(value)
        if v is None or v <= 0:
            return float(default)
        return v

    def _record_provider_4xx(self, provider_name: str, code: int, now: float | None = None) -> None:
        """记录一次 provider 网关 4xx，按滚动窗口计数，达阈值置 open。

        5xx / 网络错误不调用本方法（design D4）。窗口外的旧事件先滑出。
        """
        if not provider_name:
            return
        now = self._pm._now() if now is None else now
        # 数值容错（code-review item 12595e41e08f）：window/threshold/cooldown 直接
        # 取配置并参与 `now - t <= window` / `>= threshold` / `now + cooldown`——若
        # 用户写入非数值（字符串）会在此抛 TypeError 打挂 provider 失败路径；0/负数
        # 冷却则让熔断瞬间失效。与本文件 signal-kill 助手同口径：
        # try/except (TypeError, ValueError) + 下限钳制。
        window = self._positive_number(
            self._pm._get_config(
                "agents.provider_circuit_window_seconds", PROVIDER_CIRCUIT_WINDOW_SECONDS
            ),
            PROVIDER_CIRCUIT_WINDOW_SECONDS,
        )
        threshold = self._positive_number(
            self._pm._get_config(
                "agents.provider_circuit_threshold", PROVIDER_CIRCUIT_THRESHOLD
            ),
            PROVIDER_CIRCUIT_THRESHOLD,
        )
        cooldown = self._positive_number(
            self._pm._get_config(
                "agents.provider_circuit_cooldown_seconds", PROVIDER_CIRCUIT_COOLDOWN_SECONDS
            ),
            PROVIDER_CIRCUIT_COOLDOWN_SECONDS,
        )

        # 记账本体加锁（code-review item 8f5a6e6e02bf）：并发 run-worker 同时记账
        # 同一 provider 时，锁外「读-过滤-整体回写」会以本线程的过滤版本覆盖并发
        # 线程刚 append 的事件（4xx 少记、达阈值的熔断被推迟）。与
        # _append_transient_event 的 _unseal_lock 临界区同款（item 0e23519cd2d1）；
        # 状态 dict 的惰性创建一并收进临界区（并发首建会互相覆盖丢事件）。
        with self._provider_circuit_lock:
            st = self._circuit_state(provider_name)
            # 滑出滚动窗口外的旧事件
            st["events"] = [t for t in st["events"] if now - t <= window]
            st["events"].append(now)
            st["count"] = len(st["events"])
            st["code"] = code

            if st["count"] >= threshold:
                # 进入熔断（或重新进入冷却）。半开探针仍 4xx → 重新冷却。
                st["cooldown_until"] = now + cooldown
                self._pm.logger.error(
                    "agent_runner",
                    f"Provider circuit OPEN for '{provider_name}' "
                    f"(HTTP {code} x{st['count']} within {int(window)}s), "
                    f"cooldown {int(cooldown)}s — suppress dispatch until probe recovers",
                )

    def _record_provider_probe(
        self, provider_name: str, success: bool, now: float | None = None
    ) -> None:
        """半开探针结果：成功闭合（closed）、失败重新冷却（design D4/D5）。

        成功：清空计数、回到 closed。失败：重新进入冷却期（沿用上次 code），不进计数
        （避免探针失败被反复计数导致无限冷却；R2 防护：解析不出 code 的失败也不计数）。
        """
        if not provider_name:
            return
        now = self._pm._now() if now is None else now
        # 数值钳制（code-review item 7729e93d1efe，与 _record_provider_4xx 同口径）：
        # 非数值配置会让 now + cooldown 抛 TypeError，0/负数静默禁用重冷却。
        cooldown = self._positive_number(
            self._pm._get_config(
                "agents.provider_circuit_cooldown_seconds", PROVIDER_CIRCUIT_COOLDOWN_SECONDS
            ),
            PROVIDER_CIRCUIT_COOLDOWN_SECONDS,
        )
        # 状态回写加锁（code-review item 8f5a6e6e02bf）：与 _record_provider_4xx 的
        # 记账临界区互斥，防探针闭合清空 events 与并发 4xx append 交错互相覆盖。
        # st 存在性检查同收进临界区（code-review item a8410c7a7b01）：读侧同纪律
        # （item 63ff3c6e0d87），取用与回写取同代快照（与 _record_provider_4xx 的
        # _circuit_state 同口径），消除锁外存在性检查与加锁回写之间的间隙；临界区
        # 内仅 dict 读改写与日志，无网络等慢操作。
        with self._provider_circuit_lock:
            st = self.provider_circuits.get(provider_name)
            if st is None:
                return
            if success:
                self._pm.logger.info(
                    "agent_runner",
                    f"Provider circuit CLOSED for '{provider_name}' — probe recovered",
                )
                # 回到 closed：清空窗口计数与冷却，但保留 code 信息供诊断
                st["events"] = []
                st["count"] = 0
                st["cooldown_until"] = 0.0
            else:
                st["cooldown_until"] = now + cooldown
                self._pm.logger.warning(
                    "agent_runner",
                    f"Provider circuit re-cooled for '{provider_name}' — probe still failing, "
                    f"cooldown {int(cooldown)}s",
                )
