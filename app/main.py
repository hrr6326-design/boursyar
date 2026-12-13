from __future__ import annotations
import os, time, threading
from datetime import datetime, timezone
from typing import Any
import requests
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

BASE = os.getenv("TSETMC_BASE_URL", "https://cdn.tsetmc.com/api")
UA = os.getenv("TSETMC_USER_AGENT", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36")
CACHE_SECONDS = int(os.getenv("CACHE_SECONDS", "20"))
TIMEOUT = int(os.getenv("HTTP_TIMEOUT", "15"))

app = FastAPI(title="Boursyar v1", version="0.1.0")
app.mount("/static", StaticFiles(directory="app/static"), name="static")
_session = requests.Session()
_session.headers.update({"User-Agent": UA, "Accept": "application/json,text/plain,*/*", "Referer": "https://www.tsetmc.com/"})
_cache: dict[str, Any] = {"at": 0.0, "data": None, "error": None}
_lock = threading.Lock()

def pick(obj: dict, *keys, default=None):
    for k in keys:
        if k in obj and obj[k] is not None:
            return obj[k]
    return default

def num(v, default=0.0):
    try:
        if v is None or v == "":
            return default
        return float(str(v).replace(",", ""))
    except (ValueError, TypeError):
        return default

def unwrap(payload, *keys):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, list):
                return value
            if isinstance(value, dict):
                # Some endpoints wrap the actual list one level deeper.
                for inner in value.values():
                    if isinstance(inner, list):
                        return inner
        for value in payload.values():
            if isinstance(value, list):
                return value
    return []

def normalize(row: dict) -> dict:
    symbol = str(pick(row, "lVal18AFC", "symbol", "Symbol", "instrumentName", "instrumentTitle", default="")).strip()
    name = str(pick(row, "lVal30", "name", "Name", "instrumentName", default=symbol)).strip()
    ins = str(pick(row, "insCode", "InsCode", "instrumentCode", "inscode", default=""))
    last = num(pick(row, "pDrCotVal", "pl", "lastPrice", "last", "LastPrice"))
    close = num(pick(row, "pClosing", "pc", "closingPrice", "close", "ClosingPrice"))
    yesterday = num(pick(row, "priceYesterday", "py", "yesterdayPrice", "yesterday"))
    first = num(pick(row, " priceFirst", "pf", "firstPrice", "open"))
    high = num(pick(row, "priceMax", "pMax", "high"))
    low = num(pick(row, "priceMin", "pMin", "low"))
    volume = num(pick(row, "qTotTran5J", "qTotTran", "volume", "totalVolume"))
    value = num(pick(row, "qTotCap", "value", "totalValue"))
    trades = num(pick(row, "zTotTran", "tradeCount", "numberOfTrades"))
    buy_iv = num(pick(row, "buy_I_Volume", "buyIVolume", "buyIndividualVolume"))
    sell_iv = num(pick(row, "sell_I_Volume", "sellIVolume", "sellIndividualVolume"))
    buy_ic = num(pick(row, "buy_CountI", "buyCountI", "buyIndividualCount"))
    sell_ic = num(pick(row, "sell_CountI", "sellCountI", "sellIndividualCount"))
    net = buy_iv - sell_iv
    buy_avg = buy_iv / buy_ic if buy_ic else 0
    sell_avg = sell_iv / sell_ic if sell_ic else 0
    power = buy_avg / sell_avg if sell_avg else 0
    pct = ((last / yesterday) - 1) * 100 if last and yesterday else 0
    close_pct = ((close / yesterday) - 1) * 100 if close and yesterday else 0
    return {
        "symbol": symbol, "name": name, "ins_code": ins,
        "last": last, "close": close, "yesterday": yesterday,
        "first": first, "high": high, "low": low,
        "volume": volume, "value_irr": value, "trades": trades,
        "buy_i_volume": buy_iv, "sell_i_volume": sell_iv,
        "buy_i_count": buy_ic, "sell_i_count": sell_ic,
        "net_real_money_irr": net * (close or last or 0),
        "buyer_power": power, "last_pct": pct, "close_pct": close_pct,
        "source_fields": sorted(row.keys())
    }


def fetch_marketwatch():
    url = f"{BASE}/ClosingPrice/GetMarketWatch"

    params = {
        "market": "0",
        "industrialGroup": "",
        "withBestLimits": "true",
        "showTraded": "false",
        "hEven": "0",
        "RefID": "0",
    }

    for i in range(9):
        params[f"paperTypes[{i}]"] = str(i + 1)

    headers = {
        "User-Agent": UA,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "fa-IR,fa;q=0.9,en-US;q=0.8,en;q=0.7",
        "Origin": "https://www.tsetmc.com",
        "Referer": "https://www.tsetmc.com/",
    }

    response = _session.get(
        url,
        params=params,
        headers=headers,
        timeout=TIMEOUT
    )

    response.raise_for_status()

    try:
        payload = response.json()
    except Exception as exc:
        raise RuntimeError(
            f"TSETMC JSON نامعتبر برگرداند. "
            f"HTTP={response.status_code}"
        ) from exc

    if isinstance(payload, dict):
        rows = payload.get("marketwatch", [])
    elif isinstance(payload, list):
        rows = payload
    else:
        rows = []

    if not isinstance(rows, list) or not rows:
        keys = list(payload.keys()) if isinstance(payload, dict) else []
        raise RuntimeError(
            f"فهرست نمادها خالی است. "
            f"HTTP={response.status_code}, "
            f"Response keys={keys}, "
            f"URL={response.url}"
        )

    items = []

    for row in rows:
        if not isinstance(row, dict):
            continue

        item = normalize(row)

        if item["symbol"]:
            items.append(item)

    if not items:
        sample_keys = list(rows[0].keys()) if rows else []
        raise RuntimeError(
            f"ردیف دریافت شد اما نماد استخراج نشد. "
            f"Sample fields={sample_keys}"
        )

    return items

def get_market(force=False):
    now = time.time()
    with _lock:
        if not force and _cache["data"] is not None and now - _cache["at"] < CACHE_SECONDS:
            return _cache["data"], True
        try:
            items = fetch_marketwatch()
            data = {
                "ok": True, "source": "TSETMC CDN REST (unofficial endpoint adapter)",
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "count": len(items), "items": items,
                "note": "مقادیر حقیقی/حقوقی و قدرت خریدار فقط در صورت وجود فیلدهای مربوط در پاسخ منبع محاسبه می‌شوند."
            }
            _cache.update(at=now, data=data, error=None)
            return data, False
        except Exception as exc:
            _cache["error"] = str(exc)
            if _cache["data"] is not None:
                stale = dict(_cache["data"])
                stale["ok"] = False
                stale["stale"] = True
                stale["error"] = str(exc)
                return stale, True
            raise

def score(item):
    # Provisional score. Missing fields are not treated as positive evidence.
    points = 0
    reasons = []
    p = item["buyer_power"]
    if p >= 2: points += 20; reasons.append("قدرت خریدار حقیقی قوی")
    elif p >= 1.3: points += 12; reasons.append("قدرت خریدار حقیقی مثبت")
    elif p > 0: points += 4
    net = item["net_real_money_irr"]
    if net > 0: points += 15; reasons.append("خالص خرید حقیقی مثبت")
    elif net < 0: points -= 5; reasons.append("خالص فروش حقیقی")
    if item["last_pct"] > 0 and item["close_pct"] >= 0:
        points += 10; reasons.append("قیمت بالاتر از مبنای روز")
    if item["value_irr"] >= 1_000_000_000_000: points += 10; reasons.append("ارزش معامله بالا")
    elif item["value_irr"] >= 200_000_000_000: points += 5
    if item["trades"] >= 1000: points += 5; reasons.append("تعداد معاملات قابل توجه")
    points = max(0, min(100, points))
    return points, reasons

@app.get("/")
def home():
    return FileResponse("app/static/index.html")

@app.get("/api/health")
def health():
    return {"status": "ok", "service": "boursyar-v1", "source": "TSETMC", "cache_seconds": CACHE_SECONDS}

@app.get("/api/market")
def market(force: bool = False):
    try:
        data, cached = get_market(force)
        data["cached"] = cached
        for item in data["items"]:
            item["score"], item["reasons"] = score(item)
        data["items"].sort(key=lambda x: (x["score"], x["value_irr"]), reverse=True)
        return data
    except Exception as exc:
        raise HTTPException(status_code=502, detail={"message": str(exc), "hint": "ممکن است TSETMC دسترسی سرور خارج از ایران را محدود کرده باشد."})

@app.get("/api/symbol/{ins_code}/history")
def history(ins_code: str):
    url = f"{BASE}/ClosingPrice/GetClosingPriceDailyList/{ins_code}/30"
    try:
        r = _session.get(url, timeout=TIMEOUT)
        r.raise_for_status()
        payload = r.json()
        rows = unwrap(payload, "closingPriceDaily")
        return {"ok": True, "items": rows}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
