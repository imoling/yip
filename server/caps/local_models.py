# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""本机模型管理：先找（Yip 自己的目录 → 本机其他应用/技能目录），SHA256 校验过就原地引用，找不到再装。

管理对象：
- sensevoice：语音识别 SenseVoice-Small int8 + tokens（约 228 MB）
- silero_vad：边听边断句（约 2 MB）
- speaker_diarization：离线说话人分离与声纹提取（约 38 MB）
- bge_small_zh：中文语义向量 bge-small-zh-v1.5（约 95 MB）
- ollama：本机 Ollama 服务与模型硬件评估（按内存判断 14B 4-bit 跑不跑得动）
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import httpx

from .. import db


@dataclass(frozen=True)
class FileSpec:
    name: str
    sha256: str = ""
    url: str = ""


@dataclass(frozen=True)
class LocalModelSpec:
    id: str
    name: str
    cap: str
    note: str
    size_mb: int
    subdir: str
    files: tuple[FileSpec, ...]


SPECS: tuple[LocalModelSpec, ...] = (
    LocalModelSpec(
        id="sensevoice",
        name="语音识别 SenseVoice",
        cap="听",
        note="中英粤日韩离线识别",
        size_mb=228,
        subdir="asr",
        files=(
            FileSpec(
                "sensevoice.int8.onnx",
                "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51",
                "https://hf-mirror.com/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main/model.int8.onnx",
            ),
            FileSpec(
                "sensevoice.tokens.txt",
                "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc",
                "https://hf-mirror.com/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main/tokens.txt",
            ),
        ),
    ),
    LocalModelSpec(
        id="silero_vad",
        name="分句 silero VAD",
        cap="听",
        note="边听边断句",
        size_mb=2,
        subdir="asr",
        files=(
            FileSpec(
                "silero_vad.onnx",
                "a35ebf52fd3ce5f1469b2a36158dba761bc47b973ea3382b3186ca15b1f5af28",
                "https://hf-mirror.com/csukuangfj/silero-vad/resolve/main/silero_vad.onnx",
            ),
        ),
    ),
    LocalModelSpec(
        id="speaker_diarization",
        name="说话人分离",
        cap="听 · 分清谁说的",
        note="逐字稿区分说话人并认熟人",
        size_mb=38,
        subdir="speaker",
        files=(
            FileSpec(
                "3dspeaker_eres2net_zh.onnx",
                "",
                "https://hf-mirror.com/csukuangfj/speaker-embedding-models/resolve/main/3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx",
            ),
            FileSpec(
                "pyannote_segmentation.onnx",
                "",
                "https://hf-mirror.com/csukuangfj/sherpa-onnx-pyannote-segmentation-3-0/resolve/main/model.onnx",
            ),
        ),
    ),
    LocalModelSpec(
        id="bge_small_zh",
        name="中文向量 bge-small",
        cap="按意思搜听到的",
        note="不装只能按字面搜",
        size_mb=95,
        subdir="embed",
        files=(
            FileSpec(
                "bge-small-zh-v1.5.onnx",
                "",
                "https://hf-mirror.com/Xenova/bge-small-zh-v1.5/resolve/main/onnx/model_quantized.onnx",
            ),
            FileSpec(
                "tokenizer.json",
                "",
                "https://hf-mirror.com/Xenova/bge-small-zh-v1.5/resolve/main/tokenizer.json",
            ),
        ),
    ),
)

BY_ID = {s.id: s for s in SPECS}

# 后台下载进度：{model_id: {"state": "downloading"|"paused"|"error", "progress": 0..100, "error": "", "cancel": Event}}
_DOWNLOADS: dict[str, dict] = {}
# SHA256 结果按 (path, mtime_ns, size) 缓存，避免每次打开设置重复扫 230 MB 文件
_SHA_CACHE: dict[tuple[str, int, int], str] = {}


def own_models_root() -> Path:
    """Yip 自己管理的模型根目录。测试或自定义 SA_DATA_DIR 时跟 DATA_DIR 走，冻结版放 Application Support。"""
    env = os.environ.get("SA_MODELS_DIR")
    if env:
        return Path(env).expanduser().resolve()
    if os.environ.get("SA_DATA_DIR") or "PYTEST_CURRENT_TEST" in os.environ:
        return db.DATA_DIR / "models"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "cn.imoling.yip" / "models"
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "cn.imoling.yip" / "models"
    return db.DATA_DIR / "models"


def external_asr_dirs() -> list[tuple[str, Path]]:
    """本机其他应用或技能里现成的 ASR 模型目录：(来源名称, 目录路径)。"""
    extra = os.environ.get("SA_EXTERNAL_MODEL_DIRS")
    if extra is not None:
        if not extra.strip():
            return []
        return [("外部共享目录", Path(p).expanduser()) for p in extra.split(os.pathsep) if p.strip()]
    if "PYTEST_CURRENT_TEST" in os.environ:
        return []
    home = Path.home()
    return [
        ("iML Markdown Editor", home / "Library" / "Application Support" / "iML Markdown Editor" / "asr" / "models"),
        ("本机转写技能", home / ".agents" / "skills" / "local-asr" / "models"),
        ("本机转写技能", home / ".Codex" / "skills" / "local-asr" / "models"),
        ("本机模型库", home / "Models" / "asr"),
    ]


def external_sherpa_runtimes() -> list[Path]:
    """查找本机已有的 sherpa-onnx-node 运行时入口 sherpa-onnx.js。"""
    if "PYTEST_CURRENT_TEST" in os.environ and not os.environ.get("SA_ALLOW_REAL_ASR"):
        return []
    home = Path.home()
    roots = [
        own_models_root() / "runtime",
        home / ".agents" / "skills" / "local-asr" / "runtime",
        home / ".Codex" / "skills" / "local-asr" / "runtime",
        home / "Library" / "Application Support" / "iML Markdown Editor" / "asr" / "runtime",
    ]
    out: list[Path] = []
    for r in roots:
        if not r.is_dir():
            continue
        # 支持 runtime/1.13.8/sherpa-onnx-node/sherpa-onnx.js 或直接 runtime/sherpa-onnx-node/sherpa-onnx.js
        direct = r / "sherpa-onnx-node" / "sherpa-onnx.js"
        if direct.is_file():
            out.append(direct)
        for sub in sorted((p for p in r.iterdir() if p.is_dir()), key=lambda x: x.name, reverse=True):
            js = sub / "sherpa-onnx-node" / "sherpa-onnx.js"
            if js.is_file():
                out.append(js)
    return out


def _sha256_ok(path: Path, expected: str) -> bool:
    if not path.is_file():
        return False
    if not expected or os.environ.get("SA_SKIP_MODEL_SHA") == "1":
        return path.stat().st_size > 0
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    digest = _SHA_CACHE.get(key)
    if not digest:
        h = hashlib.sha256()
        with path.open("rb") as f:
            while chunk := f.read(1024 * 1024):
                h.update(chunk)
        digest = h.hexdigest()
        _SHA_CACHE[key] = digest
    return digest.lower() == expected.lower()


def locate(model_id: str) -> dict:
    """查找单个本机模型，返回状态字典。"""
    spec = BY_ID[model_id]
    own_dir = own_models_root() / spec.subdir
    if all(_sha256_ok(own_dir / f.name, f.sha256) for f in spec.files):
        return {
            "id": spec.id,
            "name": spec.name,
            "cap": spec.cap,
            "note": spec.note,
            "size_mb": spec.size_mb,
            "state": "installed",
            "source": "own",
            "where": "Yip 本机模型目录",
            "dir": str(own_dir),
            "removable": True,
        }

    # 在本机其他应用里找（目前主要是 ASR 和 embed）
    candidates = list(external_asr_dirs())
    if spec.subdir != "asr" and "PYTEST_CURRENT_TEST" not in os.environ:
        candidates.append(("本机模型库", Path.home() / "Models" / spec.subdir))
    for label, ext_dir in candidates:
        if ext_dir.is_dir() and all(_sha256_ok(ext_dir / f.name, f.sha256) for f in spec.files):
            return {
                "id": spec.id,
                "name": spec.name,
                "cap": spec.cap,
                "note": spec.note,
                "size_mb": spec.size_mb,
                "state": "shared",
                "source": "external",
                "where": f"用 {label} 里那份",
                "dir": str(ext_dir),
                "removable": False,
            }

    dl = _DOWNLOADS.get(spec.id)
    if dl and dl.get("state") in ("downloading", "paused", "error"):
        return {
            "id": spec.id,
            "name": spec.name,
            "cap": spec.cap,
            "note": spec.note,
            "size_mb": spec.size_mb,
            "state": dl["state"],
            "progress": dl.get("progress", 0),
            "error": dl.get("error", ""),
            "source": "none",
            "where": f"正在下载 {dl.get('progress', 0)}%" if dl["state"] == "downloading" else (dl.get("error") or "已暂停"),
            "dir": "",
            "removable": False,
        }

    return {
        "id": spec.id,
        "name": spec.name,
        "cap": spec.cap,
        "note": spec.note,
        "size_mb": spec.size_mb,
        "state": "missing",
        "source": "none",
        "where": spec.note,
        "dir": "",
        "removable": False,
    }


def machine_memory_gb() -> int:
    """获取本机物理内存（GB），用来判断本地视觉/对话大模型跑不跑得动。"""
    if sys.platform == "darwin":
        try:
            out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=2).strip()
            return round(int(out) / (1024 ** 3))
        except Exception:  # noqa: BLE001
            return 16
    return 16


def can_run_llm_params_b(params_b: float) -> tuple[bool, str]:
    """按本机内存判断 4-bit 量化大模型能不能流畅跑（24 GB 机器上限 14B）。"""
    mem = machine_memory_gb()
    limit = 14.0 if mem >= 22 else (8.0 if mem >= 14 else 4.0)
    if params_b <= limit:
        return True, f"{mem} GB 内存跑得动"
    return False, "这台电脑跑不动"


def ollama_status() -> dict:
    """检测本机 Ollama 安装与运行状态。"""
    if "PYTEST_CURRENT_TEST" in os.environ and not os.environ.get("SA_TEST_OLLAMA"):
        return {"id": "ollama", "name": "Ollama", "cap": "本机大脑、看图", "installed": False, "running": False,
                "path": "", "models": [], "state": "missing", "where": "还没装 Ollama"}
    bin_path = shutil.which("ollama") or next(
        (p for p in ("/opt/homebrew/bin/ollama", "/usr/local/bin/ollama") if Path(p).is_file()), ""
    )
    if not bin_path:
        return {"id": "ollama", "name": "Ollama", "cap": "本机大脑、看图", "installed": False, "running": False,
                "path": "", "models": [], "state": "missing", "where": "还没装 Ollama"}
    running = False
    models: list[str] = []
    try:
        with httpx.Client(timeout=1.2, trust_env=False) as c:
            r = c.get("http://127.0.0.1:11434/api/tags")
            if r.status_code == 200:
                running = True
                models = [str(m.get("name") or "") for m in (r.json().get("models") or []) if m.get("name")]
    except Exception:  # noqa: BLE001
        running = False
    return {
        "id": "ollama",
        "name": "Ollama",
        "cap": "本机大脑、看图",
        "installed": True,
        "running": running,
        "path": bin_path,
        "models": models,
        "state": "running" if running else "stopped",
        "where": f"已开 · {len(models)} 个模型" if running else bin_path,
    }


async def start_ollama() -> dict:
    st = ollama_status()
    if not st["installed"]:
        return {"ok": False, "error": "这台电脑还没装 Ollama"}
    if st["running"]:
        return {"ok": True}
    subprocess.Popen([st["path"], "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    for _ in range(12):
        await asyncio.sleep(0.4)
        if ollama_status()["running"]:
            return {"ok": True}
    return {"ok": False, "error": "Ollama 没拉起来，去终端看一眼 ollama serve"}


def disk_summary() -> dict:
    root = own_models_root()
    used = 0
    if root.is_dir():
        for p in root.rglob("*"):
            if p.is_file():
                used += p.stat().st_size
    probe = root if root.exists() else Path.home()
    free = shutil.disk_usage(probe).free
    return {
        "root": str(root),
        "used_bytes": used,
        "free_bytes": free,
        "used_human": _fmt_bytes(used),
        "free_human": _fmt_bytes(free),
        "memory_gb": machine_memory_gb(),
    }


def _fmt_bytes(n: int) -> str:
    if n < 1024 * 1024:
        return f"{max(0, round(n / 1024))} KB"
    if n < 1024 ** 3:
        return f"{n / (1024 ** 2):.0f} MB"
    return f"{n / (1024 ** 3):.1f} GB"


def list_all() -> dict:
    items = [locate(s.id) for s in SPECS]
    ol = ollama_status()
    ok_7b, why_7b = can_run_llm_params_b(7)
    ok_32b, why_32b = can_run_llm_params_b(32)
    return {
        "disk": disk_summary(),
        "models": items,
        "ollama": ol,
        "vision_recommendations": [
            {"model": "qwen2.5vl:7b", "size_mb": 6000, "can_run": ok_7b, "note": why_7b},
            {"model": "qwen2.5vl:32b", "size_mb": 20000, "can_run": ok_32b, "note": why_32b},
        ],
    }


async def install_model(model_id: str) -> dict:
    """启动后台断点续传下载；本机已有的直接返回无需下载。"""
    if model_id not in BY_ID:
        return {"ok": False, "error": f"未知本机模型：{model_id}"}
    cur = locate(model_id)
    if cur["state"] in ("installed", "shared"):
        return {"ok": True, "already": True, "item": cur}
    dl = _DOWNLOADS.get(model_id)
    if dl and dl.get("state") == "downloading":
        return {"ok": True, "downloading": True, "item": cur}

    cancel = asyncio.Event()
    _DOWNLOADS[model_id] = {"state": "downloading", "progress": 0, "error": "", "cancel": cancel}
    asyncio.create_task(_download_worker(model_id, cancel))
    return {"ok": True, "downloading": True, "item": locate(model_id)}


def pause_download(model_id: str) -> dict:
    dl = _DOWNLOADS.get(model_id)
    if dl and dl.get("cancel"):
        dl["cancel"].set()
        dl["state"] = "paused"
    return {"ok": True, "item": locate(model_id)}


def remove_model(model_id: str) -> dict:
    """只允许删除 Yip 自己目录里下载的模型文件，别的应用里的绝不碰。"""
    if model_id not in BY_ID:
        return {"ok": False, "error": f"未知模型：{model_id}"}
    spec = BY_ID[model_id]
    own_dir = own_models_root() / spec.subdir
    removed = False
    for f in spec.files:
        for cand in (own_dir / f.name, own_dir / f"{f.name}.part"):
            if cand.is_file():
                cand.unlink()
                removed = True
    _DOWNLOADS.pop(model_id, None)
    return {"ok": True, "removed": removed, "item": locate(model_id)}


async def _download_worker(model_id: str, cancel: asyncio.Event) -> None:
    spec = BY_ID[model_id]
    dest_dir = own_models_root() / spec.subdir
    dest_dir.mkdir(parents=True, exist_ok=True)
    total_expected = max(1, spec.size_mb * 1024 * 1024)
    done_bytes = 0
    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=True, trust_env=False) as c:
            for f in spec.files:
                target = dest_dir / f.name
                if _sha256_ok(target, f.sha256):
                    done_bytes += target.stat().st_size
                    continue
                part = dest_dir / f"{f.name}.part"
                offset = part.stat().st_size if part.is_file() else 0
                headers = {"Range": f"bytes={offset}-"} if offset > 0 else {}
                async with c.stream("GET", f.url, headers=headers) as resp:
                    if resp.status_code == 416:  # Range 已满
                        part.rename(target)
                        continue
                    resp.raise_for_status()
                    mode = "ab" if resp.status_code == 206 and offset > 0 else "wb"
                    if mode == "wb":
                        offset = 0
                    with part.open(mode) as out:
                        async for chunk in resp.aiter_bytes(256 * 1024):
                            if cancel.is_set():
                                _DOWNLOADS[model_id]["state"] = "paused"
                                return
                            out.write(chunk)
                            done_bytes += len(chunk)
                            pct = min(99, int((done_bytes + offset) * 100 / total_expected))
                            _DOWNLOADS[model_id]["progress"] = pct
                if not _sha256_ok(part, f.sha256):
                    part.unlink(missing_ok=True)
                    raise RuntimeError(f"{f.name} 下载校验未通过")
                part.replace(target)
        _DOWNLOADS.pop(model_id, None)
    except Exception as e:  # noqa: BLE001
        if not cancel.is_set():
            _DOWNLOADS[model_id] = {"state": "error", "progress": 0, "error": f"下载失败：{str(e)[:120]}", "cancel": cancel}
