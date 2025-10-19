# core/accounts.py
import os
from pathlib import Path
from config import PROJECT_DIR

# База для всех аккаунтов
ACCOUNTS_DIR = PROJECT_DIR / "accounts"
ACCOUNTS_DIR.mkdir(parents=True, exist_ok=True)

def get_account_name() -> str:
    """Имя аккаунта из ENV (TF_ACCOUNT) или дефолт."""
    return os.environ.get("TF_ACCOUNT", "TopTrailer82")

def account_dir(account: str) -> Path:
    """Папка аккаунта: PROJECT_DIR/accounts/<account>/"""
    d = ACCOUNTS_DIR / account
    d.mkdir(parents=True, exist_ok=True)
    return d

def get_profile_dir(account: str) -> Path:
    """
    Папка профиля для браузера (Playwright/Selenium).
    Для Playwright сюда можно передать как user_data_dir.
    """
    p = account_dir(account) / "profile"
    p.mkdir(parents=True, exist_ok=True)
    return p

def get_cookies_file(account: str) -> Path:
    """Файл cookies.json для текущего аккаунта."""
    return account_dir(account) / "cookies.json"
