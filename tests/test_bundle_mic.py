import json
import plistlib
from pathlib import Path

TAURI = Path(__file__).resolve().parents[1] / "app" / "src-tauri"


def test_packaged_app_may_use_mic():
    # 打包版开了 hardened runtime：不声明 audio-input，系统不弹授权，麦克风只给全 0
    mac = json.loads((TAURI / "tauri.conf.json").read_text())["bundle"]["macOS"]
    ent = plistlib.loads((TAURI / mac["entitlements"]).read_bytes())
    assert ent.get("com.apple.security.device.audio-input") is True
    info = plistlib.loads((TAURI / "Info.plist").read_bytes())
    assert info.get("NSMicrophoneUsageDescription")
