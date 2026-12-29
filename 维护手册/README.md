# Everstay 维护手册 · 总索引

> **项目地图**（`../项目地图.md`）回答「功能在哪个文件」；**维护手册**（本目录）回答「这块代码具体怎么运作、函数各自管什么、改它要注意什么」。
> **使用指南**（`../使用指南.md`）给普通使用者看，按任务讲安装、初始化、日常功能、QQ、语音与故障排查；**操作指南**（`../操作指南.md`）回答开发者/AI 的「怎么装、怎么跑、怎么做常见修改、怎么排查」。
> 本目录按机制分册，面向 **接手维护的 AI 与开发者**；01–16 覆盖聊天主链路与运行机制，17 收口辅助组件/旧入口/工具脚本，18 是折腾向改造指引（换 QQ 源 / 换语音源），19 是软件内置使用指南助手。基准：2026-12-29 开源版工作树；与稳定版 v2 的旧手册同源但**全部以本仓库实际代码重新核对**，不复用 v2 的失效细节（如配角引擎、向外探索、旧管理台 18977 等在本仓库已不存在/已变）。

---

## 怎么读

1. 先看 `../项目地图.md` §2「按问题快速定位」找到功能落在哪个模块。
2. 再打开对应分册读「机制 + 函数表 + 改动注意」。
3. 动手前遵守 `../操作指南.md` §9《改代码守则》；改完跑 `tests/run_all.py`。
4. 函数定位一律写 **文件名 + 函数/类名**，不写死行号（行号会随改动漂移，用编辑器搜索符号名即可）。文中出现的阈值/默认值均为 2026-12-29 代码快照，若与代码不一致以代码为准并回来修文档。

---

## 分册目录

| # | 手册 | 覆盖机制 / 代码 | 什么时候看 |
|---|---|---|---|
| 01 | [一轮对话链路](01-一轮对话链路.md) | `brain.py` 的 `main()` / `handle_batch()` / `resolve_brain_reply()`：启动、主循环、一条消息从入站到回复落盘的全流程 | 改 prompt 注入顺序、回复不对、排查一轮对话 |
| 02 | [规则、提示词与输出审核](02-规则提示词与输出审核.md) | `api_brain/rules/*`、`xlib/prompt_library.py`、`build_persona_systems()`、`reply_parse.py`、`audit_reply()`、`xlib/outbound.py`、`xlib/text_split.py` | 改人设规则/提示词块、世界形态文案、JSON 协议、审核与出口清洗 |
| 03 | [记忆系统 MemoryKeeper](03-记忆系统MemoryKeeper.md) | `memory_keeper.py`（feed、buffer、`_do_summarize`、`_midmem_tick`、后台 worker、生活刷新、默契/里程碑/约定/他说的） | 改记忆沉淀节律、缓冲、长期事实文件、后台 tick |
| 04 | [记忆网络 v4 与自动入网](04-记忆网络v4与自动入网.md) | `memory_network.py`、`memory_hybrid.py`、`xlib/event_pool.py`、`xlib/event_extract.py`、`xlib/net_schema.py`、`memory_ingest.py`、`memory_auto_ingest.py`、`memory_trace.py` | 改召回打分/门槛/混合召回、原始事件→记忆网络入网、溯源 |
| 05 | [记忆维护与默契手记](05-记忆维护与默契手记.md) | `memory_lifecycle.py`、`memory_weekly.py`、`memory_llm_maintain.py`、`memory_consolidate.py`、`memory_dedup.py`、`memory_guard.py`、`memory_habits*.py`、`memory_handnote.py`、`memory_maint_records.py` 等 | 改归档/压缩/模型维护/默契固化/手记/守卫 |
| 06 | [状态帧、情绪与时效层](06-状态帧情绪与时效层.md) | `state_frame.py`、`mood_state.py`、`timeliness.py`、`xlib/his_facts.py`、`impression_card.py`、`board.py` | 改状态帧注入、情绪状态机、时效台账、印象卡、他此刻事实 |
| 07 | [环境注记、链条事件与时间线](07-环境注记链条事件与时间线.md) | `xlib/env_notes.py`、`xlib/chain_events.py`、`time_anchors.json` 替换（`brain.time_values/subst_time_placeholders`）、`xlib/timefmt.py`、`xlib/clock.py`、`xlib/common.py` 的时间锚定 | 改天气/日历/纪念日、年龄年级占位符、链式事件与日期固化 |
| 08 | [主动消息](08-主动消息.md) | `proactive.py` + `brain.maybe_proactive()` / `_proactive_send()` / `_send_via_note()` | 主动消息不发/太频/重复/久别开场/续话 |
| 09 | [初始化向导](09-初始化向导.md) | `setup.py`、`setup_gui.pyw`、`setup.html`、`初始化.bat`、`reset_data.py` | 改问答式引导、预览/定点改写对照、落盘字段、默认模板 |
| 10 | [开发者管理平台](10-开发者管理平台.md) | `memory_viz_server.py`、`admin_config_api.py`、`static/mem_viz.html` | 改管理台页面、配置保存接口、记忆精修/维护/agent 接口、对话实测 |
| 11 | [窗口主程序与前端加载链](11-窗口主程序与前端加载链.md) | `companion-ui/sim_chat_web.pyw`（`SimChatWebApp` / `Api`）、`ui/bridge.js`、`ui/app.js`、`motion.js`、`ui/index.html` | 改桌面窗、Bridge RPC、消息收发/聚合/轮询、前端加载与主题 |
| 12 | [插件体系与各插件](12-插件体系与各插件.md) | 插件装载器（`app.js`）、`sim_chat_web.pyw` 插件接口、`ui/plugins/{warp,background,qq,phone,memory}` | 加/删/改插件、开关顺序、各插件边界与后端接口 |
| 13 | [手机端与共享序列化](13-手机端与共享序列化.md) | `companion-ui/web_chat_server.py`、`_shared_serialize.py`、`ui/bridge.js` 手机分支 | 改手机端鉴权/API/历史同步/表情语音词元 |
| 14 | [语音与看图](14-语音与看图.md) | `api_brain/voice.py`、`vision.py`、`companion-ui/runtime/tts_server.py`、TTS 面板控制 | 改语音闸门/TTS/看图配额与多模态回复 |
| 15 | [QQ 链路与进程看护](15-QQ链路与进程看护.md) | `runtime/qqbot/qq_bridge_v2.py`、`start_napcat_chain.py`、`start_bot_chain.py`、`stop_lane.py`、`stop_qq_chain.py`、`watchdog.*`、`offline_shutdown.py`、`autostart.py` | QQ 大小号双入口、桥收发、看护、关窗全下线、自启 |
| 16 | [配置、数据与测试维护](16-配置数据与测试维护.md) | `brain_config` 键表、热更/重启、`providers`、`personas`、`world`、`lexicon`、`reset_data.py`、`tests/` 结构与新增测试方法 | 改配置/加字段、理解数据文件归属、写测试、开源前自检 |
| 17 | [辅助组件、旧入口与开发工具](17-辅助组件旧入口与开发工具.md) | `setting_prefix.py`、`xlib/{xio,text_order,api_budget}.py`、`_tray_notify.py`/`_wake_sim.pyw`、`liquid-slider.*`、runtime 辅助脚本、旧 GUI（`api_brain_gui.pyw`/`manager/admin_tool.pyw`）、`companion-ui/tools/*`、`docs/` | 遇到主册没提的脚本/旧面板/托盘/唤醒/性能探针/图标快捷方式时查 |
| 18 | [折腾指南：换 QQ 源 / 换语音源](18-折腾指南-换QQ源与换语音源.md) | QQ 桥↔brain 文件契约、官方桥零件、接新 QQ 通道/补回 NapCat 大号的接线；TTS HTTP 契约（`/tts`+`/status`）、`tts_server.py`/`tts_config.json` 字段、换 TTS 引擎最小模板、随窗启停 `AC_TTS_*` | 用户想自己改接入层（换 QQ 源、换语音源、补 NapCat 大号）时先读本册 |
| 19 | [内置使用指南助手](19-内置使用指南助手.md) | `api_brain/guide_ai.py`、`api_brain/guide_actions.json`、`使用指南.md` 的解析/检索/动作卡、前端 `app.js` 指南面板、`bridge.js` 与桌面 `Api.guide_*`/手机 `/api/guide/*` 接口 | 改指南问答、加动作卡/新入口、查“找不到章节/不出原文/动作卡不出来” |

---

## 跨分册约定（先读这几条）

1. **静态 system vs 每轮 notes**：`build_persona_systems()` 在启动/沉淀后各拼一次，跨轮缓存；`handle_batch()` 里每轮变化的注记都放在当前 user 消息前（`notes`），不塞 system——这是前缀缓存纪律（详见 01/02）。
2. **所有「角色相关」都是数据**：人设、世界词、锚词、方言、时间线都从 `brain_config / personas / world.json / instance_lexicon.json / time_anchors.json` 读；代码只认配置，不认具体角色名（详见 16）。
3. **brain 重新导出**：`brain.py` 把拆出去的模块符号 `from ... import ...` 重新导出，测试依赖 `brain.xxx = fake` 打桩（如 `xlib.llm.call_api`、`state_frame`、`proactive`、`history` 等）。拆分可以，别悄悄删掉 brain 侧的名字或绕过它改调用点（详见 01）。
4. **异常降级**：记忆网络、印象卡、时效层、主动消息、看图、语音等旁路模块内部一律吞异常、返回空/False，不拖累聊天；但配置/规则缺失（`风格脊柱.md`、提示词块、schema）应尽早抛错（详见 02/03/04）。
5. **写盘纪律**：主网络/记忆/配置的写入口要么原子写（tmp + `os.replace`），要么先备份再写；离线维护脚本默认 dry-run，写副本/预览，`--apply` 才动主网络（详见 05/16）。
6. **预留数据不入库**：`brain_config.json`、`world.json`、`time_anchors.json`、`instance_lexicon.json`、`personas/*`（除 `_example`）、`companion-ui/{人格,记忆,他,聊天记录}/`、`api_brain/memories/`、provider key 都是本机数据，**文档和代码示例不要写入真实私密内容**。
7. **与稳定版 v2 的差异**：本仓库没有 `side_character.py`（配角引擎已砍）、没有 `explore_kb.py`/向内探索插件、没有 `memory_candidate.py`/`memory_audit.py`（候选/审计链已停用）、管理台默认端口是 28777（不是 18977）。另有三处**已知缺口**（详见 10/15/03）：管理台「对话实测」依赖的 `api_brain/tests/probe_realflow.py` 与「网络体检」依赖的 `api_brain/tests/check_network.py` 当前不在本仓库；大号 QQ 桥 `NapCat/qq_bridge_napcat.py` 不在本仓库（只带小号官方桥 `qq_bridge_v2.py`）。遇到 v2 手册里的这些内容不要照搬。

---

## 维护本文档

- 改了某机制的**函数名、数据文件、阈值、流程** → 同步改对应分册的「机制」「函数表」「注意」三处；只改一处不算同步。
- 新增一个独立机制 → 新建分册并在这里登记一行。
- 行号故意不写；引用代码用反引号包住 `文件 :: 函数名` 形式，方便搜索。