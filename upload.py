import os, csv, shutil, io, requests, time, json, tempfile, random, traceback
from pathlib import Path
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from requests.packages.urllib3.exceptions import InsecureRequestWarning  # type: ignore
requests.packages.urllib3.disable_warnings(InsecureRequestWarning)
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
# === TikTok uploader (pip install tiktok-uploader) ===
from tiktok_uploader.upload import upload_videos
from tiktok_uploader.auth import AuthBackend
from core.accounts import get_account_name
from core.auth_cookies import ensure_cookies
import config
from core.accounts import get_account_name
import json
from pathlib import Path
from tiktok_uploader.auth import AuthBackend
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# --- Проектные пути/настройки ---
PROJECT_DIR   = config.PROJECT_DIR
INBOX_DIR     = config.INBOX_DIR
UPLOADED_DIR  = config.UPLOADED_DIR
CSV_PATH      = config.CSV_PATH
ACCOUNT = get_account_name()
COOKIES_PATH = r"E:\code\ReelFlowTiktok\cookies.txt"


TELEGRAM_BOT_TOKEN = config.TELEGRAM_BOT_TOKEN or os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID   = config.TELEGRAM_CHAT_ID   or os.getenv("TELEGRAM_CHAT_ID", "")

# Поведение по умолчанию можно переопределить из config.py
HEADLESS = bool(getattr(config, "HEADLESS", True))
RETRIES  = int(getattr(config, "RETRIES", 2))

# Московская зона
MSK_TZ = timezone(timedelta(hours=3))

# Разрешённые/интересующие домены TikTok (для фильтра куков)
TIKTOK_BASES = (
    "tiktok.com", "tiktokw.eu", "tiktok.org", "tiktokv.com", "tiktokcdn.com"
)

def _pick_session_cookie(cookies: list[dict]) -> dict | None:
    """
    Ищем «сессионный» куки среди популярных имён.
    Предпочитаем домен *.tiktok.com.
    Возвращаем словарь формата, который понимает AuthBackend(cookies_list=...).
    """
    if not cookies:
        return None

    # нормализуем
    norm = []
    for c in cookies:
        name  = (c.get("name") or "").strip()
        value = c.get("value")
        domain = (c.get("domain") or "").strip()
        path = (c.get("path") or "/") or "/"
        if not name or value is None:
            continue
        # приводим домен к виду .example.com
        if domain and not domain.startswith("."):
            domain = "." + domain
        norm.append({"name": name, "value": value, "domain": domain, "path": path})

    # 1) сперва пытаемся найти session-куки именно на *.tiktok.com
    for cand in SESSION_COOKIE_CANDIDATES:
        for c in norm:
            if c["name"].lower() == cand and c["domain"].lstrip(".").endswith("tiktok.com"):
                return c

    # 2) если не нашли — берём любой сессионный на других tiktok-доменах (tiktokw.eu и т.д.)
    for cand in SESSION_COOKIE_CANDIDATES:
        for c in norm:
            if c["name"].lower() == cand and any(
                c["domain"].lstrip(".").endswith(base) for base in TIKTOK_BASES
            ):
                # мини-трюк: подменим домен на .tiktok.com — часто помогает
                return {"name": c["name"], "value": c["value"], "domain": ".tiktok.com", "path": c["path"]}

    return None

def _domain_is_tiktok(d: str) -> bool:
    """
    true если домен принадлежит одному из TIKTOK_BASES.
    Поддерживает 'www.', поддомены и запись с точкой впереди ('.tiktok.com').
    """
    if not d:
        return False
    d = d.lower().lstrip(".")
    return any(d == base or d.endswith("." + base) for base in TIKTOK_BASES)

def _filter_cookies_file(src_path: str) -> str:
    """
    Принимает экспорт браузера (JSON список/объект или Netscape txt) и возвращает путь
    к временному JSON с ТОЛЬКО tiktok-куками, которые понимает tiktok_uploader.
    """
    src = Path(src_path)
    if not src.is_file():
        raise FileNotFoundError(f"Файл cookies не найден: {src_path}")

    raw = src.read_text(encoding="utf-8", errors="ignore")

    # Попробуем JSON
    filtered = []
    try:
        data = json.loads(raw)
        if isinstance(data, dict) and "cookies" in data:
            data = data.get("cookies") or []
        if isinstance(data, list):
            for c in data:
                dom = str(c.get("domain", "")).strip()
                if _domain_is_tiktok(dom):
                    # Нормализуем минимальный набор полей
                    filtered.append({
                        "name":     c.get("name"),
                        "value":    c.get("value"),
                        "domain":   dom if dom.startswith(".") else "." + dom,
                        "path":     c.get("path", "/"),
                        "expires":  c.get("expires"),
                        "httpOnly": bool(c.get("httpOnly", False)),
                        "secure":   True,            # чаще всего требуется
                        "sameSite": c.get("sameSite", "None") or "None",
                    })
    except Exception:
        pass

    # Если JSON не распарсился — пробуем Netscape
    if not filtered:
        for line in raw.splitlines():
            if not line or line.startswith("#"):
                continue
            # Формат: domain \t include_subdomains \t path \t secure \t expires \t name \t value
            parts = line.split("\t")
            if len(parts) >= 7:
                domain = parts[0].strip()
                if _domain_is_tiktok(domain):
                    name  = parts[5].strip()
                    value = parts[6].strip()
                    path  = parts[2].strip() or "/"
                    secure = parts[3].strip().upper() == "TRUE"
                    filtered.append({
                        "name": name,
                        "value": value,
                        "domain": domain if domain.startswith(".") else "." + domain,
                        "path": path,
                        "secure": bool(secure),
                        "httpOnly": False,
                        "sameSite": "None",
                    })

    # Записываем во временный JSON
    dst = tempfile.NamedTemporaryFile(delete=False, suffix=".json")
    dst_path = dst.name
    with open(dst_path, "w", encoding="utf-8") as fh:
        json.dump(filtered, fh, ensure_ascii=False)
    print(f"[~] Отфильтровано tiktok-куков: {len(filtered)} из файла: {src_path}")
    return dst_path



# === Авторизация для tiktok_uploader ===


SESSION_NAMES = {"sessionid","sessionid_ss","sid_tt","sid_tt_ss"}

def _parse_netscape_cookies(txt_path: str):
    cookies = []
    p = Path(txt_path)
    if not p.exists():
        raise FileNotFoundError(f"cookies.txt не найден: {txt_path}")
    for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line or line.startswith("#"): 
            continue
        parts = line.split("\t")
        if len(parts) < 7: 
            continue
        domain, flag, path, secure, expires, name, value = parts[:7]
        dom = (domain or "").strip()
        if dom and not dom.startswith("."):
            dom = "." + dom
        cookies.append({
            "name": name,
            "value": value,
            "domain": dom or ".tiktok.com",
            "path": path or "/",
            "expires": int(expires) if str(expires).isdigit() else None,
            "httpOnly": False,                     # в txt нет этого флага
            "secure": secure.upper() == "TRUE",
            "sameSite": "Lax"
        })
    return cookies

def _pick_session_cookie(cookies):
    for c in cookies:
        if c["name"] in SESSION_NAMES and "tiktok.com" in (c["domain"] or ""):
            return c
    return None

def make_auth():
    cookies = _parse_netscape_cookies(COOKIES_PATH)
    sess = _pick_session_cookie(cookies)
    if not sess:
        raise RuntimeError(
            "В cookies.txt нет sessionid/sid_tt для *.tiktok.com. "
            "Экспортируй куки заново, убедись что залогинен."
        )
    extras = [c for c in cookies if c["name"] in {"tt_csrf_token","msToken"} and "tiktok.com" in c["domain"]]
    print(f"[~] Использую session cookie: {sess['name']} @ {sess['domain']}")
    return AuthBackend(cookies_list=[sess] + extras)
def _preflight_tiktok():
    """
    Лёгкий сетевой префлайт: проверяем доступность обоих хостов.
    """
    try:
        s = requests.Session()
        s.headers.update({"User-Agent": "Mozilla/5.0"})
        r = Retry(
            total=2, backoff_factor=0.5,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["GET"]
        )
        s.mount("https://", HTTPAdapter(max_retries=r))
        ok = True
        for host in ("https://www.tiktok.com/", "https://www.tiktokw.eu/"):
            try:
                resp = s.get(host, timeout=8, verify=False)
                if resp.status_code >= 400:
                    print(f"[!] Префлайт: {host} -> HTTP {resp.status_code}")
                    ok = False
                else:
                    print(f"[~] Предпроверка сети OK: {host}")
            except Exception as e:
                print(f"[!] Префлайт: {host} -> {e}")
                ok = False
        return ok
    except Exception as e:
        print(f"[!] Сбой префлайта: {e}")
        return False

def tg_notify(text: str):
    token, chat_id = TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
    if not token or not chat_id:
        print("[TG] ⛔ TELEGRAM_* не заданы")
        return

    s = requests.Session()
    retry = Retry(
        total=3, backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["POST"]
    )
    s.mount("https://", HTTPAdapter(max_retries=retry))
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        s.post(url, json={"chat_id": chat_id, "text": text}, timeout=15)
        print("[TG] ✅ Отправлено")
    except Exception as e:
        print(f"[TG] ⚠️ {e}")


# === Работа с CSV ===
def read_rows(csv_path: Path):
    base_headers = ["name", "description", "complete"]
    ext_headers  = base_headers + ["uploaded_at"]

    # 1) читаем байты, выбираем кодировку
    with open(csv_path, "rb") as fh:
        raw = fh.read()

    used_encoding = None
    for enc in ("utf-8-sig", "utf-8", "cp1251", "cp866", "latin-1"):
        try:
            text = raw.decode(enc); used_encoding = enc; break
        except UnicodeDecodeError:
            continue
    if used_encoding is None:
        text = raw.decode("utf-8", errors="ignore"); used_encoding = "utf-8(ignore)"

    # уберём возможные BOM-хвосты
    if text.startswith("\ufeff"):
        text = text.lstrip("\ufeff")
    if text.startswith("ï»¿"):
        text = text.replace("ï»¿", "", 1)

    import csv as _csv

    # 2) определяем разделитель
    sample = "".join(text.splitlines(True)[:50])
    try:
        dialect = _csv.Sniffer().sniff(sample, delimiters=",;\t|")
        chosen = dialect.delimiter
    except Exception:
        first_line = text.splitlines()[0] if text.splitlines() else ""
        chosen = max([",",";","\t","|"], key=lambda d: first_line.count(d))

    # 3) читаем заголовок «как есть»
    reader = _csv.reader(io.StringIO(text), delimiter=chosen)
    try:
        raw_headers = next(reader)
    except StopIteration:
        raise RuntimeError("CSV пустой.")

    headers = [str(h).strip().lstrip("\ufeff").replace("ï»¿", "").lower() for h in raw_headers]
    if len(headers) == 1 and chosen in headers[0]:
        headers = [h.strip().lower() for h in headers[0].split(chosen)]

    if headers not in (base_headers, ext_headers):
        raise RuntimeError(
            f"Ожидал заголовки {base_headers} или {ext_headers}, а получил {headers}. "
            f"Кодировка: {used_encoding}, delim={repr(chosen)}"
        )

    have_uploaded_at = ("uploaded_at" in headers)

    # 4) запасной парсер одной строки (если csv.reader сломался на ней)
    def _split_with_quotes(line: str, delim: str):
        out, cur, in_q = [], [], False
        for ch in line:
            if ch == '"':
                in_q = not in_q
                cur.append(ch)
            elif ch == delim and not in_q:
                out.append("".join(cur))
                cur = []
            else:
                cur.append(ch)
        out.append("".join(cur))
        # убираем внешние кавычки и лишние пробелы
        cleaned = []
        for cell in out:
            cell = cell.strip()
            if len(cell) >= 2 and cell[0] == '"' and cell[-1] == '"':
                cell = cell[1:-1]
            cleaned.append(cell)
        return cleaned

    rows = []
    line_no = 1  # уже съели заголовок
    for raw_line in io.StringIO(text).read().splitlines()[1:]:
        line_no += 1
        # обычный разбор
        parsed = next(_csv.reader([raw_line], delimiter=chosen))
        # фоллбэк: если всё слиплось в одно поле — разбираем вручную
        if len(parsed) == 1 and chosen in parsed[0]:
            parsed = _split_with_quotes(parsed[0], chosen)

        # выравниваем длину до заголовков
        if len(parsed) < len(headers):
            parsed += [""] * (len(headers) - len(parsed))
        elif len(parsed) > len(headers):
            parsed = parsed[:len(headers)]

        item = dict(zip(headers, parsed))
        rows.append({
            "name":        (item.get("name") or "").strip(),
            "description": (item.get("description") or "").strip(),
            "complete":    (item.get("complete") or "").strip(),
            "uploaded_at": (item.get("uploaded_at") or "").strip() if have_uploaded_at else "",
        })

    print(f"[*] CSV OK: {csv_path} (enc={used_encoding}, delim={repr(chosen)}, rows={len(rows)})")
    return rows

def write_rows_atomic(path: Path, rows):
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
def upload_one(video_path: str, description: str, auth, headless: bool) -> bool:
    if not os.path.isfile(video_path):
        print(f"[!] Файл не найден: {video_path}")
        return False
    if os.path.getsize(video_path) == 0:
        print(f"[!] Файл пустой: {video_path}")
        return False

    payload = [{"video": video_path, "description": description or ""}]
    last_err = None

    # Алгоритм ретраев:
    # 1..RETRIES: пробуем с текущим headless
    # если все попытки провалились и headless=True — один форс-ретрай с headless=False
    attempts = RETRIES
    use_headless = headless

    for attempt in range(1, attempts + 1):
        try:
            print(f"[*] Пытаюсь загрузить (попытка {attempt}/{attempts}): {video_path}")
            failed = upload_videos(videos=payload, auth=auth, headless=use_headless)
            if failed:
                print(f"[✖] Либа вернула failed: {failed}")
                last_err = RuntimeError(f"upload_videos failed: {failed}")
            else:
                print(f"[✔] Успешно загружено: {video_path}")
                return True
        except Exception as e:
            last_err = e
            print(f"[~] Ошибка попытки {attempt}: {e}")
        # небольшая задержка с джиттером между повторными попытками
        time.sleep(2 + random.random() * 2)

    # Fallback: если падали в headless — сделать один пробный прогон с видимым окном
    if headless:
        try:
            print("[~] Все headless-попытки неудачны. Пробую ещё раз с видимым браузером…")
            failed = upload_videos(videos=payload, auth=auth, headless=False)
            if not failed:
                print(f"[✔] Успешно загружено в видимом режиме: {video_path}")
                return True
            else:
                print(f"[✖] Либа вернула failed (видимый режим): {failed}")
        except Exception as e:
            last_err = e
            print(f"[~] Ошибка в видимом режиме: {e}")

    print(f"[!] Не удалось загрузить {video_path}. Последняя ошибка: {last_err}")
    return False

# === Основная логика ===
def main():
    print(f"[*] Читаю CSV: {CSV_PATH}")
    rows = read_rows(CSV_PATH)

    pending = [r for r in rows if r.get("complete") != "+" and r.get("name")]
    if not pending:
        print("[*] Нет задач: все строки уже помечены '+', или нет валидных имён файлов.")
        return

    # Берём первую задачу и заранее формируем параметры
    task = pending[0]
    name = task["name"]
    desc = task["description"]
    video_path = str((INBOX_DIR / name).resolve())

    print("[*] Инициализирую авторизацию через cookies")
    try:
        auth = make_auth()
    except Exception as e:
        print(f"[!] Не удалось подготовить авторизацию из cookies: {e}")
        tg_notify("❌ Не удалось подготовить cookies для TikTok (проверь файл/домены)")
        return

    # Префлайт сети ДО запуска selenium/браузера
    if not _preflight_tiktok():
        tg_notify("❌ TikTok недоступен на этапе префлайта (проверь VPN/прокси/антивирус/DNS)")
        return

    # Один вызов upload_one, используем глобальный HEADLESS
    ok = upload_one(video_path, desc, auth, headless=HEADLESS)

    if ok:
        uploaded_at = None
        # Отмечаем выполненную строку и время (МСК)
        for r in rows:
            if r is task:
                r["complete"] = "+"
                r["uploaded_at"] = datetime.now(MSK_TZ).strftime("%Y-%m-%d %H:%M:%S")
                uploaded_at = r["uploaded_at"]
                break
        write_rows_atomic(CSV_PATH, rows)

        # Перемещаем файл в uploaded/
        try:
            UPLOADED_DIR.mkdir(exist_ok=True)
            shutil.move(video_path, str((UPLOADED_DIR / name).resolve()))
            print(f"[✔] Перемещено: {name}")
        except Exception as e:
            print(f"[!] Не удалось переместить файл: {e}")

        tg_notify(f"✅ Залито: {name}")
        print(f"[✔] Готово: {name} @ {uploaded_at}")
    else:
        tg_notify(f"❌ Ошибка загрузки: {name}")
        print(f"[!] Ошибка загрузки: {name}")

if __name__ == "__main__":
    print("=== ENTRY ===", flush=True)
    print("Python:", os.sys.version, flush=True)
    print("Executable:", os.sys.executable, flush=True)
    print("CWD:", os.getcwd(), flush=True)
    print("This file:", __file__, flush=True)
    try:
        main()
        print("=== EXIT OK ===", flush=True)
    except Exception:
        print("=== EXCEPTION ===", flush=True)
        traceback.print_exc()
