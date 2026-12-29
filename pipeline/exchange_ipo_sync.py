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
    if val is None:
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


def is_excluded_instrument(name: str, series: str = "") -> bool:
    combined = f"{name} {series}".lower()
    return any(kw in combined for kw in EXCLUDE_KEYWORDS)


def detect_board(row: dict) -> str:
    raw = " ".join(
        str(row.get(k) or "")
        for k in ("series", "category", "issueType", "segment", "board", "subType")
    ).lower()
    if "sme" in raw or "emerge" in raw:
        return "SME"
    return "Mainboard"


def create_nse_session() -> requests.Session:
    session = requests.Session(impersonate="chrome124")
    session.headers.update(NSE_HEADERS)
    try:
        session.get(NSE_BASE, timeout=15)
        time.sleep(0.5)
        session.get(f"{NSE_BASE}/market-data/all-upcoming-issues-ipo", timeout=15)
        time.sleep(0.5)
    except Exception as e:
        print(f"[NSE Warmup Warning] {e}")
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


def fetch_ipo_subscription(session: requests.Session, symbol: str) -> dict | None:
    """Fetch live QIB, NII, Retail, and Total subscription multiples from NSE."""
    url = f"{NSE_BASE}/api/ipo-active-category?symbol={quote(symbol)}"
    try:
        resp = session.get(url, timeout=15)
        if resp.status_code != 200:
            return None
        payload = resp.json()
        rows = (
            payload.get("dataList")
            or payload.get("data")
            or (payload if isinstance(payload, list) else [])
        )
        if not rows:
            return None

        sub = {"qib": None, "nii": None, "retail": None, "total": None}
        for r in rows:
            cat = str(r.get("category") or r.get("srNo") or "").lower()
            mult = to_float(r.get("noOfTime") or r.get("noOfTimes") or r.get("subscription"))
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

        return sub if any(v is not None for v in sub.values()) else None
    except Exception:
        return None


def fetch_quote_details(session: requests.Session, symbol: str) -> dict:
    """Try <SYMBOL>.NS first, then fall back to <SYMBOL>.BO for SME/BSE listings."""
    clean_sym = symbol.strip().upper()
    for suffix in (".NS", ".BO"):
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
                }
        except Exception:
            continue
    return {"price": None, "company_name": None, "ticker": None}


def normalize_nse_row(session: requests.Session, row: dict, default_status: str) -> dict | None:
    symbol = str(row.get("symbol") or "").strip().upper()
    raw_name = str(
        row.get("companyName") or row.get("name") or row.get("issuerName") or ""
    ).strip()
    series = str(row.get("series") or "").strip()

    if not raw_name and not symbol:
        return None
    if is_excluded_instrument(raw_name, series):
        return None

    open_date = row.get("issueStartDate") or row.get("openDate") or row.get("startDate")
    close_date = row.get("issueEndDate") or row.get("closeDate") or row.get("endDate")
    listing_date = row.get("listingDate") or row.get("dateOfListing")

    if not open_date and not close_date and not listing_date:
        return None

    status = default_status
    board = detect_board(row)

    price_band = str(row.get("issuePrice") or row.get("priceBand") or "").strip() or None
    issue_price = to_float(
        row.get("finalIssuePrice") or row.get("cutOffPrice") or row.get("issuePrice")
    )
    # If price_band is a range like "120-126", issue_price may be None until cut-off is set
    if price_band and "-" in price_band and row.get("finalIssuePrice") is None:
        issue_price = None

    raw_lot = (
        row.get("lotSize")
        or row.get("minOrderQuantity")
        or row.get("bidLot")
        or row.get("marketLot")
    )
    lot_size = int(float(str(raw_lot).replace(",", ""))) if raw_lot not in (None, "", "-") else None
    upper_price = parse_upper_price(issue_price, price_band)
    min_investment = round(lot_size * upper_price, 2) if (lot_size and upper_price) else None

    quote_info = {"price": None, "company_name": None, "ticker": None}
    if symbol and status == "Listed":
        quote_info = fetch_quote_details(session, symbol)
        time.sleep(0.15)

    company_name = raw_name or quote_info["company_name"] or symbol
    slug = make_slug(company_name)
    if not slug:
        return None

    listing_price = quote_info["price"]
    base_issue_price = issue_price or upper_price
    listing_gain_pct = None
    if listing_price is not None and base_issue_price and base_issue_price > 0:
        listing_gain_pct = round(((listing_price - base_issue_price) / base_issue_price) * 100, 2)

    subscription = None
    if status == "Open" and symbol:
        subscription = fetch_ipo_subscription(session, symbol)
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
        time.sleep(0.25)

    return {
        "company_name": company_name,
        "slug": slug,
        "symbol": symbol or None,
        "ticker": quote_info["ticker"],
        "board": board,
        "status": status,
        "open_date": open_date,
        "close_date": close_date,
        "listing_date": listing_date,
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