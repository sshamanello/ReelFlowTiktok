from pathlib import Path

SRC = r"E:\code\ReelFlowTiktok\cookies.txt"           # исходный файл (где у тебя доступ)
DST = r"E:\code\ReelFlowTiktok\cookies_tiktok.txt"     # отфильтрованный

# Допустимые домены и имена cookie
KEEP_DOMAINS = {"tiktok.com", ".tiktok.com", "tiktokw.eu", ".tiktokw.eu"}
KEEP_NAMES = {
    "sessionid", "sid_tt", "msToken", "tt_csrf_token", "s_v_web_id",
    "sid_guard", "tt_chain_token", "passport_csrf_token"
}

n_in, n_out = 0, 0
with open(SRC, "r", encoding="utf-8") as fin, open(DST, "w", encoding="utf-8") as fout:
    for line in fin:
        if line.startswith("#") or not line.strip():
            fout.write(line); continue
        n_in += 1
        cols = line.rstrip("\n").split("\t")
        if len(cols) < 7:
            continue
        domain = cols[0].strip()
        name   = cols[5].strip()
        if (domain in KEEP_DOMAINS) and (name in KEEP_NAMES):
            fout.write(line)
            n_out += 1

print(f"Done. Kept {n_out} of {n_in} cookies -> {DST}")
