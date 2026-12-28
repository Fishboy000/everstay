# 03 · 记忆系统 MemoryKeeper

> 定位：`api_brain/memory_keeper.py` → `MemoryKeeper`；辅助 `xlib/memory_io.py`、`xlib/importance.py`、`xlib/event_pool.py`、`memory_guard.py`
> 相关：分册 04（原始事件→记忆网络）、05（维护/默契/手记）、06（状态/时效/印象卡）、01（`handle_batch` 如何调 `feed`）、10（管理台记忆页）、17 §1（`setting_prefix.py` 事实层前缀、`xlib/xio.py` 原子写）
> 2026-12-28 代码口径：**旧「分区记忆主文件整体覆写」已废弃**；现在 `MemoryKeeper` 是「对话归档 + 原始事件池 + 四路长期事实（默契/里程碑/约定/他说的）+ 后台维护调度」的写者。

---

## 1. 它管什么、不管什么

```
handle_batch 收尾 → memory.feed(uid, in_msgs, out_texts, ...)
   ├─ archive_exchange()：立刻写流水档（按月分档 + 来源映射旁路）
   ├─ today_buf / _buf_meta：入站/出站缓冲（持久化到 memory_state.json）
   ├─ 触发判定：大总结(50 条 / 6h) / 小总结(重要判据 xlib.importance) / 关键词兜底
   └─ 丢进异步队列 → _sum_worker（daemon 线程，串行处理）：
         full/small 总结：_do_summarize → 四路长期事实
         midmem_tick：对话流水增量 → 结构化原始事件 → 原始事件池
         auto_ingest_tick：池子新事件 → 记忆网络（分册 04）
         daily_lifecycle_tick / memory_maintenance_tick / weekly_compact_tick
         handnote_tick / llm_maintain_tick / health_tick
```

- **写者**：`MemoryKeeper` 是流水档、四路长期事实文件、池子写入、运行时 state 的写者；主网络 `记忆网络.json` 另由自动入网/维护/管理台写（分册 04/05/10）。
- **只读消费**：`get_card_note`/`build_midmem_note`/`impression_card.refresh_variable` 等从流水档/记忆文件读料。
- **不负责**：记忆网络召回打分（分册 04）、印象卡渲染（分册 06）、主动消息（分册 08）、原始事件入网算法（分册 04）。

---

## 2. 初始化与配置（`MemoryKeeper.__init__`）

从 `cfg["memory"]` 读取：

| 键 | 默认 | 用途 |
|---|---|---|
| `enabled` | True | 总开关；False 时 brain 不建 `MemoryKeeper` |
| `archive_file` | 无 | 旧流水档路径（默认配置 `{ROOT}/companion-ui/聊天记录/流水/QQ聊天记录.md`）；`archive_exchange` 写这里 |
| `memory_file` | 无 | **历史兼容字段**：v4 起 `_do_summarize` 不再读写它（见 §6 注意） |
| `midmem_file` | 无 | 原始事件池路径（`_midmem_path`）；缺省回落 `persona.dir` 同级 `记忆/原始事件.md` |
| `habits_file` | 无 | `他/默契.md`；缺省从 `memory_file` 目录推导 `../他/默契.md` |
| `we_file` / `promise_file` / `told_file` | 无 | `他/我们.md`、`他/约定.md`、`他/他说的.md`（同理推导） |
| `network_file` | 生产 `记忆网络.json` | 约定入网目标/维护对象（测试可指到临时目录，防污染生产） |
| `trigger_msgs` / `trigger_hours` | 50 / 6.0 | 大总结触发：入站条数或距上次总结小时数 |
| `section_limit` | 15 | 四路长期事实裁剪时每区保留条数 |
| `small_after_minutes` / `small_per_day` | 15 / 5 | 小总结最小间隔、每日配额 |
| `value_keywords` | 内置列表 | 无重要判据时的高价值关键词兜底（考试/生日/约定/答应…） |
| `importance` | `{enabled:true, min_cats:2, strong_per_day:3}` | 代码判据（`xlib.importance`）；`memorable` 只作为其中一格信号 |
| `block_words` | 列表 | 红线词（戏外/身份证/密码/验证码…）；命中的条目丢弃不沉淀 |
| `nickname_map` | {} | uid→昵称覆盖；否则读 `bridge_dir/contacts.json` |
| `auto_ingest` | 子段（默认 enabled 按配置） | 自动入网参数，见分册 04 |
| `daily_lifecycle` | `{enabled:true, min_sessions:3, extend_days:30}` | daily 节点多会话强命中延长到期 |
| `maintenance` | `{enabled, soft_cap:600, interval_hours:24, daily_grace_days:7, trivia_days:90, backup_keep_recent:30, backup_keep_daily:14}` | 软上限归档 + 备份轮转（分册 05） |
| `weekly` | `{enabled, interval_days:7, max_gap_days:7, min_note_sim:0.82, min_title_sim:0.82}` | 每周确定性合并（分册 05） |
| `handnote` | `{enabled, interval_days:7, recent_days:14, max_notes:2}` | 手记整理（分册 05） |
| `llm_maintain` | `{enabled, apply, interval_hours:24, provider:"aux", days:30, max_nodes:160, max_related:30, out_dir:"logs/memory_preview", full_interval_days:7}` | 模型定期维护（分册 05） |

其他字段：`self.self_name = persona.name`；`self.persona_dir = Path(persona.dir)`；`self.contacts_nick`、`self.provider`（实际由 brain 传 `aux_provider` 作为写侧模型）、`self.reload_hook`；`self._life_path = persona.life`；`self._card_path` 来自 `mem.impression_card.path`；`self._state_path = memory_state.json`（位于 `memory_file` 同目录，实际指向 `记忆/`）。

启动时：`_load_state()` 恢复缓冲/游标/每日配额/上次刷新时间等；启动后台线程 `_sum_worker`（daemon）。

---

## 3. 对话归档与缓冲（`feed` 之前/之内）

### 3.1 流水档 `archive_exchange` / `archive_outbound`

- 路径：`self._archive_path` 指向「流水/QQ聊天记录.md」；`_archive_path_now()` **按月分档**：基名档不够当月时自动在 `流水/` 下建 `QQ聊天记录-YYYYMM.md`（`_last_section_day` 从尾部回扫最后一个 `## YYYY-MM-DD`；只回扫 256KB）。
- 格式：按 `## YYYY-MM-DD` 日期节、行 `[HH:MM] 角色: 内容`；`_norm_arch_line()` 会把 `[HH:MM] 角色: 内容` 归一成 `[角色] 内容`（用于内存/注入一致性，不丢内容）。
- 旁路映射：每次写流水同时在 `聊天记录/流水/QQ聊天记录.meta.jsonl` 追加「流水行 ↔ 原始消息引用」，供 `memory_trace` 从记忆节点反查原始聊天（分册 04）。
- `archive_outbound(uid, texts)`：主动消息只存档、不触发总结计数（对方没说话，无新料）。
- `feed_mobile_backlog(uid, history_paths)`：补齐手机端写入历史的对话（手机会话不经过 brain 进程的 `feed`）；按 `_mobile_cursor` / `_mobile_ingested`（seq 集合）幂等，60s 节流。

### 3.2 `feed()` 主流程（brain 每轮回复定稿后调用）

1. 手机入站幂等过滤：`src=="mobile"` 且 `_mobile_key(m)` 已在 `_mobile_ingested` → 跳过（避免桌面代发+60s 补喂双写）。
2. `_is_forget(t)` 命中遗忘短语 → 本条不沉淀；`archive_exchange()` 仍会归档到流水档（喂 `keep_in` + `out_texts`）。
3. 跨天重置：`today != self._today` → `small_count`、`_memorable_streak`、`_strong_count` 归零 + `_save_state()`；缓冲和计时器保留。
4. `_mem_path` 缺失或 `enabled=False` → 返回（只归档不总结）。
5. 跨天首次 `_settle_overdue_pending()`：调 `memory_lifecycle.settle_overdue_pending(net, dry_run=False)` 把已过 due 的 pending 约定结算为 expired（只更新数据层状态，不删节点）。
6. 加缓冲（持 `_buf_lock`）：入站 `[{nick}] 消息`、出站 `[{self_name}] 回复`；同步 `_buf_meta`（消息引用/时刻）；`in_count += len(keep_in)`。
7. 手机 key 记录到 `_mobile_ingested_order` 并持久化。
8. 重要判据（`xlib.importance._imp_score`）：用入站文本、回复、`memorable`、`state_changed`、`mood_present`、`mood_weight`、配置算 `n/cats/strong/detail`；日志 `[重要]`。
9. 触发判定（`_sum_fail_at` 失败冷却 600s 内不再触发）：
   - 大总结：`in_count >= trigger_msgs` 或 `hours >= trigger_hours` → 入队 `("full", None)`。
   - 小总结配额：`small_count < small_per_day`；强信号配额独立：`strong` 且 `_strong_count < strong_per_day`。
     - 判据开启：`_imp_decide()` 决定；弱信号还要满足 `small_after_minutes` 间隔；配额用完时只有强信号能进门（且才占强配额）。
     - 判据关闭（回滚路径）：`memorable` 连续 ≥2 轮。
     - 关键词兜底：距上次总结 ≥ `small_after_minutes` 且入站命中 `value_keywords` → 小总结（料为命中句）。
10. `self._q.put(("small", extra or None))`；不阻塞聊天线程。

### 3.3 状态文件 `memory_state.json`

`_save_state()` / `_load_state()` 持久化：`today_buf`、`_buf_meta`、`in_count`、`small_count`、`_memorable_streak`、`last_summary_ts`、`_today`、`last_life_refresh_ts`、`last_life_segment`、`last_big_event_date`、`_mobile_cursor`、`_mobile_ingested_order`、`_small_cursor`（新版本字段，旧 state 缺失按默认补齐）。

---

## 4. 异步 worker 与后台 tick

`_sum_worker()` 单线程循环消费队列（保证写操作串行）：

| 队列项 | 执行 | 结束后 |
|---|---|---|
| `("life", extra)` | `_do_life_refresh(slots, allow_big, tier)`：按「上次成功写到的段 → 现在」补写生活事件到池子；成功更新 `last_life_refresh_ts` / 保存 state，失败 10 分钟后可重试；`job_record("life_refresh", ...)` | `reload_hook()` |
| `("full"/"small", extra)` | `_do_summarize(kind, extra)`；`job_record("summarize", ...)` | `reload_hook()`；然后依次跑 tick（每个 try/except 独立）： |

tick 顺序与职责（全部吞异常、失败写 `jobs_health`，不阻塞聊天）：

| tick | 触发条件 | 作用 |
|---|---|---|
| `_midmem_tick` | 每次总结后 | 从今天流水档**增量**（`.midmem_cursor` 记录已处理行数）抽结构化事件，追加到池子 `_midmem_path`，写 `原始事件-来源.jsonl` 映射；一次最多喂 80 行；失败不推进游标 |
| `_auto_ingest_tick` | `auto_ingest.enabled` | 用 `AutoIngest.tick()` 把池子新事件并入记忆网络（分册 04）；失败 5 分钟内不重试 |
| `_daily_lifecycle_tick` | `daily_lifecycle.enabled` | 读 `daily_sessions.json`，≥`min_sessions` 个会话强命中的 daily → 延长 `expire_at` `extend_days` 天 |
| `_memory_maintenance_tick` | `maintenance.enabled` 且间隔到（或 `force`） | `run_maintenance()`：强制归档 + 软上限裁剪（默认 600）+ 备份轮转；本 tick 用 `dry_run=False`，写前备份 |
| `_weekly_compact_tick` | `weekly.enabled` 且间隔到（或 `force`） | `run_weekly_compact()` 确定性合并（只动 `origin=auto`，无 LLM） |
| `_handnote_tick` | `handnote.enabled` 且间隔到（或 `force`） | `generate_handnotes()` 每 7 天用最近记忆生成 0~2 条手记追加到 `记忆/手记.md` |
| `_llm_maintain_tick` | `llm_maintain.enabled` 且间隔到（或 `force`/`force_full`） | 调 `memory_llm_maintain.run_maintenance()`：日增量 + 周全量；写维护记录/台账；默认看 `apply`；成功后记录 `_llm_last_ts` / `_llm_full_last_ts` |
| `_health_tick` | 每小时最多一次 | 存活体检：汇总 `jobs_health.jsonl` 的硬告警，供 `memory_viz` 网络体检页使用 |

> 首次自动维护前要求至少一次成功 midmem tick（避免启动瞬间打模型）；`_maint_last_ts` / `_weekly_last_ts` / `_hand_last_ts` / `_llm_last_ts` 进程内计时，重启后会按配置间隔重新判断。

---

## 5. 总结任务 `_do_summarize(kind, extra)`

> 这一步已经不是「写分区记忆主文件」了。2026-12-04 起主库废弃，事件由 `_midmem_tick` 写池子；`_do_summarize` 只负责四路长期事实。

1. 读目标文件现有块：`parse_memory_blocks` 解析 `他/默契.md`、`他/我们.md`、`他/约定.md`、`他/他说的.md` 的 `## 区`；每份各自保留 header/blocks，只有 dirty 才写回。
2. 选料：`small` 用 `extra`（已过滤 block_words）；否则 `today_buf[-300:]` 过滤红线词；空 → 跳过。
3. 拼 system：`build_memory_system_prompt(_prompt_blocks, persona_dir, card_path)`（`brain.build_memory_system_prompt`：设定前缀 + `memory_prompt()`（读 `后台提示词库` 模板）+ 既有记忆；总额 3000 字）。既有「里程碑（我们.md）/约定/他说的」排在前面防重复写。
4. `call_api(self.provider, [system, user=conv], temperature=0.3, max_tokens=3000, thinking=False)`。
5. `_parse_sections_json(raw)`：支持 ```json 围栏、前后废话；合法 `{"sections": {}}` 或 `{}` 视为「本批无新增」安静跳过；解析失败只记账不写盘。
6. 写入前守卫：`memory_guard.extract_body_facts(conv)` + `guard_bullets(bullets, facts)`（保守档）拦「他+身体事实」主语倒置。
7. 分区路由：
   - 含「默契」→ `他/默契.md`（`默契候选` / `相处默契` 按 key 是否含「候选」匹配）；
   - 含「里程碑」→ `他/我们.md`；
   - 含「约定」且非里程碑 → `auto_ingest.enabled` 时**跳过**（约定统一由自动入网生成带 due/source 的节点）；未开启时 `_net_promise_add()` 入网，失败才落 `他/约定.md` 暂存；
   - 含「你告诉我的事 / 告诉我的事 / 他说的」→ `他/他说的.md`（节名别名兜底匹配）；
   - 「最近的事」系统独占区 → **硬拒写**（只由 life_refresh 管理）；
   - 「生活碎片」拒绝一次性流水（以日期/时段开头且无长期标记「每天/每年/平时/一直/习惯…」的条目丢弃，保留长期事实）；
   - 其他 key 回落到 `blocks`（v4 下 `blocks` 通常为空，未知区丢弃并 warning）。
8. 去重/合并：`_mk_item` 统一 `- 内容（MM/DD）`；与已有条目相似度 ≥0.85 跳过；0.55~0.85 覆盖旧条；否则追加。`当前状态` 类快照区为**覆写**（保留非条目行 + 新条目）。
9. 写回：dirty 的文件用 `_atomic_write`（`render_memory_text`）；`_after_summary(kind, today)`：
   - 更新 `last_summary_ts` / `_today`；
   - `full`：在 `_buf_lock` 内把 `today_buf` 快照到 `_summary_buf` 再 `clear()`，`in_count=0`，`_small_cursor=0`（快照给印象卡刷新料源）；
   - `small`：推进 `_small_cursor` 到当前缓冲长度（防下次重复喂旧料）。

### 5.1 `_apply_caps` / 容量压缩

- 对每个区：`当前状态`/`最近的事`/`默契候选` 跳过；每区普通条目（非 `- [往事]`、无缩进子项的类别节点）超 `section_limit`（默认 15）时，把最老的溢出条目压成一行 `- [往事] …`（按条目边界拼接，上限 420 字），**原位置的旧 `[往事]` 行合并替换**，其余行原位保留。
- 主要服务于四路长期事实文件；`build_memory_system_prompt` 读入时已有总量控制。

---

## 6. 原始事件池（`_midmem_tick` 等）

- 文件格式（`xlib/event_pool.py`）：`# 原始事件` 头部 + `## YYYY-MM-DD` 日期节 + `- HH:MM [主体] 描述[ #情绪值][ @载体]` 条目；条目带 HTML 注释 `<!-- evt:... -->`。
- `_midmem_take_today()` / `_midmem_take_day()`：从流水档取当天/指定天原文（每条截 60 字，前带稳定 `[ref=key:seq]` 引用标记）；`_midmem_tick` 读 `.midmem_cursor`（按日期存已处理行数，跨天归零），只取新增行（一次最多 80 行）→ `_midmem_gen()`（自然叙述结构化事件，模型调用在 `_midmem_gen` 内，读 `后台提示词库` 的原始事件块；失败回退）→ `coerce_entry` 归一 → `event_pool.append` → `mtrace.record_event_sources` 写来源索引 → 更新游标。
- 原始事件抽取的提示词与结构化字段：`xlib/event_extract.py`（`generate` / `generate_natural`，输出 core/detail/outcome/weight 等；渲染成自然叙述）。模型不可用/异常时 `_midmem_gen` 返回空，游标不推进，下轮重试。
- 旧「最近几天.md」按天滚动/5 天截尾的逻辑已废弃（注释保留在 `_midmem_tick`/`_midmem_days` 常量里作历史说明）；`_MIDMEM_*` 常量仍用于「今天」抽取上限（每条 ≤150 字、每天今天 ≤5 条等）。

> ⚠️ **配置一致性注意（维护者必读）**：`brain_config.example.json` 与 `setup.py` 写入的 `memory.midmem_file` 目前仍是 `{ROOT}/companion-ui/记忆/最近几天.md`，但 v4 代码把 `midmem_file` 当作**原始事件池**（`_midmem_tick` 追加、`AutoIngest` 读取）。若按旧默认值跑，池子文件名会是「最近几天.md」而不是 `原始事件.md`，离线脚本/文档默认路径会对不上。新装/迁移时请把 `memory.midmem_file`（以及 `memory.memory_file` 如仍存旧值）统一指向 `{ROOT}/companion-ui/记忆/原始事件.md`，或确认运行配置已迁移；改配置前备份。

---

## 7. 生活事件刷新（`maybe_queue_life_refresh` / `_do_life_refresh`）

- **触发**：brain 每轮开头调 `memory.maybe_queue_life_refresh()`；按「上次成功写到的段 → 现在」用 `xlib.event_pool.slots_between()` 计算缺失的「早/午/晚」段（每天 3 段）；不新增定时器；`_life_inflight` 防同轮重复入队，`_life_fail_at` 10 分钟失败冷却。
- **素材**：
  - `_life_persona_text()` 读 `persona.life`（生活素材.md）按 `##` 分区；
  - `_life_rules_text()` 读规则/提示词（`后台提示词库` 生活刷新块等）；
  - `_life_recent_used()` 归档里最近 14 天用过的条目（防反复用同一件事）；
  - `_life_present_window()` 扫两个档案取 `world=="sim_face"` 的他在场时段（决定面对面/线上口径）；
  - `_today_dialogue_lines()` / `_recent_days_dialogue_lines()` 从流水档取今天/最近 N 天对话；
  - `_life_tier_line()` / `_life_pending_line()` / `_life_pending_tick()` 管理大事情档位与后续收尾（`xlib/life_refresh.py` 的纯函数）。
- **写入**：模型输出经 `_life_parse()` → 文本锚定日期（`_life_stamp_dates` 等）→ 追加到 `_midmem_path` 的池子对应日期节（`event_pool` 格式，带 `[他]/[我]` 主体与 `#情绪/@载体`）；`roll_and_merge` 等负责面层 `last` 记账与旧条目滚动；被裁旧条 `_life_archive()` 进归档。
- 失败不写盘、不推进段；最多补 `max_slots` 段。
- 并发：与总结共享 `_sum_worker` 串行队列，写池子互斥。

---

## 8. 习惯/默契、链条事件、体检

- `promote_habits()`：扫 `他/默契.md`「默契候选」区，同一行为跨 ≥`min_days` 天且出现 ≥`min_hits` 次 → 标 `[待固化]`（默认参数见函数签名）；`_write_habit_report()` 把待固化清单写到 `companion-ui/桌面预览/默契-待固化.md`；完整固化/拒绝/归并/微调/归档由 `memory_habits.py` 提供（分册 05）。
- `_net_promise_add(bullets)`：把归属明确的约定写进记忆网络（status=pending，`p_<md5>` 节点）——仅 `auto_ingest` 关闭时的兜底；开启后走自动入网 scheduled 节点（避免裸 pending 重复）。
- `_capture_chain_events()`：生活刷新后扫她最近 24h+ 的话，提时间表述落定入库到 `chain_events.json`（分册 07）。
- `_health_tick()`：每小时最多一次，检查 jobs 健康、汇总硬告警条数；供管理台网络体检页。
- `job_record(task, ran, source_rows, ok, detail)`（`xlib.jobs`）：每次后台任务写一行到 `api_brain/memories/jobs_health.jsonl`；`source_rows == 0` 视为失败（禁止静默 return False）；管理台「网络体检」/记忆维护页读它。

---

## 9. 函数/方法速查

| 方法/函数 | 作用 |
|---|---|
| `MemoryKeeper.__init__` | 读配置/解析路径/建队列和 worker/加载 state |
| `_save_state` / `_load_state` | 持久化缓冲与节律状态到 `memory_state.json` |
| `_aligned_buf_meta` / `_in_buf_meta` / `_out_buf_meta` | 缓冲并行的来源元信息（用于来源映射/引用） |
| `nick_of` | 联系人昵称解析（`nick_overrides` → `contacts_nick` → uid） |
| `_mobile_key` / `_remember_mobile_key` | 手机入站幂等键（seq 优先） |
| `_archive_path_now` / `_last_section_day` | 流水档按月分档 |
| `archive_exchange` / `archive_outbound` | 写流水档 + meta 映射；主动消息只存档 |
| `feed_mobile_backlog` | 手机端补喂（游标/幂等/节流） |
| `_is_forget` / `_is_blocked` / `_is_valuable` | 遗忘短语豁免 / 红线词 / 高价值关键词 |
| `_small_extra` | 小总结料：从 `_small_cursor` 起的新窗口（最多 300 行） |
| `_settle_overdue_pending` | 每日一次：过期 pending 约定结算 expired |
| `feed` | 归档 + 缓冲 + 触发判定（见 §3.2） |
| `_midmem_tick` | 流水增量→原始事件→池子（见 §6） |
| `_midmem_gen` / `_midmem_dedup` | 生成事件条目 / 梗概写入前判重（旧路径保留） |
| `_auto_ingest_tick` / `_daily_lifecycle_tick` / `_memory_maintenance_tick` / `_weekly_compact_tick` / `_handnote_tick` / `_llm_maintain_tick` | 后台 tick（见 §4） |
| `_sum_worker` | 串行消费队列 + 调用 tick |
| `_parse_sections_json` / `_match_block` / `_clean_bullet` | 总结输出解析/分区匹配/红线过滤 |
| `_do_summarize` | 四路长期事实写入（见 §5） |
| `_apply_caps` | 分区超限压缩成 `[往事]` |
| `_after_summary` | 更新时间戳/清缓冲/推进游标 |
| `maybe_queue_life_refresh` / `_do_life_refresh` | 生活刷新调度/主体（见 §7） |
| `_life_*` 系列 | 素材/在场窗口/解析/归档/日期锚定（与 `xlib/life_refresh.py` 配合） |
| `_today_dialogue_lines` / `_recent_days_dialogue_lines` | 从流水档取对话料 |
| `_capture_chain_events` / `_health_tick` | 链条事件捕获 / 存活体检 |
| `build_memory_system_prompt` | 转发到 `brain` 侧实现（延迟 import 避环） |
| `_write_habit_report` / `promote_habits` / `_net_promise_add` | 默契候选转待固化 / 约定入网兜底 |

---

## 10. 改动注意

1. **不要恢复对 `memory_file` 的分区覆写**：v4 主记忆在 `记忆网络.json`，原料在池子；`_do_summarize` 只写四路长期事实。
2. **新写入口必须串行**：所有写流水/池子/四路文件的逻辑放在 `_sum_worker` 的 tick 里或持对应锁；`feed` 本身不总结、不阻塞。
3. **缓冲锁**：`today_buf` 的 append/快照/清空必须在 `_buf_lock` 内；`_summary_buf` 语义是「full 清空前快照」，不能省。
4. **节律参数**：改 `trigger_msgs/trigger_hours/small_*` 前看 `xlib/importance._imp_decide` 与 `_imp_score`；「memorable 连续 2 轮」是回滚路径，不再是主判据。
5. **失败冷却**：总结失败 600s 冷却；各 tick 300s 冷却；失败不推进游标/段/状态，避免重复烧模型。
6. **去重/覆盖阈值 0.85 / 0.55**、**`[往事]` 合并上限 420 字**、**`section_limit=15`** 是实测值；调前确认测试（`tests/test_board_write.py`、`test_interview.py` 等间接覆盖）。
7. **四路文件写入别名**：“默契/里程碑/约定/你告诉我的事”是模型 key 名与文件节名的映射，改提示词 key 时要同步 `_do_summarize` 路由与 `memory_habits.py` 解析。
8. 改完跑 `tests/run_all.py`；手工验证：用临时配置/临时目录跑一轮 `feed`，或在管理台查看 `jobs_health.jsonl` / 原始事件池 / 四路文件变化。