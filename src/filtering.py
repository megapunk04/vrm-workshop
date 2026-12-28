"""РћС‚СЃРµРІ РЅРµ-VRM СЂР°Р±РѕС‚ Рё РёРЅРґРµРєСЃ РїСЂРѕРІРµСЂРµРЅРЅС‹С… Р·Р°РіСЂСѓР·РѕРє.

РџРѕРґРєР»СЋС‡Р°РµС‚СЃСЏ РёР· main.py: classify_item() СЂРµС€Р°РµС‚ vrm / other / unknown
РїРѕ РјРµС‚Р°РґР°РЅРЅС‹Рј Steam, Р±РµР· СЃРєР°С‡РёРІР°РЅРёСЏ.
"""
import json
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
INDEX = BASE / "index.json"

VRM_EXTS = {".vrm", ".glb", ".gltf"}
NONVRM_EXTS = {
    ".fbx", ".anim", ".controller", ".unitypackage", ".wav", ".mp3", ".ogg",
    ".flac", ".mp4", ".webm", ".png", ".jpg", ".jpeg", ".gif", ".tga", ".psd",
    ".exe", ".dll", ".blend", ".pmx", ".vmd", ".zip",
}
VRM_TAGS = {"avatar", "vrm", "vrm0", "vrm1", "character", "characters", "model", "models", "vrchat"}
ALLOWED_APPIDS = {3625270, 4301100}
NONVRM_TAGS = {
    "animation", "animations", "dance", "dances", "emote", "emotes", "motion",
    "voice", "voices", "sound", "sounds", "audio", "music", "sfx", "bgm",
    "texture", "textures", "shader", "shaders", "material", "materials",
}

_cache = None


def load_index() -> dict:
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(INDEX.read_text("utf-8")) if INDEX.exists() else {}
            if not isinstance(_cache, dict):
                _cache = {}
        except Exception:
            _cache = {}
    return _cache


def save_index() -> None:
    try:
        INDEX.write_text(json.dumps(load_index(), ensure_ascii=False, indent=1), "utf-8")
    except Exception:
        pass


def index_kind(item_id) -> str:
    return (load_index().get(str(item_id)) or {}).get("kind", "")


def index_set(item_id, kind: str, note: str = "") -> None:
    load_index()[str(item_id)] = {"kind": kind, "ts": int(time.time()), "note": note}
    save_index()


def classify_item(item_id, d: dict) -> str:
    """vrm / other / unknown вЂ” РїРѕ РјРµС‚Р°РґР°РЅРЅС‹Рј GetPublishedFileDetails."""
    known = index_kind(item_id)
    if known in ("vrm", "other"):
        return known
    if not d:
        return "unknown"
    if d.get("result") not in (None, 1, "1"):
        return "other"
    if d.get("banned"):
        return "other"
    ext = Path(d.get("filename") or "").suffix.lower()
    if ext in VRM_EXTS:
        return "vrm"
    if ext in NONVRM_EXTS:
        return "other"
    tags = {str(t).strip().lower() for t in (d.get("tags") or [])}
    if tags & NONVRM_TAGS:
        return "other"
    if tags & VRM_TAGS:
        return "vrm"
    appid = int(d.get("consumer_appid") or 0)
    if appid in ALLOWED_APPIDS:
        return "vrm"
    return "unknown"
