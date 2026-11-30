import json
import os
import datetime
import re
import time
import requests
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from bs4 import BeautifulSoup
from google_play_scraper import search, app as gplay_app

DATA_FILE = "data.json"
MAPPING_FILE = "mapping.json"
START_TIME = time.time()
MAX_RUNTIME = 600

# 基础默认映射库（作为兜底）
DEFAULT_MAPPING = {
    "bigo": "欢聚集团 (BIGO)",
    "funplus": "趣加 (FunPlus)",
    "kingsgroup": "莉莉丝 (KingsGroup)",
    "archosaur": "鹰角网络 (Archosaur)",
    "farlight": "沐瞳科技 (Farlight)",
    "yotta": "游族网络 (Yotta)",
    "hypergryph": "鹰角网络",
    "lilith": "莉莉丝游戏",
    "papergames": "叠纸游戏",
    "moonton": "沐瞳科技",
    "yostar": "悠星网络",
    "mihoyo": "米哈游",
    "hoyoverse": "米哈游 (HoYoverse)",
    "tencent": "腾讯",
    "netease": "网易",
}

# 加载前端提交的自定义映射
ENTITY_MAPPING = DEFAULT_MAPPING.copy()
if os.path.exists(MAPPING_FILE):
    try:
        with open(MAPPING_FILE, "r", encoding="utf-8") as f:
            custom_map = json.load(f)
            ENTITY_MAPPING.update(custom_map)
            print(f"已加载自定义映射库，共 {len(custom_map)} 条记录。")
    except Exception as e:
        print(f"读取 mapping.json 失败: {e}")

COUNTRIES = {
    "us": "美国", "jp": "日本", "kr": "韩国", "tw": "中国台湾", 
    "hk": "中国香港", "sa": "沙特", "ae": "阿联酋", "id": "印尼", 
    "vn": "越南", "th": "泰国", "my": "马来西亚", "ph": "菲律宾"
}

APPSTORE_GENRES = {"game": "6014", "lifestyle": "6012", "utilities": "6002", "social": "6005"}
GPLAY_CATEGORIES = {
    "game": ["pre-register game", "new mobile game", "strategy game"],
    "lifestyle": ["new lifestyle app", "pre-register lifestyle"],
    "utilities": ["new utility app", "pre-register utility"],
    "social": ["new social app", "pre-register social"]
}

OVERSEAS_BLACKLIST = [
    "facebook", "meta", "google", "apple", "amazon", "microsoft", "netflix", "spotify", 
    "tiktok", "supercell", "zynga", "king", "ea", "gameloft", "riot", "roblox", "epic games", 
    "ubisoft", "take-two", "bandai", "square enix", "konami", "sega", "nexon"
]
CN_COMPANY_SUFFIXES = ["co., ltd", "co.,ltd", "technology", "network", "interactive", "entertainment", "information", "software", "digital", "game", "studio"]
CN_CITY_PINYIN = ["beijing", "shanghai", "shenzhen", "guangzhou", "hangzhou", "chengdu", "xiamen", "fuzhou", "suzhou", "wuhan", "nanjing", "zhuhai", "xi'an", "tianjin", "chongqing"]

def check_timeout():
    return (time.time() - START_TIME) > MAX_RUNTIME

def is_within_120_days(date_str: str) -> bool:
    if not date_str: return False
    try:
        for fmt in ("%Y-%m-%d", "%b %d, %Y", "%Y-%m-%dT%H:%M:%SZ"):
            try:
                dt = datetime.datetime.strptime(date_str[:19], fmt).replace(tzinfo=datetime.timezone.utc)
                now = datetime.datetime.now(datetime.timezone.utc)
                return dt > now or (now - dt).days <= 120
            except ValueError:
                continue
        return False
    except Exception:
        return False

def evaluate_entity(dev_name: str, dev_url: str, privacy_url: str = "") -> tuple:
    name_lower = str(dev_name).lower()
    url_lower = str(dev_url).lower() if dev_url else ""
    
    if any(bad in name_lower for bad in OVERSEAS_BLACKLIST):
        return "", "❌排除", "命中海外黑名单"

    # 1. 优先匹配人工映射库
    for shell_key, cn_name in ENTITY_MAPPING.items():
        if shell_key.lower() in name_lower:
            return cn_name, "✅实锤", f"命中人工映射库 ({shell_key})"
        
    if ".cn" in url_lower or "qq.com" in url_lower or "163.com" in url_lower:
        return dev_name, "✅实锤", "官网域名包含国内特征(.cn等)"
        
    if re.search(r'[\u4e00-\u9fa5]', dev_name):
        return dev_name, "✅实锤", "开发者名称包含中文"

    is_suspect = any(city in name_lower for city in CN_CITY_PINYIN) or any(suffix in name_lower for suffix in CN_COMPANY_SUFFIXES)
                 
    if is_suspect or privacy_url:
        target_url = privacy_url if privacy_url else dev_url
        if target_url and target_url.startswith("http"):
            try:
                headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
                r = requests.get(target_url, headers=headers, timeout=3)
                r.encoding = r.apparent_encoding
                text = r.text
                
                icp_match = re.search(r'((?:京|沪|粤|浙|苏|闽|川|鄂|湘|皖|鲁|豫|冀|陕|渝|辽|吉|黑|云|贵|甘|青|台|桂|蒙|藏|宁|新)ICP备\d+号(?:-\d+)?)', text)
                if icp_match:
                    return f"国内备案主体({icp_match.group(1)})", "✅实锤", "隐私政策/官网含ICP备案"
                
                if re.search(r'\+86[\s\-]?1[3-9]\d{9}', text) or "86-" in text:
                    return f"{dev_name}(运营壳)", "⚠️高度疑似", "官网含+86联系方式"
                    
                copyright_match = re.search(r'©.*?(co\.,?\s*ltd|technology|network|interactive|game)', text.lower())
                if copyright_match:
                    return f"{dev_name}(运营壳)", "⚠️高度疑似", "版权声明含国内公司特征"
            except Exception:
                pass 

    if is_suspect:
        return f"疑似国内团队({dev_name})", "❓线索待核验", "名称含城市拼音/公司后缀"

    return "", "❌排除", "特征不足，无法穿透"

def scrape_appstore(country_code: str, country_name: str) -> list:
    items = []
    for cat_key, genre_id in APPSTORE_GENRES.items():
        if check_timeout(): break
        for feed in ["topfreeapplications", "topgrossingapplications"]:
            url = f"https://itunes.apple.com/{country_code}/rss/{feed}/limit=100/genre={genre_id}/json"
            try:
                r = requests.get(url, timeout=5)
                entries = r.json().get("feed", {}).get("entry", [])
                app_ids = [e.get("id", {}).get("attributes", {}).get("im:id") for e in entries]
                app_ids = [aid for aid in app_ids if aid]
                if not app_ids: continue
                
                lr = requests.get(f"https://itunes.apple.com/lookup?id={','.join(app_ids)}&country={country_code}", timeout=10)
                for info in lr.json().get("results", []):
                    release_date = info.get("releaseDate", "")
                    if not is_within_120_days(release_date): continue
                    dev_name = info.get("artistName", "")
                    dev_url = info.get("sellerUrl", "")
                    cn_entity, confidence, basis = evaluate_entity(dev_name, dev_url)
                    if confidence == "❌排除": continue
                    expected_status = "预约中" if datetime.datetime.strptime(release_date[:10], "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc) > datetime.datetime.now(datetime.timezone.utc) else "已上线"
                    items.append({
                        "name": info.get("trackName", ""), "platform": "app_store", "category": cat_key,
                        "domestic": cn_entity, "confidence": confidence,
                        "overseas": f"{country_name} App Store (原: {dev_name})",
                        "expected": expected_status, "expected_raw": release_date[:10], 
                        "source_ts": datetime.date.today().isoformat(),
                        "source_label": f"App Store {country_name}", "source_url": info.get("trackViewUrl", ""),
                        "basis": f"P1 {basis}", "contact": "—", "pinned": False
                    })
            except Exception: pass
    return items

def scrape_gplay(country_code: str, country_name: str) -> list:
    items = []
    for cat_key, keywords in GPLAY_CATEGORIES.items():
        for keyword in keywords:
            if check_timeout(): break
            try:
                results = search(keyword, lang="en", country=country_code, n_hits=20)
                for r in results:
                    app_id = r.get("appId")
                    if not app_id: continue
                    detail = gplay_app(app_id, lang="en", country=country_code)
                    released = detail.get("released", "")
                    is_preregister = "pre-register" in keyword.lower()
                    if not is_preregister and not is_within_120_days(released): continue
                    dev_name = detail.get("developer", "")
                    dev_url = detail.get("developerWebsite", "")
                    privacy_url = detail.get("privacyPolicy", "")
                    cn_entity, confidence, basis = evaluate_entity(dev_name, dev_url, privacy_url)
                    if confidence == "❌排除": continue
                    items.append({
                        "name": detail.get("title", ""), "platform": "google", "category": cat_key,
                        "domestic": cn_entity, "confidence": confidence,
                        "overseas": f"{country_name} Google Play (原: {dev_name})",
                        "expected": "预约中" if is_preregister or not released else "已上线",
                        "expected_raw": released or "预约阶段", "source_ts": datetime.date.today().isoformat(),
                        "source_label": f"Google Play {country_name}", "source_url": detail.get("url", ""),
                        "basis": f"P1 {basis}", "contact": "—", "pinned": False
                    })
            except Exception: pass
    return items

def scrape_taptap(is_global=False) -> list:
    if check_timeout(): return []
    items = []
    domain = "taptap.io" if is_global else "taptap.cn"
    url = f"https://www.{domain}/webapiv2/app-top/v2/hits?platform=android&type_name=reserve&dataSource=Android"
    headers = {"User-Agent": "Mozilla/5.0", "Referer": f"https://www.{domain}/"}
    try:
        resp = requests.get(url, headers=headers, timeout=10)
        for game in resp.json().get("data", {}).get("list", []):
            title = game.get("title") or game.get("name", "未知")
            app_id = game.get("app_id") or game.get("id")
            items.append({
                "name": title, "platform": "other", "category": "game",
                "domestic": "国内厂商", "confidence": "✅实锤",
                "overseas": "全球" if is_global else "中国大陆",
                "expected": "预约中", "expected_raw": "TapTap 预约", "source_ts": datetime.date.today().isoformat(),
                "source_label": f"TapTap {'国际' if is_global else '国内'}预约榜",
                "source_url": f"https://www.{domain}/app/{app_id}" if app_id else "",
                "basis": "P0 预约榜", "contact": "—", "pinned": False
            })
    except Exception: pass
    return items

def main():
    existing = json.load(open(DATA_FILE, "r", encoding="utf-8")) if os.path.exists(DATA_FILE) else {"items": []}
    name_map = {i["name"]: i for i in existing.get("items", []) if i.get("platform") not in ["app_store", "google"]}
    all_items = []
    all_items.extend(scrape_taptap(False))
    all_items.extend(scrape_taptap(True))
    
    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = [executor.submit(scrape_appstore, code, name) for code, name in COUNTRIES.items()]
        futures += [executor.submit(scrape_gplay, code, name) for code, name in COUNTRIES.items()]
        for future in as_completed(futures):
            try:
                res = future.result()
                if res: all_items.extend(res)
            except Exception: pass

    for i in all_items:
        name_map[i["name"]] = i
        
    cutoff = (datetime.date.today() - datetime.timedelta(days=180)).isoformat()
    kept = [v for v in name_map.values() if v.get("source_ts", "9999") >= cutoff]
    
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump({"updated_at": datetime.datetime.utcnow().isoformat() + "Z", "items": kept}, f, ensure_ascii=False, indent=2)

if __name__ == "__main__":
    main()
