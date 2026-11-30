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
START_TIME = time.time()
MAX_RUNTIME = 600  # 10分钟硬熔断，防止超时

# 覆盖核心出海国家/地区
COUNTRIES = {
    "us": "美国", "jp": "日本", "kr": "韩国", "tw": "中国台湾", 
    "hk": "中国香港", "sa": "沙特", "ae": "阿联酋", "id": "印尼", 
    "vn": "越南", "th": "泰国", "my": "马来西亚", "ph": "菲律宾"
}

# 覆盖全品类
APPSTORE_GENRES = {"game": "6014", "lifestyle": "6012", "utilities": "6002", "social": "6005"}
GPLAY_CATEGORIES = {
    "game": ["pre-register game", "new mobile game", "strategy game"],
    "lifestyle": ["new lifestyle app", "pre-register lifestyle"],
    "utilities": ["new utility app", "pre-register utility"],
    "social": ["new social app", "pre-register social"]
}

# ================= 穿透逻辑与词库 =================
# 1. 集团级 / 国内出海知名大厂（✅实锤）
CONFIRMED_CN_STUDIOS = [
    "tencent", "netease", "mihoyo", "hoyoverse", "lilith", "funplus", "hypergryph", 
    "yostar", "moonton", "habby", "igg", "century", "perfect world", "37 interactive", 
    "efun", "tap4fun", "farlight", "archosaur", "kingsgroup", "onemt", "joycast", 
    "spinX", "happyelements", "papergames", "xishanju", "kingsoft", "cheetah", "dianping"
]

# 2. 常见运营壳/海外发行品牌（⚠️需验证）
SHELL_CN_STUDIOS = ["bigo", "starunion", "yotta", "longe", "dragonest", "kick9", "ezjoy", "firestix"]

# 3. 海外巨头/纯外企黑名单（❌排除）
OVERSEAS_BLACKLIST = [
    "facebook", "meta", "google", "apple", "amazon", "microsoft", "netflix", "spotify", 
    "tiktok", "supercell", "zynga", "king", "ea", "gameloft", "riot", "roblox", "epic games", 
    "ubisoft", "take-two", "bandai", "square enix", "konami", "sega", "nexon"
]

# 4. 名称特征词库
CN_COMPANY_SUFFIXES = ["co., ltd", "co.,ltd", "technology", "network", "interactive", "entertainment", "information", "software", "digital", "game", "studio"]
CN_CITY_PINYIN = ["beijing", "shanghai", "shenzhen", "guangzhou", "hangzhou", "chengdu", "xiamen", "fuzhou", "suzhou", "wuhan", "nanjing", "zhuhai", "xi'an", "tianjin", "chongqing"]

def check_timeout():
    return (time.time() - START_TIME) > MAX_RUNTIME

# ================= 精准时间判断 (120天 + 未来预约) =================
def is_within_120_days(date_str: str) -> bool:
    if not date_str: return False
    try:
        for fmt in ("%Y-%m-%d", "%b %d, %Y", "%Y-%m-%dT%H:%M:%SZ"):
            try:
                dt = datetime.datetime.strptime(date_str[:19], fmt).replace(tzinfo=datetime.timezone.utc)
                now = datetime.datetime.now(datetime.timezone.utc)
                # 1. 未来时间（预约产品）  2. 过去120天内
                return dt > now or (now - dt).days <= 120
            except ValueError:
                continue
        return False
    except Exception:
        return False

# ================= 深度穿透引擎 =================
def evaluate_entity(dev_name: str, dev_url: str, privacy_url: str = "") -> tuple:
    """
    返回 (国内主体判定结果, 置信度标签, 依据说明)
    优先级：黑名单剔除 -> 白名单实锤 -> 网页实锤(ICP) -> 网页佐证(+86/版权) -> 名称疑似
    """
    name_lower = str(dev_name).lower()
    url_lower = str(dev_url).lower() if dev_url else ""
    
    # 1. 绝对排除纯海外
    if any(bad in name_lower for bad in OVERSEAS_BLACKLIST):
        return "", "❌排除", "命中海外黑名单"
        
    # 2. 白名单直接实锤
    if any(studio in name_lower for studio in CONFIRMED_CN_STUDIOS):
        return dev_name, "✅实锤", "命中出海大厂白名单"
        
    # 3. 域名直接实锤
    if ".cn" in url_lower or "qq.com" in url_lower or "163.com" in url_lower:
        return dev_name, "✅实锤", "官网域名包含国内特征(.cn等)"
        
    # 4. 中文名实锤
    if re.search(r'[\u4e00-\u9fa5]', dev_name):
        return dev_name, "✅实锤", "开发者名称包含中文"

    # 5. 深度网页抓取验证 (仅当有嫌疑且提供了网址时)
    is_suspect = any(shell in name_lower for shell in SHELL_CN_STUDIOS) or \
                 any(city in name_lower for city in CN_CITY_PINYIN) or \
                 any(suffix in name_lower for suffix in CN_COMPANY_SUFFIXES)
                 
    if is_suspect or privacy_url:
        target_url = privacy_url if privacy_url else dev_url
        if target_url and target_url.startswith("http"):
            try:
                headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
                r = requests.get(target_url, headers=headers, timeout=3)
                r.encoding = r.apparent_encoding
                text = r.text
                
                # 寻找 ICP 备案号（最高级别的企业实锤）
                icp_match = re.search(r'((?:京|沪|粤|浙|苏|闽|川|鄂|湘|皖|鲁|豫|冀|陕|渝|辽|吉|黑|云|贵|甘|青|台|桂|蒙|藏|宁|新)ICP备\d+号(?:-\d+)?)', text)
                if icp_match:
                    return f"国内备案主体({icp_match.group(1)})", "✅实锤", "隐私政策/官网含ICP备案"
                
                # 寻找 +86 联系方式
                if re.search(r'\+86[\s\-]?1[3-9]\d{9}', text) or "86-" in text:
                    return f"{dev_name}(运营壳)", "⚠️高度疑似", "官网含+86联系方式"
                    
                # 版权声明特征
                copyright_match = re.search(r'©.*?(co\.,?\s*ltd|technology|network|interactive|game)', text.lower())
                if copyright_match:
                    return f"{dev_name}(运营壳)", "⚠️高度疑似", "版权声明含国内公司特征"
                    
            except Exception:
                pass # 网页抓取失败静默跳过

    # 6. 如果没有抓到网页实锤，只能靠名字特征兜底
    if is_suspect:
        return f"疑似国内团队({dev_name})", "❓线索待核验", "名称含壳特征/城市拼音/公司后缀"

    # 7. 纯路人，直接丢弃（既然只要国内出海）
    return "", "❌排除", "特征不足，无法穿透为国内主体"

# ================= 抓取模块 =================
def scrape_appstore(country_code: str, country_name: str) -> list:
    items = []
    for cat_key, genre_id in APPSTORE_GENRES.items():
        if check_timeout(): break
        # 扩大抓取量：同时抓免费榜和畅销榜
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
                    
                    # 穿透引擎判定
                    cn_entity, confidence, basis = evaluate_entity(dev_name, dev_url)
                    if confidence == "❌排除": continue
                    
                    expected_status = "预约中" if datetime.datetime.strptime(release_date[:10], "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc) > datetime.datetime.now(datetime.timezone.utc) else "已上线"
                    
                    items.append({
                        "name": info.get("trackName", ""), "platform": "app_store", "category": cat_key,
                        "domestic": f"{cn_entity} {confidence}",
                        "overseas": f"{country_name} App Store (原: {dev_name})",
                        "expected": expected_status, "expected_raw": release_date[:10], 
                        "source_ts": datetime.date.today().isoformat(),
                        "source_label": f"App Store {country_name}", "source_url": info.get("trackViewUrl", ""),
                        "basis": f"P1 {basis}", "contact": "—", "pinned": False
                    })
            except Exception:
                pass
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
                        "domestic": f"{cn_entity} {confidence}",
                        "overseas": f"{country_name} Google Play (原: {dev_name})",
                        "expected": "预约中" if is_preregister or not released else "已上线",
                        "expected_raw": released or "预约阶段", "source_ts": datetime.date.today().isoformat(),
                        "source_label": f"Google Play {country_name}", "source_url": detail.get("url", ""),
                        "basis": f"P1 {basis}", "contact": "—", "pinned": False
                    })
            except Exception:
                pass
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
                "domestic": "国内厂商 ✅实锤", "overseas": "全球" if is_global else "中国大陆",
                "expected": "预约中", "expected_raw": "TapTap 预约", "source_ts": datetime.date.today().isoformat(),
                "source_label": f"TapTap {'国际' if is_global else '国内'}预约榜",
                "source_url": f"https://www.{domain}/app/{app_id}" if app_id else "",
                "basis": "P0 预约榜", "contact": "—", "pinned": False
            })
    except Exception:
        pass
    return items

# ================= 多线程调度器 =================
def main():
    existing = json.load(open(DATA_FILE, "r", encoding="utf-8")) if os.path.exists(DATA_FILE) else {"items": []}
    
    # 清理旧的应用商店数据，保留三方数据
    name_map = {i["name"]: i for i in existing.get("items", []) if i.get("platform") not in ["app_store", "google"]}
    
    all_items = []
    
    # 1. 抓取 TapTap
    print("抓取 TapTap 预约榜...")
    all_items.extend(scrape_taptap(False))
    all_items.extend(scrape_taptap(True))
    
    # 2. 多线程并发抓取应用商店（防超时神器，速度提升 5-10 倍）
    print("启动多线程并发抓取 12 国应用商店...")
    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = []
        for code, name in COUNTRIES.items():
            futures.append(executor.submit(scrape_appstore, code, name))
            futures.append(executor.submit(scrape_gplay, code, name))
            
        for future in as_completed(futures):
            try:
                res = future.result()
                if res: all_items.extend(res)
            except Exception as e:
                print(f"线程抓取异常: {e}")

    # 3. 合并、去重、保存
    print(f"抓取完成，开始合并... 本次共获取 {len(all_items)} 条有效穿透数据")
    for i in all_items:
        name_map[i["name"]] = i
        
    # 保留最近 180 天的数据（给前端留余地）
    cutoff = (datetime.date.today() - datetime.timedelta(days=180)).isoformat()
    kept = [v for v in name_map.values() if v.get("source_ts", "9999") >= cutoff]
    
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump({"updated_at": datetime.datetime.utcnow().isoformat() + "Z", "items": kept}, f, ensure_ascii=False, indent=2)
    print(f"入库成功，当前库中共 {len(kept)} 条数据。")

if __name__ == "__main__":
    main()
