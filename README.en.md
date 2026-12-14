<!--
  Images use jsDelivr URLs on purpose (see the note at the top of README.md): relative paths are served from
  raw.githubusercontent.com, which many networks in China cannot reach. Keep images in assets/readme/.
-->

<p align="center">
  <img src="https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/icon.png" width="128" alt="Yip">
</p>

<h1 align="center">Yip 26</h1>

<p align="center"><b>Yip 26 (v26.0.1) Official Release · A local-first Personal Agent<br>Your AI assistant and its team of friends: chats, takes selfies, transcribes meetings, and connects to WeChat — cut in any time; it asks before acting and reports when done.</b></p>

<p align="center">
  <a href="LICENSE"><img src="https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/badge-license.svg" alt="Apache-2.0"></a>
  <img src="https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/badge-version-v26.svg" alt="26.0.1">
  <img src="https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/badge-platform.svg" alt="macOS">
</p>

<p align="center">Author: imoling (imoling.cn@gmail.com)</p>

<p align="center"><a href="README.md">中文</a> · English</p>

> The app's interface is in Chinese. Yip replies in the language you write in.

![Yip 26 Keynote-style Promo Film: Mascot Jasmine, Emotional AI Companion, Tailored Workspaces & Goal Growth](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/intro-v26.gif)

<p align="center"><em>Yip 26 Keynote-style showcase: live mascot states · emotional companion (photos, voice &amp; video) · tailored code/video/Office workspaces · goal growth tracking · <a href="media/yip-26-intro.mp4">Watch HD MP4 with narration &amp; BGM</a></em></p>

> **What's new in Yip 26 (`v26.0.0`)**: Graduating from `0.x` to annual release versioning — bringing a **12-step one-line short video pipeline** (10 visual styles + dedicated Video Reviewer), **in-place Office editing & Review Mode**, **Project Studio with Git diffs**, **per-worker model selection**, plus a full production hardening pass (scoped read-only artifact preview tokens, SQLite composite indexes, HTTP connection pooling, 41% smaller initial JS bundle, and one-click local storage cleanup).

![Yip 26 main view: persona selfie chat, PC/Phone channel switch, parallel workers, and mid-flight Augment/Append receipts](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/hero-v08.jpg)

<p align="center"><em>Chats naturally, sends selfies, and syncs with WeChat while splitting jobs across workers in parallel — mid-flight interruptions are automatically classified as Augment or Append without losing progress.</em></p>

You have one main conversation with Yip. Chat, ask questions, or ask for a selfie or voice message and it responds directly. Hand it a job and it splits the work across specialized workers in parallel — searching, browsing, reading and writing files in your workspace, running commands, editing media, and generating real Office documents — then brings everything back in one clear summary.

| Area | Overview |
|---|---|
| **Persona & multimodal companion** | Mascot Jasmine + 6 face-locked human presets (3F / 3M) + Custom persona; first-person chat, async selfies, videos & TTS voice |
| **Cut in any time** | Change your mind mid-flight: Yip classifies each interruption as **Augment / Append / Overturn**, overridable in one click |
| **WeChat remote chat** | Official bot QR login (no public IP required); isolated **PC \| Phone** chat channels with auto-pushed approvals & deliverables |
| **Heard (`⌘5`)** | Offline meeting transcription (SenseVoice + system audio), click-to-seek transcript, structured minutes & clipboard file copy |
| **19 built-in + 10 external workers** | Research, software engineering, office docs, content writing, video editing & solution architecture, plus local CLI/ACP agents |
| **Workspace, goals & full-screen settings** | Directory-scoped project studio, long-term goals & schedules, 5-module full-screen settings & capability matrix |

---

## Persona, multimodal expression & first-person companion

- **Flexible visual identities**: choose **Jasmine (mascot)**, **6 built-in face-locked human presets** (3 female, 3 male, read-only), or a standalone **Custom persona** (upload your own front/full/side photos or AI-generate a 3-view set without altering presets).
- **First-person natural chat & message coalescing**: rich persona profiles keep replies grounded in first person ("I"), avoiding robotic third-person commentary; rapid back-to-back messages are debounced and merged into one cohesive reply.
- **Async selfies, selfie videos & gender-synced voice**: asking for a selfie or short video gets an instant reply while media renders in the background (with automatic text-to-video fallback when an engine blocks real-person first frames); iFlytek TTS voices automatically sync to the active persona's gender.
- **Themed players & custom context menu**: unified light/dark themed audio and video players (video controls appear on hover), plus a native-style right-click menu on chat bubbles to copy, quote, read aloud, copy media files to the clipboard, reveal in Finder, or delete.

![Full-screen Settings · Yip Persona](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/soul-v08.jpg)

---

## Cutting in: augment, append, overturn

Changing your mind halfway through is the most common case. Every time you cut in, Yip first decides which kind it is, then acts:

| Decision | When | What happens |
|---|---|---|
| **Augment** | Same goal; a constraint, narrower scope or different format | Written into the current task, applied from the next round; no interruption, no lost progress |
| **Append** | Same goal; one more thing that wasn't there before | A new queued sub-task that runs after the current ones |
| **Overturn** | The goal changed or the direction was rejected | Stops this run, drops progress and reruns with the new goal; asks first if progress is above 70% |

Decisions go to the fast model first (3-second timeout), falling back to local rules if unconfigured or offline. If it guessed wrong, click "Change to…" next to the receipt to override immediately.

![How each cut-in was handled stays in the conversation: augment, append, a worker sending work back, and a pause for your call at the token limit](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/done-v26.jpg)

---

## WeChat remote chat & separate PC / Phone channels

Scan the QR code in **Settings → Remote** to bind the official WeChat bot channel (no public IP or API keys required). Message Yip, assign jobs, approve actions, and receive deliverables or selfies directly from WeChat.

- **Separate PC / Phone channels**: a capsule switch (`PC | Phone`) in the chat header keeps WeChat remote messages completely isolated from local desktop conversations, with an unread dot indicator.
- **Automatic push**: pending approvals, overturn confirmations, and finished deliverables push directly to your phone; reply with "allow", "allow for this job", or "deny" remotely.

![Settings · Remote Connections](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/remote-v08.jpg)

---

## Heard: local meeting transcription & minutes

Promoted to a top-level sidebar view (**`⌘5`**):

- **Offline transcription**: powered by local SenseVoice + VAD, capturing both microphone and system audio (Tencent Meeting, Feishu, etc.) or imported audio/video files, with an optional local-only summarization toggle. Recording keeps going when you switch pages and picks up again after the window reloads.
- **Meeting assistant & notes**: jot a timestamped note (Enter) or ask a question (⌘Enter); the assistant answers from the transcript and notes so far, citing timestamps you can click to replay. Transcription can be paused, and the paused part is transcribed afterwards.
- **Click-to-seek playback**: themed audio player with `1× / 1.25× / 1.5× / 2×` playback speed; click any transcript sentence to jump to that timestamp with live highlighting and speaker renaming.
- **One-click clipboard copy & Finder reveal**: copy minutes, transcript, raw audio, or all files directly to the macOS clipboard (`⌘V` anywhere), reveal in Finder, or delete sessions.

![Heard: minutes, notes and the meeting assistant, with notes marked on the player](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/heard-v26.jpg)

---

## Workers & skills

<img src="https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/team.jpg" width="240" align="right" alt="Jasmine and the workers">

### 19 built-in workers

- **Research & Analysis**: Intel Researcher, Data Analyst, Report Writer
- **Software Engineering**: Requirements Analyst, Developer, Tester, Code Reviewer
- **Office & Operations**: General Assistant, Mail Assistant, Meeting Secretary, Document Clerk, Reporting Assistant, PPT Designer, File Keeper
- **Content, Media & Solutions**: Content Writer, Copyeditor, Video Editor, Video Reviewer, Solution Architect

The everyday model handles routine tasks; complex software, deep research, and multi-file deliverables switch automatically to the hard-job model with automated checks and model review. You can also author or import custom worker packages and test them in isolation.

### 10 external Agent workers

Connect locally installed agents as **external workers** (Antigravity, Claude Code, Codex, Hermes, WorkBuddy, Pi, Grok Bot, OpenClaw, Muse, Doubao Work) via official ACP or native CLI without touching subscription credentials, with one-click terminal login and model discovery. Type `@worker` to assign directly, or say "stop" to cancel. Their questions and out-of-bounds actions go to "Waiting for you", with a short explanation for each option; the Workers page shows each one's usage and 5-hour / weekly quota, skips workers that are out of quota, and tells you when they reset.

<br clear="right">

### 22 built-in skills (`SKILL.md`)

22 built-in standard `SKILL.md` skills covering research reports, consulting analysis, chart reports, data tables, diagrams, official notices, meeting minutes, outline-based PPTs, articles & video scripts, publication-grade copyediting, solution blueprints, product white papers with real UI screenshots, video rough-cuts, one-line short videos with a 10-style visual library (explainers, product launches and demos) and review, and web games. Install Claude Code / Hermes skill folders, GitHub URLs, or zip archives directly.

![Skill library](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/skills-v26.jpg)

---

## Full-screen settings & capability workbench

Settings is a 5-module full-screen workspace (**Yip Persona / Models & Capabilities / Remote / Work & Safety / Appearance & About**) with instant auto-save:

- **Side-by-side capability matrix**: assign Daily, Hard, Hear, Speak, See, Draw, Film, and Search slots on the left while configuring grouped providers (**LLMs & Multimodal**, **Voice & Local**, **Web Search**) on the right.
- **Built-in presets**: DeepSeek, Doubao, iFlytek Spark, Qwen, Zhipu GLM, Kimi, MiniMax, OpenAI, OpenRouter, Switchboard, Ollama (local), iFlytek TTS, Keenable / Tavily / Bocha search, and custom endpoints.

![Settings · Models & Capabilities](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/models-v26.jpg)

![Settings · Appearance & About: visual themes and Yip 26 local storage cleanup](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/about-v26.jpg)

---

## Progress, project studio, goals & records

- **Right rail (Progress & Artifacts)**: track every active job and worker live; preview documents, live HTML pages, Office files, images, audio, and video inline.
- **Project Studio (`⌘2`)**: work inside any local folder. The left panel shows status (plan, services, changes, context); the right panel shows things (files, web pages, terminals with up to 4 tabs that keep running when hidden, dual-write, comments and review). Supports resident external workers, the one-line short video pipeline and temporary model overrides.
- **Run to the end**: turn on "Run to the end" for a resident worker, or just say "I'm going to bed". It moves from one stage to the next on its own and commits after each stage in code projects. Its questions are settled with its own recommendation and listed under "Decided for you" in the plan, where you can change them.
- **Services**: long-running frontend and backend processes in code projects are detected from package.json, Procfile, Makefile and project docs and start with a click. Click a name for logs, a port to open the page on the right, or hand a crash's failing line to a worker. A LAN address and QR code let you open it on your phone.
- **Suggested replies**: when a resident worker stops, the input box shows your most likely next reply in grey; press Tab to use it.
- **Goals & Schedules (`⌘3`)**: track multi-day goals and recurring automations; Yip stays running in the menu bar when the window closes.
- **Records & cleanup (`⌘4`)**: browse, search, and filter completed jobs; records, Heard sessions, chat history entries, and individual chat messages all support safe deletion.

![Project Studio: a developer working to the end, with plan, services and changes on the left](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/studio-plan-v26.jpg)

![Progress panel: one card per job, one row per worker](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/progress-v26.jpg)

![Records: finished jobs in time order, searchable by job, worker or file](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/records-v26.jpg)

---

## Getting started

### Install

Download the macOS installer (`Yip_26.0.1_aarch64.dmg`) or Windows preview from [GitHub Releases](https://github.com/imoling/yip/releases). Mirror in China: [Gitee](https://gitee.com/imoling/yip).

### Run from source (macOS)

```bash
git clone https://github.com/imoling/yip.git && cd yip
uv venv --python 3.12 .venv
uv pip install -r requirements.txt --python .venv/bin/python
cd app && npm install && npm run tauri dev
```

First launch opens a redesigned **4-step onboarding flow** (Pick Persona · Connect Brain · Workspace & Phone · Enable Workers), all skippable. Pick Jasmine, any of the 6 human presets, or upload custom photos right away. It also runs in demo mode without any model configured.

### Browser only

```bash
cd app && npm run build && cd ..
.venv/bin/uvicorn server.main:app --port 8770
```

Open http://127.0.0.1:8770 . For UI development, run `cd app && npm run dev` and open http://localhost:1420.

<details>
<summary>Building installers, logs, demo pacing</summary>

```bash
uv pip install --python .venv/bin/python pyinstaller
packaging/build_dmg.sh
```

Output goes to `app/src-tauri/target/release/bundle/dmg/`. Unsigned builds require right-click → Open in Finder on first launch.

- Desktop logs: `~/Library/Application Support/cn.imoling.yip/logs/server.log`; in development, data lives in `data/`
- Slow down demo pacing: `SA_STEP_DELAY=4,6 .venv/bin/uvicorn server.main:app --port 8770`

</details>

---

## Worker package format

```
<package root>/
├─ yip.json                      # name / type / version / introduction / personality / capabilities / prompts
└─ <agent-id>/
   ├─ agents/<agent-id>.md       # identity, workflow, routing, inputs, deliverables, safety rules
   └─ skills/<skill-id>/
      ├─ SKILL.md
      └─ scripts/main.py         # optional
```

## Tests

```bash
.venv/bin/pytest -q                                   # rules, interruptions, workers, multimodal, WeChat & UI copy
.venv/bin/python scripts/eval_classify.py             # 30 interruption cases
.venv/bin/python scripts/eval_classify.py --rules     # local rules only
.venv/bin/python scripts/run_evals.py                 # end-to-end evals with live models
```

## License

[Apache-2.0](LICENSE). Commercial use and modification are allowed. Keep the attribution in [`NOTICE`](NOTICE) and mark your changes when redistributing. The mascot Jasmine and the app icon belong to the author and are not covered by the code license.
