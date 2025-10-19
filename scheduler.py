import os, csv, io, shutil, argparse, time
from pathlib import Path
from datetime import datetime, timedelta, timezone

# --- конфиг ---
try:
    import config as cfg
except ImportError:
    import config_example as cfg

PROJECT_DIR   = cfg.PROJECT_DIR
INBOX_DIR     = cfg.INBOX_DIR
UPLOADED_DIR  = cfg.UPLOADED_DIR
CSV_PATH      = cfg.CSV_PATH
SCHEDULE_PATH = PROJECT_DIR / "schedule.csv"
COOKIES_PATH  = cfg.COOKIES_PATH
HEADLESS      = getattr(cfg, "HEADLESS", True)
RETRIES       = getattr(cfg, "RETRIES", 3)

# Telegram
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
TELEGRAM_BOT_TOKEN = (getattr(cfg, "TELEGRAM_BOT_TOKEN", "") or os.getenv("TELEGRAM_BOT_TOKEN", ""))
TELEGRAM_CHAT_ID   = (getattr(cfg, "TELEGRAM_CHAT_ID", "") or os.getenv("TELEGRAM_CHAT_ID", ""))

# TikTok uploader
from tiktok_uploader.upload import upload_videos
from tiktok_uploader.auth import AuthBackend

# TZ Москва
MSK_TZ = timezone(timedelta(hours=3))

# === утилиты ===
def tg_notify(text: str):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("[TG] ⛔ нет токена/чата"); return
    s = requests.Session()
    r = Retry(total=3, backoff_factor=1, status_forcelist=[429,500,502,503,504], allowed_methods=["GET","POST"])
    s.mount("https://", HTTPAdapter(max_retries=r))
    try:
        s.post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
               json={"chat_id": TELEGRAM_CHAT_ID, "text": text}, timeout=15)
        print("[TG] ✅")
    except Exception as e:
        print(f"[TG] ⚠️ {e}")

def read_csv_generic(path: Path, need_headers):
    if not path.exists():
        return []
    raw = path.read_bytes()
    for enc in ("utf-8-sig","utf-8","cp1251","latin-1"):
        try:
            text = raw.decode(enc); break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="ignore")
    lines = [ln for ln in text.splitlines() if ln.strip()!=""]
    if not lines: return []
    # переберём delimiters
    for delim in [",",";","\t","|"]:
        reader = csv.DictReader(io.StringIO("\n".join(lines)), delimiter=delim)
        headers = [h.strip().lower() for h in (reader.fieldnames or [])]
        if headers == [h.lower() for h in need_headers]:
            return [ {k: (r.get(k) or "").strip() for k in need_headers} for r in reader ]
    # если не угадали — пробуем первый делимитер по частоте
    first = lines[0]
    delim = max([",",";","\t","|"], key=lambda d: first.count(d))
    reader = csv.DictReader(io.StringIO("\n".join(lines)), delimiter=delim)
    return [ {k: (r.get(k) or "").strip() for k in (reader.fieldnames or [])} for r in reader ]

def write_csv(path: Path, rows, headers):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=headers)
        w.writeheader(); w.writerows(rows)
    tmp.replace(path)

def read_videos():
    rows = read_csv_generic(CSV_PATH, ["name","description","complete","uploaded_at"])
    # поддержка таблицы без uploaded_at
    out=[]
    for r in rows:
        out.append({
            "name": r.get("name",""),
            "description": r.get("description",""),
            "complete": r.get("complete",""),
            "uploaded_at": r.get("uploaded_at",""),
        })
    return out

def write_videos(rows):
    headers = ["name","description","complete"] + (["uploaded_at"] if any(r.get("uploaded_at") for r in rows) else [])
    write_csv(CSV_PATH, rows, headers)

def read_schedule():
    rows = read_csv_generic(SCHEDULE_PATH, ["name","at_msk"])
    # нормализуем формат времени
    for r in rows:
        r["name"] = r.get("name","").strip()
        r["at_msk"] = r.get("at_msk","").strip()
    return [r for r in rows if r["name"] and r["at_msk"]]

def write_schedule(rows):
    write_csv(SCHEDULE_PATH, rows, ["name","at_msk"])

def make_auth():
    return AuthBackend(cookies=COOKIES_PATH)

def list_inbox():
    return {p.name: p for p in INBOX_DIR.glob("*.mp4")}

def upload_file_now(path: Path, description: str, headless: bool=True) -> bool:
    payload = [{"video": str(path), "description": description or ""}]
    auth = make_auth()
    last = None
    for i in range(1, RETRIES+1):
        try:
            mode = "headless" if headless or i <= 2 else "headed"
            use_headless = (mode=="headless")
            print(f"[*] upload try {i}/{RETRIES} ({mode}): {path}")
            failed = upload_videos(videos=payload, auth=auth, headless=use_headless)
            if not failed:
                print(f"[✔] uploaded: {path.name}")
                return True
            print(f"[✖] failed: {failed}")
            last = str(failed)
        except Exception as e:
            print(f"[~] error: {e}")
            last = e
        time.sleep(4 if i<3 else 7)
    print(f"[!] give up: {path.name}. last={last}")
    return False

# === команды ===
def cmd_add(name: str, at_str: str):
    # валидация времени
    try:
        dt = datetime.strptime(at_str.strip(), "%Y-%m-%d %H:%M").replace(tzinfo=MSK_TZ)
    except Exception:
        print("[!] формат времени: YYYY-MM-DD HH:MM (МСК)"); return
    sch = read_schedule()
    sch.append({"name": name, "at_msk": dt.strftime("%Y-%m-%d %H:%M")})
    # удалим дубль того же файла на то же время
    seen=set()
    dedup=[]
    for r in sch:
        key=(r["name"], r["at_msk"])
        if key in seen: continue
        seen.add(key); dedup.append(r)
    write_schedule(dedup)
    print(f"[+] добавлено в расписание: {name} @ {dt.strftime('%Y-%m-%d %H:%M')} MSK")

def cmd_list():
    sch = read_schedule()
    if not sch:
        print("[*] schedule пуст"); return
    sch_sorted = sorted(sch, key=lambda r: r["at_msk"])
    print("[*] Текущая очередь:")
    for r in sch_sorted:
        print(f"  - {r['name']} @ {r['at_msk']} MSK")

def cmd_tick():
    now = datetime.now(MSK_TZ)
    print(f"[*] tick @ {now.strftime('%Y-%m-%d %H:%M:%S')} MSK")
    sch = read_schedule()
    if not sch:
        print("[*] нет задач"); return

    # due = всё, у чего at_msk <= сейчас - 2 минуты (чуть аванс/дедлайн)
    due, later = [], []
    for r in sch:
        try:
            when = datetime.strptime(r["at_msk"], "%Y-%m-%d %H:%M").replace(tzinfo=MSK_TZ)
        except Exception:
            continue
        (due if when <= now+timedelta(minutes=0) else later).append(r)

    if not due:
        print("[*] ничего не наступило"); return

    vids = read_videos()
    inbox = list_inbox()

    # мапа описаний
    desc_map = {v["name"]: v.get("description","") for v in vids}
    # статусы
    changed_videos = False
    processed = []

    for r in sorted(due, key=lambda x: x["at_msk"]):
        name = r["name"]
        p = inbox.get(name)
        if not p:
            print(f"[~] нет файла в inbox: {name}, пропускаю")
            processed.append(r); continue

        desc = desc_map.get(name, "")
        ok = upload_file_now(p, desc, headless=HEADLESS)
        if ok:
            # отметить в videos.csv
            for v in vids:
                if v["name"] == name:
                    v["complete"] = "+"
                    v["uploaded_at"] = datetime.now(MSK_TZ).strftime("%Y-%m-%d %H:%M:%S")
                    changed_videos = True
                    break
            # перенести файл
            try:
                UPLOADED_DIR.mkdir(exist_ok=True)
                shutil.move(str(p), str(UPLOADED_DIR / p.name))
                print(f"[✔] Удалено: {p.name}")
            except Exception as e:
                print(f"[!] move fail: {e}")
            tg_notify(f"✅ Залито: {name} (по расписанию {r['at_msk']} MSK)")
            processed.append(r)
        else:
            tg_notify(f"❌ Ошибка заливки: {name}")

    # сохранить videos.csv при необходимости
    if changed_videos:
        write_videos(vids)

    # удалить выполненные из schedule.csv
    if processed:
        rest = [x for x in sch if x not in processed]
        write_schedule(rest)
        print(f"[+] обработано {len(processed)}, осталось {len(rest)}")

# === CLI ===
def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")

    addp = sub.add_parser("add", help="Добавить видео в расписание")
    addp.add_argument("name", type=str, help="имя файла из inbox/")
    addp.add_argument("at",   type=str, help='время МСК: "YYYY-MM-DD HH:MM"')

    sub.add_parser("list", help="Показать расписание")
    sub.add_parser("tick", help="Обработать наступившие задачи")

    args = ap.parse_args()
    if args.cmd == "add":
        cmd_add(args.name, args.at); return
    if args.cmd == "list":
        cmd_list(); return
    if args.cmd == "tick":
        cmd_tick(); return
    ap.print_help()

if __name__ == "__main__":
    main()
