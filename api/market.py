import logging
import os
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from threading import Lock

import httpx
import yfinance
from yfinance.exceptions import YFException


ASSETS = {
    "RELIANCE": ("Reliance Industries", "Stock", "RELIANCE.NS", 1410),
    "TCS": ("Tata Consultancy Services", "Stock", "TCS.NS", 3580),
    "INFY": ("Infosys", "Stock", "INFY.NS", 1520),
    "BTC": ("Bitcoin", "Crypto", "bitcoin", 8200000),
    "ETH": ("Ethereum", "Crypto", "ethereum", 260000),
}
UNIT = Decimal("0.000001")
logger = logging.getLogger(__name__)
cache = {}
cache_lock = Lock()


def quote(symbol):
    name, market, ticker, fixed_price = ASSETS[symbol]
    if os.getenv("SECURELEDGER_LIVE_QUOTES") != "1":
        return {"symbol": symbol, "name": name, "market": market,
                "price_paise": fixed_price * 100, "source": "Sample price", "as_of": None}

    with cache_lock:
        cached = cache.get(symbol)
        if cached and cached[0] > time.monotonic():
            return cached[1]

    try:
        if market == "Stock":
            closes = yfinance.Ticker(ticker).history(
                period="5d", auto_adjust=False, actions=False, timeout=5
            )["Close"].dropna()
            price, as_of = closes.iloc[-1], closes.index[-1].date().isoformat()
            source = "Yahoo Finance (last close)"
        else:
            key = os.getenv("COINGECKO_DEMO_API_KEY")
            response = httpx.get(
                "https://api.coingecko.com/api/v3/simple/price",
                params={"ids": ticker, "vs_currencies": "inr", "include_last_updated_at": "true"},
                headers={"x-cg-demo-api-key": key} if key else {},
                timeout=5,
            )
            response.raise_for_status()
            item = response.json()[ticker]
            price = item["inr"]
            as_of = datetime.fromtimestamp(item["last_updated_at"], tz=timezone.utc).isoformat()
            source = "CoinGecko"
        price = Decimal(str(price))
        if not price.is_finite() or price < Decimal("0.01"):
            raise ValueError("invalid price")
    except (httpx.HTTPError, YFException, KeyError, IndexError, ValueError, TypeError, InvalidOperation, RuntimeError) as exc:
        logger.warning("Quote unavailable for %s (%s)", symbol, type(exc).__name__)
        return {"symbol": symbol, "name": name, "market": market,
                "price_paise": None, "source": "Quote unavailable", "as_of": None}

    result = {"symbol": symbol, "name": name, "market": market,
              "price_paise": int((price * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)),
              "source": source, "as_of": as_of}
    with cache_lock:
        cache[symbol] = (time.monotonic() + 60, result)
    return result
