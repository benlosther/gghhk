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
| `bootstrap.py` | Rootless chromium + system libs installer (auto-chalta hai) |
| `.wispbyte/deploy.sh` | Wispbyte startup hook -> bootstrap.py |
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

Wispbyte ka startup command khud se chalta hai (deploy.sh -> pip -> PY_FILE).
Isliye kuch set karne ki zarurat nahi, bas repo push karo:

1. GitHub repo me ye 7 files + `bootstrap.py` + `.wispbyte/deploy.sh` daalo.
2. Panel me `PY_FILE=bot.py` (default yahi hota hai).
3. **Start** dabao. Pehla boot lamba hoga (2-5 min):
   - `.wispbyte/deploy.sh` khud `bootstrap.py` chalata hai
   - `bootstrap.py` Playwright ka chromium download karta hai (`~/.cache/ms-playwright`)
   - phir `ldd` se missing system libs dhoondhta hai aur unke Debian `.deb`
     packages `deb.debian.org` se utha kar `~/pwlibs` me extract karta hai
     (ksis root / apt ki zarurat nahi)
4. Agle restart fast honge — browser aur libs disk par save rehte hain.

Agar panel "Start" ke baad ek baar crash dikhaye to dobara Start dabao —
pehla run sirf download karta hai.

**Disk/RAM:** chromium ~350MB + libs ~120MB. Jitni jagah chahiye utni do.
RAM me ek chromium ~400MB leta hai -> `MAX_CONCURRENT=1` hi rakho.

Manually bhi chala sakte ho (File manager -> Console):
```sh
python3 bootstrap.py
```

Bina jhanjhat: **Koyeb / Railway / Fly.io** — `Dockerfile` direct use karo.

**Agar UIDAI page hi na khule** (login timeout / access denied): host ka IP UIDAI
block kar raha hoga. `PROXY_URL` me India ka proxy daal do, ya Koyeb/Railway ka
India region try karo.

## Troubleshooting

**`chromium not found` / browser launch fail**
`python3 bootstrap.py` chalao — chromium aur uske system libs khud install ho jayenge
(root ki zarurat nahi). Bot khud bhi start par ye try karta hai.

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
