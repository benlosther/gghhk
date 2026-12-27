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

## Files (bas 7)

| File | Kya karta hai |
|---|---|
| `bot.py` | Telegram handlers, FSM, **queue**, sqlite (users/jobs/quota), PDF unlock |
| `engine.py` | Config (token/admin), UIDAI selectors, captcha OCR, Playwright flow |
| `requirements.txt` | Python deps |
| `start.sh` | Panel hosts ke liye one-shot start (deps + chromium + run) |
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
| `/ban` `/unban` `/broadcast` | admin only |

## Test (OTP check)

1. Bot ko host par chalao (ya local: `pip install -r requirements.txt && python -m playwright install chromium && python bot.py`).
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

1. GitHub repo connect karo (ya files upload karo).
2. **Startup command:** `bash start.sh`
3. Startup variables me chaho to `BOT_TOKEN`, `ADMIN_IDS` daal do (code me already hain).
4. Pehla boot 2-4 min lega (chromium download).
5. Agar `libnss3` / `libgbm` missing error aaye to panel ke packages me ye list daalo:
   `libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 libxkbcommon0
   libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libgbm1 libasound2
   libpango-1.0-0 libcairo2 fonts-liberation`
6. RAM: ek chromium ~400MB. 512MB plan par `MAX_CONCURRENT=1` hi rakho.

Bina jhanjhat: **Koyeb / Railway / Fly.io** — `Dockerfile` direct use karo.

**Agar UIDAI page hi na khule** (login timeout / access denied): host ka IP UIDAI
block kar raha hoga. `PROXY_URL` me India ka proxy daal do, ya Koyeb/Railway ka
India region try karo.

## Troubleshooting

**`chromium not found` / browser launch fail**
`python -m playwright install chromium` (root ho to `--with-deps`).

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
