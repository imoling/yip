<!--
  Images use jsDelivr URLs on purpose (see the note at the top of README.md): relative paths are served from
  raw.githubusercontent.com, which many networks in China cannot reach. Keep images in assets/readme/.
-->

<p align="center">
  <img src="https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/icon.png" width="128" alt="Yip">
</p>

<h1 align="center">Yip</h1>

<p align="center"><b>A simple personal agent: your AI assistant and its team of friends.<br>It works like a real person on your behalf. Cut in any time; it asks before acting and reports when done.</b></p>

<p align="center">
  <a href="LICENSE"><img src="https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/badge-license.svg" alt="Apache-2.0"></a>
  <img src="https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/badge-version.svg" alt="0.7.0">
  <img src="https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/badge-platform.svg" alt="macOS">
</p>

<p align="center">Author: imoling (imoling.cn@gmail.com)</p>

<p align="center"><a href="README.md">中文</a> · English</p>

> The app's interface is in Chinese. Yip replies in the language you write in.

![One job split across three workers running in parallel; an added constraint and an extra request mid-way, neither interrupting](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/interject.jpg)

<p align="center"><em>One job split into three parts running at once. Saying "domestic only" mid-way merges into the current task; "also list the free tiers" is queued to run after.</em></p>

You have a single conversation with Yip. Chat or ask a question and it answers directly. Hand it a job and it splits the job into parts and sends them to the right workers in parallel. Workers really search, read web pages, read and write files in your working folder, run commands and call connectors, then Yip pulls the results into one document back in the conversation.

## Cutting in: augment, append, overturn

Changing your mind halfway through is the most common case. Every time you cut in, Yip first decides which kind it is, then acts:

| Decision | When | What happens |
|---|---|---|
| Augment | Same goal; a constraint, narrower scope or different format | Written into the current task, applied from the next round; no interruption, no lost progress |
| Append | Same goal; one more thing that wasn't there before | A new queued sub-task that runs after the current ones |
| Overturn | The goal changed or the direction was rejected | Stops this run, drops progress and reruns with the new goal; asks first if progress is above 70% |

The decision goes to the fast model first (3-second timeout). With no model, no connection or a timeout, local rules decide and the receipt says so. Anything uncertain is queued. If it guessed wrong, click "Change to…" next to the receipt and it does what you pick.

![When done, results are combined into one document; how each interruption was handled stays in the conversation](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/done.jpg)

## Workers

<img src="https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/team.jpg" width="240" align="right" alt="Jasmine and the workers">

14 built-in workers in three squads:

- Research: Intel Researcher, Data Analyst, Report Writer
- Software: Requirements Analyst, Developer, Tester, Code Reviewer
- Office: General Assistant, Mail Assistant, Meeting Secretary, Document Clerk, Reporting Assistant, PPT Designer, File Keeper

The everyday model does most of the work. Hard jobs (multi-file software, research that needs cross-checking), or a worker that gets stuck, switch to the hard-job model. Software, web pages and hard jobs go through machine checks and a model review before delivery and are sent back for rework if they fail. Everything else is delivered once the machine checks pass, while the model review keeps running in the background and sends it back if it finds a problem.

You can also create or import workers. After creating one, click "Try it" to give it a small job that stays out of the conversation and memory.

Agents already installed on your machine can join as **external workers** (Antigravity, Codex, Pi, Hermes, WorkBuddy, Grok Bot, OpenClaw, Claude Code, Muse). They are driven through the official ACP protocol or their own command line, and Yip never touches any subscription credentials. Type `@worker` in the input box to give a job to a specific worker; say "never mind" or "stop" to cancel the current job.

Each external worker can have a default model, set on the Workers page from the models the worker reports. While it is resident in a project, switch its model from the input box; the change applies from the next turn. This only affects work Yip hands out and never changes the worker's own config.

<br clear="right">

## Getting started

Install: download the macOS dmg or the Windows installer (preview) from [GitHub Releases](https://github.com/imoling/yip/releases). If GitHub is slow for you, the code is mirrored on [Gitee](https://gitee.com/imoling/yip): `git clone https://gitee.com/imoling/yip.git`.

Run the desktop app from source (macOS):

```bash
git clone https://github.com/imoling/yip.git && cd yip
uv venv --python 3.12 .venv
uv pip install -r requirements.txt --python .venv/bin/python
cd app && npm install && npm run tauri dev
```

On first launch a welcome walks you through four skippable steps: what Yip calls you, which model to use, the working folder, and which external workers to enable. If Switchboard or Ollama is installed, one click sets it up. Once a model is set you can switch to setting things up by chatting. Change anything later in Settings (bottom left); Settings · About can run the welcome again. It also runs without a model: decisions and job splitting use local rules, and workers play demo data.

Browser only:

```bash
cd app && npm run build && cd ..
.venv/bin/uvicorn server.main:app --port 8770
```

Open http://127.0.0.1:8770. When working on the UI, run `cd app && npm run dev` in another terminal and use http://localhost:1420 (`/api` is proxied to 8770).

<details>
<summary>Building installers, logs, demo pacing</summary>

```bash
uv pip install --python .venv/bin/python pyinstaller
packaging/build_dmg.sh
```

Output goes to `app/src-tauri/target/release/bundle/dmg/`. It is not signed: the first time, right-click Yip in Finder and choose Open.

- Desktop logs: `~/Library/Application Support/cn.imoling.yip/logs/server.log`; in development, data lives in the repo's `data/`
- Each step takes 2–4 seconds by default; to slow it down for a demo: `SA_STEP_DELAY=4,6 .venv/bin/uvicorn …`

</details>

## Progress and records

The Progress panel on the right shows one card per job, with what each worker is doing and how far along it is. Finished jobs move to Records on the left, searchable by job, worker or file.

![Progress panel: one card per job, one row per worker](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/progress.jpg)

![Records: finished jobs in time order, searchable by job, worker or file](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/records.jpg)

## Skills

Skills use the standard `SKILL.md` format. 14 are built in (research reports, official notices, meeting minutes, PPT from an outline, chart reports, flowcharts and more), and you can install your own: Claude Code and Hermes skill folders install as-is, as do GitHub links and zip files, or just tell Yip "install xx from ~/.claude/skills". Describe one in a sentence and Yip drafts a new skill. Tick an installed skill on a worker to let it use it.

![Skill library](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/skills.jpg)

## Personality

Yip follows a set of rules for how it talks and works, plus a persona card: its name, what it calls you, its tone (crisp / warm / teasing but kind), your relationship, and whether it uses emoji. Change any of it with one sentence in chat; correct it once and it remembers. You can let it reach out now and then during weekday daytime: at most twice a day, never in the evening or at weekends.

![Settings · Personality](https://cdn.jsdelivr.net/gh/imoling/yip@main/assets/readme/soul.jpg)

## What it can do

- **Model services**: presets for DeepSeek, iFlytek Spark, Qwen, Zhipu GLM, Kimi, Doubao, MiniMax, OpenAI, OpenRouter, Switchboard, Ollama (local) and any custom service. The main model splits, works and summarizes; the fast model judges interruptions; hard jobs can use a separate, stronger model
- **How workers work**: pick one of three in Settings · General: Standard (default), Deep Agents (experimental), or Agent SDK (experimental; workers use Claude Code's tools with the model from your settings. Needs a service that speaks the Anthropic protocol; custom services are probed when you click Test connection)
- **Images and video** (experimental): two options at the bottom of Settings · Model. With Switchboard installed it is used automatically, or pick a service and model; files are saved to the project's assets/ folder
- **Office files**: asks for PPT, Word, Excel or PDF get real files; PPT speaker notes go in the notes
- **Browser**: workers use your local Chrome to open, click, fill in and read pages, and a login lasts. It normally runs in the background, and you can watch it in the right panel
- **Using the computer** (macOS): reads the front app's buttons and fields through Accessibility, then clicks by name, types and presses shortcuts; it asks you before every step
- **Search**: Keenable by default, no key needed; connect Tavily for deep search. Keys pasted into the chat are masked automatically
- **Waiting for you**: read-only actions just happen. Writing files, running commands and calling connectors ask first above the input box, with an "allow for this job" option; Settings · General can switch to allow-all or ask-everything
- **Connectors**: MCP servers, configured in `data/mcp.json` in the same format as Claude Desktop and Cursor, so you can paste a whole block
- **Attachments**: click the paperclip, drag or paste images and files; they are saved to `<working folder>/附件/`, and txt, md, csv, docx, xlsx and pdf are turned into text first
- **Email**: workers can search, read and draft; every send asks you first, even in allow-all mode
- **Scheduled automations**: hand Yip a sentence at a set time; close the window and Yip keeps running from the menu bar
- **Memory**: say "remember…" to save something; preferences, lessons and conclusions carry across conversations
- **Clear screen and chat history**: clearing only tidies the view; earlier messages stay in Chat History and Yip still remembers them

## Worker package format

A worker is a folder with a manifest, a persona and skills (zip import supported):

```
<package root>/
├─ yip.json                      # name / type / version / introduction / personality / capabilities / prompts
└─ <agent-id>/
   ├─ agents/<agent-id>.md       # identity, way of working, capability routing, inputs, deliverables, safety rules
   └─ skills/<skill-id>/
      ├─ SKILL.md
      └─ scripts/main.py         # optional
```

Built-in workers live in `workers/` and are generated by `scripts/build_builtin_workers.py`; squads are in `workers/_teams.json`; created and imported workers are in `data/workers/`.

## Tests

```bash
.venv/bin/pytest -q                                   # rules, the three actions, worker packages, agent loop, connectors, UI copy
.venv/bin/python scripts/eval_classify.py             # 30 interruption cases, using the model from your settings
.venv/bin/python scripts/eval_classify.py --rules     # local rules only
.venv/bin/python scripts/run_evals.py                 # real models run typical jobs and are graded automatically
```

The glossary and development conventions are in [`CLAUDE.md`](CLAUDE.md) (Chinese).

## License

[Apache-2.0](LICENSE). Commercial use and modification are allowed. If you redistribute or build a product on this project, keep the attribution in [`NOTICE`](NOTICE) and mark your changes in the files you modified. The mascot Jasmine and the app icon belong to the author and are not covered by the code license.
