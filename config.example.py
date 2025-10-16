from pathlib import Path

# БАЗОВЫЕ ПУТИ (можешь оставить относительные)
PROJECT_DIR   = Path(__file__).resolve().parent
INBOX_DIR     = PROJECT_DIR / "inbox"
UPLOADED_DIR  = PROJECT_DIR / "uploaded"
CSV_PATH      = PROJECT_DIR / "videos.csv"

# Путь к cookies-файлу (локально у каждого свой)
COOKIES_PATH  = str(PROJECT_DIR / "cookies_example.txt")

# Telegram (оставляем пустым в примере)
TELEGRAM_BOT_TOKEN = ""
TELEGRAM_CHAT_ID   = ""

# Поведение
HEADLESS = True
RETRIES  = 3
