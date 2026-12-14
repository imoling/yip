# Yip

1. 删掉多余的标语、说明文字和次要标签。如果删完界面就看不懂，说明布局本身就有问题，直接重新设计。
2. 每次修改都要兼顾用户体验、开发体验和 AI Agent 的使用体验。三个都要变好，而且不能破坏现有功能。

## 需求与计划

以 `docs/需求定稿与开工计划.md` 为准，它覆盖了 `docs/设计参考/` 下的 PDF 文档和 `docs/设计参考/超级助理-harness说明.md` 里互相矛盾的地方。

## 术语表

| 界面上说 | 代码里叫 | 含义 |
|---|---|---|
| 补充 | `augment` | 目标没变，加约束或改路径；融进当前任务，下一轮生效，不丢进度 |
| 追加 | `append` | 目标没变，多了一件事；排队，目标任务跑完后接上 |
| 推翻 | `overturn` | 目标变了；丢掉进度重跑，进度 > 70% 先确认 |
| 判断回执 | `Decision` | 系统对一句插话的理解，人可以改 |
| 改成… | `override` | 人改判断，直接按人指定的动作执行，不重跑分类 |
| 队员 | `worker` | 一个队员包：yip.json + agents/<name>.md + skills/；界面上不说「数字员工」 |
| 一件事 | 主任务（`tasks.parent_id IS NULL`） | 一次要干的活；和 Yip 只有一条对话，「事」只在右栏「进度」、「记录」页和产物里当分组 |
| 技能 | `skill`（`tools/skills.py`） | 标准 Agent Skills 格式（SKILL.md + 参考资料 / 脚本）；技能库 = 内置 `skills/` + 主人装的 `data/skills/`，能从文件夹、zip、GitHub 装，对话里也能装；队员从库里勾，内置队员默认见 `workers/_skills.json`；`demo/` 只是没配模型时的演示数据，不算技能 |
| 连接器 | `mcp` | MCP 服务，配置在 `data/mcp.json`（标准 mcpServers 格式） |
| 等你确认 | `approvals` + `pending_confirm` 的判断 | 输入框上方一次问一件，编号选项（按 1 到 3 选）：工具放行请求和超过门槛的推翻 |
| 模式 | 设置 `approval`（`tools/risk.py`） | 输入框右下角：自动 `auto`（默认，工作文件夹里不问）/ 手动 `ask_writes` / 计划 `plan`（拆完等你说开工）/ 全部放行 `allow_all`（Token 到上限也不停，只记一笔；打转照常停）；发邮件任何模式都问 |
| 斜杠命令 | `main._slash` | `/新事` `/自动化` `/记住` `/停下` `/计划` `/清屏` |
| 清屏 / 聊天记录 | `server/chatlog.py`、`History.tsx` | 清屏只清界面不删记录：这一段压成前情，Yip 照样记得，细节用 search_history 自己翻；聊天记录照微信，按关键词、文件、图片、链接、日期找 |
| 日常模型 / 难活模型 | 设置 `fast_model` / `model`（`worker.need_pro`） | 队员、聊天、拆活先用日常模型；拆活标了「难」、验收没过返工、连着出错卡住时换难活模型；验收评审用难活模型，图片先给它看，看不了换能看图的 |
| 队员的模型 | 偏好里的 `model`（`registry.model_of`）、`worker.own_model`、`/api/chat-models`、`ChatModels.tsx` | 队员页「模型和权限」给内置队员单独选一个对话模型（`provider:model`，来自「设置 · 模型」拉过的列表）；只管日常，难活、返工、卡住照旧换难活模型，验收评审不跟着它；驻场时输入框右下能临时换，下一轮生效，优先于队员页；服务连不上这一轮换回日常模型，进度里记 `model_fallback`；Deep Agents / Agent SDK 方式同样生效（SDK 要这家有 Anthropic 入口） |
| 本机应用托管的服务 | `server/apps.py`、预置 `switchboard`（`server/switchboard.py`） | 地址和密钥由本机另一个应用管：每次现读、设置里不存，没开时后台拉起；Switchboard 是本机 `127.0.0.1:18081` 的 OpenAI 兼容门面，自动读门面密钥，`router-high` / `router-low` 让它分档；预置标了 `egg` 的平时不露面，连点 Switchboard 卡片 10 下才出来；`server/private/` 是本机私有扩展，不进 git，启动时有就加载 |
| 平时搜索 | 设置 `search.provider`（`tools/web.py`） | 默认 Keenable（免 key，每个 IP 每小时 1000 次），先直连、连不上再走环境代理；搜不动换 DuckDuckGo；读网页取不到也换 Keenable 抓取；都失败时界面只说一句，每家的原因进日志 |
| 深度搜索 | Tavily 连接器（预置 `tavily`） | 要挖得深时用；平时的搜失败了也自动换它；连接器在「连接器」页或对话里都能接 |
| 浏览器 | `tools/browser.py` | 队员用的 Yip 专用浏览器（本机 Chrome + 自己的登录资料 data/browser/），右栏「浏览器」看画面；要登录弹窗请主人登 |
| 操作电脑 | `tools/computer.py` | 用「辅助功能」看应用界面、按编号点和打字；`computer_screenshot` 只截某个应用的一个窗口（先切到前台、等加载完，存进 `shots/`，要「屏幕录制」权限），截完让看图模型查隐私，`computer_redact` 按比例坐标打马赛克；任何模式都问，可以选「这件事里的电脑操作都允许」；命令行里的 osascript 在自动模式下也要问 |
| 外部队员的安全规矩 | `external.runtime_env`、`worker_acp.ask_owner` | 环境变量走白名单，别家密钥不给，本机登录模式连本家密钥也不给；越界的命令和改动逐条进「等你确认」；只替主人选「允许这一次」，不选会写进外部 Agent 配置的「总是允许」；Antigravity 不带 `--agent`（自定义 agent 按 4 倍扣配额） |
| 打码 | `server/setup.py` | 主人在对话里贴的 key 一进来就换成「【密钥 tvly-…a3F9】」，库、模型、记忆里只有占位符；Yip 用聊天里的工具自己写进设置 |
| 干活的方式 | 设置 `engine`（`worker_deep.py`、`worker_sdk.py`） | 标准 `classic` / Deep Agents（试验）`deep` / Agent SDK（试验）`sdk`：队员用 Claude Code 的工具干活，模型照旧用设置里的，要这家服务有 Anthropic 兼容入口（`providers.Preset.anthropic_url`，本机应用管的服务走它的 `anthropic_env`，比如 Switchboard）；用不了时按标准方式干并在进度里记一笔；用量按 `worker_claude.tokens_of` 记（缓存读到的按十分之一），到上限时在下一次调工具前（PreToolUse 钩子）停下，照样进「等你确认」 |
| 标准方式的提速 | `worker.prompt_parts`、`parallel_ok`、`compact_messages`、`squash_history` | 系统提示分固定段和每轮变化段（变化段是对话最后那条「当前状态」），按前缀缓存的服务能命中；连着的只读调用同时跑；模型边出边推 `task_stream`（不落库）；几轮前的读文件和命令输出只留头尾，太长压成前情；有 `grep`、`glob`、`write_todos`（步骤只在右栏） |
| 生图 / 生视频 | 设置 `image_model` / `video_model`（`server/media.py`、`tools/media.py`） | 「设置 · 模型」最下面：自动（本机有 Switchboard 就走它的 MCP）/ 指定 `服务:模型` / 关；生视频第一版只走 Switchboard；队员按 `workers/_skills.json` 的 `_media` 名单带这两个工具，出的文件进 `assets/` 记成产物 |
| 第一次见面 | `Welcome.tsx`、`/api/welcome`、设置 `welcomed` / `welcome_chat` | 没走过欢迎、又没配模型或没起名时弹：称呼 → 模型（一键用本机 Switchboard / Ollama）→ 文件夹和模式 → 外部队员上岗；配好模型后能换「在对话里聊着配」，Yip 按 `soul.welcome_hint` 一件件问，问完调 `finish_welcome` |
| 默认上岗 | `ExternalSpec.default_on`、`external.get_entry` | 主人没动过开关、本机检测到命令就默认上岗（私有扩展里的队员用）；测试里一律当没装（`conftest.no_local_agents`） |
| 本次都允许 | `allow_task` / `tasks.grants` | 这件事里同一个工具不再问 |
| 产物 | `artifacts` | 队员写进工作文件夹的文件和汇总文档 |
| 批注 | `server/annotations.py`（`.yip/annotations.json`）、`AnnotationDrawer.tsx` | 划选原文记一条修改意见，攒齐「交给队员改」；记原文摘录 + 位置 + 前后几个字，原文重复时靠前后文认是哪一处；Word 里用 Word / WPS 写的批注能「收进」，Yip 的批注能「写进 Word 批注」（`word_id` 记着，不重复写） |
| 审阅 | `ReviewMode.tsx`、`annHighlight.ts`、`PdfView.tsx` | Word / PPT / Excel / PDF / Markdown 顶栏点「审阅」铺满主窗口：左边原样大页面，右边批注卡片跟原文对齐、跟着滚；划词后选区旁弹「批注」（回车开写），点高亮原文跳到批注；J / K 上下条、E 核销、Esc 退出。高亮用 CSS Highlight，不往文档 DOM 里插标签。PDF 用 pdf.js 画页面加文字层，只读：批注交给队员时让他另写一份 |
| Office 双写 | `server/officetext.py`、`OfficeView.tsx`、队员工具 `office_outline` / `office_edit` | 右栏照原件排版：Word 用 docx-preview、PPT 用 pptx-renderer（都按需加载），Excel 显示计算后的值、没缓存的公式标出来；双击一段就地改字，按原文定位、只换变了的那几个字，样式不动；存盘只换改过的 XML 部件，其余逐字节不变（94 MB 的 PPT 改一个字约 0.4 秒）；Excel 不经 openpyxl 存，直接改单元格 XML 并让打开时重算；排版精修交给「用本机应用打开」，那边存了这边自动刷新。不用 ONLYOFFICE |
| 出片流程 | `server/pipeline.py`、`.yip/pipeline.json`、右栏「流程」页签（`PipelinePane.tsx`） | 一句话做短视频的十二步：立项 → 查资料 → 拆题 → 旁白稿 → 选风格 → 分镜 → 找素材 → 配音 → 镜头 → 小样 → 审片 → 成片；步骤状态按文件推，json 只记谁做、定了没、在跑什么；上游改过下游只标「上游改过」，不自动重做；每步的做法从技能的同名一节塞进派活，换谁做都照着来；点卡片上的人能换；新建项目说到「抖音」「出片」「科普」「…的真相」这类词就默认搭上；音视频项目的文件夹里没有录好的素材、也没有别的活（代码、文档、表格）时，打开或改成音视频就自动搭上，选题取文件夹名；有素材的照旧用剪辑工作台，切换菜单里留着「按出片流程搭」 |
| 片型 | `pipeline.GENRES` / `guess_genre`、brief 里的「片型」 | 出片流程分科普 `explain` / 发布 `launch` / 演示 `demo`，新建项目时猜、出片那一行能改；发布片讲 痛点 → 产品亮相 → 三个卖点（每个用真实界面演示）→ 怎么开始用，演示片讲 先给结果 → 一步一步操作 → 结果；两种都靠真实产品界面：`capture_ui`（Yip 浏览器截图或录一段，主人登录过的都能用）、主人给的录屏先 `scan_recording` 体检（画面不动、没声音、点击和跳页的位置）再 `trim_recording` 剪成每镜一段；分镜的 `focus` 写要推近的区域，渲染时 `<video data-start>` 跟着镜头时间走 |
| 小样 / 成片 | `server/render.py`、工具 `render_video` | 镜头页面（scenes/*.html）用无头 Chrome 逐帧截图交给 ffmpeg；小样 720p 24 帧给人看和审片，成片 1080p；按镜头缓存，只重渲改过的；每版另存（drafts/v{n}_720p.mp4），不覆盖；页面提供 `window.render(t)` 按时间画；分镜写 `"subtitles": false` 时字幕由页面按风格自己画，不然按 subtitles.srt 叠在画面上；镜头引用的 assets/ 换了只重渲用到它的镜头 |
| 审片员 | `workers/审片员`（`video-reviewer`）、工具 `review_kit` | 每次新开对话，只看小样、brief、资料来源、style.md 和素材来源.md，按九个维度（多了「像不像 PPT」「守风格」）判过不过，写审片单和 `.yip/review_v{n}.json`；不过的「交给队员改」按文件分给原来做的人，改完自动重渲再审，最多 2 轮；播放器进度条上标出问题位置 |
| 风格库 / 选风格 | `server/styles.py`、内置 `styles/<id>/`（STYLE.md + frame.webp）、主人加的 `data/styles/` | 每种风格一份规则文档：本质、配色、字体、字幕、材质、运镜与转场、素材处理、生图提示、禁忌、竖屏排版；内置 10 种（含 Blender 3D 产品渲染、产品界面推镜），文字自己写，不搬 opuscar。选风格交给剪辑师：挑 2 到 3 个各写一页样帧 `style_frames/<id>.html` 和 `候选.json`（第一个是推荐），Yip 截成图在流程页并排，点一张就复制成项目的 `style.md`；派活时把库复制到 `.yip/风格库/`，因为队员只能读项目里的文件 |
| 找素材 / 素材账本 | 工具 `find_media` / `save_media`（`tools/video.py`）、`.yip/assets.json` | 真实素材先搜 Wikimedia Commons，只存公有领域、CC0、CC BY、CC BY-SA；国界地图只用标准地图，主人提供；真人不生成。生成图和视频照 style.md 的生图提示，角色定妆图放 `assets/角色/` 当参考图，生成数量有上限（`gen_cap`，默认 12 张图、3 段视频）。每存一个就记进账本，`素材来源.md` 里的表按账本自动写；主人拖进格子的图记成「主人提供」 |
| 产品白皮书 | 技能 `product-whitepaper`、`make_docx` 的 `image` 块 | 说到「白皮书」「产品手册」「使用手册」认成方案项目，方案架构师和报告撰写员带这个技能；先出 `大纲.md` 等主人定，再对着真实产品逐个功能截图（网页用 Yip 浏览器，Mac 应用用操作电脑截窗口），文件名按图号起，过隐私检查才能进文档；截图时只点导航不改数据；截不到的写【待补截图】并列进文末清单，不拿示意图冒充 |
| 改动 | `server/codechange.py`、消息 `kind=changes`、右栏「改动」页签 | 代码工程不交附件，交这件事改了哪些文件（开工前给 git 工作区拍树快照，收尾比对）、跑过的测试、还差什么；日志、补丁、编译产物、缓存不列；队员的临时文件放 `.yip/tmp/`（自带忽略，收尾清掉） |
| 驻场 | `server/resident.py`、主任务 `kind=resident`、输入框选择器 | 项目工作台里选一个队员一直干：话直接交给他、接着上一轮，不经过 Yip 分流拆活和插话判断；干活时说的话排队「下一轮带上」；换人带交接单；`/新事`、清屏结束；代码工程默认开发工程师，其他类型默认「Yip 派活」 |
| 做完为止 | `server/autorun.py`、`projects.autorun`、`tasks.autorun`、`server/awake.py` | 驻场的长任务模式：输入框右下的开关，或主人说「我去睡了」「全部做完」时打开；队员一轮做完，Yip 替主人说「按计划接着做下一段」，直到它写【全部做完】【卡住】、连着 2 轮没改动、跑满 30 轮或 Token 到上限；代码工程每轮提交一次（不是 git 仓库先 init），队员的提问按推荐的先定、停下时一起报「替你定的事」；开着时用 caffeinate 挡闲置睡眠；服务重启一律关掉 |
| 计划 | `server/plan.py`、`.yip/plan.json`、左栏「计划」（`PlanPane.tsx`） | 驻场队员定的阶段：从回复里认【计划】格式（「1. 标题：验收标准」）或「阶段 N：」标题，每轮按【做完了】N、【卡住】标状态，做完的段记提交号和跑过的测试；常驻左栏状态区最上面，点一段就地展开；「替你定的事」也在这里，点「改」把改法作为一句话交给驻场队员 |
| 服务 | `server/services.py`、`.yip/services.json`、左栏「服务」（`ServicesPane.tsx`）、队员工具 `service` | 代码工程里要一直开着的进程（node 服务、前端 dev、后端 API）：按 package.json、Python 入口、Procfile、Makefile 和项目说明里写的启动命令自动认，能加、改、删；每个跑在后台终端会话 `svc-<id>` 里，点名字看日志、点端口在右栏「网页」打开（关掉就没这个页签），挂了显示出错那一行能交给队员，端口被占说清是谁、能结束它；切项目不停，退出 Yip 全停，切换器标「服务在跑」；局域网：听在所有网卡上的服务给局域网地址和二维码（`LanShare.tsx`，本地生成），只听本机的在「…」里「让局域网访问」，按服务类型补 `--host` 这类参数（`services.lan_cmd`，原命令不动，起的时候才换），默认关；队员起长期进程用 `service`，不用 run_shell 后台起 |
| 外部队员只套外壳 | `worker.verify_node`、`graph.whole_to_external`、`worker_acp._POOL` | Codex、Antigravity 这类自己会拆步骤和自查：Yip 不写验收、不评审返工，接力里有它就整件交给它；驻场时 ACP 会话常开，Codex 走 `codex app-server`（`worker_codex.py`，线程 id 记在 ext_session，进程没了 thread/resume），Claude Code 走 Agent SDK（`worker_claude.py`，resume 接着上一轮）；主人填过 `codex exec` / `claude -p` 老命令照老路走 |
| 额度 / 用量 | `server/quota.py`、SSE `quota`、`app/src/quota.ts` | 用量是这件事花的 token：Codex 按 `thread/tokenUsage/updated`、ACP 按回包里的 usage 记进 `tokens_used`，计法同 `worker_claude.tokens_of`；额度是外部队员订阅的 5 小时 / 每周窗口：Codex 读 `account/rateLimits`（队员页打开时过了 10 分钟后台重读，不花额度），Claude Code 收 `RateLimitEvent`；快照存内存和 `data/quota.json`，不存账号；用完的不参与派活（进度里记 `quota_exhausted`），驻场和点名时直接说几点重置；队员页卡片一行、驻场输入框快到了或用完时一行 |
| 派活分档 | `graph.PLAN_PROMPT`、`graph.wants_light` | 写代码默认「直接做」一个人做完自己跑测试；动接口或配置「做完看一眼」加审查；新功能新模块才走全流程；主人说「别这么重」「直接改」就并成一个人 |
| 小队 | `workers/_teams.json` / 偏好里的 `team` | 队员分组，不写进 yip.json |
| 试一下 | 主任务 `kind=trial` | 只派给一个队员的试用活，不进对话、记录和记忆 |
| 自动化 | `automations`（`server/automation.py`） | 到点把一句话交给 Yip，主任务 `kind=auto` |
| 目标 | `goals`（`server/goals.py`）、`goal_checkins`、侧栏「目标」页（`Goals.tsx`） | 一个项目 + 路径 + 复盘节奏；一个项目同一时间只挂一个没完成的目标。主对话或项目里说一句就地定（最多三问含「放在哪个项目」，出草案，点「就按这个」才建）；达成型（阶段 + 检查点）/ 维持型（节奏 + 规矩）；指标分你报 / Yip 查、累积（按日子插值「这时计划」）/ 定额；到点在项目对话里复盘，你报的只问一次，没回记「这次没报数」。目标页 = 那个项目的工作台，左栏换成路径，右栏多「记录」。定时任务收在目标看板底部 |
| 附件 | `uploads`（`server/uploads.py`） | 对话里加的图片和文件，存在工作文件夹/附件/ |
| 记忆 | `memories`（`server/memory.py`） | Yip 跨对话记得的事：偏好、关于你、经验、结论、进展；「记住…」直接记 |
| 性格 / 人设卡 | `server/soul.py`、设置 `yip.soul` | Yip 的灵魂：内置说话和干活规矩（话跟着主人走、不用破折号省略号、干正事人在场、知道几点、纠正一次记成规矩）+ 每个主人自己的人设卡（名字、称呼、性格 干练 / 温和 / 嘴欠心软、关系、表情、自我介绍、白天主动找你）；对话里说一句就能改；只管 Yip 说的话，队员文档照常正式 |
| 项目 | `project`（`server/project.py`、侧栏「项目」、`Studio.tsx`） | 一个文件夹 + 它的对话、上下文、驻场队员；界面上只说「项目」，不说「目录」；「打开文件夹…」「在访达中显示」说的是文件夹本身。新建项目（⌘N，`project.create_project`）只要写「要做什么」，名字和类型替你猜，默认建在 工作文件夹/项目/，可从 Git 克隆，新代码工程先 git init；打开没配过的文件夹直接按自动识别配好，顶上横幅能改。左栏看状态、右栏看东西：左栏是计划、服务、改动、上下文（统一的「小标题 + 列表」，不套卡片），代码工程的文件列表在右栏「文件」里，别的项目还在左栏；右栏一排页签（记录 / 改动 / 原型 之一 + 文件 + 网页 + 终端），当前页签的工具并在同一排。项目和目标同一套交互（v15）：侧栏进去先到列表页（顶上「继续」卡），卡片 `Tiles.tsx` 共用，工作台左上角「← 全部项目 / 全部目标」，新建弹窗共用 `QuickSheet`；Yip 为目标建的文件夹不进项目列表。删除项目在左上角切换菜单的最后一项（`project.delete_project`）：停下在干的活，清掉这个项目的事、对话、动态和产物记录；Yip 建在 工作文件夹/项目/ 下的，可以连文件夹移进废纸篓（默认勾上），别的文件夹一个字不动；挂着目标的先去「目标」里结束 |
| 工作文件夹 | `settings.workspace()` | 队员只在这里读写，默认 `~/Documents/Yip` |
| 能力卡片 | `WorkerCard` | 会什么（capabilities）、要什么（需要的输入）、交付标准 |
| 派给 / 改派 | `assign` / `reassign` | 子任务交给哪个队员；改派按推翻的代价规则处理 |
| 本机 | — | 程序跑在用户电脑上 |
| Yip | `yip` | 产品名，对外和界面都只写 Yip，不带 iML 前缀；仓库 imoling/yip；英文 yip 是草原犬鼠站岗时提醒同伴的叫声 |
| 验收标准 | `tasks.accept` | 拆活时每块写 2 到 4 条能核对的标准 |
| 验收 / 返工 | `server/verify.py`、worker 图的 `verify` 节点 | 队员说做完先机器检查再模型评审，不过退回返工，最多 2 次 |
| 还差什么 | `graph.goal_check` | 交付前对照主人原话查一遍，没满足的写进汇总和最后一条消息 |
| 小队频道 / 留言 | `server/team.py`、`team_msgs`、工具 `team_post` | 同一件事的队员互相传话；每轮系统提示里带队友实时状态，新留言下一轮插进对话 |
| 退回 / 复查 | 工具 `send_back`、`runner.reopen` / `hand_back` | 测试、审查把问题退回给前面的人返工，改完自动叫退回的人复查；每人最多被退回 2 次，下游等复查完才开工 |
| 考题 | `evals/cases.jsonl`、`scripts/run_evals.py` | 真模型跑典型的活并自动判分，报告在 `evals/results/` |
| 茉莉 | `mascot` | 吉祥物：头戴茉莉花的草原犬鼠，工作时才戴耳机；素材在 `assets/brand/`，四段状态动画的原视频在 `assets/brand/anim/`，压缩后给胶囊头像用的在 `app/src/assets/anim/`（256 像素正放加倒放循环） |

口吻统一用「点一下」，不用「点击」。

## 约束

- worker 是独立 compiled graph，不是 supervisor 的节点
- 判断没返回前不执行动作；队列按 seq 排，不按时间
- 推翻前后 task_id 不变、run_id 变，落 `discarded` 事件
- 模型服务和 Yip 设置存 `data/settings.json`（预置表在 `server/providers.py`），不硬编码，不进 git
- 不读、不存、不转发别家的登录令牌
- 一句话先过 `router/front.py`：有模型时 Yip 用工具决定（回答 / 派活 / 建自动化 / 插话），没模型走规则；插话再过 `router/classify.py`
- 改了拆活、队员提示词、验收这些影响交付质量的地方，跑一遍 `.venv/bin/python scripts/run_evals.py`，把通过率写进说明
- 队员配了模型走工具调用循环（`server/worker.py` 的 agent 模式），没配走演示脚本；要问人的调用在 gate 节点 `interrupt()`，由 `runner.resume()` 接着跑
- 测试不碰真模型和用户文件夹：`SA_WORKSPACE` 指到缓存目录，假模型见 `tests/test_agent.py`
- 对话里像人一样说话：派活一句话、接力和退回各冒一句、交付带附件；进度卡和插话判断只在右栏「进度」里，不进对话；做完的事在左侧「记录」页，一件事一行
- 前端只在 Yip 状态胶囊和「正在想」上做轻动效（待命、想、干活、等你确认各不一样，尊重「减少动态效果」），其他地方不做动画
- 运行：桌面版 `cd app && npm run tauri dev`；只跑后端 `.venv/bin/uvicorn server.main:app --port 8770`（托管 `app/dist`，先 `npm run build`）
- 测试：`.venv/bin/pytest -q`；界面改完 `cd app && npx tsc --noEmit`
- 打包：`packaging/build_dmg.sh`（后端 PyInstaller onedir → Tauri sidecar 资源 → dmg）
- 界面在 `app/src`（React + Tailwind），颜色只在 `styles.css` 的变量里定义；`.ring` 等 Tailwind 自带的类名不要拿来当组件类名
