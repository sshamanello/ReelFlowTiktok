import os, csv, shutil, io, requests, time
from pathlib import Path
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from requests.packages.urllib3.exceptions import InsecureRequestWarning # type: ignore
requests.packages.urllib3.disable_warnings(InsecureRequestWarning)
from datetime import datetime, timedelta, timezone


# === TikTok uploader ===
from tiktok_uploader.upload import upload_videos
from tiktok_uploader.auth import AuthBackend
import config
from pathlib import Path

PROJECT_DIR   = config.PROJECT_DIR
INBOX_DIR     = config.INBOX_DIR
UPLOADED_DIR  = config.UPLOADED_DIR
CSV_PATH      = config.CSV_PATH
COOKIES_PATH  = config.COOKIES_PATH

TELEGRAM_BOT_TOKEN = config.TELEGRAM_BOT_TOKEN or os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID   = config.TELEGRAM_CHAT_ID   or os.getenv("TELEGRAM_CHAT_ID", "")

HEADLESS = getattr(config, "HEADLESS", True)
RETRIES  = getattr(config, "RETRIES", 3)
NEEDED_HEADERS = ["name", "description", "complete", "uploaded_at"]


# Московская зона
MSK_TZ = timezone(timedelta(hours=3))

# Telegram
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN") or "7084684070:AAGmLufFvd5f6pugKqkdvJD41m2FzRAZS9U"
TELEGRAM_CHAT_ID   = os.getenv("TELEGRAM_CHAT_ID") or "466688523"

# === Telegram уведомления ===
def tg_notify(text: str):
    token, chat_id = TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
    if not token or not chat_id:
        print("[TG] ⛔ TELEGRAM_* не заданы"); return

    s = requests.Session()
    r = Retry(
        total=3,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "POST"]
    )
    s.mount("https://", HTTPAdapter(max_retries=r))
    s.mount("http://",  HTTPAdapter(max_retries=r))
    url = f"https://api.telegram.org/bot{token}/sendMessage"

    try:
        s.post(url, json={"chat_id": chat_id, "text": text}, timeout=15)
        print("[TG] ✅ Отправлено")
    except Exception as e:
        print(f"[TG] ⚠️ {e}")

# === Авторизация ===
def make_auth():
    return AuthBackend(cookies=COOKIES_PATH)

# === Работа с CSV ===
def read_rows(csv_path: Path):
    base_headers = ["name", "description", "complete"]
    ext_headers  = base_headers + ["uploaded_at"]

    # 1) читаем байты и подбираем кодировку
    with open(csv_path, "rb") as fh:
        raw = fh.read()
    for enc in ("utf-8-sig","utf-8","cp1251","cp866","latin-1"):
        try:
            text = raw.decode(enc); used_encoding = enc; break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="ignore"); used_encoding = "utf-8(ignore)"

    # 2) убираем пустые строки
    lines = [ln for ln in text.splitlines() if ln.strip() != ""]
    if not lines:
        raise RuntimeError("CSV пустой или состоит из пустых строк.")
    text = "\n".join(lines)

    # 3) подбираем корректный разделитель
    candidates = [",",";","\t","|"]
    chosen = None
    rows_iter = None
    headers = []
    for delim in candidates:
        reader = csv.DictReader(io.StringIO(text), delimiter=delim)
        headers = [h.strip().lower() for h in (reader.fieldnames or [])]
        if headers == base_headers or headers == ext_headers:
            chosen = delim
            rows_iter = list(reader)
            break
    if chosen is None:
        raise RuntimeError(
            f"Ожидал заголовки {base_headers} или {ext_headers}, а получил {headers}. "
            f"Кодировка: {used_encoding}"
        )

    have_uploaded_at = ("uploaded_at" in headers)
    rows = []
    for r in rows_iter:
        rows.append({
            "name":        (r.get("name") or "").strip(),
            "description": (r.get("description") or "").strip(),
            "complete":    (r.get("complete") or "").strip(),
            "uploaded_at": (r.get("uploaded_at") or "").strip() if have_uploaded_at else "",
        })
    print(f"[*] CSV OK: {csv_path} (enc={used_encoding}, delim={repr(chosen)}, rows={len(rows)})")
    return rows

def write_rows_atomic(path: Path, rows):
    # если хотя бы у одной строки есть uploaded_at — добавляем колонку
    include_uploaded = any("uploaded_at" in r for r in rows)
    fieldnames = ["name", "description", "complete"] + (["uploaded_at"] if include_uploaded else [])

    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in rows:
            w.writerow({
                "name":        r.get("name", ""),
                "description": r.get("description", ""),
                "complete":    r.get("complete", ""),
                "uploaded_at": r.get("uploaded_at", "") if include_uploaded else "",
            })
    shutil.move(str(tmp), str(path))

# === Загрузка видео ===
RETRIES  = 2
HEADLESS = True

def upload_one(video_path: str, description: str, auth, headless: bool = HEADLESS) -> bool:
    if not os.path.isfile(video_path):
        print(f"[!] Файл не найден: {video_path}")
        return False
    if os.path.getsize(video_path) == 0:
        print(f"[!] Файл пустой: {video_path}")
        return False

    payload = [{"video": video_path, "description": description or ""}]
    last_err = None

    for attempt in range(1, RETRIES + 1):
        try:
            print(f"[*] Пытаюсь загрузить (попытка {attempt}/{RETRIES}): {video_path}")
            failed = upload_videos(videos=payload, auth=auth, headless=headless)
            if failed:
                print(f"[✖] Либа вернула failed: {failed}")
                last_err = RuntimeError(f"upload_videos failed: {failed}")
            else:
                print(f"[✔] Успешно загружено: {video_path}")
                return True
        except Exception as e:
            last_err = e
            print(f"[~] Ошибка попытки {attempt}: {e}")
        time.sleep(3)

    print(f"[!] Не удалось загрузить {video_path}. Последняя ошибка: {last_err}")
    return False

# === Основная логика ===
def main():
    print(f"[*] Читаю CSV: {CSV_PATH}")
    rows = read_rows(CSV_PATH)

    pending = [r for r in rows if r.get("complete") != "+"]
    if not pending:
        print("[*] Нет задач: все строки уже помечены '+'.")
        return

    task = pending[0]
    print("[*] Инициализирую авторизацию через cookies")
    auth = make_auth()

    name = task["name"]
    desc = task["description"]
    video_path = str(INBOX_DIR / name)

    ok = upload_one(video_path, desc, auth, headless=True)
    if ok:
        for r in rows:
            if r is task:
                r["complete"] = "+"
                # Время загрузки (МСК)
                r["uploaded_at"] = datetime.now(MSK_TZ).strftime("%Y-%m-%d %H:%M:%S")
                break
        write_rows_atomic(CSV_PATH, rows)
        tg_notify(f"✅ Залито: {name}")
        print(f"[✔] Готово: {name} @ {r['uploaded_at']}")
        
        # Перемещаем файл
        try:
            UPLOADED_DIR.mkdir(exist_ok=True)
            shutil.move(video_path, str(UPLOADED_DIR / name))
            print(f"[✔] Удалено: {name}")
        except Exception as e:
            print(f"[!] Не удалось переместить: {e}")

        tg_notify(f"✅ Залито: {name}")
        print(f"[+] Готово: {name}")
    else:
        tg_notify(f"❌ Ошибка загрузки: {name}")
        print(f"[!] Ошибка загрузки: {name}")

if __name__ == "__main__":
    main()
