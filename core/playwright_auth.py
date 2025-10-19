# rf_core/playwright_auth.py
import os
import json
import time
from pathlib import Path
from typing import List, Dict, Optional
from playwright.sync_api import sync_playwright

# Конфиг: куда сохранять куки
from .accounts import account_dir, get_profile_dir, get_cookies_file

# Telegram (опционально)
from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
import requests

SESSION_NAMES = {"sessionid", "sessionid_ss", "sid_tt", "sid_tt_ss"}

def tg_notify(text: str):
    token = os.environ.get("TELEGRAM_BOT_TOKEN") or TELEGRAM_BOT_TOKEN
    chat = os.environ.get("TELEGRAM_CHAT_ID") or TELEGRAM_CHAT_ID
    if not token or not chat:
        print("[tg] skip notify — token/chat not set")
        return
    try:
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat, "text": text}, timeout=10).raise_for_status()
        print("[tg] notified")
    except Exception as e:
        print("[tg] notify failed:", e)

def norm_cookie_for_uploader(c: Dict) -> Dict:
    # Playwright cookie keys: name, value, domain, path, expires (float), httpOnly, secure, sameSite
    dom = c.get("domain") or ".tiktok.com"
    if not dom.startswith("."):
        dom = "." + dom
    return {
        "name": c.get("name"),
        "value": c.get("value"),
        "domain": dom,
        "path": c.get("path") or "/",
        "expires": c.get("expires"),
        "httpOnly": c.get("httpOnly", False),
        "secure": c.get("secure", True),
        "sameSite": c.get("sameSite") or "Lax"
    }

def extract_tiktok_cookies(cookies: List[Dict]) -> List[Dict]:
    out = []
    for c in cookies:
        dom = (c.get("domain") or "").lower()
        if "tiktok.com" in dom:
            out.append(norm_cookie_for_uploader(c))
    return out

def has_session_cookie(cookies: List[Dict]) -> bool:
    for c in cookies:
        if c.get("name") in SESSION_NAMES and "tiktok.com" in (c.get("domain") or ""):
            return True
    return False

def ensure_playwright_cookies(account: str,
                              user_data_dir: Optional[str] = None,
                              profile_dir: Optional[str] = None,
                              headful_on_missing_session: bool = True,
                              login_wait_seconds: int = 60) -> Path:
    """
    Возвращает путь к cookies.json (accounts/<account>/cookies.json).
    Если куки отсутствуют или нет session — пытается вытащить из userDataDir/profile.
    Если session не найден и headful_on_missing_session=True — откроет окно и даст время на ручной вход.
    """
    if user_data_dir is None:
        # по умолчанию — клонированный профиль внутри проекта
        user_data_dir = os.environ.get("CHROME_USER_DATA")  # можно задавать извне
    if profile_dir is None:
        profile_dir = os.environ.get("CHROME_PROFILE_DIR") or "Default"

    acc_dir = account_dir(account)
    acc_dir.mkdir(parents=True, exist_ok=True)
    out_path = get_cookies_file(account)

    launch_args = {}
    # Playwright принимает user_data_dir in "launch_persistent_context"
    # Если указан user_data_dir в окружении — используем его. Иначе создаём временный local profile (get_profile_dir)
    if user_data_dir:
        persistent_dir = Path(user_data_dir) / profile_dir
    else:
        persistent_dir = get_profile_dir(account)

    persistent_dir = str(persistent_dir)

    print(f"[pw] persistent profile dir: {persistent_dir} (headful_on_missing_session={headful_on_missing_session})")

    with sync_playwright() as pw:
        # Запускаем persistent context (не headless для работы с реальным профилем лучше headful=False? Playwright maps headless differently)
        browser_type = pw.chromium
        context = browser_type.launch_persistent_context(user_data_dir=persistent_dir,
                                                         headless=not headful_on_missing_session,
                                                         args=[
                                                             "--no-first-run",
                                                             "--no-default-browser-check",
                                                         ])
        try:
            # Получаем куки из текущего контекста
            cookies = context.cookies()
            tt = extract_tiktok_cookies(cookies)
            print(f"[pw] found tiktok cookies: {len(tt)}")

            if has_session_cookie(tt):
                out_path.write_text(json.dumps(tt, ensure_ascii=False, indent=2), encoding="utf-8")
                print(f"[pw] saved cookies -> {out_path}")
                return out_path

            # Нет session — если разрешено, открываем окно и ждём ручной логин
            if headful_on_missing_session:
                page = context.new_page()
                page.goto("https://www.tiktok.com/login", timeout=60000)
                print("[pw] opened login page — please login manually in the opened window")
                start = time.time()
                while time.time() - start < login_wait_seconds:
                    time.sleep(2)
                    cookies = context.cookies()
                    tt = extract_tiktok_cookies(cookies)
                    if has_session_cookie(tt):
                        out_path.write_text(json.dumps(tt, ensure_ascii=False, indent=2), encoding="utf-8")
                        print(f"[pw] saved cookies after manual login -> {out_path}")
                        context.close()
                        return out_path
                # если вышли по таймауту
                print("[pw] manual login timeout — session cookie still missing")
                tg_notify(f"ReelFlow: manual login timed out for account {account}. Please login in browser.")
                # сохраняем whatever (diagnostics) - maybe empty
                out_path.write_text(json.dumps(tt, ensure_ascii=False, indent=2), encoding="utf-8")
                context.close()
                return out_path

            # headful_on_missing_session == False и нет session — сохраняем найденное (возможно пусто)
            out_path.write_text(json.dumps(tt, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[pw] saved cookies (no session) -> {out_path}")
            context.close()
            return out_path
        finally:
            try:
                context.close()
            except Exception:
                pass
