立项

（上一轮助手的提议原文，用户以「立项」批准）
建议补一道机械保障（SPEC-D，很小）：
1. `fenix_spec.py new` 脚手架默认写 `locale: <项目 locale>`。项目是中文、SPEC 也是中文的常见情形完全不依赖 agent；只有用其他语言起草时才需要改这一行。
2. 晋升 lint 对缺失 `title_en` / `locale` 记告警（不拦截，保持零迁移），让漏字段至少在日志里可见。
3. SPEC-B 的回填脚本改为按当前项目根解析（现在按脚本所在仓库解析，对其它项目无效），顺带扫一遍其它注册项目（playgroup、dsh-plugins 等）的活跃 SPEC 补 `title_en`。
