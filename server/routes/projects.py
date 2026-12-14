"""目录工作台（项目文件树/读写/导入/批注/Office 双写）与出片流程、风格库路由。"""
# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from .. import apps, artifacts, automation, db, events, goals, graph, llm, memory, project, remote_approval, runner, settings, starters, team, uploads, wechat, worker
from ..router import actions, classify, front
from ..schema import Assign, Interject, NewTask, Override
from ..tools import mail as t_mail, mcp as t_mcp, mcp_presets, skills as t_skills
from ..workers import author, registry

router = APIRouter()


def _404(what: str = "任务"):
    raise HTTPException(404, f"{what}不存在")


# ---------- 目录工作台 ----------
@router.get("/api/projects")
async def list_projects():
    return await asyncio.to_thread(project.list_projects, 20)


@router.post("/api/projects/open")
async def open_project(body: dict):
    try:
        res = await asyncio.to_thread(project.open_project, str(body.get("path") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    pp = res["project"]["path"]
    if body.get("refresh"):  # 收到「项目已更新」后的刷新：只读状态，不再起后台的模型活，免得来回触发
        return res
    asyncio.create_task(project.refresh_suggestions_bg(pp))
    if not res["project"].get("context_inited"):
        asyncio.create_task(project.init_context_async(pp))
    return res


@router.post("/api/projects/init")
async def init_project_context(body: dict):
    """主动扫描目录并刷新 .yip/CONTEXT.md（对应 /init 指令与界面重抽按钮）。"""
    try:
        res = await project.init_context_async(
            str(body.get("path") or ""),
            extra_hint=str(body.get("hint") or ""),
            force=True,
        )
        opened = await asyncio.to_thread(project.open_project, res["path"])
        return {**res, "project": opened["project"]}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/projects/pick")
async def pick_native_folder():
    """在 macOS 上调起系统原生访达选文件夹面板（桌面端与浏览器模式通用）。"""
    if sys.platform != "darwin":
        return {"path": None}
    proc = await asyncio.create_subprocess_exec(
        "osascript", "-e", 'POSIX path of (choose folder with prompt "选择工作文件夹")',
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, _ = await proc.communicate()
    if proc.returncode != 0:
        return {"path": None}
    chosen = out.decode("utf-8", errors="replace").strip()
    return {"path": str(Path(chosen).resolve()) if chosen else None}


@router.get("/api/projects/profiles")
async def project_profiles():
    """预置工作台模板：名字、一句说明、推荐队员（只列在岗的）。"""
    return project.profiles_catalog()


@router.post("/api/projects/guess")
async def guess_project(body: dict):
    """新建项目：按「要做什么」猜名字和类型，还有默认放哪。"""
    text = str(body.get("text") or "")
    g = project.guess(text)
    if llm.configured() and text.strip() and not re.search(r"https?://|git@", text):
        kinds = "、".join(f"{k}={project.PROFILES[k]['label']}" for k in project.PROFILE_ORDER)
        try:
            got = await llm.chat_json([{"role": "user", "content": (
                f"主人要新建一个项目，他说：{text}\n给这个项目起个名字：不超过 16 个字的名词短语，像文件夹名，"
                f"不要「帮我」「做一个」这类字，英文单词不切断。再从这些类型里选一个：{kinds}。"
                '只返回 JSON：{"name": "...", "kind": "..."}')}], fast=True, timeout=8)
            if str(got.get("name") or "").strip():
                g["name"] = re.sub(r'[\\/:*?"<>|]', "", str(got["name"]).strip())[:24] or g["name"]
            if got.get("kind") in project.PROFILES:
                g["kind"] = got["kind"]
        except Exception:  # noqa: BLE001 — 模型慢或出错就用规则
            pass
    if re.search(project.GENRE_CLIP, text):  # 产品发布片、演示片：模型猜成别的类型也按音视频走
        g["kind"] = "media"
    g["pipeline"] = g["kind"] == "media" and project.wants_pipeline(text)
    from .. import pipeline as _pl
    g["genre"] = _pl.guess_genre(text) if g["pipeline"] else ""
    return {**g, "parent": str(settings.workspace() / "项目")}


@router.post("/api/projects/create")
async def create_project_api(body: dict):
    try:
        res = await asyncio.to_thread(project.create_project, str(body.get("text") or ""),
                                      name=str(body.get("name") or ""), kind=str(body.get("kind") or ""),
                                      parent=str(body.get("parent") or ""), git=str(body.get("git") or ""),
                                      pipeline=body.get("pipeline") if isinstance(body.get("pipeline"), dict) else None)
    except (ValueError, OSError, subprocess.TimeoutExpired) as e:
        raise HTTPException(400, str(e)) from e
    asyncio.create_task(project.refresh_suggestions_bg(res["project"]["path"]))
    return res


# ---------- 出片流程（server/pipeline.py） ----------
@router.get("/api/pipeline")
async def pipeline_status(path: str):
    from .. import pipeline
    try:
        return await asyncio.to_thread(pipeline.status, path) or {}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/pipeline/{action}")
async def pipeline_action(action: str, body: dict):
    """scaffold 按出片流程搭 / run 做这一步 / approve 就按这个 / owner 换人 / rework 交给队员改 / fix 交给负责人修 /
    style 选定一个风格。"""
    from .. import pipeline
    pp = str(body.get("path") or "")
    sid = str(body.get("step") or "")
    try:
        if action == "scaffold":
            root = project.resolve_project(pp)
            pipeline.scaffold(root, topic=str(body.get("topic") or ""), aspect=str(body.get("aspect") or "9:16"),
                              duration=int(body.get("duration") or 60), genre=str(body.get("genre") or ""))
            project.configure_project(str(root), "media", [])
            out = {"ok": True}
        elif action == "run":
            out = await pipeline.run_step(pp, sid, str(body.get("note") or ""))
        elif action == "approve":
            out = await pipeline.approve(pp, sid)
        elif action == "owner":
            out = pipeline.set_owner(pp, sid, str(body.get("worker_id") or ""))
        elif action == "rework":
            out = await pipeline.rework(pp)
        elif action == "fix":
            out = await pipeline.fix_error(pp, sid)
        elif action == "style":
            out = await pipeline.choose_style(pp, str(body.get("style") or ""))
        elif action == "asset_mine":
            out = await asyncio.to_thread(pipeline.asset_mine, pp, str(body.get("rel") or ""))
        else:
            raise HTTPException(404, "没有这个动作")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {**out, "pipeline": await asyncio.to_thread(pipeline.status, pp)}


@router.get("/api/styles")
async def styles_list():
    """出片风格库：内置 styles/ + 主人加的 data/styles/。"""
    from .. import styles
    return [{k: v for k, v in s.items() if k not in ("dir", "frame")} | {"has_frame": bool(s["frame"])}
            for s in styles.all_styles()]


@router.get("/api/styles/{sid}/frame")
async def style_frame(sid: str):
    from .. import styles
    s = styles.get(sid)
    if not s or not s["frame"]:
        raise HTTPException(404, "没有样帧")
    return FileResponse(s["frame"], headers={"Cache-Control": "max-age=3600"})


@router.post("/api/projects/configure")
async def configure_project_api(body: dict):
    try:
        proj = project.configure_project(
            str(body.get("path") or ""),
            str(body.get("kind") or "auto"),
            list(body.get("squad") or []),
            str(body.get("rule_note") or ""),
            str(body.get("trace_mode") or ""),
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    asyncio.create_task(project.refresh_suggestions_bg(proj["path"]))
    return proj


@router.put("/api/projects/trace")
async def update_project_trace_mode(body: dict):
    try:
        return project.set_trace_mode(str(body.get("path") or ""), str(body.get("trace_mode") or "detailed"))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/projects/capture")
async def capture_prototype_shot(body: dict):
    """「图文标书与原型」工作面：对本地 mock 页面或指定网址截取高清 PNG 存入 shots/ 素材篮。"""
    import time as _time
    from ..tools import browser as t_browser
    try:
        root = project.resolve_project(str(body.get("path") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    raw_target = str(body.get("target") or "").strip()
    if not raw_target:
        raise HTTPException(400, "请先指定原型文件或系统网址")
    if re.match(r"^https?://", raw_target, re.I):
        url = raw_target
    else:
        f = project.safe_file(root, raw_target)
        if not f.is_file():
            raise HTTPException(404, "找不到该原型文件")
        url = f.as_uri()
    shots_dir = root / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", str(body.get("name") or "").strip()).strip("-")
    fname = f"{stem or 'shot-' + _time.strftime('%H%M%S')}.png"
    dest = shots_dir / fname
    try:
        p = await t_browser.B.page("proto_shot", notify_open=False)
        await p.set_viewport_size({"width": 1440, "height": 900})
        await p.goto(url, wait_until="domcontentloaded", timeout=20000)
        await asyncio.sleep(0.4)
        await p.screenshot(path=str(dest), full_page=False)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"截图失败：{type(e).__name__}") from e
    events.publish("fs_changed", {"path": str(root), "file": str(dest)})
    return {"rel": f"shots/{fname}", "name": fname}


@router.put("/api/projects/squad")
async def save_project_squad(body: dict):
    try:
        return project.update_squad(str(body.get("path") or ""), list(body.get("squad") or []))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.put("/api/projects/kind")
async def save_project_kind(body: dict):
    try:
        return project.set_project_kind(str(body.get("path") or ""), str(body.get("kind") or "auto"))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/api/projects/browse")
async def browse_project_dirs(path: str = ""):
    return project.browse_dirs(path)


@router.get("/api/projects/tree")
async def project_tree(path: str, sub: str = ""):
    """sub：只要这个子文件夹的一层（前端展开 partial 文件夹时用）"""
    try:
        root = project.resolve_project(path)
        tree = await asyncio.to_thread(project.scan_tree, root, sub=sub) if sub else await asyncio.to_thread(project.scan_tree, root)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if sub:
        return {"path": str(root), "sub": sub, "tree": tree}
    return {"path": str(root), "tree": tree, "files": project.flat_files(tree)}


@router.get("/api/projects/file")
async def project_read_file(path: str, rel: str):
    try:
        return project.read_text_file(path, rel)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


def _change_base(path: str, task: str) -> tuple[Path, str]:
    from .. import codechange
    root = project.resolve_project(path)
    base = ((db.task(task) or {}).get("code_base") or "") if task else ""
    if not base:  # 没指定哪件事：和最近一次提交比，就是全部没提交的改动
        base = (codechange._git(root, "rev-parse", "HEAD^{tree}") or "").strip()
    return root, base


@router.put("/api/projects/resident")
async def set_resident(body: dict):
    """输入框选择器：选一个队员驻场，或选回 Yip 派活（yip）。"""
    from .. import resident
    try:
        pp = str(project.resolve_project(str(body.get("path") or "")))
        out = {}
        if "worker_id" in body:
            out["resident_worker"] = resident.set_choice(pp, str(body.get("worker_id") or ""))
        if "model" in body:  # 驻场时临时换模型，下一轮生效
            out["resident_model"] = resident.set_model(pp, str(body.get("model") or ""))
        if "autorun" in body:  # 做完为止：关掉时把这一趟报一句
            from .. import autorun
            cur = (resident.active(pp) or [None])[0]
            if body.get("autorun"):
                await asyncio.to_thread(autorun.turn_on, pp, cur["id"] if cur else "")
                out["started"] = bool(cur) and await autorun.kick(pp, cur["id"])
            else:
                autorun.stop(pp, cur["id"], autorun.OFF) if cur else autorun.turn_off(pp)
            out["autorun"] = autorun.is_on(pp)
        return out
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/api/projects/plan")
async def project_plan(path: str):
    """右栏「计划」：阶段、替你定的事；kid 是正在驻场的那一轮，界面拿它看「正在想 / 正在写」"""
    from .. import plan, resident
    try:
        pp = str(project.resolve_project(path))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    d = plan.load(pp)
    if any(st.get("status") == "done" and not st.get("summary") and not st.get("did") for st in d["stages"]):
        turns = {}
        for m in db.q("SELECT content, meta, created_at FROM messages WHERE project_path=? "
                      "AND json_extract(meta,'$.kind')='turn' AND json_extract(meta,'$.commit') IS NOT NULL", (pp,)):
            turns[str((m.get("meta") or {}).get("commit") or "")] = {"content": m["content"], "at": m["created_at"]}
        d = plan.fill_from_turns(d, turns)
    disp = _dispatch_plan(pp)
    if disp and (disp["live"] or not d["stages"] or disp["updated_at"] > d["updated_at"]):
        return disp
    cur = (resident.active(pp, d["worker_id"] or None) or resident.active(pp) or [None])[0]
    kid = resident.kid_of(cur) if cur else None
    live = bool(kid and kid["status"] not in db.TERMINAL)
    return {**d, "kid": kid["id"] if kid else "", "live": live, "note": (kid or {}).get("note") or ""}


def _dispatch_plan(pp: str) -> dict | None:
    """这个项目里最近一件拆成两块以上的派活：在跑的优先"""
    from .. import plan
    from ..workers import registry
    mains = db.q("SELECT * FROM tasks WHERE parent_id IS NULL AND project_path=? AND COALESCE(kind,'')='' "
                 "ORDER BY (status IN ('done','failed','cancelled')), updated_at DESC LIMIT 5", (pp,))
    for m in mains:
        kids = [k for k in db.children(m["id"]) if k["status"] != "cancelled"]
        if len(kids) < 2:
            continue
        names = {k["worker_id"]: (registry.get(k["worker_id"]).name if registry.get(k["worker_id"]) else k["worker_id"])
                 for k in kids if k.get("worker_id")}
        out = plan.from_dispatch(m, kids, names)
        doing = next((k for k in kids if k["status"] not in db.TERMINAL and k["status"] in ("running", "waiting", "active")), None)
        return {**out, "kid": doing["id"] if doing else "", "live": m["status"] not in db.TERMINAL,
                "note": (doing or {}).get("note") or ""}
    return None


@router.get("/api/projects/suggest")
async def project_suggest(path: str):
    """驻场输入框的灰字建议：队员停下后替主人想的下一句，按 Tab 填进去"""
    from .. import plan, suggest
    try:
        pp = str(project.resolve_project(path))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    left = [s["title"] for s in plan.load(pp)["stages"] if s.get("status") != "done"]
    return await suggest.for_project(pp, left)


@router.post("/api/projects/plan/revise")
async def project_plan_revise(body: dict):
    """主人改一条替他定的事：记下来，并作为一句话交给驻场队员（在干活就排到下一轮）"""
    from .. import plan, resident
    try:
        pp = str(project.resolve_project(str(body.get("path") or "")))
        text = str(body.get("text") or "").strip()
        if not text:
            raise ValueError("写一下改成什么")
        said = plan.revise(pp, int(body.get("index") or 0), text)
        wid = plan.load(pp)["worker_id"] or resident.choice(pp, project.project_kind(pp))
        if wid == resident.YIP:
            raise ValueError("先在输入框选一个队员驻场")
        return await resident.say(said, pp=pp, wid=wid, shown=f"改一下：{text}")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/projects/compact")
async def project_compact(body: dict):
    """手动触发驻场上下文压缩接力，释放外部队员旧会话并保留摘要。"""
    from .. import resident
    try:
        pp = str(project.resolve_project(str(body.get("path") or "")))
        wid = str(body.get("worker_id") or "")
        focus = str(body.get("focus") or "")
        res = await resident.compact(pp, wid=wid, focus=focus)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if res.get("ok"):
        events.message(
            None, "assistant",
            f"已压缩 {res['worker_name']} 的上下文（{res['turns']} 轮 → 新会话接力），下一句轻装接着做。",
            project_path=pp, kind="chat",
        )
    return res


@router.get("/api/projects/changes")
async def project_changes(path: str, task: str = "", commit: str = ""):
    """这件事（task）、某一次提交（commit，计划里一段的改动）或全部没提交的改动：改了哪些文件、各加减几行。"""
    from .. import codechange
    if commit:
        try:
            root = project.resolve_project(path)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        a, b = await asyncio.to_thread(codechange.commit_trees, root, commit)
        files = await asyncio.to_thread(codechange.tree_changes, root, a, b) if b else []
        return {"files": files, "repo": bool(b), "task": "", "commit": commit}
    try:
        root, base = await asyncio.to_thread(_change_base, path, task)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    files = await asyncio.to_thread(codechange.changes, root, base, use_cache=True) if base else []
    return {"files": files, "repo": bool(base), "task": task}


@router.get("/api/projects/diff")
async def project_diff(path: str, rel: str, task: str = "", commit: str = ""):
    from .. import codechange
    if commit:
        try:
            root = project.resolve_project(path)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        a, b = await asyncio.to_thread(codechange.commit_trees, root, commit)
        return {"rel": rel, "diff": await asyncio.to_thread(codechange.tree_diff, root, a, b, rel, limit=60000) if b else ""}
    try:
        root, base = await asyncio.to_thread(_change_base, path, task)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"rel": rel, "diff": await asyncio.to_thread(codechange.file_diff, root, base, rel, use_cache=True) if base else ""}


@router.put("/api/projects/file")
async def project_write_file(body: dict):
    try:
        exp = body.get("expected_mtime")
        return project.write_text_file(
            str(body.get("path") or ""),
            str(body.get("rel") or ""),
            str(body.get("content") or ""),
            int(exp) if exp is not None else None,
        )
    except PermissionError:
        raise HTTPException(409, "文件刚刚被队友更新了，请先载入最新版本再保存") from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/api/projects/preview")
async def project_office_preview(path: str, rel: str):
    """目录内 Word / Excel / PPT 转 HTML 预览。"""
    from fastapi.responses import HTMLResponse
    from .. import docview
    try:
        root = project.resolve_project(path)
        f = project.safe_file(root, rel)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if not f.is_file():
        _404("文件")
    try:
        out = await asyncio.to_thread(docview.render, f)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, f"打不开：{type(e).__name__}") from e
    if out is None:
        raise HTTPException(415, "这类文件用系统里的应用打开")
    return HTMLResponse(out, headers={"Cache-Control": "no-store"})


@router.get("/site/{tok}/{enc}/{rel:path}")
async def project_site_file(tok: str, enc: str, rel: str):
    """项目里的网页在右栏原样跑：路径放进 URL，相对引用的 js、css、图片都能加载；只给登记过的项目文件夹里的文件。"""
    try:
        root = project.site_root(tok, enc)
        f = project.safe_file(root, rel)
    except PermissionError as e:
        raise HTTPException(401, str(e)) from e
    except ValueError as e:
        raise HTTPException(404, str(e)) from e
    if not f.is_file():
        _404("文件")
    return FileResponse(f, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                    "X-Content-Type-Options": "nosniff"})


@router.get("/api/projects/raw")
async def project_raw_file(path: str, rel: str, request: Request):
    """流式读取目录内图片、PDF、HTML、音视频，原生支持 HTTP Range 分段拖动。"""
    import mimetypes
    try:
        root = project.resolve_project(path)
        f = project.safe_file(root, rel)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if not f.is_file():
        _404("文件")
    mime, _ = mimetypes.guess_type(str(f))
    mime = mime or "application/octet-stream"
    rng = request.headers.get("range")
    file_size = f.stat().st_size
    if not rng or not rng.startswith("bytes="):
        return FileResponse(f, media_type=mime, headers={"Accept-Ranges": "bytes", "Cache-Control": "no-store"})
    spec = rng[6:].split(",")[0].strip()
    s_part, _, e_part = spec.partition("-")
    try:
        start = int(s_part) if s_part else max(0, file_size - int(e_part))
        end = int(e_part) if (e_part and s_part) else file_size - 1
    except ValueError:
        raise HTTPException(416, "范围无效") from None
    if start >= file_size or end < start:
        raise HTTPException(416, "范围无效")
    end = min(end, file_size - 1)
    length = end - start + 1

    def iter_chunk():
        with open(f, "rb") as fp:
            fp.seek(start)
            left = length
            while left > 0:
                buf = fp.read(min(65536, left))
                if not buf:
                    break
                left -= len(buf)
                yield buf

    return StreamingResponse(
        iter_chunk(),
        status_code=206,
        media_type=mime,
        headers={
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(length),
            "Cache-Control": "no-store",
        },
    )


@router.post("/api/projects/reveal")
async def project_reveal(body: dict):
    try:
        root = project.resolve_project(str(body.get("path") or ""))
        rel = str(body.get("rel") or "").strip()
        target = project.safe_file(root, rel) if rel else root
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if not target.exists():
        _404("文件")
    if sys.platform == "darwin":
        if body.get("open"):
            subprocess.Popen(["open", str(target)])
        elif target.is_file():
            subprocess.Popen(["open", "-R", str(target)])
        else:
            subprocess.Popen(["open", str(target)])
    return {"ok": True, "path": str(target)}


@router.post("/api/projects/import")
async def project_import_files(
    path: str = Form(...),
    target_dir: str = Form(""),
    rels: list[str] = Form(default=[]),
    files: list[UploadFile] = File(...),
):
    """拖入或粘贴上传文件/文件夹进项目目录，重名自动编号。"""
    added: list[dict] = []
    try:
        root = project.resolve_project(path)
        for idx, up in enumerate(files):
            rel_name = (rels[idx] if idx < len(rels) and rels[idx] else None) or up.filename or "未命名文件"
            _, dest = project.prepare_upload_dest(str(root), rel_name, target_dir=target_dir)
            size = 0
            with dest.open("wb") as out:
                while True:
                    chunk = await up.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    size += len(chunk)
            await up.close()
            added.append({"rel": dest.relative_to(root).as_posix(), "name": dest.name, "dir": False, "size": size})
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except OSError as e:
        raise HTTPException(500, f"写入文件失败：{e}") from e
    if added:
        events.publish("fs_changed", {"path": str(root)})
    return {"items": added}


@router.post("/api/projects/paste")
async def project_paste_files(body: dict):
    """把本机剪贴板（或显式传入 sources）里的文件/文件夹复制到项目目录。"""
    raw_path = str(body.get("path") or "")
    target_dir = str(body.get("target_dir") or "")
    sources = body.get("sources")
    if sources is None:
        sources = await asyncio.to_thread(project.clipboard_file_paths)
    if not isinstance(sources, list) or not sources:
        return {"items": [], "empty": True}
    try:
        root = project.resolve_project(raw_path)
        added = await asyncio.to_thread(project.copy_paths_into, str(root), [str(x) for x in sources], target_dir=target_dir)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except OSError as e:
        raise HTTPException(500, f"复制文件失败：{e}") from e
    if added:
        events.publish("fs_changed", {"path": str(root)})
    return {"items": added, "empty": len(added) == 0}


@router.post("/api/projects/mkdir")
async def project_mkdir(body: dict):
    try:
        root = project.resolve_project(str(body.get("path") or ""))
        res = project.create_folder(str(root), str(body.get("name") or ""), parent=str(body.get("parent") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except OSError as e:
        raise HTTPException(500, f"新建文件夹失败：{e}") from e
    events.publish("fs_changed", {"path": str(root)})
    return res


@router.post("/api/projects/rename")
async def project_rename(body: dict):
    try:
        root = project.resolve_project(str(body.get("path") or ""))
        res = project.rename_entry(str(root), str(body.get("rel") or ""), str(body.get("name") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except OSError as e:
        raise HTTPException(500, f"重命名失败：{e}") from e
    events.publish("fs_changed", {"path": str(root)})
    return res


@router.get("/api/projects/footprint")
async def project_footprint_api(path: str):
    """删项目前看一眼：几件事、几条对话、是不是还在干活、能不能连文件夹删。"""
    try:
        return project.project_footprint(path)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/projects/remove")
async def project_remove_api(body: dict):
    """删项目：默认只从 Yip 里移除，文件夹不动；trash=true 且是 Yip 建的，文件夹移进废纸篓。"""
    try:
        return await project.delete_project(str(body.get("path") or ""), bool(body.get("trash")))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except OSError as e:
        raise HTTPException(500, f"移到废纸篓失败：{e}") from e


@router.post("/api/projects/delete")
async def project_delete(body: dict):
    try:
        root = project.resolve_project(str(body.get("path") or ""))
        res = project.trash_entry(str(root), str(body.get("rel") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except OSError as e:
        raise HTTPException(500, f"移到废纸篓失败：{e}") from e
    events.publish("fs_changed", {"path": str(root)})
    return res


@router.get("/api/projects/annotations")
async def project_list_annotations(path: str, rel: str = ""):
    from .. import annotations
    try:
        return {"items": annotations.list_items(path, rel)}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/projects/annotations")
async def project_add_annotation(body: dict):
    from .. import annotations
    try:
        item = annotations.add_item(
            str(body.get("path") or ""),
            str(body.get("rel") or ""),
            quote=str(body.get("quote") or ""),
            comment=str(body.get("comment") or ""),
            anchor=str(body.get("anchor") or ""),
            before=str(body.get("before") or ""),
            after=str(body.get("after") or ""),
        )
        return {"item": item}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.patch("/api/projects/annotations/{aid}")
async def project_update_annotation(aid: str, body: dict):
    from .. import annotations
    try:
        item = annotations.update_item(
            str(body.get("path") or ""),
            str(body.get("rel") or ""),
            aid,
            comment=body.get("comment") if "comment" in body else None,
            status=body.get("status") if "status" in body else None,
        )
        return {"item": item}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.delete("/api/projects/annotations/{aid}")
async def project_delete_annotation(aid: str, path: str, rel: str):
    from .. import annotations
    try:
        ok = annotations.delete_item(path, rel, aid)
        return {"ok": ok}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/projects/annotations/handoff")
async def project_handoff_annotations(body: dict):
    """把当前文件所有待处理批注打包成结构化修改指令，并标为 sent（已交办）。"""
    from .. import annotations
    raw_path = str(body.get("path") or "")
    rel = str(body.get("rel") or "")
    ids = body.get("ids") if isinstance(body.get("ids"), list) else None
    try:
        changed = annotations.mark_sent(raw_path, rel, ids)
        if not changed:
            raise ValueError("没有待处理的批注")
        prompt = annotations.build_handoff_prompt(rel, changed)
        return {"count": len(changed), "prompt": prompt, "items": changed}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/projects/annotations/clear")
async def project_clear_annotations(body: dict):
    from .. import annotations
    try:
        n = annotations.clear_items(
            str(body.get("path") or ""),
            str(body.get("rel") or ""),
            mode=str(body.get("mode") or "resolved"),
        )
        return {"count": n}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


def _office_target(body_or_path, rel: str | None = None, *, pdf: bool = False) -> tuple[Path, Path]:
    """pdf=True 的接口（看原件、看大纲）也收 PDF；改字、批注写回这些只认 Office"""
    raw = body_or_path if rel is not None else str(body_or_path.get("path") or "")
    r = rel if rel is not None else str(body_or_path.get("rel") or "")
    try:
        root = project.resolve_project(raw)
        f = project.safe_file(root, r)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if not f.is_file():
        _404("文件")
    from .. import officetext
    if f.suffix.lower() not in officetext.OFFICE_EXT and not (pdf and f.suffix.lower() == ".pdf"):
        raise HTTPException(400, "只支持 Word / PPT / Excel" + (" / PDF" if pdf else ""))
    return root, f


@router.get("/api/projects/office/raw")
async def project_office_raw(path: str, rel: str):
    """原件字节，给前端的 docx-preview / pptx-renderer 渲染；带 mtime 让前端判断要不要重渲"""
    from fastapi.responses import Response
    _root, f = _office_target(path, rel, pdf=True)
    data = await asyncio.to_thread(f.read_bytes)
    return Response(data, media_type="application/octet-stream",
                    headers={"Cache-Control": "no-store", "X-Mtime": str(int(f.stat().st_mtime * 1000))})


@router.post("/api/projects/office/edit")
async def project_office_edit(body: dict):
    """人在预览里双击改字：按原文定位，只换这几个字，样式不动；文件被别人改过就不写"""
    from .. import officetext
    root, f = _office_target(body)
    expected = body.get("expected_mtime")
    cur = int(f.stat().st_mtime * 1000)
    if expected is not None and abs(cur - int(expected)) > 50:
        return {"conflict": True, "mtime": cur, "results": [], "changed": 0}
    edits = [e for e in (body.get("edits") or []) if isinstance(e, dict)]
    if not edits:
        raise HTTPException(400, "没有要改的内容")
    busy = project.mark_write_start(f, "owner", None)
    if busy:
        raise HTTPException(409, busy.split("，")[0] + "，等他写完再改")
    try:
        res = await asyncio.to_thread(officetext.edit_file, f, edits)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"保存失败：{type(e).__name__}") from e
    finally:
        project.mark_write_end(f, "owner")
    events.publish("fs_changed", {"path": str(root), "file": str(f)})
    return {**res, "conflict": False, "mtime": int(f.stat().st_mtime * 1000)}


@router.get("/api/projects/office/comments")
async def project_office_comments(path: str, rel: str):
    """Word 里用 Word / WPS 写的原生批注"""
    from .. import officetext
    _root, f = _office_target(path, rel)
    if f.suffix.lower() != ".docx":
        return {"items": []}
    try:
        return {"items": await asyncio.to_thread(officetext.word_comments, f)}
    except Exception:  # noqa: BLE001  读不出来不挡预览
        return {"items": []}


@router.get("/api/projects/office/grid")
async def project_office_grid(path: str, rel: str):
    """Excel 表格视图：显示计算后的值，没缓存的公式标出来"""
    from .. import officetext
    _root, f = _office_target(path, rel)
    if f.suffix.lower() not in (".xlsx", ".xlsm"):
        raise HTTPException(400, "只有 Excel 有表格视图")
    try:
        return {"sheets": await asyncio.to_thread(officetext.xlsx_grid, f), "mtime": int(f.stat().st_mtime * 1000)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, f"打不开：{type(e).__name__}") from e


@router.post("/api/projects/office/comments/import")
async def project_office_import_comments(body: dict):
    """把 Word / WPS 里别人写的批注收进批注栏，一起交给队员改"""
    from .. import annotations, officetext
    root, f = _office_target(body)
    if f.suffix.lower() != ".docx":
        return {"count": 0}
    try:
        items = await asyncio.to_thread(officetext.word_comments, f)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, f"读不出批注：{type(e).__name__}") from e
    return {"count": annotations.import_word(str(root), str(body.get("rel") or ""), items)}


@router.post("/api/projects/office/comments/export")
async def project_office_export_comments(body: dict):
    """把 Yip 里的批注写成 Word 原生批注，发给别人用 Word / WPS 打开能看到"""
    from .. import annotations, officetext, soul
    root, f = _office_target(body)
    if f.suffix.lower() != ".docx":
        raise HTTPException(400, "只有 Word 能写原生批注")
    items = [x for x in annotations.list_items(str(root), str(body.get("rel") or "")) if x.get("status") != "resolved"]
    ids = body.get("ids")
    if isinstance(ids, list) and ids:
        items = [x for x in items if x.get("id") in ids]
    items = [x for x in items if not x.get("word_id")]
    if not items:
        raise HTTPException(400, "没有要写进 Word 的批注")
    author = str(soul.card().get("call_me") or "").strip() or "Yip"
    busy = project.mark_write_start(f, "owner", None)
    if busy:
        raise HTTPException(409, busy.split("，")[0] + "，等他写完再导出")
    try:
        res = await asyncio.to_thread(officetext.add_word_comments, f, [
            {"quote": x.get("quote") or "", "comment": x.get("comment") or "", "where": x.get("anchor") or "",
             "before": x.get("before") or "", "after": x.get("after") or ""} for x in items], author)
    finally:
        project.mark_write_end(f, "owner")
    for x, r in zip(items, res):
        if r.get("ok"):
            annotations.set_word_id(str(root), str(body.get("rel") or ""), x["id"], r["word_id"])
    events.publish("fs_changed", {"path": str(root), "file": str(f)})
    ok = sum(1 for r in res if r.get("ok"))
    return {"count": ok, "failed": [{"comment": x.get("comment", "")[:40], "error": r.get("error")}
                                    for x, r in zip(items, res) if not r.get("ok")]}


@router.get("/api/projects/office/outline")
async def project_office_outline(path: str, rel: str):
    """每段文字和位置：前端拿它把划选的字对回原文，给批注配位置"""
    from .. import officetext
    _root, f = _office_target(path, rel, pdf=True)
    fn = officetext.pdf_outline if f.suffix.lower() == ".pdf" else officetext.outline
    try:
        return {"items": await asyncio.to_thread(fn, f, 5000),
                "mtime": int(f.stat().st_mtime * 1000)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, f"打不开：{type(e).__name__}") from e


# ---------- 服务：左栏「服务」那一块（server/services.py） ----------

def _svc_root(path: str) -> str:
    try:
        return str(project.resolve_project(path))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/api/projects/services")
async def project_services(path: str):
    from .. import services
    pp = _svc_root(path)
    return {"services": await asyncio.to_thread(services.overview, pp)}


@router.post("/api/projects/services/{action}")
async def project_service_action(action: str, body: dict):
    """start / stop / restart / save / remove / lan（让局域网访问，on 开关）/ free（结束占着端口的那个进程）"""
    from .. import services
    pp = _svc_root(str(body.get("path") or ""))
    sid = str(body.get("id") or "")
    try:
        if action == "start":
            return await services.start(pp, sid)
        if action == "stop":
            return await services.stop(pp, sid)
        if action == "restart":
            return await services.restart(pp, sid)
        if action == "save":
            return await asyncio.to_thread(services.upsert, pp, body)
        if action == "remove":
            await asyncio.to_thread(services.remove, pp, sid)
            return {"ok": True}
        if action == "lan":
            return await services.set_lan(pp, sid, bool(body.get("on")))
        if action == "free":
            await asyncio.to_thread(services.kill_port_owner, int(body.get("pid") or 0), int(body.get("port") or 0))
            return {"ok": True}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    raise HTTPException(404, "没有这个动作")


@router.get("/api/projects/services/log")
async def project_service_log(path: str, id: str, lines: int = 60):
    from .. import services
    pp = _svc_root(path)
    return {"log": await asyncio.to_thread(services.log_tail, pp, id, max(1, min(lines, 400)))}
