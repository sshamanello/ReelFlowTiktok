// tiktok_upload.mjs
// Запуск:
//   node tiktok_upload.mjs --video "E:\\code\\ReelFlowTiktok\\inbox\\kino009.mp4" --desc "Текст описания" --cookies "./cookies.json" --headless=false
//
// Требуется: npm i puppeteer

import fs from "fs";
import path from "path";
import url from "url";
import os from "os";
import process from "process";
import puppeteer from "puppeteer";

const argv = (() => {
  const args = Object.create(null);
  for (let i = 2; i < process.argv.length; i++) {
    const a = process.argv[i];
    if (a.startsWith("--")) {
      const [k, v] = a.replace(/^--/, "").split("=");
      if (typeof v === "undefined") {
        // флажок формата --headless=false/true или --headless
        const next = process.argv[i + 1];
        if (next && !next.startsWith("--")) {
          args[k] = next;
          i++;
        } else {
          args[k] = "true";
        }
      } else {
        args[k] = v;
      }
    }
  }
  return args;
})();

const VIDEO_PATH = argv.video || "";
const DESCRIPTION = argv.desc || "";
const COOKIES_PATH = argv.cookies || "";
const HEADLESS = String(argv.headless ?? "false").toLowerCase() !== "false";

const TIKTOK_DOMAINS = new Set([
  ".tiktok.com", "tiktok.com",
  ".tiktok.org", "tiktok.org",
  ".tiktokv.com", "tiktokv.com",
  ".tiktokcdn.com", "tiktokcdn.com",
  ".tiktokw.eu", "tiktokw.eu"
]);

function log(...a) { console.log(...a); }
function fail(msg, code = 1) { console.error(msg); process.exit(code); }

function fileExists(p) {
  try { return fs.existsSync(p) && fs.statSync(p).isFile(); } catch { return false; }
}

function readJSON(p) {
  try { return JSON.parse(fs.readFileSync(p, "utf-8")); } catch { return null; }
}

function parseNetscapeCookies(txt) {
  // Простейший парсер формата Netscape (domain \t flag \t path \t secure \t expiry \t name \t value)
  const out = [];
  const lines = txt.split(/\r?\n/);
  for (const line of lines) {
    if (!line || line.startsWith("#")) continue;
    const parts = line.split("\t");
    if (parts.length < 7) continue;
    const [domain,, cookiePath,, expiry, name, value] = parts.map(s => s.trim());
    out.push({
      domain, name, value,
      path: cookiePath || "/",
      expires: Number(expiry) || undefined,
      httpOnly: false,
      secure: false,
      sameSite: "Lax"
    });
  }
  return out;
}

function filterTikTokCookies(cookies) {
  return cookies.filter(c => {
    const d = String(c.domain || "").toLowerCase();
    return TIKTOK_DOMAINS.has(d);
  });
}

async function preflight() {
  try {
    const controller = new AbortController();
    const t = setTimeout(() => controller.abort(), 8000);
    const r = await fetch("https://www.tiktok.com/", { signal: controller.signal });
    clearTimeout(t);
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    log("[~] Префлайт сети OK (tiktok.com доступен)");
    return true;
  } catch (e) {
    log(`[!] Префлайт сети провален: ${e}`);
    return false;
  }
}

// Глубокий селектор через Shadow DOM
async function queryDeep(page, selector, timeoutMs = 20000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const handle = await page.evaluateHandle((sel) => {
      const deepQuery = (root, sel) => {
        const el = root.querySelector(sel);
        if (el) return el;
        const all = root.querySelectorAll("*");
        for (const node of all) {
          if (node.shadowRoot) {
            const found = deepQuery(node.shadowRoot, sel);
            if (found) return found;
          }
        }
        return null;
      };
      return deepQuery(document, sel);
    }, selector);
    const el = await handle.asElement();
    if (el) return el;
    await new Promise(r => setTimeout(r, 300));
  }
  return null;
}

async function clickDeep(page, selector, timeoutMs = 20000) {
  const el = await queryDeep(page, selector, timeoutMs);
  if (!el) return false;
  try {
    await el.evaluate(e => { e.scrollIntoView({ block: "center", inline: "center" }); });
    await el.click({ delay: 60 });
    return true;
  } catch {
    return false;
  }
}

async function setValueDeep(page, selector, value, timeoutMs = 20000) {
  const el = await queryDeep(page, selector, timeoutMs);
  if (!el) return false;
  try {
    await el.evaluate((e) => { e.style.display = "block"; e.style.opacity = 1; });
    // Если input[type=file]
    const tag = await el.evaluate(e => e.tagName.toLowerCase());
    if (tag === "input") {
      const type = await el.evaluate(e => e.getAttribute("type") || "");
      if (type.toLowerCase() === "file") {
        const box = await el.boxModel(); // просто чтобы получить хэндл правильно
        await el.uploadFile(value);
        return true;
      }
    }
    // Иначе текстовые поля
    await el.click({ clickCount: 3 });
    await page.keyboard.type(value, { delay: 10 });
    return true;
  } catch {
    return false;
  }
}

async function run() {
  if (!VIDEO_PATH) fail("Укажи --video <путь к файлу>");
  if (!fileExists(VIDEO_PATH)) fail(`Файл не найден: ${VIDEO_PATH}`);
  if (!DESCRIPTION) log("[!] Пустое описание --desc (продолжим, но лучше указать)");
  if (COOKIES_PATH && !fileExists(COOKIES_PATH)) fail(`Cookies не найден: ${COOKIES_PATH}`);

  const okNet = await preflight();
  if (!okNet) fail("❌ TikTok недоступен на этапе префлайта (проверь VPN/прокси/антивирус)");

  log(`[+] Headless: ${HEADLESS ? "ON" : "OFF"}`);
  log(`[+] Видео: ${VIDEO_PATH}`);
  log(`[+] Описание: ${DESCRIPTION}`);

  const browser = await puppeteer.launch({
    headless: HEADLESS ? "new" : false,
    args: [
      "--disable-gpu",
      "--no-sandbox",
      "--disable-dev-shm-usage",
      "--disable-features=NetworkService,NetworkServiceInProcess",
      // Гасим WebRTC/STUN, чтобы не захлёбывалась сетью
      "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
      "--disable-webrtc"
    ],
    defaultViewport: { width: 1400, height: 900 }
  });

  const page = await browser.newPage();
  await page.setBypassCSP(true);
  await page.setUserAgent("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/115 Safari/537.36");

  // Загружаем и чистим куки
  if (COOKIES_PATH) {
    try {
      const raw = fs.readFileSync(COOKIES_PATH, "utf-8");
      let cookies = null;
      try {
        const json = JSON.parse(raw);
        cookies = Array.isArray(json) ? json : (json.cookies || []);
      } catch {
        cookies = parseNetscapeCookies(raw);
      }
      cookies = filterTikTokCookies(cookies || []);
      if (cookies.length) {
        // Puppeteer требует url для setCookie; разобьём по доменам
        const toSet = cookies.map(c => {
          const domain = c.domain.startsWith(".") ? c.domain.slice(1) : c.domain;
          const url = `https://${domain}/`;
          // Приводим к формату Puppeteer
          const { name, value, path = "/", expires, httpOnly = false, secure = false, sameSite = "Lax" } = c;
          return { name, value, url, path, expires, httpOnly, secure, sameSite };
        });
        // setCookie пачками
        for (const ck of toSet) {
          try { await page.setCookie(ck); } catch { /* пропускаем неисправные */ }
        }
        log(`[+] Загружено куков TikTok: ${toSet.length}`);
      } else {
        log("[!] После фильтрации куков для доменов TikTok ничего не осталось");
      }
    } catch (e) {
      log(`[!] Не удалось применить cookies: ${e.message}`);
    }
  }

  // Переходим к стабильной странице аплоада
  log("[*] Открываю Creator Center Upload…");
  await page.goto("https://www.tiktok.com/creator-center/upload?lang=en", { waitUntil: "domcontentloaded", timeout: 60000 });

  // Убираем cookie-баннер, если появится
  try {
    await clickDeep(page, 'button[data-e2e="cookie-banner-accept"], button[aria-label*="Accept"]', 5000);
  } catch {}

  // Находим input[type=file] в тенях и загружаем файл
  log("[*] Ищу input[type=file]…");
  let okInput = await setValueDeep(page, 'input[type="file"]', VIDEO_PATH, 20000);
  if (!okInput) {
    okInput = await setValueDeep(page, "input[type=file]", VIDEO_PATH, 20000);
  }
  if (!okInput) {
    await browser.close();
    fail("❌ Не нашёл file input в Shadow DOM — проверь верстку/аккаунт");
  }
  log("[+] Файл выбран, жду прогресс/превью…");
  // Ждём появления превью или прогресса
  await page.waitForTimeout(2000);

  // Вставляем описание (поле описания ищем глубоко)
  if (DESCRIPTION) {
    const possibleDescSelectors = [
      '[data-e2e="compose-textarea"]',
      'div[contenteditable="true"][data-e2e*="caption"]',
      'textarea'
    ];
    let descOk = false;
    for (const sel of possibleDescSelectors) {
      descOk = await setValueDeep(page, sel, DESCRIPTION, 8000);
      if (descOk) break;
    }
    if (!descOk) log("[!] Не удалось найти поле описания — публикация продолжится без установки описания");
  }

  // Ждём кнопку публикации
  log("[*] Ищу кнопку Publish…");
  const pubSelectors = [
    'button[data-e2e="post-button"]',
    'button[data-e2e="publish"]',
    'button:has-text("Post")',
    'button:has-text("Publish")'
  ];

  let clicked = false;
  for (const sel of pubSelectors) {
    clicked = await clickDeep(page, sel, 20000);
    if (clicked) break;
  }
  if (!clicked) {
    await browser.close();
    fail("❌ Не нашёл кнопку публикации (Publish/Post)");
  }
  log("[+] Нажал Publish, жду подтверждения…");

  // Ожидаем элемент успеха/тост/редирект
  const successStart = Date.now();
  let success = false;
  while (Date.now() - successStart < 90000) {
    const ok = await queryDeep(page, '[data-e2e="upload-success"], .toast-success, [data-status="success"]', 1500);
    if (ok) { success = true; break; }
    await page.waitForTimeout(1000);
  }

  await browser.close();

  if (!success) fail("⚠️ Публикация не подтвердилась за 90s (возможно, грузится, проверь руками в Creator Center)", 0);

  log("✅ Залито успешно");
  process.exit(0);
}

run().catch(async (e) => {
  console.error("FATAL:", e);
  process.exit(1);
});
