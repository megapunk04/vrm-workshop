import asyncio
import json
import re
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

from astra_plugin_sdk import Plugin, tool, ui_call, ui_page

import filtering

BASE = Path(__file__).resolve().parent.parent
DEPOTDL = BASE / "src" / "bin" / "depotdl" / "DepotDownloaderMod.exe"
CACHE = BASE / "ui" / "cache"
DOWNLOADS = Path.home() / "Downloads"
HISTORY = BASE / "history.json"
MAX_HISTORY = 30
STEAM_API = "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"}


def parse_workshop_id(url_or_id: str) -> int:
    s = url_or_id.strip()
    if s.isdigit():
        return int(s)
    q = urllib.parse.urlparse(s)
    params = urllib.parse.parse_qs(q.query)
    if "id" in params and params["id"][0].isdigit():
        return int(params["id"][0])
    raise ValueError("Р­С‚Рѕ РЅРµ СЃСЃС‹Р»РєР° РЅР° РјР°СЃС‚РµСЂСЃРєСѓСЋ Steam Рё РЅРµ ID СЂР°Р±РѕС‚С‹")


def _http_get(url: str) -> str:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "ignore")


def fetch_details(item_id: int) -> dict:
    body = f"itemcount=1&publishedfileids[0]={item_id}"
    req = urllib.request.Request(STEAM_API, data=body.encode(), headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode())
    d = data["response"]["publishedfiledetails"][0]
    return {
        "appid": int(d.get("consumer_app_id") or d.get("creator_app_id") or 0),
        "title": d.get("title", f"item_{item_id}"),
        "preview_url": d.get("preview_url", ""),
        "file_size": int(d.get("file_size", 0)),
        "tags": [t.get("tag", "") for t in (d.get("tags") or [])],
    }


def fetch_details_bulk(item_ids: list[int]) -> dict:
    out = {}
    for i in range(0, len(item_ids), 100):
        chunk = item_ids[i:i + 100]
        parts = [f"itemcount={len(chunk)}"]
        parts += [f"publishedfileids[{j}]={pid}" for j, pid in enumerate(chunk)]
        body = "&".join(parts)
        req = urllib.request.Request(STEAM_API, data=body.encode(), headers={"Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode())
        for d in data["response"]["publishedfiledetails"]:
            out[str(d.get("publishedfileid"))] = {
                "title": d.get("title", ""),
                "preview_url": d.get("preview_url", ""),
                "file_size": int(d.get("file_size", 0)),
                "filename": d.get("filename", "") or "",
                "result": d.get("result", 1),
                "banned": bool(d.get("banned")),
                "consumer_appid": int(d.get("consumer_app_id") or 0),
                "tags": [t.get("tag", "") for t in (d.get("tags") or []) if isinstance(t, dict)],
            }
    return out


def search_app(query: str) -> list[dict]:
    url = "https://store.steampowered.com/api/storesearch/?term=" + urllib.parse.quote(query) + "&l=russian&cc=RU"
    with urllib.request.urlopen(url, timeout=30) as r:
        data = json.loads(r.read().decode())
    out = []
    for it in data.get("items", []):
        if it.get("type") != "app":
            continue
        out.append({"appid": it["id"], "name": it.get("name", ""), "image": it.get("tiny_image", "")})
    return out


def _extract_workshop_items(html: str) -> dict | None:
    """Р’С‹С‚Р°СЃРєРёРІР°РµС‚ СЃРїРёСЃРѕРє СЂР°Р±РѕС‚ РёР· РЅРѕРІРѕРіРѕ JSON-Р±Р»РѕРєР° СЃС‚СЂР°РЅРёС†С‹ РјР°СЃС‚РµСЂСЃРєРѕР№ (React SSR)
    Рё РґРѕРїРѕР»РЅСЏРµС‚ РёР· HTML-СЃСЃС‹Р»РѕРє, РµСЃР»Рё СЌР»РµРјРµРЅС‚РѕРІ РјРµРЅСЊС€Рµ 30."""
    m = re.search(r'<script[^>]*id="valve-ssr-data"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return None
    items_map = {}
    total = 0

    def walk(o):
        nonlocal total
        if isinstance(o, dict):
            if isinstance(o.get("results"), list) and o["results"] and isinstance(o["results"][0], dict) and "publishedfileid" in o["results"][0]:
                for r in o["results"]:
                    pid = str(r.get("publishedfileid", ""))
                    if pid and pid not in items_map:
                        items_map[pid] = {
                            "id": pid,
                            "title": r.get("title", ""),
                            "preview": r.get("preview_url", ""),
                            "file_size": int(r.get("file_size", 0) or 0),
                        }
                if o.get("total_count"):
                    total = int(o.get("total_count"))
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
        elif isinstance(o, str) and o[:1] in "{[":
            try:
                walk(json.loads(o))
            except Exception:
                pass

    try:
        data = json.loads(m.group(1))
        walk(data)
    except Exception:
        pass

    # Р•СЃР»Рё СЌР»РµРјРµРЅС‚РѕРІ РјРµРЅСЊС€Рµ 30, РґРѕР±РёСЂР°РµРј ID РёР· HTML-СЃСЃС‹Р»РѕРє
    if len(items_map) < 30:
        for m_id in re.finditer(r'sharedfiles/filedetails/\?id=(\d+)', html):
            pid = m_id.group(1)
            if pid not in items_map:
                items_map[pid] = {"id": pid, "title": "", "preview": "", "file_size": 0}

    items = list(items_map.values())
    if not items:
        return None

    # Р•СЃР»Рё Сѓ РєР°РєРёС…-С‚Рѕ СЌР»РµРјРµРЅС‚РѕРІ РЅРµС‚ Р·Р°РіРѕР»РѕРІРєРѕРІ (РґРѕР±СЂР°РЅС‹ РїРѕ СЃСЃС‹Р»РєР°Рј), РїРѕРґС‚СЏРЅРµРј РёС… РґРµС‚Р°Р»Рё РїР°С‡РєРѕР№
    missing_details = [int(x["id"]) for x in items if not x["title"]]
    if missing_details:
        details = fetch_details_bulk(missing_details)
        for it in items:
            if not it["title"] and int(it["id"]) in missing_details:
                d = details.get(it["id"], {})
                it["title"] = d.get("title", "")
                it["preview"] = d.get("preview_url", "")
                it["file_size"] = int(d.get("file_size", 0))

    return {"items": items, "total": total or len(items)}


# РљСЌС€ ID РґР»СЏ РёРіСЂС‹, С‡С‚РѕР±С‹ РѕР±С…РѕРґРёС‚СЊ РѕРіСЂР°РЅРёС‡РµРЅРёРµ Steam SSR РЅР° СЃС‚СЂР°РЅРёС†Р°С… > 3
_WORKSHOP_ID_CACHE = {}

def browse_catalog(appid: int, page: int = 1, numperpage: int = 30, query: str = "", only_vrm: bool = True) -> dict:
    global _WORKSHOP_ID_CACHE
    cache_key = f"{appid}_{query}"
    
    # Р•СЃР»Рё РєСЌС€Р° РЅРµС‚ РёР»Рё РѕРЅ СЃС‚Р°СЂС‹Р№, СЃРѕР±РµСЂРµРј РІСЃРµ РґРѕСЃС‚СѓРїРЅС‹Рµ ID СЃРѕ СЃС‚СЂР°РЅРёС† 1-3 (РёР»Рё Р±РѕР»СЊС€Рµ)
    if cache_key not in _WORKSHOP_ID_CACHE or len(_WORKSHOP_ID_CACHE[cache_key]) < 90:
        all_ids = []
        total_count = 0
        # РџСЂРѕС…РѕРґРёРј РїРµСЂРІС‹Рµ 3 СЃС‚СЂР°РЅРёС†С‹, РіРґРµ Steam РіР°СЂР°РЅС‚РёСЂРѕРІР°РЅРЅРѕ РѕС‚РґР°РµС‚ SSR-РґР°РЅРЅС‹Рµ
        for p in range(1, 4):
            url = f"https://steamcommunity.com/workshop/browse/?appid={appid}&section=readytouseitems&numperpage=30&p={p}"
            if query:
                url += "&searchtext=" + urllib.parse.quote(query)
            try:
                t = _http_get(url)
                parsed = _extract_workshop_items(t)
                if parsed and parsed["items"]:
                    total_count = max(total_count, parsed["total"])
                    for it in parsed["items"]:
                        if it["id"] not in all_ids:
                            all_ids.append(it["id"])
            except Exception:
                pass
        
        # Р•СЃР»Рё РІРґСЂСѓРі РІ РєСЌС€Рµ РїСѓСЃС‚Рѕ, РїРѕРїСЂРѕР±СѓРµРј С…РѕС‚СЏ Р±С‹ РїРµСЂРІСѓСЋ СЃС‚СЂР°РЅРёС†Сѓ СЃС‚Р°СЂС‹Рј РјРµС‚РѕРґРѕРј
        if not all_ids:
            try:
                t = _http_get(f"https://steamcommunity.com/workshop/browse/?appid={appid}&section=readytouseitems&numperpage=30&p=1")
                for m in re.finditer(r'sharedfiles/filedetails/\?id=(\d+)', t):
                    if m.group(1) not in all_ids:
                        all_ids.append(m.group(1))
                total_count = max(total_count, len(all_ids) * 3) # РїСЂРёРјРµСЂРЅС‹Р№ С‚РѕС‚Р°Р»
            except Exception:
                pass
                
        _WORKSHOP_ID_CACHE[cache_key] = {"ids": all_ids, "total": max(total_count, len(all_ids))}

    cached = _WORKSHOP_ID_CACHE[cache_key]
    all_ids = cached["ids"]
    total = cached["total"]
    
    # Р’С‹С‡РёСЃР»СЏРµРј СЃСЂРµР· РґР»СЏ Р·Р°РїСЂРѕС€РµРЅРЅРѕР№ СЃС‚СЂР°РЅРёС†С‹
    start_idx = (page - 1) * numperpage
    end_idx = start_idx + numperpage
    page_ids = all_ids[start_idx:end_idx]
    
    # Р•СЃР»Рё РґР»СЏ СЌС‚РѕР№ СЃС‚СЂР°РЅРёС†С‹ ID РµС‰Рµ РЅРµ СЃРѕР±СЂР°РЅС‹ (РЅР°РїСЂРёРјРµСЂ, Р·Р°РїСЂРѕСЃРёР»Рё РѕС‡РµРЅСЊ РґР°Р»РµРєСѓСЋ СЃС‚СЂР°РЅРёС†Сѓ),
    # РїРѕРїСЂРѕР±СѓРµРј РЅР°РїСЂСЏРјСѓСЋ Р·Р°РїСЂРѕСЃРёС‚СЊ HTML СЌС‚РѕР№ СЃС‚СЂР°РЅРёС†С‹
    if not page_ids and start_idx < total:
        url = f"https://steamcommunity.com/workshop/browse/?appid={appid}&section=readytouseitems&numperpage=30&p={page}"
        if query:
            url += "&searchtext=" + urllib.parse.quote(query)
        try:
            t = _http_get(url)
            parsed = _extract_workshop_items(t)
            if parsed and parsed["items"]:
                page_ids = [it["id"] for it in parsed["items"][:numperpage]]
        except Exception:
            pass

    # РџРѕР»СѓС‡Р°РµРј РґРµС‚Р°Р»СЊРЅСѓСЋ РёРЅС„РѕСЂРјР°С†РёСЋ РґР»СЏ С‚РµРєСѓС‰РµР№ СЃС‚СЂР°РЅРёС†С‹ РїР°С‡РєРѕР№
    numeric_ids = [int(x) for x in page_ids if x.isdigit()]
    details = fetch_details_bulk(numeric_ids) if numeric_ids else {}
    
    items = []
    for pid in page_ids:
        d = details.get(pid, {})
        items.append({
            "id": pid,
            "title": d.get("title", f"Item {pid}"),
            "preview": d.get("preview_url", ""),
            "file_size": int(d.get("file_size", 0)),
        })
        
    filtered = []
    hidden = 0
    for it in items:
        kind = filtering.classify_item(it["id"], details.get(str(it["id"]), {}))
        it["kind"] = kind
        if kind == "other":
            hidden += 1
            if only_vrm:
                continue
        filtered.append(it)

    return {"items": filtered, "total": total, "page": page, "hidden": hidden, "only_vrm": only_vrm}


def run_depotdl(appid: int, item_id: int, out_dir: Path) -> str:
    out_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [str(DEPOTDL), "-app", str(appid), "-pubfile", str(item_id), "-dir", str(out_dir)],
        capture_output=True, text=True, timeout=540,
    )
    return (proc.stdout or "") + "\n" + (proc.stderr or "")


def find_model(out_dir: Path) -> Path | None:
    for ext in ("*.vrm", "*.glb", "*.gltf", "*.me"):
        hits = list(out_dir.rglob(ext))
        if hits:
            return hits[0]
    return None


def read_bundle_metadata(out_dir: Path) -> dict:
    """metadata.json РёР· СЂР°Р±РѕС‚ Desktop Mate: title, isDance, originalFile."""
    for p in out_dir.rglob("metadata.json"):
        try:
            data = json.loads(p.read_text("utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def describe_bundle(out_dir: Path) -> str:
    """РљРѕСЂРѕС‚РєРѕРµ РѕРїРёСЃР°РЅРёРµ С‚РѕРіРѕ, С‡С‚Рѕ СЂРµР°Р»СЊРЅРѕ Р»РµР¶РёС‚ РІ Р·Р°РіСЂСѓР·РєРµ."""
    files = [p.name for p in out_dir.rglob("*") if p.is_file() and ".DepotDownloader" not in str(p)]
    meta = read_bundle_metadata(out_dir)
    if meta.get("isDance"):
        return "СЌС‚Рѕ Р°РЅРёРјР°С†РёСЏ (С‚Р°РЅРµС†), Р° РЅРµ VRM-РјРѕРґРµР»СЊ"
    if meta.get("originalFile"):
        return f"РІРЅСѓС‚СЂРё {meta['originalFile']} вЂ” РЅРµ VRM/GLB"
    if files:
        return "РІРЅСѓС‚СЂРё " + ", ".join(files[:4])
    return "РїР°РїРєР° Р·Р°РіСЂСѓР·РєРё РїСѓСЃС‚Р°"


def _safe_name(title: str, item_id: int) -> str:
    s = "".join(c for c in title if c not in '\\/:*?"<>|').strip()
    return s or f"item_{item_id}"


def _skin_key(title: str) -> str:
    """РљР»СЋС‡ РїРµСЂСЃРѕРЅР°Р¶Р° РёР· РЅР°Р·РІР°РЅРёСЏ СЂР°Р±РѕС‚С‹: СѓР±РёСЂР°РµРј РїСЂРµС„РёРєСЃС‹/СЃСѓС„С„РёРєСЃС‹-СЃРєРёРЅС‹."""
    t = re.sub(r'^[^A-Za-zРђ-РЇР°-СЏРЃС‘0-9]+', '', title or '')
    t = re.sub(r'\b(skin|ver\.?|v\d+(\.\d+)*|breakdown|white|black|lavender|shiro|red nightshade|ж¬Ўз”џй“¶зїј|е№»ж»…д№‹еЅў|з…§дё–з›ё|еўЁеЅўеЅ±и№¤)\b.*$', '', t, flags=re.IGNORECASE)
    # РґР»СЏ РєРёС‚Р°Р№СЃРєРёС… РёРјС‘РЅ РІ СЃРєРѕР±РєР°С… Р±РµСЂС‘Рј Р»Р°С‚РёРЅРёС†Сѓ РґРѕ РЅРµС‘
    m = re.match(r'^([A-Za-z][A-Za-z0-9 .\'\-]*)', t)
    return (m.group(1).strip().lower() if m else t.strip().lower())


def search_skins(appid: int, title: str) -> list[dict]:
    """РС‰РµС‚ РґСЂСѓРіРёРµ СЂР°Р±РѕС‚С‹ С‚РѕРіРѕ Р¶Рµ РїРµСЂСЃРѕРЅР°Р¶Р° (СЃРєРёРЅС‹) РІ РјР°СЃС‚РµСЂСЃРєРѕР№."""
    key = _skin_key(title)
    if len(key) < 2:
        return []
    url = f"https://steamcommunity.com/workshop/browse/?appid={appid}&section=readytouseitems&numperpage=30&p=1&searchtext=" + urllib.parse.quote(key)
    t = _http_get(url)
    # РќРѕРІС‹Р№ С„РѕСЂРјР°С‚ (React SSR): РґР°РЅРЅС‹Рµ РІРѕ РІСЃС‚СЂРѕРµРЅРЅРѕРј JSON
    parsed = _extract_workshop_items(t)
    if parsed:
        return parsed["items"]
    # РЎС‚Р°СЂС‹Р№ С„РѕСЂРјР°С‚: СЃСЃС‹Р»РєРё filedetails/?id= РІ HTML
    ids = []
    for m in re.finditer(r'sharedfiles/filedetails/\?id=(\d+)', t):
        if m.group(1) not in ids:
            ids.append(m.group(1))
    if not ids:
        return []
    details = fetch_details_bulk([int(x) for x in ids])
    out = []
    for pid in ids:
        d = details.get(pid, {})
        out.append({"id": pid, "title": d.get("title", ""), "preview": d.get("preview_url", ""), "file_size": d.get("file_size", 0)})
    return out


def _load_history() -> list:
    if not HISTORY.exists():
        return []
    try:
        return json.loads(HISTORY.read_text("utf-8"))
    except Exception:
        return []


def _save_history(items: list) -> None:
    HISTORY.write_text(json.dumps(items, ensure_ascii=False, indent=2), "utf-8")


def _push_history(entry: dict) -> None:
    items = _load_history()
    items = [x for x in items if x.get("appid") != entry.get("appid")]
    items.insert(0, entry)
    _save_history(items[:MAX_HISTORY])


@ui_page("vrm-workshop", "VRM Workshop", "index.html")
class VrmWorkshop(Plugin):
    def __init__(self):
        super().__init__()
        CACHE.mkdir(parents=True, exist_ok=True)

    async def _ensure_model(self, url_or_id: str) -> dict:
        item_id = parse_workshop_id(url_or_id)
        details = await asyncio.to_thread(fetch_details, item_id)
        if not details["appid"]:
            raise RuntimeError("РќРµ СѓРґР°Р»РѕСЃСЊ РѕРїСЂРµРґРµР»РёС‚СЊ РёРіСЂСѓ (appid) РґР»СЏ СЌС‚РѕР№ СЂР°Р±РѕС‚С‹")
        _cached = sorted(CACHE.glob(f"{item_id}.*"))
        target = _cached[0] if _cached else CACHE / f"{item_id}.vrm"
        if not target.exists():
            out = BASE / "cache" / f"dl_{item_id}"
            log = await asyncio.to_thread(run_depotdl, details["appid"], item_id, out)
            model = find_model(out)
            if model is None:
                low = (log or "").lower()
                if any(s in low for s in ("no subscription", "not authorized", "access denied", "no license", "does not own", "failed to get app info")):
                    raise RuntimeError(
                        "Steam РЅРµ РѕС‚РґР°С‘С‚ С„Р°Р№Р»С‹ СЌС‚РѕР№ СЂР°Р±РѕС‚С‹: РЅСѓР¶РЅР° РєСѓРїР»РµРЅРЅР°СЏ РёРіСЂР° РІ Р°РєРєР°СѓРЅС‚Рµ. "
                        "Р”Р»СЏ MateEngine С‚Р°РєРѕРіРѕ РѕРіСЂР°РЅРёС‡РµРЅРёСЏ РЅРµС‚ вЂ” РѕС‚РєСЂРѕР№ РµС‘ РєР°С‚Р°Р»РѕРі РІ РїР»Р°РіРёРЅРµ."
                    )
                filtering.index_set(item_id, "other", "РЅРµС‚ VRM РІРЅСѓС‚СЂРё")
                raise RuntimeError("Р’ СЌС‚РѕР№ СЂР°Р±РѕС‚Рµ РЅРµС‚ VRM-РјРѕРґРµР»Рё: " + describe_bundle(out))
            target = CACHE / f"{item_id}{model.suffix.lower()}"
            if target.exists():
                target.unlink()
            model.replace(target)
        filtering.index_set(item_id, "vrm")
        return {
            "vrm_url": f"cache/{target.name}",
            "title": details["title"],
            "preview_url": details["preview_url"],
            "file_size": details["file_size"],
        }

    @ui_call("search-app")
    async def search_app(self, query: str = ""):
        items = await asyncio.to_thread(search_app, query)
        for it in items:
            _push_history({
                "appid": it["appid"],
                "name": it["name"],
                "image": it["image"],
                "query": query,
                "ts": int(time.time()),
            })
        return {"items": items}

    @ui_call("history")
    async def history(self):
        return _load_history()

    @ui_call("clear-history")
    async def clear_history(self):
        if HISTORY.exists():
            HISTORY.unlink()
        return []

    @ui_call("catalog")
    async def catalog(self, appid: int = 0, page: int = 1, query: str = "", only_vrm: bool = True):
        return await asyncio.to_thread(browse_catalog, int(appid), int(page), 30, query, bool(only_vrm))

    @ui_call("skins")
    async def skins(self, appid: int = 0, title: str = ""):
        return await asyncio.to_thread(search_skins, int(appid), title)

    @ui_call("preview")
    async def preview(self, url: str = ""):
        return await self._ensure_model(url)

    @ui_call("download")
    async def download(self, url: str = ""):
        info = await self._ensure_model(url)
        item_id = parse_workshop_id(url)
        src = CACHE / Path(info["vrm_url"]).name
        dest = DOWNLOADS / f"{_safe_name(info['title'], item_id)}{src.suffix}"
        if dest.exists():
            dest.unlink()
        shutil.copy2(src, dest)
        return {"path": str(dest)}

    @tool("РЎРєР°С‡Р°С‚СЊ VRM-РјРѕРґРµР»СЊ РёР· РјР°СЃС‚РµСЂСЃРєРѕР№ Steam РїРѕ СЃСЃС‹Р»РєРµ РёР»Рё ID. Р’РѕР·РІСЂР°С‰Р°РµС‚ РїСѓС‚СЊ Рє С„Р°Р№Р»Сѓ.")
    async def download_vrm_workshop(self, url: str):
        info = await self._ensure_model(url)
        item_id = parse_workshop_id(url)
        src = CACHE / Path(info["vrm_url"]).name
        dest = DOWNLOADS / f"{_safe_name(info['title'], item_id)}{src.suffix}"
        if dest.exists():
            dest.unlink()
        shutil.copy2(src, dest)
        return {"title": info["title"], "path": str(dest), "size": info["file_size"]}


if __name__ == "__main__":
    VrmWorkshop().run()
