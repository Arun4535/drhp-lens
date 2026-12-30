import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from curl_cffi import requests

NSE_BASE = "[https://www.nseindia.com](https://www.nseindia.com)"

NSE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "[https://www.nseindia.com/market-data/all-upcoming-issues-ipo](https://www.nseindia.com/market-data/all-upcoming-issues-ipo)",
}

EXCLUDE_KEYWORDS = (
    "ncd",
    "non-convertible",
    "non convertible",
    "debenture",
    "bond",
    "invit",
    "reit",
    "municipal",
    "sovereign gold",
    "rights issue",
)


def make_slug(name: str) -> str:
    cleaned = re.sub(r"\b(limited|ltd|india|private|pvt)\b", "", name, flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]+", "-", cleaned.lower()).strip("-")[:60]


def to_float(val) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    cleaned = re.sub(r"[^\d.-]", "", str(val))
    if not cleaned or cleaned in ("-", ".", "-."):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_upper_price(issue_price: float | None, price_band: str | None) -> float | None:
    if issue_price is not None:
        return float(issue_price)
    if not price_band:
        return None
    nums = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", str(price_band))]
    return max(nums) if nums else None


def is_valid_date(val) -> bool:
    return bool(val and str(val).strip() not in ("-", "—", "NA", "N/A", "null", "None"))


def is_excluded_instrument(name: str, series: str = "", symbol: str = "") -> bool:
    if symbol and re.match(r"^\d", symbol.strip()):
        return True
    combined = f"{name} {series} {symbol}".lower()
    return any(kw in combined for kw in EXCLUDE_KEYWORDS)


def detect_board(row: dict) -> str:
    raw = " ".join(
        str(row.get(k) or "")
        for k in ("series", "category", "issueType", "segment", "board", "subType")
    ).lower()
    if "sme" in raw or "emerge" in raw or raw.strip() in ("sm", "st"):
        return "SME"
    return "Mainboard"


def _search_keys_recursive(obj, keys: tuple[str, ...]) -> list[int]:
    matches: list[int] = []
    if isinstance(obj, dict):
        for k in keys:
            val = obj.get(k)
            if isinstance(val, (int, float, str)) and not isinstance(val, bool) and val not in ("", "-", 0, "0"):
                m = re.search(r"\d+", str(val).replace(",", ""))
                if m:
                    parsed = int(m.group(0))
                    if parsed > 0:
                        matches.append(parsed)
        for v in obj.values():
            matches.extend(_search_keys_recursive(v, keys))
    elif isinstance(obj, list):
        for item in obj:
            matches.extend(_search_keys_recursive(item, keys))
    return matches


def _find_lot_recursive(obj) -> int | None:
    """Prefer explicit lot-size keys across the payload before order-quantity keys, avoiding false '1' matches."""
    primary_keys = ("lotSize", "marketLot", "bidLot", "lot_size")
    secondary_keys = ("minBidQuantity", "minimumOrderQuantity", "minOrderQuantity", "minBidQty")

    for key_group in (primary_keys, secondary_keys):
        vals = _search_keys_recursive(obj, key_group)
        larger = [v for v in vals if v > 1]
        if larger:
            return larger[0]
        if vals:
            return vals[0]
    return None


def create_nse_session() -> requests.Session:
    for browser in ("chrome131", "chrome124", "chrome120"):
        try:
            session = requests.Session(impersonate=browser)
            session.headers.update(NSE_HEADERS)
            r1 = session.get(NSE_BASE, timeout=15)
            time.sleep(0.6)
            r2 = session.get(f"{NSE_BASE}/market-data/all-upcoming-issues-ipo", timeout=15)
            time.sleep(0.6)
            if r1.status_code == 200 or r2.status_code == 200:
                return session
        except Exception:
            continue
    session = requests.Session()
    session.headers.update(NSE_HEADERS)
    return session


def fetch_nse_json(session: requests.Session, endpoint: str) -> list[dict]:
    url = f"{NSE_BASE}{endpoint}"
    try:
        resp = session.get(url, timeout=20)
        if resp.status_code != 200:
            print(f"[NSE Warning] {endpoint} returned HTTP {resp.status_code}")
            return []
        payload = resp.json()
        if isinstance(payload, list):
            return payload
        if isinstance(payload, dict):
            for key in ("data", "dataList", "issues", "rows"):
                if isinstance(payload.get(key), list):
                    return payload[key]
        return []
    except Exception as e:
        print(f"[NSE Warning] Failed fetching {endpoint}: {e}")
        return []


def fetch_ipo_detail_and_subscription(
    session: requests.Session, symbol: str, board: str
) -> tuple[int | None, dict | None]:
    """Fetch lot size and live QIB/NII/Retail subscription via /api/ipo-detail and fallback endpoint."""
    series = "SME" if board == "SME" else "EQ"
    lot_size = None
    sub = {"qib": None, "nii": None, "retail": None, "total": None}

    detail_url = f"{NSE_BASE}/api/ipo-detail?symbol={quote(symbol)}&series={series}"
    try:
        resp = session.get(detail_url, timeout=15)
        if resp.status_code == 200:
            payload = resp.json()
            lot_size = _find_lot_recursive(payload)

            bid_rows = (
                payload.get("bidDetails")
                or payload.get("activeCat")
                or payload.get("categoryDetails")
                or []
            )
            if isinstance(bid_rows, list):
                for r in bid_rows:
                    cat = str(r.get("category") or r.get("srNo") or "").lower()
                    mult = to_float(
                        r.get("noOfTime") or r.get("noOfTimes") or r.get("subscription")
                    )
                    if mult is None:
                        continue
                    if "qib" in cat or "qualified" in cat:
                        sub["qib"] = round(mult, 2)
                    elif "non institutional" in cat or "nii" in cat:
                        if sub["nii"] is None or ("above" not in cat and "below" not in cat):
                            sub["nii"] = round(mult, 2)
                    elif "retail" in cat or "rii" in cat:
                        sub["retail"] = round(mult, 2)
                    elif "total" in cat:
                        sub["total"] = round(mult, 2)
    except Exception:
        pass

    if not any(v is not None for v in sub.values()) or lot_size is None:
        cat_url = f"{NSE_BASE}/api/ipo-active-category?symbol={quote(symbol)}"
        try:
            resp = session.get(cat_url, timeout=15)
            if resp.status_code == 200:
                payload = resp.json()
                if lot_size is None:
                    lot_size = _find_lot_recursive(payload)
                rows = (
                    payload.get("dataList")
                    or payload.get("data")
                    or (payload if isinstance(payload, list) else [])
                )
                for r in rows:
                    cat = str(r.get("category") or r.get("srNo") or "").lower()
                    mult = to_float(
                        r.get("noOfTime") or r.get("noOfTimes") or r.get("subscription")
                    )
                    if mult is None:
                        continue
                    if "qib" in cat or "qualified" in cat:
                        sub["qib"] = round(mult, 2)
                    elif "non institutional" in cat or "nii" in cat:
                        if sub["nii"] is None or ("above" not in cat and "below" not in cat):
                            sub["nii"] = round(mult, 2)
                    elif "retail" in cat or "rii" in cat:
                        sub["retail"] = round(mult, 2)
                    elif "total" in cat:
                        sub["total"] = round(mult, 2)
        except Exception:
            pass

    parsed_sub = sub if any(v is not None for v in sub.values()) else None
    return lot_size, parsed_sub


def fetch_quote_details(session: requests.Session, symbol: str) -> dict:
    """
    1. Try Yahoo Finance (<SYMBOL>.NS, <SYMBOL>-SM.NS for NSE Emerge SME, then <SYMBOL>.BO).
    2. Fall back to NSE /api/quote-equity and NextApi GetQuoteApi (captures NSE Emerge SM series).
    """
    clean_sym = symbol.strip().upper()
    for suffix, inferred_board in ((".NS", None), ("-SM.NS", "SME"), (".BO", None)):
        ticker = f"{clean_sym}{suffix}"
        url = f"[https://query1.finance.yahoo.com/v8/finance/chart/](https://query1.finance.yahoo.com/v8/finance/chart/){quote(ticker)}?interval=1d&range=5d"
        try:
            resp = session.get(url, timeout=12)
            if resp.status_code != 200:
                continue
            data = resp.json()
            result = (data.get("chart", {}).get("result") or [None])[0]
            if not result:
                continue
            meta = result.get("meta") or {}
            price = to_float(meta.get("regularMarketPrice"))
            long_name = meta.get("longName") or meta.get("shortName")
            if price is not None:
                return {
                    "price": round(price, 2),
                    "company_name": long_name,
                    "ticker": ticker,
                    "board": inferred_board,
                }
        except Exception:
            continue

    eq_referer = {"Referer": f"{NSE_BASE}/get-quotes/equity?symbol={quote(clean_sym)}"}

    nse_quote_url = f"{NSE_BASE}/api/quote-equity?symbol={quote(clean_sym)}"
    try:
        resp = session.get(nse_quote_url, headers=eq_referer, timeout=12)
        if resp.status_code == 200:
            q = resp.json()
            info = q.get("info") or {}
            meta = q.get("metadata") or {}
            price_info = q.get("priceInfo") or {}
            price = to_float(price_info.get("lastPrice") or price_info.get("close"))
            series = str(meta.get("series") or info.get("series") or "").upper()
            board = "SME" if series in ("SM", "ST", "SME") else "Mainboard"
            if price is not None:
                return {
                    "price": round(price, 2),
                    "company_name": info.get("companyName"),
                    "ticker": f"{clean_sym}-SM.NS" if board == "SME" else f"{clean_sym}.NS",
                    "board": board,
                }
    except Exception:
        pass

    sme_next_url = (
        f"{NSE_BASE}/api/NextApi/apiClient/GetQuoteApi"
        f"?functionName=getSymbolData&marketType=N&series=SM&symbol={quote(clean_sym)}"
    )
    try:
        resp = session.get(sme_next_url, headers=eq_referer, timeout=12)
        if resp.status_code == 200:
            payload = resp.json()
            eq_list = payload.get("equityResponse") or []
            if eq_list and isinstance(eq_list[0], dict):
                trade_info = eq_list[0].get("tradeInfo") or eq_list[0].get("priceInfo") or eq_list[0]
                meta_info = eq_list[0].get("metaData") or eq_list[0].get("info") or {}
                price = to_float(
                    trade_info.get("lastPrice")
                    or trade_info.get("ltp")
                    or trade_info.get("closePrice")
                )
                if price is not None:
                    return {
                        "price": round(price, 2),
                        "company_name": meta_info.get("companyName"),
                        "ticker": f"{clean_sym}-SM.NS",
                        "board": "SME",
                    }
    except Exception:
        pass

    return {"price": None, "company_name": None, "ticker": None, "board": None}


def normalize_nse_row(session: requests.Session, row: dict, default_status: str) -> dict | None:
    symbol = str(row.get("symbol") or "").strip().upper()
    raw_name = str(
        row.get("companyName") or row.get("name") or row.get("issuerName") or ""
    ).strip()
    series = str(row.get("series") or "").strip()

    if not raw_name and not symbol:
        return None
    if is_excluded_instrument(raw_name, series, symbol):
        return None

    open_date = row.get("issueStartDate") or row.get("openDate") or row.get("startDate")
    close_date = row.get("issueEndDate") or row.get("closeDate") or row.get("endDate")
    listing_date = row.get("listingDate") or row.get("dateOfListing")

    if default_status != "Upcoming" and not any(
        is_valid_date(d) for d in (open_date, close_date, listing_date)
    ):
        return None

    status = default_status
    board = detect_board(row)

    price_band = str(
        row.get("issuePrice") or row.get("priceBand") or row.get("priceRange") or ""
    ).strip() or None
    if price_band in ("-", "—", "NA", "N/A"):
        price_band = None

    issue_price = to_float(
        row.get("finalIssuePrice") or row.get("cutOffPrice") or row.get("issuePrice")
    )
    if price_band and "-" in price_band and row.get("finalIssuePrice") is None:
        issue_price = None

    lot_size = _find_lot_recursive(row)

    subscription = None
    if symbol and status in ("Open", "Upcoming"):
        detail_lot, detail_sub = fetch_ipo_detail_and_subscription(session, symbol, board)
        if lot_size is None and detail_lot is not None:
            lot_size = detail_lot
        if status == "Open":
            subscription = detail_sub
            overall_fallback = to_float(row.get("noOfTime") or row.get("noOfTimes"))
            if subscription is None and overall_fallback is not None:
                subscription = {
                    "qib": None,
                    "nii": None,
                    "retail": None,
                    "total": round(overall_fallback, 2),
                }
            elif (
                subscription is not None
                and subscription["total"] is None
                and overall_fallback is not None
            ):
                subscription["total"] = round(overall_fallback, 2)
        time.sleep(0.2)

    upper_price = parse_upper_price(issue_price, price_band)
    min_investment = round(lot_size * upper_price, 2) if (lot_size and upper_price) else None

    quote_info = {"price": None, "company_name": None, "ticker": None, "board": None}
    if symbol and status == "Listed":
        quote_info = fetch_quote_details(session, symbol)
        if quote_info.get("board"):
            board = quote_info["board"]
        time.sleep(0.2)

    company_name = raw_name or quote_info["company_name"] or symbol
    slug = make_slug(company_name)
    if not slug:
        return None

    listing_price = quote_info["price"]
    base_issue_price = issue_price or upper_price
    listing_gain_pct = None
    if listing_price is not None and base_issue_price and base_issue_price > 0:
        listing_gain_pct = round(((listing_price - base_issue_price) / base_issue_price) * 100, 2)

    return {
        "company_name": company_name,
        "slug": slug,
        "symbol": symbol or None,
        "ticker": quote_info["ticker"],
        "board": board,
        "status": status,
        "open_date": open_date if is_valid_date(open_date) else None,
        "close_date": close_date if is_valid_date(close_date) else None,
        "listing_date": listing_date if is_valid_date(listing_date) else None,
        "price_band": price_band,
        "issue_price": issue_price,
        "lot_size": lot_size,
        "min_investment": min_investment,
        "subscription": subscription,
        "listing_price": listing_price,
        "listing_gain_pct": listing_gain_pct,
    }


def sync_market_feed(out_path: Path = Path("data/market_feed.json")) -> dict:
    session = create_nse_session()

    open_rows = fetch_nse_json(session, "/api/ipo-current-issue")
    upcoming_rows = fetch_nse_json(session, "/api/all-upcoming-issues?category=ipo")
    if not upcoming_rows:
        upcoming_rows = fetch_nse_json(session, "/api/ipo-upcoming")
    past_rows = fetch_nse_json(session, "/api/public-past-issues")

    print(
        f"Raw NSE rows -> Open: {len(open_rows)}, Upcoming: {len(upcoming_rows)}, Past: {len(past_rows)}"
    )

    status_priority = {"Open": 0, "Upcoming": 1, "Listed": 2}
    merged: dict[str, dict] = {}

    sources = [
        (open_rows, "Open"),
        (upcoming_rows, "Upcoming"),
        (past_rows[:35], "Listed"),
    ]

    for rows, status in sources:
        for raw in rows:
            item = normalize_nse_row(session, raw, status)
            if not item:
                continue
            slug = item["slug"]
            existing = merged.get(slug)
            if existing is None or status_priority[status] < status_priority[existing["status"]]:
                merged[slug] = item

    ordered_ipos = sorted(
        merged.values(),
        key=lambda x: status_priority.get(x["status"], 9),
    )

    if not ordered_ipos and out_path.exists():
        try:
            prev = json.loads(out_path.read_text(encoding="utf-8"))
            if prev.get("ipos"):
                print(
                    f"[Warning] NSE returned 0 usable IPO rows; preserving {len(prev['ipos'])} existing rows in {out_path}."
                )
                return prev
        except Exception:
            pass

    feed = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "ipos": ordered_ipos,
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(feed, indent=2), encoding="utf-8")
    print(f"Saved {len(ordered_ipos)} IPOs to {out_path}")
    return feed


if __name__ == "__main__":
    sync_market_feed()