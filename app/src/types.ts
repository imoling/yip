// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 后端 /api 返回的形状，字段名和 server/db.py 的表一致。界面上「队员」= 代码里的 worker。

export type Intent = "augment" | "append" | "overturn";
export type TaskStatus = "pending" | "waiting" | "running" | "done" | "failed" | "cancelled";

export interface Task {
  id: string;
  parent_id: string | null;
  label: string;
  title: string;
  goal: string;
  constraints: string[] | null;
  status: TaskStatus;
  progress: number;
  note: string | null;
  worker_id: string | null;
  assign_reason: string | null;
  artifact: string | null;
  result: string | null;
  depends_on: string | null;
  goal_id?: string | null;
  kind?: string; // resident 是驻场对话
  resident?: number;
  verdict?: { pass: boolean; problems: string[]; reworks?: number; score?: number | null } | null;
  created_at: number;
  accept?: string[];
  updated_at: number;
  recent_events?: TaskEvent[];
}

export interface TeamMsg {
  id: number;
  from_task: string | null;
  to_task: string | null;
  from: string;
  to: string | null;
  kind: "note" | "issue";
  text: string;
  created_at: number;
}

export interface Job extends Task {
  children: Task[];
  team?: TeamMsg[];
}

export interface Decision {
  id: number;
  task_id: string;
  utterance: string;
  intent: Intent;
  target: string | null;
  reason: string;
  confidence: number;
  detail: string | null;
  source: "model" | "rule" | "fallback";
  need_confirm: number;
  progress: number;
  status: "pending_confirm" | "running" | "done" | "failed";
  final_action: Intent | null;
  overridden: number;
}

export interface PlanItem {
  label: string;
  title: string;
  worker: string;
  reason: string;
}

export interface CodeChange {
  path: string;
  add: number | null;
  del: number | null;
  status: string; // A 新建 / M 修改 / D 删除
}

/** 代码工程交付的「改动」：这件事改了哪些文件、跑过的测试、还差什么、不算产物的日志和编译产物 */
export interface CodeChanges {
  files: CodeChange[];
  total: number;
  checks: { cmd: string; ok: boolean }[];
  gaps: string[];
  junk?: string[];
}

export interface GoalProposal {
  title?: string; kind?: string; end?: string; deadline?: string;
  stages?: { title: string; until: string; checks: string[] }[];
  metrics?: { name: string; unit?: string; source?: string; mode?: string; target?: number | null }[];
  rule?: Record<string, unknown>; first_step?: string; assumed?: string[];
}

export interface Message {
  id: number;
  task_id: string | null;
  role: "user" | "assistant" | "decision";
  content: string;
  meta: {
    kind?: "plan" | "artifact" | "file" | "chat" | "memory" | "automation" | "clear" | "changes" | "relay" | "turn" | "handoff" | "autorun"
      | "goal_ask" | "goal_draft" | "goal_card" | "goal_review" | "goal_review_card" | "goal_ping";
    goal_id?: string; // 长期目标的几种卡片
    options?: string[];
    review?: boolean;
    proposal?: GoalProposal;
    dir?: string;
    checkin?: number;
    ticks?: { stage: number; check: number; text: string }[];
    adjust?: { stage: number; until: string; text: string }[];
    focus?: string;
    worker_id?: string; // kind=turn：驻场队员自己回的话
    who?: string;
    queued?: boolean; // 驻场队员在干活时说的话：这一轮做完带上
    auto?: boolean; // 做完为止：Yip 替主人说的「接着做」
    commit?: string; // 做完为止：这一轮存档的提交号
    round?: number;
    changes?: CodeChanges;
    automation_id?: number;
    items?: PlanItem[];
    decision_id?: number;
    unsure?: boolean;
    artifact_id?: number;
    voice?: { url: string; duration: number };
    selfie?: { url: string; caption?: string };
    video?: { url: string; poster?: string; duration?: number };
    final?: boolean;
    files?: number[];
    act?: number; // 这条是哪个判断执行后的回话；改判断后只留最新一条
  } | null;
  created_at: number;
}

export interface Approval {
  id: number;
  task_id: string;
  main_id: string;
  worker_id: string | null;
  tool: string;
  summary: string;
  risk: "read" | "write" | "exec" | "external" | "guard";
  status: string;
  created_at: number;
  args?: Record<string, unknown>;
}

export interface Artifact {
  id: number;
  task_id: string;
  main_id: string;
  worker_id: string | null;
  path: string;
  name: string;
  kind: "doc" | "sheet" | "slides" | "media" | "code" | "other";
  size: number;
  preview: string;
  created_at: number;
  view_token?: string;
}

export interface ProjectSuggestion {
  title: string;
  prompt: string;
}

export type ProjectRunStatus = "working" | "confirm" | "done" | "serving" | "";

export interface ProjectSummary {
  path: string;
  name: string;
  kind: string;
  label: string;
  squad: string[];
  last_opened_at: number;
  live?: boolean; // 有队员在干活
  run_status?: ProjectRunStatus; // 下拉切换器状态：在干活 / 等你确认 / 刚完成
  has_goal?: boolean; // 挂着目标
  last?: { title: string; who: string; worker_id: string; status: string; note: string; at: number } | null;
}

export interface ProfileCatalogItem {
  kind: string;
  label: string;
  desc: string;
  placeholder: string;
  recommended_squad: string[];
}

export interface SolutionAssets {
  proto_rel: string;
  shots: { rel: string; name: string; media: "image" | "video" }[];
}

export interface ProjectInfo extends ProjectSummary {
  summary: string;
  kind_mode?: "auto" | "manual";
  auto_kind?: string;
  configured?: boolean;
  rule_note?: string;
  trace_mode?: "detailed" | "compact";
  resident_worker?: string; // 输入框选择器：驻场队员 id，yip 是 Yip 派活
  /** 驻场的外部队员这会儿临时用哪个模型；空串用队员页的默认 */
  resident_model?: string;
  goal?: { id: string; status: string; title: string } | null; // 这个项目挂着的目标
  goal_owned?: boolean; // Yip 为目标新建的文件夹：只从「目标」进，不算项目
  pipeline?: PipelineStatus | null; // 出片流程（server/pipeline.py）；没搭的是 null
  context_inited?: boolean;
  evolved_count?: number;
  primary_file?: string;
  /** 项目里网页预览的路径前缀 /site/<签名>/<项目>，相对引用的脚本能加载 */
  site?: string;
  solution?: SolutionAssets;
  recommended_squad: string[];
  suggestions: ProjectSuggestion[];
  context_rel: string;
}

export interface PipelineIssue { t: string; dim: string; text: string; file: string; quote?: string }
export type PipelineState = "todo" | "running" | "wait" | "stale" | "bad" | "error" | "done";
export interface PipelineStep {
  id: string;
  n: number;
  title: string;
  state: PipelineState;
  owner: string;
  owner_name: string;
  files: string[];
  gate: "human" | "auto" | "review";
  error: string;
  scenes?: number;
  count?: number;
  review?: { v: number; scores: Record<string, boolean>; issues: PipelineIssue[]; rel: string };
  render?: { tier: string; done: number; total: number; scene: string; scenes: string[]; eta: number; error?: string };
  /** 选风格：剪辑师挑的候选（第一个是推荐）和已经定下的 */
  candidates?: PipelineStyle[];
  chosen?: string;
  chosen_name?: string;
  /** 找素材：assets/ 里的图和视频 */
  assets?: PipelineAsset[];
}
export interface PipelineStyle {
  id: string;
  name: string;
  essence: string;
  why?: string;
  frame?: string;
  suits?: string;
  builtin?: boolean;
  has_frame?: boolean;
}
export interface PipelineAsset {
  rel: string;
  video: boolean;
  ai: boolean;
  shot: string;
  license: string;
  check: boolean;
  role: boolean;
}
export interface PipelineDraft {
  v: number;
  rel: string;
  mtime: number;
  review: { pass: boolean; fails: number; rel: string; issues: PipelineIssue[] } | null;
}
export interface PipelineStatus {
  aspect: string;
  duration: number;
  topic: string;
  genre?: string;
  steps: PipelineStep[];
  current: string;
  drafts: PipelineDraft[];
  rounds: number;
}

export interface TreeNode {
  name: string;
  rel: string;
  dir: boolean;
  kind?: "code" | "media" | "image" | "slides" | "sheet" | "doc" | "other";
  size?: number;
  mtime?: number;
  editable?: boolean;
  active_worker?: string;
  children?: TreeNode[];
  /** 文件夹太深或太多没扫孩子：展开时再要这一层 */
  partial?: boolean;
}

export interface HostSkill {
  id: string;
  name: string;
  description: string;
  dir: string;
  has_script: boolean;
  installed: boolean;
}

export interface GoalCheck { text: string; done: boolean }
export interface GoalStage { title: string; until: string; checks: GoalCheck[]; targets?: Record<string, number>; done?: boolean }
export interface GoalMetric {
  name: string; unit: string; source: "you" | "yip"; mode: "cumulative" | "quota";
  start: number | null; target: number | null;
  last: number | null; plan: number | null; behind: boolean; last_text: string; plan_text: string; series: number[];
}
export interface GoalCheckin {
  id: number; kind: "review" | "adjust"; stage: number | null; vals: Record<string, number>; missed: number;
  note: string; level: string; created_at: number;
}

export interface Goal {
  id: string;
  title: string;
  target: string;
  status: "draft" | "active" | "paused" | "done";
  kind: "achieve" | "maintain";
  project_path: string;
  owned: boolean; // 目录是 Yip 为它新建的：删目标时目录一起移到废纸篓
  deadline: string;
  path: GoalStage[];
  metrics: GoalMetric[];
  metric_view: GoalMetric[];
  rules: string[];
  stage: { index: number | null; title?: string; left?: number | null; segs?: number[] };
  blocks: string[];
  last_note: string;
  missing: string;
  draft: { scope?: string; live?: boolean };
  rule: Record<string, unknown> | null;
  when: string;
  progress_note: string;
  days: number;
  started_at: number;
  last_review_at: number | null;
  next_review_at: number | null;
  review_open: number | null;
  last_job: string | null;
  job_count: number;
  jobs: { id: string; title: string; status: string; updated_at: number; note: string }[];
  artifacts: { id: number; name: string; kind: string; path: string; created_at: number }[];
  memories: { id: number; kind: string; content: string; created_at: number }[];
}

export interface StarterPack {
  id: string;
  title: string;
  tag: string;
  prompt: string;
  mode: "once" | "schedule";
  rule?: Record<string, unknown>;
  when?: string;
}

export interface ResidentCtx {
  worker_id: string;
  worker_name: string;
  turns: number;
  tokens: number;
  level: "ok" | "warm" | "high";
  can_compact: boolean;
  compacted: boolean;
}

export interface AppState {
  jobs: Job[];
  messages: Message[];
  decisions: Decision[];
  approvals: Approval[];
  /** 主对话：其他项目、目标里等你确认的，只给计数和去处 */
  elsewhere?: { path: string; title: string; count: number; goal: boolean }[];
  artifacts: Artifact[];
  workspace: string;
  default_workspace?: string;
  recent_workspaces?: string[];
  connectors: number;
  name?: string;
  avatar?: string;
  goals?: Goal[];
  projects?: ProjectSummary[];
  /** 「听得到」正在录音：左侧导航亮红点 */
  heard_active?: boolean;
  resident_ctx?: ResidentCtx | null;
  /** 做完为止：开着没有、跑了几轮 */
  autorun?: { on: boolean; rounds: number; commits: number; decided: number } | null;
}

export interface Skill {
  id: string;
  name: string;
  description: string;
  has_script?: boolean;
}

export interface Worker {
  id: string;
  name: string;
  introduction: string;
  personality: string[];
  skills: Skill[];
  inputs: string;
  deliverable: string;
  source: "builtin" | "custom" | "imported" | "external";
  enabled: boolean;
  kind: string;
  avatar: string;
  team?: string;
  global_skills: string[];
  connectors: string[] | null;
  /** 单独配的对话模型 provider:model；空串跟着设置 */
  model?: string;
  /** 外部队员的订阅额度；内置队员和没读到时为空 */
  quota?: Quota | null;
}

export interface QuotaWindow {
  kind: string;
  mins: number | null;
  used_pct: number | null;
  resets_at: number | null;
  state: "ok" | "warn" | "out";
}

export interface Quota {
  plan: string;
  windows: QuotaWindow[];
  status: "ok" | "warn" | "out";
  stale: boolean;
  updated_at: number;
}

export interface ExternalAgent {
  quota?: Quota | null;
  id: string;
  name: string;
  protocol: "acp" | "cli" | "openapi";
  status: "ready" | "planned";
  introduction: string;
  avatar: string;
  binary: string;
  env_key: string;
  default_auth: "cli" | "api_key";
  safety_note: string;
  install_hint: string;
  install_cmd: string;
  login_cmd?: string;
  /** 没装时那一行：下一步做什么 */
  next_step?: string;
  enabled: boolean;
  auth_mode: "cli" | "api_key";
  has_key: boolean;
  api_key: string;
  command: string;
  installed: boolean;
  path: string;
  probe_reason: string;
  checked_ok: boolean;
  check_msg: string;
  /** Yip 派活时用哪个模型；空串用它自己的默认 */
  model?: string;
  checked_at: number;
}

export interface Preset {
  id: string;
  name: string;
  base_url: string;
  model: string;
  fast_model: string;
  key_url: string;
  needs_key: boolean;
  note: string;
  managed: boolean;
  egg: boolean;
}

export interface YipSettings {
  approval: "auto" | "plan" | "ask_writes" | "allow_all" | "ask_all";
  overturn_confirm: number;
  classify_timeout: number;
  low_confidence: number;
  max_parallel: number;
  max_rounds: number;
  max_task_tokens?: number;
  workspace: string;
  search: { provider: "keenable" | "ddgs" | "tavily" | "bocha"; api_key: string; deep_provider?: "" | "tavily" | "bocha"; deep_key?: string };
  note: string;
  engine?: "classic" | "deep" | "sdk";
  icons?: "simple" | "plush";
  soul?: Soul;
}

export interface FeishuConfig {
  enabled?: boolean;
  app_id?: string;
  app_secret?: string;
  receive_id_type?: "open_id" | "chat_id";
  receive_id?: string;
  connected?: boolean;
  error?: string;
}

export interface WeChatQrState {
  status: "idle" | "loading" | "wait" | "scanned" | "confirmed" | "expired" | "error";
  qr_url?: string;
  qr_image?: string;
  qrcode?: string;
  error?: string;
}

export interface WeChatConfig {
  enabled?: boolean;
  paired?: boolean;
  connected?: boolean;
  account_id?: string;
  owner_id?: string;
  allow_users?: string;
  push_deliveries?: boolean;
  push_approvals?: boolean;
  error?: string;
  qr?: WeChatQrState;
}

export interface Soul {
  name: string;
  call_me: string;
  tone: "steady" | "warm" | "cheeky";
  relation: "assistant" | "partner" | "friend";
  emoji: "none" | "few";
  intro: string;
  proactive: boolean;
  appearance_kind?: "mascot" | "human";
  human_preset?: "gentle" | "smart" | "sweet" | "steady_m" | "warm_m" | "bright_m" | "custom";
  appearance_desc?: string;
  selfie_on_ask?: boolean;
  selfie_proactive?: boolean;
  selfie_on_deliver?: boolean;
  voice_proactive?: boolean;
}

export interface Settings {
  providers: Record<string, { base_url: string; api_key: string; has_key: boolean }>;
  model: string;
  fast_model: string;
  vision_model?: string;
  image_model?: string;
  video_model?: string;
  /** 生图 / 生视频现在为什么用不了；能用是空串 */
  media?: { image: string; video: string };
  /** Agent SDK 引擎用不了的原因；能用是空串 */
  sdk_why?: string;
  mail?: MailConfig;
  feishu?: FeishuConfig;
  wechat?: WeChatConfig;
  presets: Preset[];
  yip: YipSettings;
  configured: boolean;
  provider: string;
  model_name: string;
  status: { state: "ok" | "error" | "off" | string; text: string; detail?: string };
}

export interface Report {
  ok: boolean;
  errors: string[];
  warns: string[];
}

export interface WorkerForm {
  id?: string;
  name?: string;
  introduction?: string;
  personality?: string[];
  capability?: string;
  skills?: { id?: string; name?: string; description?: string; not_for?: string }[];
  inputs?: string;
  deliverable?: string;
  identity?: string;
  avatar?: string;
  global_skills?: string[] | null;
  missing?: string[];
  sample?: string;
}

export interface GlobalSkill {
  id: string;
  name: string;
  description: string;
  source: string;
  owner?: string;
  has_script: boolean;
  dir: string;
  users?: string[];
}

export interface Connector {
  name: string;
  config: Record<string, unknown>;
  transport: "stdio" | "http";
  enabled: boolean;
  requires_approval: boolean;
  connected: boolean;
  tools: number;
  error: string;
}

export interface MemoryItem {
  id: number;
  kind: "persona" | "preference" | "fact" | "workflow" | "conclusion" | "lesson" | "state";
  content: string;
  source: string;
  task_id: string;
  confirmed: number;
  created_at: number;
  updated_at: number | null;
  used_at: number | null;
}

export interface McpPreset {
  id: string;
  name: string;
  desc: string;
  needs: string;
  fields: { key: string; label: string; default?: string; secret?: boolean; url?: string }[];
  ready: boolean;
  added: boolean;
}

export interface TaskEvent {
  id: number;
  task_id: string;
  type: string;
  payload: { text?: string; tool?: string; label?: string; output?: string; artifact_id?: number; problems?: string[]; acp_kind?: string } | null;
  created_at: number;
}

export interface MailConfig {
  provider?: string;
  address?: string;
  name?: string;
  password?: string;
  imap_host?: string;
  imap_port?: number;
  smtp_host?: string;
  smtp_port?: number;
}
