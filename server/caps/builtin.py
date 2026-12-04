# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""四家内置能力接入 + 本机现成技能扫描：
1. local-sensevoice：本机离线语音转写（SenseVoice + silero VAD，经 sherpa-onnx 运行）
2. xfyun-tts：讯飞超拟人语音合成（cbm01.cn-huabei-1.xf-yun.com，WebSocket HMAC 签名，直连免代理）
3. switchboard：本机 Switchboard（对话、生图、生视频）
4. openai-compat：所有已配置的 OpenAI 兼容服务（对话、看图、生图、语音）

严守隐私规矩：扫描本机现成技能（如 iml-xf-tts）时只检查文件在不在，绝不提前读取里面的密钥；
只有用户点了「接上」调 adopt_discovered() 时才读取并存入 secrets.json。
"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from email.utils import format_datetime
from pathlib import Path
from urllib.parse import urlencode

import httpx

from .. import db
from . import local_models, secrets

XFYUN_HOST = "cbm01.cn-huabei-1.xf-yun.com"
XFYUN_PATH = "/v1/private/mcd9m97e6"
XFYUN_VOICES: list[tuple[str, str, str]] = [
    ("x6_lingxiaoxuan_pro", "聆小璇", "温和女声"),
    ("x6_lingxiaoyue_pro", "聆小玥", "温柔女声"),
    ("x6_lingyuyan_pro", "聆玉言", "知性女声"),
    ("x6_lingxiaoyao_pro", "聆小瑶", "元气甜美"),
    ("x6_lingxiaoxi_pro", "聆小溪", "清澈女声"),
    ("x6_lingxiaoxue_pro", "聆小雪", "柔美女声"),
    ("x6_lingxiaoli_pro", "聆小丽", "亲切女声"),
    ("x6_lingxiaoshan_pro", "聆小珊", "甜美客服"),
    ("x6_lingyouyou_pro", "聆悠悠", "轻松女声"),
    ("x6_lingfeiyi_pro", "聆飞逸", "自然男声"),
    ("x6_lingfeihan_pro", "聆飞瀚", "沉稳男声"),
    ("x6_lingfeichen_pro", "聆飞辰", "青年男声"),
    ("x6_lingfeibo_pro", "聆飞博", "磁性男声"),
    ("x6_daqixuanchuanpiannansheng_mini", "宣传男声", "大气播报"),
]
XFYUN_SPEEDS: list[tuple[int, str]] = [(44, "稍慢"), (52, "标准"), (58, "稍快"), (66, "快")]
XFYUN_VOICE_BY_LABEL = {label: vcn for vcn, label, _ in XFYUN_VOICES}
XFYUN_LABEL_BY_VCN = {vcn: label for vcn, label, _ in XFYUN_VOICES}
XFYUN_GENDER_BY_VCN = {
    vcn: ("male" if ("男" in label or "男" in note) else "female")
    for vcn, label, note in XFYUN_VOICES
}


class CapError(Exception):
    pass


def _find_bin(name: str) -> str | None:
    """找可执行文件：先查 PATH，再兜底扫描常见安装目录（解决 macOS GUI .app 缺 PATH 的问题）。"""
    found = shutil.which(name)
    if found:
        return found
    if os.name == "nt":
        return None
    home = Path.home()
    candidates = [
        Path("/opt/homebrew/bin") / name,
        Path("/usr/local/bin") / name,
        home / ".volta" / "bin" / name,
        home / ".fnm" / "current" / "bin" / name,
        home / ".local" / "bin" / name,
        home / ".asdf" / "shims" / name,
        home / ".mise" / "shims" / name,
    ]
    nvm_dir = home / ".nvm" / "versions" / "node"
    if nvm_dir.is_dir():
        for ver in sorted(nvm_dir.iterdir(), reverse=True):
            candidates.append(ver / "bin" / name)
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    return None


# ---------- 1. 本机 SenseVoice 转写（hear） ----------
_RE_ASR_TAG = re.compile(r"<\|[^|>]*\|>")
_RE_ONLY_FILLER = re.compile(
    r"^[\s，,。\.！？!\?、…~～\-—·]*"
    r"(?:嗯+|啊+|呃+|额+|哦+|噢+|唉+|哎+|诶+|欸+|哈+|呵+|嘶+|哼+|唔+|呜+|喂+|那个|就是|然后|对对对+|好好好+|行行行+|um+|uh+|ah+|er+|hmm+|oh+|mm+)"
    r"[\s，,。\.！？!\?、…~～\-—·]*$",
    re.I,
)
_RE_LEAD_FILLER = re.compile(
    r"^(?:(?:嗯+|啊+|呃+|额+|哦+|噢+|唉+|哎+|诶+|欸+|嘶+|哼+|唔+|那个|就是说|然后的话|就是|然后|um+|uh+|er+|hmm+)[，,、\s]+)+",
    re.I,
)
_RE_MID_FILLER = re.compile(
    r"([，,。；;！？!\?\s]+)(?:嗯+|啊+|呃+|额+|哦+|噢+|唉+|嘶+|哼+|那个|就是说|um+|uh+|er+)(?=[，,。；;！？!\?\s]+)",
    re.I,
)
_RE_STUTTER = re.compile(r"(就是|那个|然后|其实|所以|因为|但是|这个|这样)\1+")


def clean_transcript_text(text: str) -> str:
    """转写文本轻量清洗：去掉 SenseVoice 内部标签、纯噪音/单语气词幻觉、句首句中孤立填充词与口吃重复。"""
    s = _RE_ASR_TAG.sub("", (text or "")).strip()
    if not s:
        return ""
    # 去掉纯标点或极短单字母噪音（常见于空调/键盘底噪引起的 SenseVoice 英文幻觉）
    stripped = re.sub(r"[\s，,。\.！？!\?、…~～\-—·\"'“”‘’()（）\[\]]+", "", s)
    if not stripped:
        return ""
    if len(stripped) <= 2 and re.fullmatch(r"[A-Za-z]+", stripped):
        return ""
    if _RE_ONLY_FILLER.match(s):
        return ""
    s = _RE_STUTTER.sub(r"\1", s)
    s = _RE_LEAD_FILLER.sub("", s).strip()
    s = _RE_MID_FILLER.sub(r"\1", s)
    # 去掉句中孤立语气词后，再清理一次可能露到句首的填充词
    s = _RE_LEAD_FILLER.sub("", s).strip()
    # 收敛多余重复标点与空白
    s = re.sub(r"[，,、]{2,}", "，", s)
    s = re.sub(r"^[，,、。；;\s]+", "", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    if not s or _RE_ONLY_FILLER.match(s):
        return ""
    return s


_NODE_ASR_SCRIPT = r"""
const fs = require('fs');
const path = require('path');
const [runtimeJs, modelDir, vadDir, wavFile, lang] = process.argv.slice(2);
const sherpa = require(runtimeJs);
const SR = 16000;

function readWav(file) {
  const buf = fs.readFileSync(file);
  let at = 12, dataAt = -1, dataLen = 0;
  while (at + 8 <= buf.length) {
    const id = buf.toString('ascii', at, at + 4);
    const len = buf.readUInt32LE(at + 4);
    if (id === 'data') { dataAt = at + 8; dataLen = len; break; }
    at += 8 + len + (len % 2);
  }
  if (dataAt < 0) throw new Error('无效的 wav 文件');
  const n = Math.floor(Math.min(dataLen, buf.length - dataAt) / 2);
  const o = new Float32Array(n);
  for (let i = 0; i < n; i++) o[i] = buf.readInt16LE(dataAt + i * 2) / 32768;
  return o;
}

function hasVoice(arr) {
  if (!arr || arr.length < 400) return false;
  let sum = 0;
  for (let i = 0; i < arr.length; i++) sum += arr[i] * arr[i];
  const rms = Math.sqrt(sum / arr.length);
  return rms >= 0.008;
}

(async () => {
  const rec = new sherpa.OfflineRecognizer({
    featConfig: { sampleRate: SR, featureDim: 80 },
    modelConfig: {
      senseVoice: {
        model: path.join(modelDir, 'sensevoice.int8.onnx'),
        language: (!lang || lang === 'auto') ? '' : lang,
        useInverseTextNormalization: 1,
      },
      tokens: path.join(modelDir, 'sensevoice.tokens.txt'),
      numThreads: 4, provider: 'cpu', debug: 0,
    },
  });
  const vad = new sherpa.Vad({
    sileroVad: {
      model: path.join(vadDir, 'silero_vad.onnx'),
      threshold: 0.52, minSpeechDuration: 0.25, minSilenceDuration: 0.45, maxSpeechDuration: 20, windowSize: 512,
    },
    sampleRate: SR, numThreads: 1, provider: 'cpu', debug: 0,
  }, 120);

  const samples = readWav(wavFile);
  const segments = [];
  const drain = () => {
    while (!vad.isEmpty()) {
      const seg = vad.front(false); vad.pop();
      if (!hasVoice(seg.samples)) continue;
      const s = rec.createStream();
      s.acceptWaveform({ samples: seg.samples, sampleRate: SR });
      rec.decode(s);
      const r = rec.getResult(s);
      const text = (r.text || '').trim();
      if (text) {
        const start = +(seg.start / SR).toFixed(2);
        const end = +((seg.start + seg.samples.length) / SR).toFixed(2);
        segments.push({ start, end, text });
      }
    }
  };
  let n = 0;
  for (let i = 0; i + 512 <= samples.length; i += 512) {
    vad.acceptWaveform(samples.subarray(i, i + 512));
    if (++n % 200 === 0) { drain(); await new Promise(r => setImmediate(r)); }
  }
  vad.flush(); drain();
  // 短语音兜底：仅当能量足够确认有人声时才整段识别，避免底噪幻觉
  if (segments.length === 0 && samples.length > 1600 && hasVoice(samples)) {
    const s = rec.createStream();
    s.acceptWaveform({ samples, sampleRate: SR });
    rec.decode(s);
    const r = rec.getResult(s);
    const text = (r.text || '').trim();
    if (text) segments.push({ start: 0, end: +(samples.length / SR).toFixed(2), text });
  }
  const duration = +(samples.length / SR).toFixed(2);
  console.log(JSON.stringify({ ok: true, duration, segments }));
})().catch(e => {
  console.error(e.message || String(e));
  process.exit(1);
});
"""


def sensevoice_ready() -> tuple[bool, str]:
    sv = local_models.locate("sensevoice")
    vad = local_models.locate("silero_vad")
    if sv["state"] not in ("installed", "shared"):
        return False, "要先装语音识别（228 MB）"
    if vad["state"] not in ("installed", "shared"):
        return False, "缺分句模型 silero VAD（2 MB）"
    if "PYTEST_CURRENT_TEST" in os.environ and os.environ.get("SA_FAKE_ASR") is not None:
        return True, ""
    rts = local_models.external_sherpa_runtimes()
    if not rts:
        return False, "缺本机 sherpa-onnx 运行时"
    if not _find_bin("node"):
        return False, "本机没找到 node 运行时"
    return True, ""


async def to_16k_wav(src: Path, dst: Path) -> None:
    """用 ffmpeg（带轻量语音带通去噪）或 macOS afconvert 把任意音视频抽第一条音轨转成 16kHz 单声道 s16le WAV。"""
    ff = _find_bin("ffmpeg")
    if src.suffix.lower() == ".wav" and not ff:
        shutil.copyfile(src, dst)
        return
    if ff:
        # 优先启用 80Hz-7600Hz 语音带通，滤掉空调/桌面低频轰鸣与高频电流嘶嘶声
        for extra in (["-af", "highpass=f=80,lowpass=f=7600"], []):
            proc = await asyncio.create_subprocess_exec(
                ff, "-v", "error", "-y", "-i", str(src),
                "-map", "0:a:0", *extra, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dst),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            _, err = await asyncio.wait_for(proc.communicate(), 120)
            if proc.returncode == 0 and dst.is_file() and dst.stat().st_size > 44:
                return
            if not extra:
                raise CapError(f"音频转换失败：{err.decode('utf-8', 'ignore')[:160]}")
        return
    afc = _find_bin("afconvert")
    if afc:
        proc = await asyncio.create_subprocess_exec(
            afc, "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(src), str(dst),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        _, err = await asyncio.wait_for(proc.communicate(), 120)
        if proc.returncode == 0:
            return
    raise CapError("本机缺少 ffmpeg，无法转换该音频格式")


async def hear_sensevoice(audio_path: Path, *, lang: str = "auto") -> dict:
    """返回 {"text": str, "duration": float, "segments": [{"start", "end", "text"}], "cost": "免费"}。"""
    if not audio_path.is_file():
        raise CapError(f"找不到音频文件：{audio_path}")
    # 单测隔离钩子：绝不碰真模型
    fake = os.environ.get("SA_FAKE_ASR")
    if fake is not None:
        cleaned = clean_transcript_text(fake) or fake
        return {"text": cleaned, "duration": 1.5, "segments": [{"start": 0.0, "end": 1.5, "text": cleaned}], "cost": "免费"}

    ok, why = sensevoice_ready()
    if not ok:
        raise CapError(f"本机语音识别没准备好：{why}")
    sv = local_models.locate("sensevoice")
    vad = local_models.locate("silero_vad")
    rt_js = local_models.external_sherpa_runtimes()[0]
    node = _find_bin("node") or "node"

    with tempfile.TemporaryDirectory(prefix="yip_asr_") as td:
        wav = Path(td) / "in.wav"
        await to_16k_wav(audio_path, wav)
        script = Path(td) / "run_asr.js"
        script.write_text(_NODE_ASR_SCRIPT, "utf-8")
        proc = await asyncio.create_subprocess_exec(
            node, str(script), str(rt_js), sv["dir"], vad["dir"], str(wav), lang,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(), 300)
        if proc.returncode != 0:
            raise CapError(f"本机转写出错：{err.decode('utf-8', 'ignore').strip()[:180]}")
        lines = [ln for ln in out.decode("utf-8", "replace").splitlines() if ln.strip().startswith("{")]
        if not lines:
            raise CapError("本机转写没有返回结果")
        parsed = json.loads(lines[-1])
        segs = []
        for s in (parsed.get("segments") or []):
            tx = clean_transcript_text(str(s.get("text") or ""))
            if tx:
                segs.append({"start": s.get("start", 0), "end": s.get("end", 0), "text": tx})
        full_text = " ".join(s["text"] for s in segs).strip()
        return {
            "text": full_text,
            "duration": float(parsed.get("duration") or 0.0),
            "segments": segs,
            "cost": "免费",
        }


# ---------- 2. 讯飞超拟人语音合成（speak） ----------
def xfyun_tts_ready() -> tuple[bool, str]:
    sec = secrets.get_service("xfyun-tts")
    missing = [k for k in ("APPID", "APIKey", "APISecret") if not sec.get(k)]
    if missing:
        return False, f"还没填 {'、'.join(missing)}"
    return True, ""


def _xfyun_ws_url(api_key: str, api_secret: str) -> str:
    date = format_datetime(dt.datetime.now(dt.timezone.utc), usegmt=True)
    origin = f"host: {XFYUN_HOST}\ndate: {date}\nGET {XFYUN_PATH} HTTP/1.1"
    sig = base64.b64encode(hmac.new(api_secret.encode("utf-8"), origin.encode("utf-8"), hashlib.sha256).digest()).decode()
    auth_raw = f'api_key="{api_key}", algorithm="hmac-sha256", headers="host date request-line", signature="{sig}"'
    auth = base64.b64encode(auth_raw.encode("utf-8")).decode()
    return f"wss://{XFYUN_HOST}{XFYUN_PATH}?" + urlencode({"authorization": auth, "date": date, "host": XFYUN_HOST})


def clean_speech_text(text: str) -> str:
    """合成前清理不该念出来的符号：链接、路径、代码块、Markdown 符号、多余表情。"""
    t = re.sub(r"```[\s\S]*?```", "", text or "")
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"(?:^|\s)[~/][\w.\-/]+", " ", t)
    t = re.sub(r"[`*_#>~]", "", t)
    t = t.replace("——", "，").replace("—", "，")
    # 去掉常见 Emoji
    t = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", "", t)
    return re.sub(r"\s+", " ", t).strip()


async def speak_xfyun(text: str, out_path: Path, *, voice: str = "", speed: int = 58) -> dict:
    """调讯飞超拟人 WebSocket 合成 MP3，返回 {"path": Path, "duration": float, "voice": str, "cost": str}。"""
    cleaned = clean_speech_text(text)
    if not cleaned:
        raise CapError("没有可朗读的文字")

    # 单测隔离钩子
    if os.environ.get("SA_FAKE_TTS") is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"ID3\x04\x00\x00\x00\x00\x00\x00FAKE_MP3")
        est = max(1.0, round(len(cleaned) / 3.8, 1))
        return {"path": out_path, "duration": est, "voice": voice or "聆小璇", "cost": "¥0.01"}

    ok, why = xfyun_tts_ready()
    if not ok:
        raise CapError(f"讯飞超拟人没接好：{why}")
    sec = secrets.get_service("xfyun-tts")
    vcn = XFYUN_VOICE_BY_LABEL.get(voice, voice) or sec.get("default_vcn") or "x6_lingxiaoxuan_pro"
    spd = int(sec.get("speed") or speed or 58)
    url = _xfyun_ws_url(sec["APIKey"], sec["APISecret"])

    req = {
        "header": {"app_id": sec["APPID"], "status": 2},
        "parameter": {
            "oral": {"oral_level": "mid"},
            "tts": {
                "vcn": vcn, "speed": max(0, min(100, spd)), "volume": 50, "pitch": 50,
                "bgs": 0, "reg": 0, "rdn": 0, "rhy": 0,
                "audio": {"encoding": "lame", "sample_rate": 24000, "channels": 1, "bit_depth": 16, "frame_size": 0},
            },
        },
        "payload": {
            "text": {
                "encoding": "utf8", "compress": "raw", "format": "plain", "status": 2, "seq": 0,
                "text": base64.b64encode(cleaned[:1800].encode("utf-8")).decode(),
            }
        },
    }

    import inspect
    import websockets  # 已在 .venv 与 PyInstaller spec 内置

    audio_chunks: list[bytes] = []
    # 国内接口直连，显式 proxy=None 绕过 macOS 系统代理 / SOCKS 代理
    kw: dict = {"open_timeout": 15, "close_timeout": 5}
    if "proxy" in inspect.signature(websockets.connect).parameters:
        kw["proxy"] = None
    try:
        async with websockets.connect(url, **kw) as ws:
            await ws.send(json.dumps(req))
            while True:
                raw_msg = await asyncio.wait_for(ws.recv(), 45)
                msg = json.loads(raw_msg)
                hdr = msg.get("header") or {}
                code = hdr.get("code", 0)
                if code != 0:
                    raw_m = str(hdr.get("message") or "")
                    if code == 10163:
                        raise CapError(f"当前音色（{vcn}）不在接口支持列表内，请换一个音色再试")
                    if code == 11200:
                        raise CapError(f"账号暂未开通「{XFYUN_LABEL_BY_VCN.get(vcn, vcn)}」或触发限流，请在讯飞控制台开通或换一个已开通音色")
                    raise CapError(f"讯飞超拟人报错（{code}）：{raw_m[:120] or '请检查音色是否开通或密钥是否正确'}")
                b64 = ((msg.get("payload") or {}).get("audio") or {}).get("audio")
                if b64:
                    audio_chunks.append(base64.b64decode(b64))
                if hdr.get("status") == 2:
                    break
    except CapError:
        raise
    except Exception as e:  # noqa: BLE001
        raise CapError(f"讯飞超拟人连不上：{str(e)[:150]}") from e

    raw_audio = b"".join(audio_chunks)
    if not raw_audio:
        raise CapError("讯飞超拟人返回了空音频")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(raw_audio)
    duration = _probe_duration(out_path, fallback_chars=len(cleaned))
    cost = f"¥{max(0.01, round(len(cleaned) * 0.0003, 2)):.2f}"
    return {
        "path": out_path,
        "duration": duration,
        "voice": XFYUN_LABEL_BY_VCN.get(vcn, vcn),
        "cost": cost,
    }


def _probe_duration(audio_path: Path, fallback_chars: int = 10) -> float:
    ffprobe = shutil.which("ffprobe")
    if ffprobe and "PYTEST_CURRENT_TEST" not in os.environ:
        try:
            out = subprocess.check_output(
                [ffprobe, "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", str(audio_path)],
                text=True, timeout=4,
            ).strip()
            return round(max(0.5, float(out)), 1)
        except Exception:  # noqa: BLE001
            pass
    return round(max(1.0, fallback_chars / 3.6), 1)


# ---------- 3. OpenAI 兼容语音（speak / hear 备选） ----------
async def speak_openai(base_url: str, api_key: str, model_and_voice: str, text: str, out_path: Path) -> dict:
    cleaned = clean_speech_text(text)
    if not cleaned:
        raise CapError("没有可朗读的文字")
    model, _, voice = model_and_voice.partition("/")
    model = model or "tts-1"
    voice = voice or "alloy"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    async with httpx.AsyncClient(timeout=60, trust_env=False) as c:
        r = await c.post(
            base_url.rstrip("/") + "/audio/speech",
            json={"model": model, "input": cleaned[:1800], "voice": voice, "response_format": "mp3"},
            headers=headers,
        )
        if r.status_code >= 400:
            raise CapError(f"语音合成失败：HTTP {r.status_code} {r.text[:140]}")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(r.content)
    return {"path": out_path, "duration": _probe_duration(out_path, len(cleaned)), "voice": voice, "cost": ""}


async def hear_openai(base_url: str, api_key: str, model: str, audio_path: Path) -> dict:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    async with httpx.AsyncClient(timeout=120, trust_env=False) as c:
        with audio_path.open("rb") as f:
            r = await c.post(
                base_url.rstrip("/") + "/audio/transcriptions",
                data={"model": model or "whisper-1", "response_format": "verbose_json"},
                files={"file": (audio_path.name, f, "application/octet-stream")},
                headers=headers,
            )
        if r.status_code >= 400:
            raise CapError(f"语音转写失败：HTTP {r.status_code} {r.text[:140]}")
        data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {"text": r.text}
    segs = [
        {"start": round(float(s.get("start") or 0), 2), "end": round(float(s.get("end") or 0), 2), "text": str(s.get("text") or "").strip()}
        for s in (data.get("segments") or []) if str(s.get("text") or "").strip()
    ]
    txt = str(data.get("text") or "").strip() or " ".join(s["text"] for s in segs)
    dur = float(data.get("duration") or (segs[-1]["end"] if segs else 0.0))
    return {"text": txt, "duration": dur, "segments": segs or ([{"start": 0.0, "end": dur, "text": txt}] if txt else []), "cost": ""}


# ---------- 4. 主动发现本机现成技能（严守：不点「接上」绝不读密钥文件！） ----------
def _dismissed_path() -> Path:
    return db.DATA_DIR / "dismissed_skills.json"


def _dismissed() -> set[str]:
    p = _dismissed_path()
    if not p.is_file():
        return set()
    try:
        return set(json.loads(p.read_text("utf-8")))
    except Exception:  # noqa: BLE001
        return set()


def dismiss_discovered(item_id: str) -> None:
    cur = _dismissed()
    cur.add(item_id)
    db.DATA_DIR.mkdir(parents=True, exist_ok=True)
    _dismissed_path().write_text(json.dumps(sorted(cur), ensure_ascii=False), "utf-8")


def discover_local_skills() -> list[dict]:
    """只检查路径存在与否，绝不打开或读取外部配置文件内容！"""
    if "PYTEST_CURRENT_TEST" in os.environ and not os.environ.get("SA_DISCOVER_SKILLS_DIR"):
        return []
    ignored = _dismissed()
    out: list[dict] = []

    custom_root = os.environ.get("SA_DISCOVER_SKILLS_DIR")
    home = Path(custom_root) if custom_root else Path.home()

    # 1. 讯飞超拟人技能 iml-xf-tts（密钥在 ~/.config/xfyun/tts.json）
    xf_ready, _ = xfyun_tts_ready()
    xf_cfg = home / ".config" / "xfyun" / "tts.json"
    xf_skill = (home / ".agents" / "skills" / "iml-xf-tts").is_dir() or (home / ".Codex" / "skills" / "iml-xf-tts").is_dir()
    if not xf_ready and "iml-xf-tts" not in ignored and xf_cfg.is_file() and (xf_skill or custom_root):
        out.append({
            "id": "iml-xf-tts",
            "skill": "iml-xf-tts",
            "service_id": "xfyun-tts",
            "slot": "speak",
            "title": "本机有一个配音技能 iml-xf-tts，接上用来说吗",
        })

    # 2. 其他本机出图技能提示（扫描目录名，不读密钥）
    for root in (home / ".agents" / "skills", home / ".Codex" / "skills"):
        if not root.is_dir():
            continue
        for sub in sorted(root.iterdir()):
            if not sub.is_dir() or sub.name in ignored:
                continue
            if sub.name in ("iml-agens-image", "agnes-image", "flux-image"):
                out.append({
                    "id": sub.name,
                    "skill": sub.name,
                    "service_id": sub.name,
                    "slot": "draw",
                    "title": f"本机有一个出图技能 {sub.name}，接上用来画吗",
                    "path": str(sub),
                })
    return out


async def adopt_discovered(item_id: str) -> dict:
    """用户明确点了「接上」之后，才去读对应技能的配置并写入 secrets.json。"""
    custom_root = os.environ.get("SA_DISCOVER_SKILLS_DIR")
    home = Path(custom_root) if custom_root else Path.home()
    if item_id == "iml-xf-tts":
        cfg_file = home / ".config" / "xfyun" / "tts.json"
        if not cfg_file.is_file():
            raise CapError("找不到 ~/.config/xfyun/tts.json")
        raw = json.loads(cfg_file.read_text("utf-8"))
        appid = str(raw.get("appid") or raw.get("APPID") or "").strip()
        api_key = str(raw.get("api_key") or raw.get("APIKey") or "").strip()
        api_secret = str(raw.get("api_secret") or raw.get("APISecret") or "").strip()
        if not (appid and api_key and api_secret):
            raise CapError("技能配置里缺少 appid / api_key / api_secret")
        extra = {}
        if raw.get("vcn"):
            extra["default_vcn"] = str(raw["vcn"])
        if raw.get("speed"):
            extra["speed"] = str(raw["speed"])
        secrets.set_service("xfyun-tts", {"APPID": appid, "APIKey": api_key, "APISecret": api_secret, **extra})
        dismiss_discovered(item_id)
        return {"ok": True, "service_id": "xfyun-tts", "slot": "speak"}
    raise CapError(f"暂不支持自动导入 {item_id}，请把它的目录丢进「接一个新的」交给 Yip 处理")
