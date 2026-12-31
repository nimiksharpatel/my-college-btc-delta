# BTC Delta Scanner

BTCUSD perpetual (Delta Exchange, TradingView par `DELTA:BTCUSD.P`) ka
multi-timeframe scanner. Har 5 minute GitHub Actions par chalta hai aur
**sirf confirmed trade** Telegram par bhejta hai — buy/sell side, entry,
proper SL aur TP1/TP2/TP3 ke saath. Setup confirm na ho to kuch nahi
bhejta, forced trade kabhi nahi.

## Strategy flow (top-down)

1. **1D (30%)** — bada bias: EMA 20/50/200, structure, RSI, MACD,
   Supertrend, ADX, OBV, volume-delta
2. **4H (25%)** — trend direction, Fibonacci, S/R zones
3. **1H (20%)** — structure (HH/HL vs LH/LL), VWAP, Bollinger
4. **30m (15%)** — setup location, ATR (SL ka size yahin se)
5. **5m (10%)** — entry confirmation: BOS, engulfing, pin bar,
   liquidity sweep + reclaim (sirf closed candle par)

Saath me: daily pivot points, funding-rate crowding check, volume spike,
Bollinger squeeze, support/resistance zones, minimum 1.5R space filter.

Signal tabhi banta hai jab weighted bias strong ho **aur** 5m confirmation
mile **aur** location sahi ho (resistance ke neeche long chase nahi).
Warna scanner WAIT bolta hai exact trigger levels ke saath.

Telegram par simple 5m chart photo (sirf ENTRY, SL, TARGET lines) ke saath
yehi format jata hai:

```
BUY / LONG — Price 50,863, trade CONFIRM hai
ENTRY 50,744
SL 50,577
TARGET 50,994
```

## Setup (ek baar)

1. GitHub par naya **public** repo banao: `btc-delta-scanner`
   (public rakho taaki Actions free rahe; isme koi secret code me nahi hai)
2. Is folder ki files repo me daalo (`scanner.py`, `chart.py`, `README.md`,
   `.github/workflows/scan.yml`)
3. Telegram par **@BotFather** ko `/newbot` bhejo, bot banao,
   jo **token** mile use copy karo (chat me kisi ko mat bhejna)
4. Apne naye bot ko Telegram par `/start` bhejo, phir browser me kholo:
   `https://api.telegram.org/bot<TOKEN>/getUpdates`
   wahan `"chat":{"id": ...}` me jo number hai wahi tumhari **chat ID** hai
5. GitHub repo me **Settings → Secrets and variables → Actions** me
   do secrets banao:
   - `TELEGRAM_BOT_TOKEN` = BotFather wala token
   - `TELEGRAM_CHAT_ID` = upar wali chat ID
6. Repo ke **Actions** tab me **BTC Delta Scan → Run workflow** chalao,
   `send_test` tick karke — Telegram par test report aani chahiye

Uske baad har 5 minute auto scan chalega. Confirmed signal aate hi
Telegram par message jayega, duplicate signal `state.json` se rukega.

### Pakka timing chahiye to (optional)

GitHub ka schedule kabhi-kabhi late hota hai. Quotes workflow ki tarah
cron-job.org se har 5 minute `workflow_dispatch` trigger laga sakte ho:
`POST https://api.github.com/repos/<user>/btc-delta-scanner/actions/workflows/scan.yml/dispatches`
body `{"ref":"main"}`, header me GitHub token (sirf is repo, Actions
read-and-write). Token kabhi chat me mat bhejna.

## Local test

```bash
python3 scanner.py          # abhi ka scan, yahin print
python3 scanner.py --json   # raw data
```

Koi pip package nahi chahiye, sirf Python 3.

## Risk rule

Ye educational analysis hai, profit ki guarantee nahi. Har trade me SL
zaroor lagao, ek trade par capital ka **max 1%** risk lo, TP1 par aadha
profit book karke SL entry par le aao.
