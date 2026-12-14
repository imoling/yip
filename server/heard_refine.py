"""停录以后整场重转：按连续音频断句，分说话人，认声纹库里的熟人。

边录边出的逐字稿按 4 秒切片转写，只求快；这里用整段录音重新断句，结果换掉边录的那份。
说话人分离和声纹用 sherpa-onnx（pyannote 分段 + 3D-Speaker 声纹），模型在本机模型目录的 speaker/。
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import tempfile
import wave
from pathlib import Path

from .caps import builtin as _b
from .caps import local_models

CLUSTER_THRESHOLD = 0.7  # 越小分出的人越多；0.5 会把同一个人说的不同句子分成两个人，0.7 三个人（两男一女）仍分得开
VOICEPRINT_MATCH = 0.62  # 余弦相似度到这个数才算同一个人；再低容易把两个人认成一个

_NODE_REFINE = r"""
const fs = require('fs');
const path = require('path');
const [runtimeJs, asrDir, vadDir, spkDir, wavFile, lang, threshold] = process.argv.slice(2);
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
  const n = Math.floor(Math.min(dataLen, buf.length - dataAt) / 2);
  const o = new Float32Array(n);
  for (let i = 0; i < n; i++) o[i] = buf.readInt16LE(dataAt + i * 2) / 32768;
  return o;
}
function rms(a) { let s = 0; for (let i = 0; i < a.length; i++) s += a[i] * a[i]; return Math.sqrt(s / Math.max(1, a.length)); }

const rec = new sherpa.OfflineRecognizer({
  featConfig: { sampleRate: SR, featureDim: 80 },
  modelConfig: {
    senseVoice: { model: path.join(asrDir, 'sensevoice.int8.onnx'), language: (!lang || lang === 'auto') ? '' : lang, useInverseTextNormalization: 1 },
    tokens: path.join(asrDir, 'sensevoice.tokens.txt'), numThreads: 4, provider: 'cpu', debug: 0,
  },
});
function recognize(samples) {
  const s = rec.createStream();
  s.acceptWaveform({ samples, sampleRate: SR });
  rec.decode(s);
  return (rec.getResult(s).text || '').trim();
}

const samples = readWav(wavFile);
const vad = new sherpa.Vad({
  sileroVad: { model: path.join(vadDir, 'silero_vad.onnx'), threshold: 0.5, minSpeechDuration: 0.25, minSilenceDuration: 0.3, maxSpeechDuration: 25, windowSize: 512 },
  sampleRate: SR, numThreads: 1, provider: 'cpu', debug: 0,
}, 600);
const speech = [];
const drain = () => { while (!vad.isEmpty()) { const g = vad.front(false); vad.pop(); speech.push([g.start, g.start + g.samples.length]); } };
for (let i = 0; i + 512 <= samples.length; i += 512) { vad.acceptWaveform(samples.subarray(i, i + 512)); drain(); }
vad.flush(); drain();

let turns = [];
const clusters = {};
if (spkDir) {
  const diar = new sherpa.OfflineSpeakerDiarization({
    segmentation: { pyannote: { model: path.join(spkDir, 'pyannote_segmentation.onnx') }, numThreads: 4 },
    embedding: { model: path.join(spkDir, '3dspeaker_eres2net_zh.onnx'), numThreads: 4 },
    clustering: { numClusters: -1, threshold: +threshold },
    minDurationOn: 0.3, minDurationOff: 0.5,
  });
  turns = diar.process(samples).map(t => ({ a: Math.round(t.start * SR), b: Math.round(t.end * SR), spk: t.speaker }));
  const ext = new sherpa.SpeakerEmbeddingExtractor({ model: path.join(spkDir, '3dspeaker_eres2net_zh.onnx'), numThreads: 4 });
  const ids = [...new Set(turns.map(t => t.spk))];
  for (const id of ids) {
    // 每个人取最长的几段拼到 30 秒以内算一个声纹，太长没用还慢
    const mine = turns.filter(t => t.spk === id).sort((x, y) => (y.b - y.a) - (x.b - x.a));
    const parts = []; let n = 0;
    for (const t of mine) { if (n >= 30 * SR) break; const p = samples.subarray(t.a, Math.min(t.b, t.a + 30 * SR - n)); parts.push(p); n += p.length; }
    if (n < SR) continue;
    const all = new Float32Array(n); let o = 0; for (const p of parts) { all.set(p, o); o += p.length; }
    const st = ext.createStream();
    st.acceptWaveform({ samples: all, sampleRate: SR }); st.inputFinished();
    if (ext.isReady(st)) clusters[id] = Array.from(ext.compute(st)).map(v => +v.toFixed(5));
  }
}

// 一段话按说话人切开：跨两个人、各说了 0.8 秒以上的，在换人的地方切
function pieces(a, b) {
  if (!turns.length) return [[a, b, -1]];
  const hit = turns.filter(t => t.b > a && t.a < b).map(t => [Math.max(a, t.a), Math.min(b, t.b), t.spk]);
  if (!hit.length) return [[a, b, -1]];
  const merged = [];
  for (const h of hit) {
    const last = merged[merged.length - 1];
    if (last && last[2] === h[2]) last[1] = Math.max(last[1], h[1]); else merged.push(h.slice());
  }
  const keep = merged.filter(m => m[1] - m[0] >= 0.8 * SR);
  if (keep.length <= 1) {
    let best = merged[0];
    for (const m of merged) if (m[1] - m[0] > best[1] - best[0]) best = m;
    return [[a, b, best[2]]];
  }
  keep[0][0] = a; keep[keep.length - 1][1] = b;
  for (let i = 1; i < keep.length; i++) keep[i][0] = keep[i - 1][1];
  return keep;
}

// 同一个人、停顿不到 0.6 秒的几段连起来一起识别：句子不在换气的地方断开，标点也由模型按整句打
const spans = [];
for (const [a, b] of speech) for (const p of pieces(a, b)) {
  const last = spans[spans.length - 1];
  if (last && last[2] === p[2] && p[0] - last[1] < 0.6 * SR && p[1] - last[0] <= 20 * SR) last[1] = p[1];
  else spans.push(p.slice());
}
const segments = [];
for (const [x, y, spk] of spans) {
  const part = samples.subarray(x, y);
  if (part.length < 400 || rms(part) < 0.008) continue;
  const text = recognize(part);
  if (text) segments.push({ start: +(x / SR).toFixed(2), end: +(y / SR).toFixed(2), text, spk });
}
console.log(JSON.stringify({ ok: true, duration: +(samples.length / SR).toFixed(2), segments, clusters }));
"""


def models_ready() -> tuple[bool, bool, str]:
    """（能整场重转，能分说话人，原因）；「听」选的是云端服务时不重转，免得换掉主人选的结果"""
    from . import caps, settings
    if os.environ.get("SA_FAKE_ASR") is not None:
        return False, False, "测试用的假转写"
    if caps._caps_cfg(settings.load()).get("hear") != "local:sensevoice":
        return False, False, "「听」没用本机转写"
    ok, why = _b.sensevoice_ready()
    if not ok:
        return False, False, why
    return True, local_models.locate("speaker_diarization")["state"] in ("installed", "shared"), ""


async def ensure_speaker_model(timeout: float) -> bool:
    """第一次用到时下载说话人模型（38 MB）；超时或失败就只重转不分人"""
    if local_models.locate("speaker_diarization")["state"] in ("installed", "shared"):
        return True
    await local_models.install_model("speaker_diarization")
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        st = local_models.locate("speaker_diarization")["state"]
        if st in ("installed", "shared"):
            return True
        if st == "error":
            return False
        await asyncio.sleep(1)
    return False


def write_wav(pcm: bytes, dst: Path) -> None:
    with wave.open(str(dst), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(pcm)


async def transcribe_full(wav: Path, *, diarize: bool, threshold: float) -> dict:
    """整段 16k 单声道 wav → {duration, segments:[{start,end,text,spk}], clusters:{spk: 声纹}}"""
    sv = local_models.locate("sensevoice")
    vad = local_models.locate("silero_vad")
    spk = local_models.locate("speaker_diarization")["dir"] if diarize else ""
    rt_js = local_models.external_sherpa_runtimes()[0]
    node = _b._find_bin("node") or "node"
    with tempfile.TemporaryDirectory(prefix="yip_refine_") as td:
        script = Path(td) / "refine.js"
        script.write_text(_NODE_REFINE, "utf-8")
        proc = await asyncio.create_subprocess_exec(
            node, str(script), str(rt_js), sv["dir"], vad["dir"], spk, str(wav), "auto", str(threshold),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        secs = wav.stat().st_size / 32000
        out, err = await asyncio.wait_for(proc.communicate(), max(300.0, secs))
    if proc.returncode != 0:
        raise RuntimeError(f"整场重转出错：{err.decode('utf-8', 'ignore').strip()[-200:]}")
    lines = [ln for ln in out.decode("utf-8", "replace").splitlines() if ln.startswith("{")]
    if not lines:
        raise RuntimeError("整场重转没有返回结果")
    r = json.loads(lines[-1])
    segs = []
    for s in r.get("segments") or []:
        tx = _b.clean_transcript_text(str(s.get("text") or ""))
        if tx:
            segs.append({"start": float(s["start"]), "end": float(s["end"]), "text": tx, "spk": int(s.get("spk", -1))})
    return {"duration": float(r.get("duration") or 0.0), "segments": segs,
            "clusters": {int(k): v for k, v in (r.get("clusters") or {}).items()}}


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def name_speakers(segs: list[dict], clusters: dict[int, list[float]], voiceprints: dict[str, list[float]],
                  *, prefix: str, solo: str) -> dict[int, str]:
    """给每个说话人编号起名：声纹库里认得出的用名字，其余按第一次开口的顺序叫「说话人 1、2…」；
    只有一个人又认不出时叫 solo。两个人认成同一个熟人时，只给更像的那个。"""
    order: list[int] = []
    for s in segs:
        if s["spk"] not in order:
            order.append(s["spk"])
    best: dict[str, tuple[float, int]] = {}
    for spk in order:
        for name, vp in voiceprints.items():
            sim = cosine(clusters.get(spk) or [], vp)
            if sim >= VOICEPRINT_MATCH and sim > best.get(name, (0.0, -1))[0]:
                best[name] = (sim, spk)
    names = {spk: name for name, (_, spk) in best.items()}
    rest = [s for s in order if s not in names]
    if len(order) == 1 and rest:
        return {rest[0]: solo}
    for i, spk in enumerate(rest, 1):
        names[spk] = f"{prefix} {i}"
    return names


def carry_marks(old: list[dict], new: list[dict]) -> None:
    """重转后按时间把标过重点的句子标回去"""
    for o in old:
        if not o.get("marked"):
            continue
        t = float(o.get("start") or 0.0)
        hit = min(new, key=lambda c: abs(float(c["start"]) - t), default=None)
        if hit is not None and abs(float(hit["start"]) - t) <= 6:
            hit["marked"] = True
            if o.get("note"):
                hit["note"] = o["note"]
