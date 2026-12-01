---
name: 粗剪与音视频合成
description: 使用 ffmpeg / ffprobe 探测素材规格、按时间码裁切片段、去除静音、拼接合并、音量均衡及烧录字幕。不适用于纯文字写作或平面设计。
license: Apache-2.0（见 LICENSE.md）
metadata:
  version: "1.0.0"
  runtime: tool-loop
  author: imoling
  contact: imoling.cn@gmail.com
---

# 粗剪与音视频合成

## 标准步骤
1. **素材盘点**：用 `run_shell` 执行 `ffprobe` 获取每个音视频文件的时长、分辨率、帧率与音轨编码。
2. **分段裁切**：按时间码（`HH:MM:SS.mmm`）使用 `ffmpeg -ss ... -to ... -i ...` 切出保留片段，需要精确帧切时使用 `libx264` + `aac` 重编码。
3. **拼接与混音**：将统一规格的片段通过 concat demuxer 或 filter_complex 拼接，必要时叠加 `loudnorm` 做响度均衡。
4. **字幕处理**：生成标准 `.srt` 文件；需硬字幕时使用 `subtitles` 滤镜压制。
5. **自检**：对输出成片执行 `ffprobe` 验证视频流、音频流与总时长无异常后再交付。
