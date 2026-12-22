[立项需求原文 2026-12-14]
现在只有windows一个工位：新增windows ssh工位、linux ssh工位和android工位，ssh用于无UI交互，纯命令操作的集成测试。windows的ssh工位应当可以从与当前图形界面共用镜像。另外两个工位需要烘焙对应的镜像，烘焙时注意选择slim的基础镜像。另外，对于ssh使用vnc来显示就不合适了，你探索合适的终端显示控件。

[澄清裁决摘要 2026-12-14（Fenix Harness 侧）]
- 立项拆分（用户确认）：工位本体三 SPEC 立在 fenixd-playgroup 仓（add-workstation-flavors / add-android-workstation / add-ssh-terminal-console）；dashboard 与集成验证车道的接入由本 SPEC 承接——用户裁决「同时改 Fenix Harness dashboard」。
- SSH 终端实况（用户确认）：只读执行镜像；渲染控件选型 xterm.js（MIT）；playgroup 侧提供与既有 viewer 嵌入契约兼容的终端页，dashboard 以形态感知方式呈现。
- Android（用户确认）：redroid + adb 命令通道 + VNC 画面（沿用 noVNC 嵌入契约）。
- 执行模式：full（用户确认）。执行时机：立即执行（用户确认）。
