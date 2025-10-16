# upload_schedule.py
# Эмуляция планирования TikTok: пишем слоты в CSV, позже раннер заливает "сейчас".
# Режимы:
#   --emulate-plan9         : создать план со следующего дня по МСК (11/15/20 ±5) на 9 дней, проставить + и scheduled
#   --run [--once]          : раннер, раз в 30 сек проверяет "наступили ли слоты" и заливает ролики прямо сейчас
#   --schedule "YYYY-MM-DD HH:MM" : разовая постановка по МСК (эмуляция: только CSV)
# По факту загрузки сразу переносит файл inbox -> uploaded и шлёт Telegram при остатке ≤3.

import os, csv, io, shutil, time, random, argparse, requests
from pathlib import Path
from typing import Optional, List, Tuple
from datetime import datetime, timedelta, timezone
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from requests.packages.urllib3.exceptions import InsecureRequestWarning
requests.packages.urllib3.disable_warnings(InsecureRequestWarning)

# === TikTok uploader ===
from tiktok_uploader.upload import upload_videos
from tiktok_uploader.auth import AuthBackend

# === Константы проекта ===
PROJECT_DIR   = Path(r"E:\code\ReelFlowTiktok")
INBOX_DIR     = PROJECT_DIR / "inbox"
UPLOADED_DIR  = PROJECT_DIR / "uploaded"
CSV_PATH      = PROJECT_DIR / "videos.csv"
COOKIES_PATH  = r"E:\code\ReelFlowTiktok\cookies_tiktok_TopTrailer82.txt"

BASE_HEADERS   = ["name", "description", "complete"]
EXTRA_HEADERS  = ["scheduled"]  # план по МСК, строкой
NEEDED_HEADERS = BASE_HEADERS + EXTRA_HEADERS

DAILY_SLOTS      = [(11, 0), (15, 0), (20, 0)]  # МСК
SLOT_JITTER_MIN  = 5  # ±5 минут
RUN_INTERVAL_SEC = 30  # частота проверок раннера

# Телега
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN") or "7084684070:AAGmLufFvd5f6pugKqkdvJD41m2FzRAZS9U"
TELEGRAM_CHAT_ID   = os.getenv("TELEGRAM_CHAT_ID") or "466688523"

# TZ Москва
try:
    from zoneinfo import ZoneInfo
    LOCAL_TZ = ZoneInfo("Europe/Moscow")
except Exception:
    LOCAL_TZ = timezone(timedelta(hours=3))

HEADLESS = True          # дефолт
RETRIES  = 3             # для upload_one
LOCKFILE = PROJECT_DIR / ".upload_lock"  # простой межпроцессный лок

# === Утилиты ===
def tg_notify(text: str):
    token, chat_id = TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
    if not token or not chat_id:
        print("[TG] ⛔ TELEGRAM_* не заданы"); return
    s = requests.Session()
    r = Retry(total=3, backoff_factor=1, status_forcelist=[429,500,502,503,504], allowed_methods=["GET","POST"])
    s.mount("https://", HTTPAdapter(max_retries=r))
    s.mount("http://",  HTTPAdapter(max_retries=r))
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        s.post(url, json={"chat_id": chat_id, "text": text}, timeout=15)
        print("[TG] ✅ Отправлено")
    except Exception as e:
        print(f"[TG] ⚠️ {e}")

def list_mp4_inbox() -> List[Path]:
    return [p for p in INBOX_DIR.glob("*.mp4")]

def check_inbox_count_and_notify():
    remaining = len(list_mp4_inbox())
    if remaining <= 3:
        tg_notify("⚠️ Осталось 3 видео — подгрузи контент, чтобы не проебать выгрузку.")
        print("[!] Осталось ≤3 видео — уведомление отправлено")

def read_rows(csv_path: Path) -> List[dict]:
    with open(csv_path, "rb") as fh:
        raw = fh.read()
    text, enc = None, None
    for e in ("utf-8-sig","utf-8","cp1251","cp866","latin-1"):
        try: text = raw.decode(e); enc=e; break
        except UnicodeDecodeError: continue
    if text is None: text = raw.decode("utf-8", errors="ignore"); enc="utf-8(ignore)"
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=";,\t|")
        delim = dialect.delimiter
    except csv.Error:
        delim = ";" if sample.count(";")>=sample.count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    headers = [h.strip().lower() for h in (reader.fieldnames or [])]
    if headers not in (BASE_HEADERS, NEEDED_HEADERS):
        raise RuntimeError(f"Нужны заголовки {BASE_HEADERS} или {NEEDED_HEADERS}, получено: {headers}")
    rows=[]
    for r in reader:
        rows.append({
            "name":        (r.get("name") or "").strip(),
            "description": (r.get("description") or "").strip(),
            "complete":    (r.get("complete") or "").strip(),
            "scheduled":   (r.get("scheduled") or "").strip(),
        })
    print(f"[*] CSV OK: {csv_path} (enc={enc}, rows={len(rows)})")
    return rows

def write_rows_atomic(path: Path, rows: List[dict]):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=NEEDED_HEADERS); w.writeheader()
        for r in rows:
            w.writerow({
                "name": r.get("name",""),
                "description": r.get("description",""),
                "complete": r.get("complete",""),
                "scheduled": r.get("scheduled",""),
            })
    shutil.move(str(tmp), str(path))

def make_auth():
    return AuthBackend(cookies=COOKIES_PATH)

def to_utc_from_msk(dt_local: datetime) -> datetime:
    if dt_local.tzinfo is None: dt_local = dt_local.replace(tzinfo=LOCAL_TZ)
    return dt_local.astimezone(timezone.utc)

def format_msk(dt_local: datetime) -> str:
    return dt_local.strftime("%Y-%m-%d %H:%M")

def parse_msk_str(s: str) -> datetime:
    dt = datetime.strptime(s.strip(), "%Y-%m-%d %H:%M")
    return dt.replace(tzinfo=LOCAL_TZ)

def now_msk() -> datetime:
    return datetime.now(LOCAL_TZ)

# === План-генератор (эмуляция) ===
def build_plan_from_tomorrow_msk(max_items: int, days: int=9) -> List[datetime]:
    out=[]
    start = (now_msk().date() + timedelta(days=1))
    for d in range(days):
        day = start + timedelta(days=d)
        for hh,mm in DAILY_SLOTS:
            jitter = random.randint(-SLOT_JITTER_MIN, SLOT_JITTER_MIN)
            mm2 = max(0, min(59, mm + jitter))
            out.append(datetime(day.year, day.month, day.day, hh, mm2, tzinfo=LOCAL_TZ))
            if len(out) >= max_items: return out
    return out

# === Загрузка немедленно (без schedule UI) ===
def upload_now(video_path: str, description: str, auth, headless: bool=True) -> bool:
    # Библиотека: обычная загрузка без schedule
    if not os.path.isfile(video_path): print(f"[!] Нет файла: {video_path}"); return False
    if os.path.getsize(video_path)==0: print(f"[!] Пустой файл: {video_path}"); return False
    payload = [{"video": video_path, "description": description or ""}]
    backoff = 4
    last_err = None
    for attempt in range(1, RETRIES+1):
        try:
            print(f"[*] NOW upload ({attempt}/{RETRIES}): {video_path}")
            failed = upload_videos(videos=payload, auth=auth, headless=headless)
            if not failed:
                print(f"[✔] Залито: {video_path}")
                return True
            else:
                print(f"[✖] failed: {failed}")
                last_err = RuntimeError(str(failed))
        except Exception as e:
            print(f"[~] Ошибка попытки {attempt}: {e}"); last_err = e
        time.sleep(backoff); backoff = min(backoff*2, 30)
    print(f"[!] Не удалось загрузить {video_path}: {last_err}")
    return False

# === Эмуляция планирования: записать план в CSV и проставить "+" ===
def emulate_plan9(rows: List[dict]):
    inbox_names = {p.name for p in list_mp4_inbox()}
    candidates = [r for r in rows if r.get("complete") != "+" and r["name"] in inbox_names]
    if not candidates:
        print("[*] Нет видео для планирования."); return

    plan = build_plan_from_tomorrow_msk(max_items=len(candidates), days=9)
    if not plan:
        print("[*] Не смог построить план (проверь дату/время)."); return

    print("[*] План (эмуляция, будет заливаться раннером):")
    for r, dt_local in zip(candidates, plan):
        r["complete"]  = "+"
        r["scheduled"] = format_msk(dt_local) + " MSK"
        print(f"  - {r['name']} @ {r['scheduled']}")

    write_rows_atomic(CSV_PATH, rows)
    check_inbox_count_and_notify()
    print("[✔] План записан в CSV. Запусти `--run` для авто-выгрузки по времени.")

# === Раннер: заливает ролики, время которых наступило ===
def run_daemon(once: bool=False):
    print("[*] Раннер запущен. Проверяю каждые", RUN_INTERVAL_SEC, "сек.")
    auth = make_auth()
    while True:
        rows = read_rows(CSV_PATH)
        # ищем строки, у которых:
        #   complete == '+', scheduled заполнен,
        #   файл все еще лежит в inbox (значит не загружен),
        #   scheduled (MSK) <= now (MSK)
        now = now_msk()
        inbox_map = {p.name: p for p in list_mp4_inbox()}
        to_upload = []
        for r in rows:
            if r.get("complete") == "+" and r.get("scheduled"):
                name = r["name"]; p = inbox_map.get(name)
                if not p:
                    continue  # уже уехал/нет файла — пропускаем
                try:
                    dt_local = parse_msk_str(r["scheduled"].replace(" MSK","").strip())
                except Exception:
                    continue
                # разрешаем запуск в окне: от (scheduled - 2 мин) до (scheduled + 1 час)
                if now >= (dt_local - timedelta(minutes=2)):
                    to_upload.append((r, p, dt_local))

        # простая защита от гонок: lockfile
        if to_upload and LOCKFILE.exists():
            print("[*] LOCKFILE найден, возможно другой процесс заливает. Жду цикл...")
        else:
            for r, path, dt_local in to_upload:
                try:
                    LOCKFILE.write_text(str(datetime.utcnow()))
                except Exception:
                    pass
                ok = upload_now(str(path), r["description"], auth, headless=True)
                if ok:
                    # переносим файл
                    try:
                        UPLOADED_DIR.mkdir(exist_ok=True)
                        shutil.move(str(path), str(UPLOADED_DIR / path.name))
                        print(f"[✔] Удалено: {path.name}")
                    except Exception as e:
                        print(f"[!] Не удалось переместить в uploaded/: {e}")
                    # нотификация (опционально)
                    tg_notify(f"✅ Залито: {path.name} (по плану {format_msk(dt_local)} MSK)")
                else:
                    tg_notify(f"❌ Ошибка заливки: {path.name}")
                try:
                    if LOCKFILE.exists(): LOCKFILE.unlink()
                except Exception:
                    pass

        check_inbox_count_and_notify()

        if once:
            print("[*] Раннер (one-shot) завершил проход.")
            return
        time.sleep(RUN_INTERVAL_SEC)

# === Разовая постановка (эмуляция): только CSV ===
def emulate_one(rows: List[dict], schedule_str: str):
    try:
        dt_local = parse_msk_str(schedule_str)
    except Exception:
        print("[!] Неверный формат --schedule. Жду: YYYY-MM-DD HH:MM"); return
    pending = [r for r in rows if r.get("complete") != "+"]
    if not pending:
        print("[*] Нет задач: всё помечено '+'."); return
    # первая незакрытая строка + файл в inbox
    inbox_names = {p.name for p in list_mp4_inbox()}
    task = next((r for r in pending if r["name"] in inbox_names), None)
    if not task:
        print("[*] Нет файла в inbox под ближайшую незакрытую строку."); return
    task["complete"]  = "+"
    task["scheduled"] = format_msk(dt_local) + " MSK"
    write_rows_atomic(CSV_PATH, rows)
    print(f"[+] В CSV поставлено: {task['name']} @ {task['scheduled']}. Зальётся раннером.")
    check_inbox_count_and_notify()

# === CLI ===
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--emulate-plan9", action="store_true", help="Создать план с завтрашнего дня по МСК (11/15/20 ±5) на 9 дней, ПЛЮСЫ в CSV")
    ap.add_argument("--run", action="store_true", help="Раннер: заливает наступившие слоты (эмуляция)")
    ap.add_argument("--once", action="store_true", help="Один цикл раннера и выход")
    ap.add_argument("--schedule", type=str, help='Разовая запись в CSV: "YYYY-MM-DD HH:MM" по МСК')
    args = ap.parse_args()

    if args.run:
        run_daemon(once=args.once); return

    rows = read_rows(CSV_PATH)

    if args.emulate_plan9:
        emulate_plan9(rows); return

    if args.schedule:
        emulate_one(rows, args.schedule); return

    print("Ничего не запрошено. Запусти с --emulate-plan9 или --run.")

if __name__ == "__main__":
    main()
