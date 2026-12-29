# UIDAI e-Aadhaar Telegram Bot

Telegram se chalne wala e-Aadhaar downloader. User chat me number bhejta hai, bot
UIDAI portal kholta hai, captcha image chat me bhejta hai, user captcha type karta
hai, phir login OTP → download OTP → **PDF seedha chat me**.

Sab kuch ek process me: `python bot.py`. Sirf 7 files hain, GitHub pe seedha daal sakte ho.

```
[user]  Aadhaar / mobile number
   ↓
[queue] admin pehle, phir line order — ek finish, phir dusri
   ↓
[bot]   UIDAI login page → captcha image  ──►  chat
[user]  captcha text
   ↓
[bot]   Send OTP  →  OTP aapke mobile par
[user]  login OTP (ya poora SMS forward)
   ↓
[bot]   download page → naya captcha      ──►  chat
[user]  captcha text
[bot]   Send OTP
[user]  download OTP
   ↓
[bot]   PDF  ─────────────────────────────►  chat
```

## Files (bas 8)

| File | Kya karta hai |
|---|---|
| `main.py` | **Panel entry point** — `python main.py` se sab kuch chalta hai (bot + browser) |
| `bot.py` | Telegram handlers, FSM, **queue**, sqlite (users/jobs/quota), PDF unlock |
| `engine.py` | Config (token/admin), UIDAI selectors, captcha OCR, Playwright flow |
| `requirements.txt` | Python deps |
| `start.sh` | VPS / shell ke liye one-shot start (deps check + `bot.py`) |
| `bootstrap.py` | Rootless chromium + system libs installer (bot ke andar background me) |
| `.wispbyte/deploy.sh` | Wispbyte startup hook (fast no-op — panel khud pip install karta hai) |
| `Dockerfile` | Playwright image — Koyeb / Railway / Fly ke liye |
| `README.md` | Ye file |
| `.gitignore` | `.env`, data, pdf, cache — token commit nahi hoga |

## Token / Admin (already set)

`engine.py` ke top pe default values daal di hui hain:

```python
DEFAULT_BOT_TOKEN = "9163321592:AAG...si9U"   # @lordadharbot
DEFAULT_ADMIN_IDS = "8693300983"
```

Env (`BOT_TOKEN`, `ADMIN_IDS`) se override ho jati hain. `.env` chaho to bana lo
(gitignored hai):

```
BOT_TOKEN=...
ADMIN_IDS=8693300983
```

> Repo public karna ho to token hata ke panel ke env vars me daalo, warna koi bhi
> bot ko control kar sakta hai. Private repo me koi dikkat nahi.

## Queue kaise chalti hai

- Ek time par **ek hi request** (`MAX_CONCURRENT=1`) — pehli complete / cancel /
  timeout hone ke baad hi agli shuru hoti hai.
- **Admin ki request sabse pehle.** Admin ka job queue ke top par lagta hai; agar
  koi normal user ka session chal raha ho to wo hat jaata hai (usko message chala
  jata hai) aur admin ka session turant shuru.
- Normal users aapas me FIFO (jo pehle aaya wo pehle).
- Queue me wait karte user ko position batayi jati hai; `/queue` se poori line dikhti hai.
- Session idle timeout (`FLOW_IDLE_SECONDS`, default 600s) ke baad khud band ho
  jata hai taaki line aage badhe.

## Commands

| Command | Kaam |
|---|---|
| `/start` | naya download shuru |
| `/cancel` | session/queue band |
| `/refresh` | naya captcha |
| `/status` | abhi ka step + queue position |
| `/queue` | queue me kaun hai (sabko dikhta hai) |
| `/me` | apna usage |
| `/otp <number>` | **admin only** — seedha admin-priority queue me daalo (e.g. `/otp 7282838211`) |
| `/stats` `/jobs` | admin only |
| `/browser` | **admin only** — browser status, ya turant dobara setup |
| `/diag` | **admin only** — python / playwright / disk / browser snapshot |
| `/ban` `/unban` `/broadcast` | admin only |

## Test (OTP check)

1. Bot ko host par chalao (ya local: `pip install -r requirements.txt && python -m playwright install --only-shell chromium && python bot.py`).
2. Telegram me **@lordadharbot** kholo → `/start` (pehli baar Start dabana zaroori hai, warna bot chat nahi kar sakta).
3. Mobile number `7282838211` bhejo → captcha image aayega → captcha type karo →
   bot **Send OTP** click karega → aapke phone par UIDAI ka 6-digit OTP aayega.
4. Admin shortcut: `/otp 7282838211` bhejo — seedha queue me sabse pehle.

## Config (env vars, optional)

| Var | Default | Matlab |
|---|---|---|
| `BOT_TOKEN` | (upar wala) | BotFather token |
| `ADMIN_IDS` | `8693300983` | comma separated admin ids |
| `ALLOWED_IDS` | empty | empty = sab allowed, warna whitelist |
| `HEADLESS` | `true` | server par true hi rakho |
| `MAX_CONCURRENT` | `1` | ek time par kitne browser (512MB par 1 hi) |
| `FLOW_IDLE_SECONDS` | `600` | idle session auto-close |
| `CHROMIUM_PATH` | empty | system chrome path |
| `PROXY_URL` | empty | egress proxy (UIDAI block kare to kaam aata hai) |
| `AUTO_CAPTCHA` | `false` | OCR on (ddddocr; auto install sirf `start.sh` par) |
| `DAILY_QUOTA` | `20` | per user per day |
| `DATA_DIR` | `data` | db + pdfs |

## Wispbyte / panel host

Wispbyte ka startup command khud se chalta hai (deploy.sh -> pip -> PY_FILE).
Kuch set karne ki zarurat nahi, bas repo push karo:

1. GitHub repo me ye files (incl. `main.py` + `bootstrap.py` + `.wispbyte/deploy.sh`) daalo.
2. Panel me **PY_FILE = `main.py`** rakho (Wispbyte ka default yahi hota hai).
   ⚠️ PY_FILE me `bootstrap.py` **mat** daalo — browser setup bot ke andar khud
   chalta hai. (Agar galti se `bootstrap.py` daal diya, to wo bhi ab
   exit nahi karega — browser setup ke baad usi process me bot start kar deta hai.)
3. **Start** dabao. Bot turant online aa jata hai (5-10 second):
   - `.wispbyte/deploy.sh` kuch nahi karta (instant, non-fatal) — panel khud
     `pip install -U --prefix .local -r requirements.txt` chala deta hai
   - browser **background me** set hota hai — bot ko rokte nahi
4. Browser setup me 1-3 minute lagta hai (pehli baar):
   - `bootstrap.py` Playwright ka **chromium headless shell** download karta hai
     (~110MB, full chromium se aadha) — `~/.cache/ms-playwright`
   - default CDN fail ho to khud mirror (npmmirror) se try karta hai
   - `ldd` se missing system libs dhoondh ke Debian `.deb` `deb.debian.org` se
     utha kar `~/pwlibs` me extract karta hai (root / apt ki zarurat nahi)
5. Ready hone par admin ko `/browser` se status milta hai, `/diag` se poora snapshot.
6. Agle restart fast honge — browser aur libs disk par save rehte hain
   (doosre boot par libs dobara download nahi hoti, sirf export hoti hain).

**Crash loop kyun hua tha (fix ho gaya):** Wispbyte ka startup command
`python /home/container/${PY_FILE}` chalata hai jahan PY_FILE ka default
`main.py` hota hai — package me `main.py` hi nahi tha, is liye `can't open file
'/home/container/main.py'` (exit 2). Aur jab `PY_FILE=bootstrap.py` set kiya
gaya, to bootstrap browser install karke **exit 0** ho jata tha — Wispbyte
exit code 0 ko bhi "crashed" maan kar 60 second ke andar auto-restart band kar
deta hai. Ab `main.py` entry point hai aur supervisor loop (`run_forever`)
process ko kabhi exit nahi hone deta.

**Disk/RAM:** headless shell ~320MB extracted + libs ~100-150MB. RAM me ek
browser ~250-400MB leta hai -> `MAX_CONCURRENT=1` hi rakho.

Manually bhi chala sakte ho (File manager -> Console):
```sh
python3 main.py                        # bot (browser setup background me)
BOOTSTRAP_ONLY=1 python3 bootstrap.py  # sirf browser setup, phir exit
python3 bootstrap.py                   # setup + phir bot usi process me
```

Bina jhanjhat: **Koyeb / Railway / Fly.io** — `Dockerfile` direct use karo.

**Agar UIDAI page hi na khule** (login timeout / access denied): host ka IP UIDAI
block kar raha hoga. `PROXY_URL` me India ka proxy daal do, ya Koyeb/Railway ka
India region try karo.

## Troubleshooting

**`chromium not found` / browser launch fail**
Bot khud background me install karta rehta hai (fail ho to 15s, 30s, 45s... max
10 min ke gap par retry). Admin `/browser` se status dekh sakta hai aur turant
retry chala sakta hai; `/diag` disk/python/playwright ka snapshot deta hai.
Manually: `python3 bootstrap.py`.

**Browser mere paas pehle se hai**
`CHROMIUM_PATH=/path/to/chrome` set kar do — bootstrap usi ko use karega.
Ya `PLAYWRIGHT_BROWSERS_PATH` se browser cache ki jagah badal do.
CDN block ho to `PLAYWRIGHT_DOWNLOAD_HOSTS=https://npmmirror.com/mirrors/playwright`
(set karo, comma se multiple).

**`element nahi mila` (captcha / OTP box)**
UIDAI ne page badla. `engine.py` ke top pe selector lists hain — browser me portal
inspect karke naya selector sabse pehle add kar do.

**Captcha baar baar galat**
`/refresh` bhejo — naya image aayega.

**PDF download nahi hoti**
UIDAI rate-limit karta hai. 1-2 min ruk ke dobara try karo. `/status` se session zinda hai ya nahi.

**PDF password**
Default: naam ke pehle 4 letters CAPS + birth year → `RAHU1990`. Bot maang leta
hai aur unlock karke bhejta hai; `/skip` se locked hi bhej dega.

## Notes

- OTP kahin store nahi hota — sirf usi request ke memory me.
- Har user ka apna browser context + sqlite row.
- PDFs `data/files/` me banti hain, bhejne ke baad delete.
