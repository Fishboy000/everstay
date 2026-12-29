# Everstay · 一个会自己过日子的 AI 陪伴引擎

> **Everstay** — A companion who stays, with a life of their own.
> 常在身边，也有自己的日子。

一个**纯框架**仓库：把「聊天大脑 + 人格系统 + 记忆网络 + 多端界面 + 消息桥」做成可复用引擎，
角色本身（人设、世界观、词表、记忆、素材）**全部外置为数据文件**，换一个角色 = 换一组数据，代码零改动。

> 本仓库**不包含任何具体角色实例**。角色数据（`personas/`、`rules/`、`instance_lexicon.json`、
> `brain_config.json` 等）均不入库，仓库内只保留中性的 `_example` / `*.example` 模板。

![线上聊天：苏晚 · 在线中](docs/screenshots/chat-online.png)

> 下班到家发一句「刚下班到家，今天好冷啊。你在干嘛呢？」，她说刚收工、在窗边坐着、年糕趴在腿上不肯走——隔了几秒又追一句「你也多穿点呀，今天风是有点凶」。

---

## 这是什么

一个面向「长期陪伴 / 对话角色」的本地 AI 引擎，核心能力：

- **人格系统**：`personas/*.json` 挂载角色身份，`rules/*.md` 注入行为规则，按 `mode`（线上 / 面对面 / 手机）动态组合。
- **世界观**：`api_brain/world.json` 定义世界形态（`mode`: `two` 两个世界+一扇门 / `one` 同一个世界）、称呼与载体；世界观由初始化引导按用户设定生成。
- **记忆网络**：聊天事件自动抽取 → 归一入网 → 按需召回，支撑长期记忆与「记得你们之间的事」。
- **状态帧**：维护角色「此刻在干嘛」，驱动主动消息与时间线一致性。
- **多端界面**：本机聊天窗（pywebview）、手机端（web 服务）、开发者管理台（记忆可视化 / 对话实测）。
- **消息桥**：纯文件通信的解耦设计，brain 与前端通过信箱文件交互，可接任意消息源。

## 界面预览

> 以下截图来自独立演示实例的真实运行画面（真实模型对话）。演示角色「苏晚」（住在玉林路的插画师）是**虚构角色**，仓库不包含任何角色数据；截图里的世界形态为「同一个世界」。

**她有自己的日子，不是一问一答的客服。**

聊天里她有自己的作息和在忙的事；说「有点冷」，她会补一句「你也多穿点」。每条消息都像 QQ 那样完整带自己的头像和名字。

**同一个世界，两种见面方式。** 切到线下，界面从深色绿变成暖色琥珀，输入框变成「当面跟 苏晚 说点什么…」，两边的话都带上了动作，像同一间屋里正在发生的事：

![线下见面](docs/screenshots/chat-offline.png)

> 你「（推门进来，搓了搓手，把奶茶递过去）外面风真大，还是屋里暖和。喏，你的奶茶，少糖，还烫着呢」→ 她「（接过奶茶，两只手捂着杯子，指头慢慢回温）快进来把门关上……」「（凑近闻了一下）少糖的，还记得呀」；你说让老板多加了份莴笋，她「（夹了一筷子吹了吹）年糕刚才听见你声音就从篮子里探出头了」。

**点开头像，是一张完整的人物卡。** 她是谁、此刻在线还是不在线，以及所有插件入口——切到线下 / 聊天背景 / QQ 链路 / 手机端 / 开发者管理：

![人物卡](docs/screenshots/hero-card.png)

**界面、主题随你定。** 设置只有六个入口；深色 / 浅色 / 跟随系统、主题色、字号、时间标签都能调：

![设置](docs/screenshots/settings-main.png)

![外观设置](docs/screenshots/settings-appearance.png)

![浅色主题](docs/screenshots/chat-light.png)

**模型、温度、上下文，都在面板里。** 提供商、模型、温度、最大回复 tokens、上下文条数随时可改；内置 DeepSeek、通义千问、Kimi、智谱、豆包、OpenAI、OpenRouter、SiliconFlow、LM Studio、Ollama 等预设：

![大脑参数](docs/screenshots/brain-params.png)

**聊几句，把 TA 聊出来。** 第一次运行进入初始化向导：左边是常驻设定预览，右边蓝色气泡的引导助手一次只问一个小问题，你每答一句它就写一块进预览（每轮写入后左栏自动切成 git 风格的「修改对照」，红删绿增）；每题都有快捷选项和「默认」：

![初始化向导 · 角色设定与修改对照](docs/screenshots/setup-persona-guide.png)

![初始化向导 · 模型服务](docs/screenshots/setup-provider.png)

**角色就是数据文件，在开发者管理台里看得见、改得动。** 人格小节、规则、世界观、时间线、词表都能直接翻看和编辑，保存前自动备份：

![开发者管理台 · 人格与规则](docs/screenshots/admin-persona.png)

**出门也能接着聊。** 同一份大脑、同一份聊天记录，手机连同一 WiFi 扫码打开手机端：

<p><img src="docs/screenshots/phone-chat.png" width="300" alt="手机端聊天"></p>

**在 QQ 上，她也看得见你拍的照片、发得出语音。** 开源版自带官方 QQ 小号桥（`companion-ui/runtime/qqbot/qq_bridge_v2.py`）：同一个大脑、同一份记忆和作息可以接到 QQ 私聊里，文字、图片、引用都能接；配好语音后她还会直接发语音条，也仍然按自己的节奏分条回你。

<p>
  <img src="docs/screenshots/qq-vision.jpg" width="300" alt="QQ 私聊中，夏蝉看过苔藓缸照片后指出保鲜膜保温保湿、右边的铁线蕨和沉木，还注意到右下角的水有些浑浊">
  <img src="docs/screenshots/qq-voice.jpg" width="300" alt="QQ 私聊里的日常打趣，夏蝉发来一条 7 秒语音，并接着用文字回应">
</p>

- **会看图**：你发一张刚开缸的苔藓缸，她不是回一句“收到”，而是看得出来“上面用保鲜膜封着保温保湿”“右边那丛铁线蕨、沉木和苔藓搭得还蛮有山涧的感觉”，还注意到“右下角那小摊水怎么看着有点浑浊”。
  > 夏蝉：看到了看到了！你上面还用保鲜膜封着保温保湿啊
  >
  > 夏蝉：右边那丛铁线蕨长得挺精神嘛，沉木和苔藓搭得还蛮有山涧的感觉，不过右下角那小摊水怎么看着有点浑浊哦
- **会发语音**：不只会打字——QQ 里能直接收到她的语音条（截图里是 7″），语音和文字跟着对话走。
  > 夏蝉（语音 7″）：这话说得耍还要耍出正经来了，那我这余生里窝半天，是不是算功勋卓著了？

> QQ 截图来自另一演示实例「夏蝉」（虚构角色）的真实运行画面，仅展示 QQ 通道的识图与语音能力，角色数据不在仓库内。
> QQ 链路为可选接入：需自备 QQ 开放平台机器人的 AppID / AppSecret，安装 `requests websockets`，按《操作指南》§4.3 配置（大号 NapCat 通道需另补桥脚本）；识图需主模型支持视觉（provider 里 `"vision": true`）；语音需配置 TTS（《操作指南》§4.4）。

## 快速上手

1. **准备 Python 环境**：仓库**不带** `.venv/`（依赖不入库）。用 Python 3.11+ 在项目根目录建虚拟环境并安装依赖（`初始化.bat` / `启动.bat` 固定调用 `.venv\Scripts\python.exe`，这一步不能省）：
   ```powershell
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
   核心依赖：`pywebview`（桌面窗）、`cnlunar`（农历注记）、`Pillow`（发图 / 看图）。
2. **创建桌面快捷方式（推荐，之后全程无 cmd 窗口）**：
   ```powershell
   .venv\Scripts\pythonw.exe 创建桌面快捷方式.pyw
   ```
   桌面会出现带应用图标的「Everstay」快捷方式。以后双击它即可：
   - **首次打开**（还没有 `api_brain\brain_config.json`）：先弹出图形化初始化向导，按 7 个板块完成后**自动继续启动聊天窗口**；中途取消则安静退出，下次再点会重新进初始化；
   - **已初始化**：直接打开聊天窗口；窗口已在运行时只把它唤到前台；
   - 整个启动由 `Everstay.pyw` 通过 `pythonw` 无窗口运行，没有命令行黑框；环境变量与 `启动.bat` 的 oss 实例一致。仓库移动位置后重新运行一次上面的命令即可更新快捷方式。
3. **运行初始化向导**（用桌面快捷方式首次打开会自动进入；也可单独运行）：
   - Windows：双击 `初始化.bat`（图形界面，`setup_gui.pyw` + `setup.html`）；
   - 或命令行：`.venv\Scripts\python.exe setup.py`。
   向导分 7 个板块引导你完成（图形版左侧有板块导航，随时可回改）。
   其中 ③ 世界观 / ④ 角色设定 / ⑥ 生活词表 走**「一问一答：直接和引导助手聊，边聊边写设定预览；每题都能点默认选项」**：
   进去就开始聊，不需要先填大方向输入框——蓝色气泡的**引导助手**一次只问一个小问题（例如角色设定先问「你理想中的 TA 是什么样的人」），你回答一句（或直接点气泡下面的快捷选项/默认选项），它就把这一轮确定的那一小块写进左侧常驻的「设定预览」，再问下一个问题；一轮一轮把整块设定聊出来。
   **每个问题下面都有 2~4 个快捷选项，其中必带一个「默认」选项**（带蓝色「默认」标签）：不想细想就点默认，引导助手会结合 ② 用户信息、③ 世界形态/地理关系、前面已经写好的设定和常见偏好，自动给出自然、不矛盾的设定（如默认角色卡、默认地名、从角色设定里挑的词）。每题都可以直接点默认选项让引导助手接着往下写；不想聊了也可以点聊天框下方的「直接开始写」用默认模板自己改。
   **每轮只做「定点小版块改写」，不整篇重写**：角色设定只返回这一轮要写/改的小节（`edits: [{section, content}]` + `life` 生活素材字段），世界观只返回这一轮定的字段（`changes: {near/far/gate/summary}`，没定到的项在预览里显示「（待定）」，此时不能写入），生活词表只返回要加/要删的词（`changes: {add, remove}`）；代码把它们套回当前预览，**已写好的小节和你手改过的内容原样保留**。
   每轮写入后，左栏自动切到 **「修改对照」** 视图（git 风格）：整篇按行展示，红底 `−` 为删去、绿底 `+` 为新增、改动到的字符加深高亮，顶部显示改了哪几处；点左栏顶部「编辑文本 / 修改对照」可随时切换，手动改字后旧对照会自动清掉避免误导。预览随时可以直接改字；点「从头重新聊」会清空本板块并按当前世界形态重新开口。
   满意后点预览底部的「确定，写入设定」即落盘（点一次完成，无需二次确认）；写入后主按钮变成「下一步 →」，若又改字或再聊出新版会回到未写入状态，需重新点写入。
   不想聊、想直接自己写也可以：聊天框下方点「直接开始写」，左边会加载一份按当前世界形态/角色设定生成的起始模板（不调用模型），直接改字后点「确定，写入设定」就行（默认把角色记为「小满」，名字、性格等都可以在预览里改）。
   角色设定在收尾时会把还没聊到的小节用默认补齐，写成完整 16 节（含方言小习惯）的标准顺序（已写/手改的小节原文保留）；一句话人设、设定.md、生活素材、人格 JSON 同步。
   每个板块只写它自己对应的文件：
   ③ 世界观 → `world.json`（含世界形态 mode 与同世界时的地理关系 geo）；④ 角色设定 → `personas/<角色>.json` + `companion-ui/人格/`（设定.md / 生活锚点.md / 生活素材.md + 角色头像）与 `companion-ui/记忆/`（关系/相识按世界形态与地理距离写）；
   ⑤ 时间线 → `time_anchors.json`；⑥ 生活词表 → `instance_lexicon.json`。
   `brain_config.json` 仍在最后一步「完成初始化」统一写入（首次启动靠它判断是否已初始化）。
   > 引导助手和伴侣 AI 是两套东西：界面上用独立的蓝色 `gd-*` 气泡（不复用伴侣聊天的 `.bbl` 气泡），预览单独占左侧一栏；
   > 提示词注入也完全分开——引导助手只带「引导身份 + 当前板块的提问/写入规则 + 本板块对话历史 + 当前预览 + 用户信息/已定世界观」，不读人格、规则、记忆、配置；
   > 伴侣 AI 仍由 `brain.py` 注入完整设定。
   1. **模型服务**：内置预设 `deepseek / dashscope(通义) / kimi / zhipu(GLM) / ark(豆包) / siliconflow / openai / openrouter / lmstudio / ollama / custom(任意 OpenAI 兼容接口)`，选一个填 Key 即可（`custom` 再填 Base URL 与模型名；本地模型免密钥）；后面几个板块的引导助手也用这个服务（→ `api_brain/providers/<名>.json`）。展开「高级：后台记忆用独立模型」可给后台记忆/写侧单独配一个辅助模型：打开开关后可选**提供方**（与主模型可不同、也可同提供方换别的模型名）、填**模型名**、**Base URL**（选自定义时）和**独立 API Key**，会单独存成 `api_brain/providers/aux.json`，并在 `brain_config.json` 里设 `aux_provider: "aux"`（不和主模型共用配置）；关掉开关即跟随主模型。
   2. **你的信息**：TA 怎么称呼你、你的性别（男→他 / 女→她，后台自动对应规则里的指代）、一句话简介、**你所在的城市/地方、身份背景**都直接展示（QQ 收在「更多」里，可选）；都可以留空——留空会自动补普通默认（所在地留空则世界观用虚拟地名），填了真实城市则世界观/角色设定按该城市起地名——这些会注入引导助手，用来生成贴合「TA 眼中的你」的设定；
   3. **世界观**：先选世界形态——**两个世界 + 一扇门**（默认，穿越线/现实线）或**同一个世界**（再选同城/异地等地理关系；没有两界线上线，QQ 归到手机联系；两条线叫 **线上（没见面·手机线上聊天）/ 线下（见面后·当面互动）**，切换会换聊天界面、输入提示与背景；**线上/线下** 与两界的 **穿越线/现实线** 是两套语义）→ 右边引导助手直接开口，**必要信息单独问、小细节直接编**：只问地点锚点（你住哪/TA 住哪，或两界名与门名），氛围/日常/距离说明等由 AI 顺手补全并提醒；同世界时若 ② 填了真实城市会锚定该城市（只给城市名就用「成都城西/成都城东」泛称，不编造行政区名），每题可点默认，预览未定项显示「（待定）」→ 写入（→ `api_brain/world.json`）；
   4. **角色设定**：和引导助手一问一答把 TA 聊出来，原则同样是**必要信息单独问、小细节直接编**：理想中的 TA（性别/年龄感/性格）→ TA 做什么/住哪儿 → 相识与现在的关系阶段 → 说话方式（顺带问半句有没有方言/口音）→ 其余小节一次按默认补齐；有方言时会写「方言小习惯」小节（母语底色 / 听得懂对方方言 / 什么时候带什么时候不带 / 不硬演），住处、家乡、家庭氛围、日常、口吻等细节由 AI 顺手编好并提醒，用户看左边预览可随时改（自动贴合 ③ 的世界形态、地理关系与真实城市锚点，两界不会写成同小区邻居）→ 写入（→ `api_brain/personas/<角色>.json` + `companion-ui/人格/<角色>/`）；
   5. **时间线**：生日 / 入学年份 / 重要的关系日子（可选，不限定恋爱关系：认识、在一起、约定或自定义关系的开始都行；→ `api_brain/time_anchors.json`，可留空）；
   6. **生活词表**：引导助手结合刚定下的角色设定，问一句就写一批 TA 的专属锚词；锚词定下来（收尾）后，会按角色设定把**整套生活词表**一次补齐——口语别名 `aliases`、生活树 `life_tree`、生活面关键词 `life_face_words`、状态帧活动判定 `sf_act_table`、状态锚点 `timeliness_seed` / `anchor_state_keys`，以及泛词称呼 / 长期记忆提示 / 主动消息停用词 / 固定事件词；有方言时顺手补几条对方常说的方言词 `dialect_overrides`（运行时命中才注入方言参照提示）。左边预览会展示整份词表，可直接改字，写入时以预览为准；不再沿用示例角色（小满）的词表内容（每题可点默认，后续可增删换词，也可直接跳过）（→ `api_brain/instance_lexicon.json`，可选）；
   7. **偏好与玩法**：主动消息开关/时段/频次、启用哪些插件（去那边（两界）/ 线上·线下（一界）/ QQ / 手机端 / 记忆网络 / 聊天背景）（→ `api_brain/brain_config.json`）。
   方言按角色地区自适应：`api_brain/rules/dialect_packs.json` 内置 12 个方言包（川渝 / 东北 / 粤语 / 湘语 / 沪苏吴语 / 闽南 / 客家 / 陕西关中 / 河南 / 山东 / 武汉 / 云贵）。角色设定聊到家乡/方言时，引导助手按对应方言包写「方言小习惯」（母语底色 / 听得懂 / 说得像 / 不硬演，含该方言不拿来凑味的词），生活词表按同一方言包把当地常用词写进 `dialect_overrides` 并随人格一起生效；接口失败兜底也按角色地区取对应方言词，未知地区/普通话不硬套。可自行在该 json 里增改地区关键词、常用词、避坑词和说话要点。
   若模型接口暂时不可用（没填 Key / 网络失败 / 本地模型没起），③④⑥ 在你回答/点默认后会走本地兜底：按你的回答与默认模板补齐一份预览并说明原因，仍可手改或检查模型服务后重试。
   生成物全部落在本地（且已被 `.gitignore` 忽略），换角色重跑一次即可。
   也可手动配置（等价操作，适合脚本化）：
   - 复制 `api_brain/brain_config.example.json` → `api_brain/brain_config.json`，填 provider、persona、路径（`{ROOT}` 占位）。
   - 复制 `api_brain/personas/_example.json` → `api_brain/personas/<你的角色>.json`，写身份设定。
   - 编辑 `api_brain/world.json`：`mode` 填 `two`（两个世界+门）或 `one`（同一个世界，只剩 sim_face/sim_phone）并填称呼（该文件由初始化 ③ 生成；未初始化时默认 `two`，可先生成再改）；复制 `api_brain/instance_lexicon.example.json` → `api_brain/instance_lexicon.json`，填角色专属词表。
   - 编辑 `api_brain/time_anchors.json` 填角色生日 / 入学年份 / 重要的关系日子（初始化 ⑤ 会生成该文件，字段都可留空）。
4. **启动**（下列命令在项目根目录执行，`初始化.bat`/`启动.bat`/`停止.bat` 是传统入口，运行时会有短暂 cmd 窗口；日常推荐直接双击桌面的「Everstay」快捷方式）：
   ```bash
   # 桌面快捷方式入口（无 cmd 窗口；等价于 启动.bat + 首次自动先初始化）
   .venv\Scripts\pythonw.exe 创建桌面快捷方式.pyw   # 只需执行一次，创建桌面快捷方式
   # 旧版一键启动（brain + 桌面聊天窗；首次未初始化会先弹初始化向导）
   启动.bat
   # 停止全部本实例进程
   停止.bat
   # 开发者管理台（http://127.0.0.1:28777）
   api_brain\记忆可视化.bat
   ```

## 目录结构

> 旧版 tkinter 工具（`api_brain/api_brain_gui.pyw`、`manager/admin_tool.pyw`）仅作兼容保留，界面与主程序不统一；日常配置请优先使用开发者管理台（`api_brain\记忆可视化.bat`）。

```
├─ api_brain/                 大脑与技术配置
│   ├─ brain.py               核心编排（轮询消息 → 调 LLM → 生成回复）
│   ├─ brain_config.example.json   总配置模板（路径用 {ROOT} 占位）
│   ├─ world.json             世界形态（mode: two/one）、用词（{near}/{far}/{gate}）与载体开关
│   ├─ time_anchors.json      时间线锚点（角色生日 / 入学年份 / 重要的关系日子）
│   ├─ personas/_example.json      角色身份模板（换角色 = 换一份）
│   ├─ instance_lexicon.example.json  实例词表模板（锚词 / 别名 / 生活树 / 方言等）
│   ├─ rules/                 行为规则（core/ 为通用规则，其余随角色外置）
│   ├─ providers/             LLM 接入插件（deepseek / dashscope / kimi / zhipu / ark / siliconflow / openai / openrouter / lmstudio / ollama / custom / _template ...）
│   ├─ memory_network.py      记忆网络检索
│   ├─ impression_card.py     印象卡
│   ├─ timeliness.py          时效层 + 生活锚点回写
│   ├─ memory_viz_server.py   开发者管理台服务（:28777 起，开源版独立端口段）
│   ├─ xlib/self_update.py    软件内更新（检查 VERSION / 覆盖程序文件，不动用户数据）
│   ├─ api_brain_gui.pyw      旧版 tkinter 管理面板（legacy；日常配置请用开发者管理台）
│   └─ static/mem_viz.html    管理台前端
├─ companion-ui/               UI 层 + 运行时\n│   ├─ 人格/                   当前角色：设定.md / 生活锚点.md / 生活素材.md + 头像（不入库）\n│   ├─ 记忆/                   记忆网络与记忆文件（与人格并列，不入库）
│   ├─ sim_chat_web.pyw       主力聊天窗
│   ├─ web_chat_server.py     手机端服务（:19078）
│   ├─ ui/                    前端（index.html / app.js / 插件面板）
│   ├─ runtime/               看护 / 收尾链 / QQ 桥
│   └─ tools/                 工具（图标 / 快捷方式 / 性能探针）
├─ manager/                   旧版 QQ 联系人管理（legacy，admin_tool.pyw）
├─ setup.py                   首次运行初始化向导（命令行）
├─ setup_gui.pyw / setup.html 初始化向导（图形窗口）
├─ 初始化.bat / 启动.bat / 停止.bat / 重置数据.bat（只清初始化数据，先备份）
├─ tests/                     后端回归测试（run_all.py 一键跑）
└─ stop.py                    停止本实例全部 python 进程
```

## 角色定制（数据外置模式）

引擎把所有「角色相关」的东西都下沉为数据，代码不认具体名字：

| 想定制什么 | 文件 | 说明 |
|---|---|---|
| 身份 / 年龄 / 设定 | `personas/<角色>.json` | `identity_line`、`name` 等 |
| 行为规则 | `rules/*.md` | 按 `mode` 注入的规则文本 |
| 世界形态 / 用词与载体 | `world.json` | `mode`（two 两界三态 / one 同世界两态）、`{near}` / `{far}` / `{gate}` 与载体文案 |
| 时间线锚点 | `time_anchors.json` | 生日 / 入学年份 / 重要的关系日子（留空则不注入） |
| 锚词 / 别名 / 生活树 / 方言 | `instance_lexicon.json` | 各模块经 `load_lexicon()` 读取 |
| 主配置 / 昵称 / 路径 | `brain_config.json` | 含 provider、persona、location 等 |
| 立绘 / 头像 | `companion-ui/ui/avatar/default_avatar_female.png`（女）/ `default_avatar_male.png`（男） | 按角色性别自动选用的两版剪影默认头像；自己的图放到 `ui/avatar/<角色名>_avatar.png` 即优先使用 |

读侧均带兜底：缺失时回退到 `_example` / 内置默认值，**永不因缺角色数据而崩溃**。

## 架构（组件与通信）

| 组件 | 作用 | 入口 | 端口 |
|---|---|---|---|
| brain.py | 大脑：轮询消息 → 调 LLM → 生成回复 | `api_brain/brain.py` | 38571（实例锁）|
| 本机聊天窗 | 主界面 | `companion-ui/sim_chat_web.pyw` | — |
| 手机端 | 同一份大脑/记忆的移动端 | `companion-ui/web_chat_server.py` | 19078 |
| 开发者管理台 | 记忆网络 / 状态帧 / 对话实测 | `api_brain/memory_viz_server.py` | 18977 |
| 消息桥 | QQ / 其他消息源接入 | `companion-ui/runtime/` | — |

**纯文件通信链路**（brain 与前端解耦）：

```
聊天窗 / 手机端
      ↓ 写
信箱目录\.reply_request.json      ← 收到的消息
      ↓ brain 轮询
   brain.py  ──→ 调 LLM
      ↓ 写
信箱目录\.reply_response.json     ← brain 写的回复
      ↓ 读
聊天窗 / 手机端
```

## 软件内更新

设置 → 通用 页底部有「更新」：点「检查更新」按根目录 `VERSION` 文件比对 GitHub 仓库上的最新版本，有新版就出现「立即更新」——下载最新代码并**只覆盖程序文件**；用户数据（`brain_config.json`、`world.json`、`personas/`、`人格/`、`记忆/`、`他/`、`聊天记录/`、`providers/` 里自己的 `custom.json` / `aux.json` 与已填的 `api_key`、角色头像、`.env` 等）都在保护名单里，一律不覆盖。随库自带的预设 provider 文件（如 `deepseek.json`、`ark.json`）可随更新补齐或更新模型字段，但会保留你填过的 `api_key`。被替换的旧文件会先备份到 `更新备份/<时间戳>/`，更新后重启聊天窗和大脑生效。

- 更新源默认 `Fishboy000/everstay`，可用 `brain_config.json` 的 `"update": {"repo": "owner/repo", "mirror": "镜像前缀"}`，或环境变量 `EVERSTAY_UPDATE_REPO` / `EVERSTAY_UPDATE_MIRROR` 覆盖（访问 GitHub 不畅时填镜像前缀，形如 `https://ghproxy.net/`）。
- 自己发新版：把根目录 `VERSION` 改大（如 `0.1.1`）并 push 到 main，用户端就能检查到。

## 配置与凭据

- 总配置：`brain_config.json`（由 `brain_config.example.json` 复制而来）。
- LLM 接入：`providers/*.json`，按 provider 名在 `brain_config.json` 里指定。
- 凭据一律走环境变量 / `.env`，**不写入代码与仓库**（见 `.gitignore`）。

## 回归测试

后端回归测试在 `tests/` 下（每个测试都会把 `setup.py` 和 `api_brain` 复制到临时目录、用本地 mock 接口跑，不会动你当前的设定/聊天数据/API Key）：

```bash
.venv\Scripts\python.exe tests\run_all.py
```

目前共 19 套：一问一答面试引导（③④⑥）、定点改写对照、预览手改/解析、跳过对话直接手写、辅助模型配置、方言包按地区自适应、产物落盘、Provider 预设、软件内更新（保护名单 / 覆盖前备份 / 路径穿越防护）、语音情绪判断配置、全新克隆自动创建 `NapCat/` 目录等。

## License

见 [LICENSE](LICENSE)。