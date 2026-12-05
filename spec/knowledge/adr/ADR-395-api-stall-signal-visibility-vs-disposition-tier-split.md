# ADR-395：API 停滞信号双档分离——可见性留痕档不携带处置意图

date: 2026-12-05
status: accepted

## Context

run 期 API 停滞的 admin 信号面在收尾累计档（run_stall_budget_warning：单 run 累计停滞 >300s 或占墙钟 >50%、success 不豁免）与单轮升级档（api_round_stall_escalated：单轮 >300s、success 豁免）之间极易混淆：两档都报「停滞」且阈值同值（300s 线），消费方若把可见性档当处置信号接自动化动作（重试/重派），会对 success 正常完成的 run 发起重派，直接违背 success 终态语义；反之若把升级档当纯留痕，code-review 车道停滞致败场景将失去受控重派兜底。升级档在收尾后终态盘点面携带 stall_redispatch 受控重派语义（生命周期上限 1 次），属事后处置，与 ADR-252「期内只读不干预」分属不同时相、不冲突，但「期内只读 vs 收尾受控重派」与「留痕 vs 处置」两层边界此前未成文。

## Decision

停滞 admin 信号按消费语义分双档且档位互斥：升级档（api_round_stall_escalated）独占 stall_redispatch 受控重派等处置语义；收尾累计档（run_stall_budget_warning）定位纯可见性留痕——不携带重试/重派意图、warning 级不进人工待处理队列、不经摄取循环唤起。两档在 SIGNAL_RECOMMENDATION 处置指引中显式互相划界。后续任何停滞类新信号档在登记时必须声明档位归属：要携带处置动作，须满足升级档的事故面判据（非 success 终态）或携带新的可区分证据 supersede ADR-252；纯可见性档不得被自动化消费方接处置动作。

## Consequences

success 正常完成的 run 永不因收尾累计档被自动化重派，但停滞轮清单与终态时长来源的判读归人工（观察、换 provider 或上游网关分流由人决定）；两档阈值数值相同（300s）而语义不同（单轮即时事故面 vs run 累计收尾浪费面），阅读告警必须按 signal_type 而非数值归档；处置指引文案承担划界职责，登记表文案改动须保持双档互斥表述。
