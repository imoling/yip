<!--
  图片写成 jsDelivr 外链，不用相对路径：相对路径会被 GitHub 发到 raw.githubusercontent.com，
  国内多数网络下这个域名被 DNS 污染，访客看到碎图；外链会改走 camo.githubusercontent.com，直连可达。
  代价：@main 有缓存，换图请使用新文件名（如 *-v08.jpg）。图放在 assets/readme/，别改回相对路径。
-->

<p align="center">
  <img src="https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/icon.png" width="128" alt="Yip">
</p>

<h1 align="center">Yip 26</h1>

<p align="center"><b>Yip 26（v26.0.1）正式发布 · 一个跑在你本机上的 Personal Agent<br>你的超级 AI 助理和 TA 的朋友们：能聊、能拍、能听会、能连微信远程遥控；随时插话，有事先问，做完汇报</b></p>

<p align="center">
  <a href="LICENSE"><img src="https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/badge-license.svg" alt="Apache-2.0"></a>
  <img src="https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/badge-version-v26.svg" alt="26.0.1">
  <img src="https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/badge-platform.svg" alt="macOS">
</p>

<p align="center">作者：imoling（imoling.cn@gmail.com）</p>

<p align="center">中文 · <a href="README.en.md">English</a></p>

![Yip 26 正式版苹果发布会风格宣传片：茉莉四态联动、AI 伴侣情绪价值、专属工作台与目标成长](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/intro-v26.gif)

<p align="center"><em>Yip 26 发布会风格宣传片：茉莉四态联动 · 真人照片/语音/视频情绪陪伴 · 代码/剪辑/双写专属工作台 · 长期目标成长见证 · <a href="media/yip-26-intro.mp4">观看有声高清 MP4（含解说 + BGM）</a></em></p>

> **Yip 26（v26.0.0）正式版亮点**：从 `0.x` 迈入按年份演进的正式大版本体系——新增**一句话短视频出片流程**（12 步 + 10 种风格库 + 审片员）、**Office 原样双击改字与审阅模式**、**项目工作台与代码改动 Diff**、**队员独立模型选择**；同步完成底层**安全鉴权加固**（派生只读预览令牌 + 来源校验）、**SQLite 13 项复合索引与长连接池提速**、**前端首屏减重 41%** 及**本机存储一键清理**。

![Yip 26 主界面：真人搭档自拍互动、电脑/手机双通道、三位队员并行干活与中途插话回执](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/hero-v08.jpg)

<p align="center"><em>既能像身边人一样聊日常、发自拍、连微信，也能把一件事拆给三位队员并行干活；中途插话自动识别「补充」与「追加」，不打断进度</em></p>

和 Yip 只有一条对话。闲聊、提问、要自拍或听声音，它像身边人一样直接回应；交代一件事，它拆成几块，派给对口的队员并行干活——搜索、读网页、读写工作文件夹、跑命令、调连接器、剪音视频、做 Office 文档，做完汇总交回给你。

| 模块 | 一句话说明 |
|---|---|
| **形象与多模态伴侣** | 吉祥物茉莉 + 6 位锁脸男女角色 + 自定义角色；第一人称自然聊天，异步自拍、小视频与语音 |
| **随时插话** | 干活中途随便改主意：自动判断「补充 / 追加 / 推翻」，判错点一下即改 |
| **微信远程对话** | 扫码直连腾讯官方机器人通道（免公网 IP）；电脑与手机独立分栏，出门在外随时派活与批条子 |
| **听到的（`⌘5`）** | 本机离线会议实时听写（含电脑系统音），点字回听、结构化纪要与待办、一键复制文件到剪贴板 |
| **19 位内置 + 10 位外部队员** | 覆盖调研、开发、办公、内容、剪辑与标书方案；支持接入 Claude Code、Codex 等本机 Agent |
| **项目、目标与全屏设置** | 目录级项目驻场工作台、长期目标与定时自动化、五模块全屏设置中心与模型能力工作台 |

---

## 形象、多模态与第一人称伴侣感

Yip 不只是冰冷的工具，也是一个可以按你喜好定制形象与性格的个人搭档：

- **多种形象可选**：支持 **吉祥物（茉莉）**、**6 位内置锁脸男女真人角色**（苏晚、林知夏、陆小棠、顾沉舟、沈清和、周明朗），以及独立的 **自定义角色**（可上传正面/全身/侧面照片，或按描述 AI 生成三视图，独立槽位不改预置角色）。
- **第一人称自然交流**：每位角色自带年龄、身高、穿搭与性格档案，始终以第一人称「我」自然对话，拒绝 AI 报告腔和第三人称跳戏；短时间连发多条消息自动防抖合并成一次回复，不再重复回两遍。
- **异步自拍、自拍小视频与语音**：问在干嘛或要自拍/小视频时，2 秒内先自然回话、后台异步出图/录视频并自动送达（豆包 Seedance 遇真人首帧隐私拦截时自动降级纯文生视频）；接入讯飞超拟人后，音色库自动按角色性别同步，说「想听听你的声音」直接发语音条。
- **主题播放器与自定义右键菜单**：全站采用跟随浅色/深色主题的自定义音视频播放器（视频进度条鼠标悬停才显现）；右键任意消息气泡可复制、引用回复、朗读、复制媒体文件到剪贴板、在访达中显示或删除。

![全屏设置中心 · Yip 形象：6 位男女角色、锁脸自拍预览与性格音色](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/soul-v08.jpg)

---

## 插话：补充、追加、推翻

做事做到一半想改主意，是最常见的情况。Yip 每收到一句插话，先判断属于哪一种，再动手：

| 判断 | 什么时候 | 怎么做 |
|---|---|---|
| **补充** | 目标没变，加约束、收窄范围、改格式 | 约束写进当前任务，下一轮生效，不打断、不丢进度 |
| **追加** | 目标没变，多了一件原来没有的事 | 新建一个排队的子任务，前面的跑完按顺序接上 |
| **推翻** | 目标变了或方向被否定 | 停掉这次运行、丢掉进度、带新目标重跑；进度超过 70% 先问一句 |

判断先问快模型（3 秒超时），没配模型、连不上或超时就用本地规则，回执上会标「本地规则」。拿不准的一律先排着；判错了，回执旁点一下「改成…」，直接按你指定的动作执行。

![插话的处理留在对话里：补充、追加、队员之间退回，Token 到上限时停下来等你拍板](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/done-v26.jpg)

---

## 微信远程对话 & 电脑/手机独立分栏

在 **设置 → 远程连接** 里扫码绑定腾讯官方机器人通道（免公网 IP、不用填密钥），出门在外用手机微信直接给 Yip 发消息、派活、批条子、收做好的文件和自拍。

- **电脑 / 手机独立通道**：对话顶栏提供极简的「电脑 | 手机」胶囊切换，手机微信往来消息单独归集在「手机」通道，流式状态与消息流彻底隔离、绝不串台；收到新手机消息时亮起绿点提醒。
- **审批与交付自动回推**：待确认审批、推翻确认与最终交付文件自动推送到手机微信，回复「允许」「本次都允许」「不行」即可远程放行。

![设置 · 远程连接：微信扫码远程对话、飞书审批与工作邮箱](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/remote-v08.jpg)

---

## 听到的：离线会议听写与本地纪要

左侧栏一级入口 **「听到的」（`⌘5`）** 专为开会、访谈与录音整理打造：

- **离线转写不出电脑**：内置本机 SenseVoice + VAD，支持同时录制麦克风与电脑系统声音（腾讯会议、飞书等），也可直接导入本地音视频文件；可选「仅本机整理」全流程不出电脑。录音时切到别的页面照样录，窗口刷新后自动接上。
- **会议助手与手记**：会中记一笔带会议时间（回车），想问就问（⌘回车），助手按到目前为止的逐字稿和笔记回答，引用带时间点、点一下回听；转写可以暂停，暂停期间录下的部分之后补上。
- **点字回听与倍速播放**：主题音频播放器支持 `1× / 1.25× / 1.5× / 2×` 倍速；逐字稿里**点一下任意一句话的文字**即可跳到对应时间点回听，并随播放实时高亮当前句；支持说话人改名与声纹记忆。
- **一键复制文件 & 访达定位**：支持「复制纪要」「复制逐字稿」「复制录音」「复制全部文件」直接写入 macOS 系统剪贴板（到微信或文件夹 `⌘V` 即贴），也可一键「访达打开」或安全删除记录。

![听到的：纪要、手记与会议助手，播放器标出笔记的位置](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/heard-v26.jpg)

---

## 队员与技能

<img src="https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/team.jpg" width="240" align="right" alt="茉莉和队员">

### 19 位内置队员

- **调研与分析**：情报调研员、数据分析员、报告撰写员
- **软件开发**：需求分析师、开发工程师、测试工程师、代码审查员
- **办公与文书**：通用助理、邮件助理、会议秘书、文书专员、汇报助理、PPT 设计师、文件管家
- **内容、音视频与方案**：内容主笔、审校编辑、剪辑师、审片员、方案架构师

日常模型打底，难活（多文件软件、多方核对调研、复杂方案）自动切难活模型。软件、网页和难活交付前先过机器检查与模型评审，不过就退回返工；其余任务机器检查过了先交给你，模型评审在后台复核。也可以自建或导入队员，点「试一下」单独验收，不污染主对话和记忆。

### 10 位外部 Agent 队员

把本机已安装的外部 Agent 接成 **外部队员**（Antigravity、Claude Code、Codex、Hermes、WorkBuddy、Pi、Grok Bot、OpenClaw、Muse、豆包工作），通过官方 ACP 协议或原生 CLI 调度，不碰任何订阅凭证；支持在配置面板里一键打开终端登录与自动探测可选模型。输入 `@队员名` 可直接点名干活，说「不用了」「停下」即可随时取消。外部队员要问你的问题和越界的操作都进「等你确认」，每个选项带一句说明；队员页显示每位的用量和 5 小时、每周额度，用完的不派活，并告诉你几点重置。

<br clear="right">

### 22 个内置技能（`SKILL.md`）

内置 22 个标准 `SKILL.md` 技能（调研报告、咨询分析、图表报告、数据对照表、流程图、公文通知、会议纪要、按大纲做 PPT、公众号长短文与口播脚本、出版级审校、技术建设方案、产品白皮书（自动截真实界面）、视频粗剪、短视频从选题到成片（带 10 种画面风格库，能做科普、产品发布、操作演示三种片）、审片、网页小游戏等），也支持直接安装 Claude Code / Hermes 技能目录、GitHub 链接或 zip 包，或一句话让 Yip 起草新技能。

![技能库](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/skills-v26.jpg)

---

## 全屏设置中心与模型能力工作台

设置升级为全屏五模块工作台（**Yip 形象 / 模型与能力 / 远程连接 / 干活与安全 / 外观与关于**），全站自动保存：

- **左右同屏联动**：左侧 8 项能力分配表（日常 / 难活 / 听 / 说 / 看 / 画 / 拍 / 搜）一目了然，右侧服务胶囊按 **大模型与多模态 / 语音与本机 / 联网检索** 三组清晰排布。
- **即插即用**：预置 DeepSeek、豆包、讯飞星火、通义千问、智谱 GLM、Kimi、MiniMax、OpenAI、OpenRouter、Switchboard、Ollama（本机）、讯飞超拟人、联网搜索（Keenable / Tavily / 博查）与自定义服务，自动发现本机现成凭证并支持一键接上。

![设置 · 模型与能力：左右同屏能力分配表与分组服务配置台](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/models-v26.jpg)

![设置 · 外观与关于：简洁线条与毛绒绘本风格切换、Yip 26 本机存储与一键清理](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/about-v26.jpg)

---

## 进度、项目工作台、目标与记录

- **右栏进度与产物**：一件事一张卡，实时看到每位队员在做哪一块、做到哪；做好的文档、网页、音视频、Office 文件点一下直接在右栏预览或用系统应用打开。
- **项目工作台（`⌘2`）**：按本地文件夹独立开展项目，左栏看状态、右栏看东西：左栏是计划、服务、改动和上下文，右栏是文件、网页、终端（最多 4 个页签，收起不断）与双写/批注/审阅；支持外部队员驻场协作、一句话短视频出片流程与临时切换模型。
- **做完为止**：让一个队员驻场，打开输入框右下的「做完为止」或说一句「我去睡了」，它一段做完自动接下一段，代码工程每段提交一次；它问的问题先按推荐的定，停下时一起列在左栏「计划」下的「替你定的事」里，点「改」能改。
- **服务**：代码工程里要一直开着的前端、后端进程，按 package.json、Procfile、Makefile 和项目说明自动认出来，点一下启动；点名字看日志，点端口在右栏打开，挂了能把出错那一行交给队员；可以给出局域网地址和二维码，在手机上看。
- **建议回复**：驻场队员停下后，输入框里灰字给出你最可能说的下一句，按 Tab 填进去。
- **目标与定时自动化（`⌘3`）**：管理跨天的长期目标与复盘，以及按日程自动触发的定时任务；关掉窗口后 Yip 留在菜单栏后台继续跑。
- **记录与清理（`⌘4`）**：做完的事按天排开，支持按事、队员、文件搜索与筛选；记录页、听到的、聊天记录与单条对话气泡均支持安全删除。

![项目工作台：开发工程师驻场做完为止，左栏计划、服务与改动](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/studio-plan-v26.jpg)

![右栏进度：一件事一张卡，每位队员一行](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/progress-v26.jpg)

![记录页：做完的事按时间排开，能按事、队员、文件搜](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/records-v26.jpg)

---

## 更多能力

- **干活的方式**：「设置 · 干活与安全」支持三选一：标准（默认）、Deep Agents（试验）、Agent SDK（试验，用 Claude Code 的工具配合你的模型干活）。
- **浏览器自动化**：队员用本机 Chrome 打开网页、点、填、读，登录态持久化，平时后台静默运行，需要登录或查看时右栏一键展开。
- **操作电脑（macOS）**：通过辅助功能读前台应用控件，按名字点击、打字、按快捷键，每一步都先问你。
- **等你确认与权限边界**：只读动作直接做；写文件、跑命令、调连接器先在输入框上方确认（可选「本次都允许」），也支持「全部放行 / 重要再问 / 每步都问」及微信/飞书远程审批。
- **连接器（MCP）**：标准 `data/mcp.json` 配置格式，与 Claude Desktop / Cursor 通用，支持整段粘贴。
- **邮件与附件**：支持搜信、读信、起草（发信任何模式下都先问你）；附件支持拖拽、粘贴与回形针上传，自动提取文档正文。
- **跨对话记忆**：说「记住…」直接入库；偏好、经验、结论与纠正过的规矩跨对话持续生效。

---

## 跑起来

### 直接安装

到 [GitHub Releases](https://github.com/imoling/yip/releases) 下载 macOS 安装包（`Yip_26.0.1_aarch64.dmg`）或 Windows 预览版。国内访问 GitHub 较慢可从 [Gitee 镜像](https://gitee.com/imoling/yip) 拉取代码：`git clone https://gitee.com/imoling/yip.git`。

### 从源码运行桌面版（macOS）

```bash
git clone https://github.com/imoling/yip.git && cd yip
uv venv --python 3.12 .venv
uv pip install -r requirements.txt --python .venv/bin/python
cd app && npm install && npm run tauri dev
```

首次打开会进入 **四步新版引导页**（1 选搭档 · 2 接大脑 · 3 定边界与连手机 · 4 选队员），每步均可跳过：第 1 步即可直接挑选吉祥物、6 位预置男女角色或上传照片自定义；本机装了 Switchboard 或 Ollama 点一下即连。不配模型也能跑演示模式。

### 仅浏览器模式

```bash
cd app && npm run build && cd ..
.venv/bin/uvicorn server.main:app --port 8770
```

打开 http://127.0.0.1:8770 。开发界面时另开终端运行 `cd app && npm run dev`，访问 http://localhost:1420（`/api` 自动转发到 8770）。

<details>
<summary>打 macOS 安装包、查看日志与演示调速</summary>

```bash
uv pip install --python .venv/bin/python pyinstaller
packaging/build_dmg.sh
```

产物在 `app/src-tauri/target/release/bundle/dmg/`。安装包未签名，首次打开请在「访达」里右键 Yip →「打开」。

- 桌面版日志：`~/Library/Application Support/cn.imoling.yip/logs/server.log`；源码开发时数据在仓库 `data/`
- 演示时放慢步骤节奏：`SA_STEP_DELAY=4,6 .venv/bin/uvicorn server.main:app --port 8770`

</details>

---

## 队员包格式

一个队员是一个包含清单、人设与技能的目录（支持 zip 导入）：

```
<包根>/
├─ yip.json                      # name / type / version / introduction / personality / capabilities / prompts
└─ <agent-id>/
   ├─ agents/<agent-id>.md       # 身份、工作方式、能力路由、需要的输入、交付标准、安全规则
   └─ skills/<skill-id>/
      ├─ SKILL.md
      └─ scripts/main.py         # 可选
```

内置队员在 `workers/`，由 `scripts/build_builtin_workers.py` 生成；小队写在 `workers/_teams.json`；自建和导入的在 `data/workers/`。

## 测试

```bash
.venv/bin/pytest -q                                   # 规则、插话、队员包、多模态、微信桥接与界面文案
.venv/bin/python scripts/eval_classify.py             # 30 条插话测试集（用设置里的模型）
.venv/bin/python scripts/eval_classify.py --rules     # 仅本地规则
.venv/bin/python scripts/run_evals.py                 # 真模型跑典型任务并自动判分
```

术语表与开发约定见 [`AGENTS.md`](AGENTS.md) / [`CLAUDE.md`](CLAUDE.md)。

## 许可

[Apache-2.0](LICENSE)。可以商用、可以修改；转发或基于本项目做产品，须保留 [`NOTICE`](NOTICE) 里的署名，并在改过的文件里标明改动。吉祥物茉莉与应用图标的权属归作者，不随代码授权。
