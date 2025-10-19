import json, time
from datetime import datetime, timedelta
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from pathlib import Path
from .accounts import get_profile_dir, get_cookies_file
import os
from datetime import datetime, timedelta
from pathlib import Path
MAX_AGE_DAYS = 7

# rf_core/auth_cookies.py
import os
...
def _make_driver(profile_dir: Path, headless=False, external=False,
                 chrome_user_data=None, chrome_profile_dir=None):
    from selenium.webdriver.chrome.service import Service
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options

    opts = Options()
    if external and chrome_user_data and chrome_profile_dir:
        # ПОДКЛЮЧАЕМ ТВОЙ РЕАЛЬНЫЙ ПРОФИЛЬ CHROME
        opts.add_argument(f'--user-data-dir={chrome_user_data}')
        opts.add_argument(f'--profile-directory={chrome_profile_dir}')
    else:
        # локальный профиль проекта
        opts.add_argument(f'--user-data-dir={str(profile_dir)}')

    if headless:
        opts.add_argument("--headless=new")
    opts.add_argument("--no-first-run")
    opts.add_argument("--no-default-browser-check")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--disable-background-networking")

    # если есть локальный chromedriver — можно указать путь:
    # service = Service(r"C:\path\to\chromedriver.exe"); return webdriver.Chrome(service=service, options=opts)
    return webdriver.Chrome(options=opts)

def save_cookies(account: str, headless=False):
    import os, json, time

    chrome_user_data = os.environ.get("CHROME_USER_DATA")
    chrome_profile   = os.environ.get("CHROME_PROFILE_DIR")
    external = bool(chrome_user_data and chrome_profile)

    # отладочный лог — чтобы видеть, каким путём идём
    print(f"[auth] mode=external:{external} user-data={chrome_user_data} profile-dir={chrome_profile}")
    # защита от случайного attach
    os.environ.pop("CHROME_DEBUG_PORT", None)

    profile = get_profile_dir(account)
    out = get_cookies_file(account)
    driver = _make_driver(
        profile, headless=headless, external=external,
        chrome_user_data=chrome_user_data, chrome_profile_dir=chrome_profile
    )

    try:
        # ОБЯЗАТЕЛЬНО включаем Network-домен для CDP
        driver.execute_cdp_cmd("Network.enable", {})

        # 1) Считываем все куки из профиля (без переходов)
        all_cookies = driver.execute_cdp_cmd("Network.getAllCookies", {}).get("cookies", [])

        def norm_domain(d: str) -> str:
            d = (d or "").lower().strip()
            return "." + d if d and not d.startswith(".") else d

        tt = []
        for c in all_cookies:
            dom = norm_domain(c.get("domain", ""))
            if "tiktok.com" in dom:
                tt.append({
                    "name": c.get("name"),
                    "value": c.get("value"),
                    "domain": dom or ".tiktok.com",
                    "path": c.get("path") or "/",
                    "expires": c.get("expires"),
                    "httpOnly": bool(c.get("httpOnly", False)),
                    "secure": bool(c.get("secure", True)),
                    "sameSite": c.get("sameSite", "Lax"),
                })

        # 2) Если пусто — откроем /login и дадим время, потом повторим CDP
        if not tt:
            driver.get("https://www.tiktok.com/login")
            print("[auth] Открыл TikTok Login. Войди в аккаунт (60 сек).")
            time.sleep(60)
            driver.execute_cdp_cmd("Network.enable", {})
            all_cookies = driver.execute_cdp_cmd("Network.getAllCookies", {}).get("cookies", [])
            tt = []
            for c in all_cookies:
                dom = norm_domain(c.get("domain", ""))
                if "tiktok.com" in dom:
                    tt.append({
                        "name": c.get("name"),
                        "value": c.get("value"),
                        "domain": dom or ".tiktok.com",
                        "path": c.get("path") or "/",
                        "expires": c.get("expires"),
                        "httpOnly": bool(c.get("httpOnly", False)),
                        "secure": bool(c.get("secure", True)),
                        "sameSite": c.get("sameSite", "Lax"),
                    })

        # 3) Пишем файл (даже если tt пустой — для диагностики)
        out.write_text(json.dumps(tt, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[auth] Куки сохранены → {out} (tiktok.com: {len(tt)} шт.)")
        return out
    finally:
        driver.quit()

def cookies_fresh(path: Path, max_age_days: int = 7) -> bool:
    """
    Проверяет, что файл cookies.json существует и не старше max_age_days.
    """
    if not path.exists():
        return False
    try:
        mtime = datetime.fromtimestamp(path.stat().st_mtime)
        age = (datetime.now() - mtime).days
        return age < max_age_days
    except Exception:
        return False

def ensure_cookies(account: str, force_refresh: bool = False, headless: bool = False) -> Path:
    cookies_path = get_cookies_file(account)
    # обновляем если нет/протухли/принудительно
    if force_refresh or not cookies_fresh(cookies_path):
        print("[auth] Куки отсутствуют или устарели — обновляю.")
        save_cookies(account, headless=headless)

    # мини-валидация: есть ли sessionid?
    try:
        data = json.loads(cookies_path.read_text(encoding="utf-8"))
        found = any(
            (c.get("name") in {"sessionid","sessionid_ss","sid_tt","sid_tt_ss"})
            and ("tiktok.com" in (c.get("domain") or ""))
            for c in data
        )
        if not found:
            print("[auth] ⚠️ В cookies.json не найден session куки. Открою окно ещё раз для входа.")
            save_cookies(account, headless=False)  # второй шанс, headful
    except Exception:
        print("[auth] ⚠️ Не удалось прочитать cookies.json — пересоздаю.")
        save_cookies(account, headless=False)

    return cookies_path
