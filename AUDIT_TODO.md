# Yip 架构快速体检清单

## 【稳定性与缺陷】

- [x] `[P0] [安全与鉴权 / server/main.py]` 脱离 Tauri 单独启动后端（未设 `SA_API_TOKEN`）时 `TokenGuard` 完全放行，且 CORS 不拦截 WebSocket 握手与 `multipart/form-data` 简单请求，本机任意网页可直连 `/api/projects/terminal` 获取登录 Shell 或向 `/api/projects/import` 写文件 -> 已修复：`TokenGuard` 增加 `_origin_ok` 校验，拦截非法 Origin 的 WebSocket 握手（4403）与跨站写请求（403）。
- [x] `[P0] [产物预览鉴权 / server/main.py, app/src/api.ts]` `/view/{tok}/{aid}/{rel:path}` 将全局 `SA_API_TOKEN` 明文拼入 URL 路径并在同源执行产物 HTML/JS，产物内脚本可通过 `location.pathname` 读取令牌，或经外链资源 `Referer` 头泄露令牌 -> 已修复：`artifacts.view_token` 按产物派生 32 位只读 HMAC 令牌，响应头增加 `Referrer-Policy: no-referrer` 与 `X-Content-Type-Options: nosniff`。
- [x] `[P1] [桌面宿主进程管理 / app/src-tauri/src/lib.rs, server/main.py]` Tauri 退出时 `kill_server` 直接调用 `child.kill()`（Unix 下为不可捕获的 `SIGKILL`），跳过 FastAPI `lifespan` 清理逻辑，导致 Playwright 浏览器、MCP 子进程及常驻外部 Agent 沦为孤儿进程并残留锁文件 -> 已修复：Unix 退出时先发 `SIGTERM` 等待 3 秒优雅收尾超时再强杀。
- [x] `[P1] [配置持久化 / server/settings.py]` `_write` 直接覆盖写 `settings.json` 无并发锁与原子替换，且 `load()` 捕获 `JSONDecodeError` 后静默回退为空配置导致密钥丢失 -> 已修复：加线程锁 + `0o600` 临时文件 `fsync` + `os.replace` 原子写入，解析失败时自动保留 `.corrupt.<ts>` 备份并告警。
- [x] `[P1] [并发与看门狗 / server/runner.py, server/db.py]` `Runner.sem()` 在修改 `max_parallel` 时直接替换 `Semaphore` 实例导致新旧信号量并存突破并发上限；`db.next_seq()` 查最大值与插入非原子操作存在并发序号冲突 -> 已修复：改用 `_DynamicGate` 动态并发闸门、清理终态任务锁，并新增 `db.enqueue` 单条 SQL 原子取号。

## 【架构设计合理性】

- [x] `[P1] [巨石入口与超大组件 / server/main.py, app/src/components/Studio.tsx, server/project.py, app/src/components/Settings.tsx]` 核心模块高度膨胀，职责耦合重、局部修改回归风险高 -> 已彻底模块化拆分：`server/main.py` 从 3861 行降至 898 行（拆出 `terminal.py` 与 `server/routes/` 下 8 个独立 `APIRouter` 模块）；`Studio.tsx` 从 3065 行降至 1345 行（拆出 `components/studio/` 下 6 个独立子组件与工具模块）；`server/project.py` 从 1889 行降至 961 行（拆出 `project_fs.py` 与 `project_context.py`）；`Settings.tsx` 从 1426 行降至 143 行（拆出 `components/settings/` 下 3 个分区组件）。
- [x] `[P2] [前端跨组件通信 / app/src/bus.ts, app/src/App.tsx, app/src/store.ts, app/src/components/Studio.tsx]` 全局混用无类型的 `window.dispatchEvent(new CustomEvent("yip:..."))` -> 已修复：新建强类型事件总线 `app/src/bus.ts`（定义 `YipEventMap`、`emit`、`on`），收敛 `App.tsx`、`store.ts`、`Chat.tsx`、`Studio.tsx`、`History.tsx` 通信调用。
- [x] `[P2] [依赖与工程化配置 / pyproject.toml, requirements.lock]` 缺少根级 `pyproject.toml` 与锁文件，核心依赖未锁定版本范围 -> 已修复：补齐根级 `pyproject.toml`（含版本上限、可选依赖与 pytest 配置）及完整锁定 109 个包的 `requirements.lock`。

## 【交互与功能缺口】

- [x] `[P1] [目录文件监听盲区 / server/project.py]` `watch_loop` 中的 `dir_fingerprint` 仅遍历顶层一级 `stat().st_mtime`，子目录修改无法触发自动刷新 -> 已修复：升级为 3 层受控深度子树采样（上限 600 项）并在 `asyncio.to_thread` 中非阻塞执行。
- [x] `[P1] [SSE 断线恢复与状态感知 / app/src/store.ts, app/src/App.tsx]` `EventSource` 未处理 `onerror` 与重连后的 `onopen` 同步 -> 已修复：断连时导出 `offline` 状态在主对话展示重连提示，重连成功后自动触发 `reload(true)` 与工作台刷新补齐窗口期状态。
- [x] `[P2] [集成终端跨平台兼容 / server/terminal.py]` 原 `/api/projects/terminal` 硬编码 Unix 专属 `pty` / `fcntl` / `termios` -> 已修复：抽离 `server/terminal.py` 跨平台驱动层，Unix 走 `pty`，Windows 走 `pywinpty`（ConPTY）并在缺省时向前端返回明确降级提示。
- [x] `[P2] [长对话浏览与挂载 / server/routes/browser_mcp.py, app/src/components/Chat.tsx, app/src/styles.css]` `/api/state` 固定截断最近 400 条消息且全量绘制长对话 -> 已修复：后端新增 `GET /api/messages` 游标分页接口，前端支持顶部「加载更早的对话」保位向上翻页，并为 `.msg-row-wrap` 启用 `content-visibility: auto`。

## 【性能瓶颈】

- [x] `[P0] [SQLite 索引缺失与主线程阻塞 / server/db.py]` 业务表零二级索引，且同步默认 `FULL` 刷盘无 `busy_timeout` -> 已修复：补齐 13 个高频复合索引，开启 `PRAGMA synchronous=NORMAL`、`busy_timeout=5000` 与 `temp_store=MEMORY`。
- [x] `[P1] [SSE 引发的重复状态拉取风暴 / app/src/store.ts, app/src/components/Studio.tsx, server/main.py]` 项目工作台运行任务或目录变更时触发重复全局 `/api/state` 重拉与全表 `artifacts.listing()` 过滤 -> 已修复：`fs_changed` 按当前项目路径精确过滤，项目作用域事件跳过全局 `/api/state` 重拉，`/api/state` 改为 `WHERE main_id IN (...)` 精确查询产物。
- [x] `[P2] [多队员流式输出广播重绘 & 高频读盘读配置 / app/src/store.ts, server/settings.py]` `useTaskStream` 全局广播重渲染、`settings.load()` 每次读盘解析 -> 已修复：`liveSubs` 改为 `Map<taskId, Set<Listener>>` 按任务精准通知；`settings.load()` 按文件 `(mtime_ns, size)` 缓存解析快照。

## 【二轮深水区优化（运行期资源、存储治理与打包）】

- [x] `[P1] [本地存储治理 / server/storage.py, server/project_fs.py, server/routes/workers_skills.py, app/src/components/settings/WorkAndAbout.tsx]` `checkpoints.db` 无清理机制持续膨胀（377 MB）、废弃 `office-runtime`（611 MB）与试听临时音频只写不删 -> 已修复：删除项目/记录时联动清理对应 checkpoint，新增 `GET /api/storage` 与 `POST /api/storage/cleanup` 及设置页一键清理入口。
- [x] `[P1] [子进程回收与非阻塞思考翻译 / server/worker_acp.py, server/runner.py, server/main.py]` 常驻外部 Agent 会话池缺少空闲回收与退出清理，听会音频采集退出未兜底停止，英文思考块翻译串行阻塞 stdout 循环 -> 已修复：新增 `reap_idle`（30 分钟空闲挂起）与 `shutdown()`、`lifespan` 退出补齐音频与进程池关闭，思考翻译改为 `schedule_thought` 后台非阻塞执行。
- [x] `[P1] [LLM 连接池复用 / server/llm.py, server/main.py]` 每次模型请求新建销毁 `httpx.AsyncClient` -> 已修复：改为进程级共享连接池（兼容测试 `monkeypatch`）并在 `lifespan` 退出时 `aclose()`。
- [x] `[P1] [前端首屏分包与开发代理 / app/src/App.tsx, app/vite.config.ts]` 11 个二级大视图静态打进首屏 869 KB 主包，Vite 开发代理漏配 `/view` -> 已修复：全部非首屏页面改用 `React.lazy` + `Suspense` 按需分包，并补齐 `vite.config.ts` 的 `/view` 代理。
- [x] `[P2] [PyInstaller 冻结依赖完备性 / packaging/yip-server.spec]` 漏收飞书远程审批依赖 `lark_oapi` 子模块 -> 已修复：将 `lark_oapi` 加入 `collect_submodules`。
