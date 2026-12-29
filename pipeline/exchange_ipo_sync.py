import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
from curl_cffi import requests

NSE_BASE = "https://www.nseindia.com"
NSE_ENDPOINTS = {
    "Open": f"{NSE_BASE}/api/ipo-current-issue",
    "Upcoming": f"{NSE_BASE}/api/all-upcoming-issues?category=ipo",
    "Listed": f"{NSE_BASE}/api/public-past-issues",
}

NSE_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": f"{NSE_BASE}/market-data/all-upcoming-issues-ipo",
}

NON_EQUITY_KEYWORDS = ("NCD", "DEBT", "BOND", "INVIT", "REIT", "PREF")


def make_slug(name: str) -> str:
    cleaned = re.sub(r"\b(limited|ltd|india|private|pvt)\b", "", name, flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]+", "-", cleaned.lower()).strip("-")[:60]


def to_float(val) -> float | None:
    if val is None:
        return None
    try:
        cleaned = re.sub(r"[^\d.\-]", "", str(val))
        return float(cleaned) if cleaned else None
    except ValueError:
        return None


def get_nse_session() -> requests.Session:
    session = requests.Session(impersonate="chrome")
    r1 = session.get(NSE_BASE, timeout=20)
    r1.raise_for_status()
    time.sleep(1)
    r2 = session.get(f"{NSE_BASE}/market-data/all-upcoming-issues-ipo", timeout=20)
    r2.raise_for_status()
    session.headers.update(NSE_HEADERS)
    return session


def fetch_quote_details(session: requests.Session, symbol: str) -> dict:
    """Fetch full company name and latest traded price (LTP) via Yahoo Finance (.NS)."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol)}.NS?range=5d&interval=1d"
    try:
        resp = session.get(
            url,
            headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
            timeout=15,
        )
        if resp.status_code != 200:
            return {}
        results = resp.json().get("chart", {}).get("result")
        if not results:
            return {}
        meta = results[0].get("meta", {})
        return {
            "company_name": meta.get("longName") or meta.get("shortName"),
            "ltp": to_float(meta.get("regularMarketPrice") or meta.get("chartPreviousClose")),
        }
    except Exception:
        return {}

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
                # Avoid overwriting parent NII with bNII / sNII sub-buckets
                if sub["nii"] is None or ("above" not in cat and "below" not in cat):
                    sub["nii"] = round(mult, 2)
            elif "retail" in cat or "rii" in cat:
                sub["retail"] = round(mult, 2)
            elif "total" in cat:
                sub["total"] = round(mult, 2)

        return sub if any(v is not None for v in sub.values()) else None
    except Exception:
        return None


def normalize_nse_row(row: dict, status: str, session: requests.Session) -> dict | None:
    symbol = (row.get("symbol") or "").strip()
    name = (row.get("companyName") or row.get("name") or symbol).strip()
    if not name:
        return None

    series = str(row.get("series") or row.get("securityType") or row.get("issueType") or "").upper()
    # Skip NCDs, Debt, InvITs, REITs, and bond tickers starting with digits (e.g. 9AEL29)
    if any(kw in series for kw in NON_EQUITY_KEYWORDS) or any(kw in name.upper() for kw in ("INVIT", "REIT")):
        return None
    if status == "Listed" and symbol and symbol[0].isdigit():
        return None

    listing_date = row.get("listingDate") or row.get("dateOfListing")
    issue_price = to_float(row.get("issuePrice") or row.get("priceBand"))

    # Drop incomplete past-issue rows that have no listing date or no issue price
    if status == "Listed" and (not listing_date or listing_date == "-" or issue_price is None):
        return None

    board = "SME" if ("SME" in series or "EMERGE" in series) else "Mainboard"
    listing_price = to_float(
        row.get("listingPrice") or row.get("openPrice") or row.get("listPrice")
    )

    # Enrich Listed rows with full company name + live LTP from NSE Quote API
    if status == "Listed" and symbol:
        quote_data = fetch_quote_details(session, symbol)
        if quote_data.get("company_name"):
            name = quote_data["company_name"].strip()
        if listing_price is None and quote_data.get("ltp") is not None:
            listing_price = quote_data["ltp"]
        if quote_data.get("is_sme"):
            board = "SME"
        time.sleep(0.25)  # Polite delay for NSE quote API

    listing_gain_pct = None
    if issue_price and listing_price and issue_price > 0:
        listing_gain_pct = round(((listing_price - issue_price) / issue_price) * 100, 2)

    subscription = None
    if status == "Open" and symbol:
        subscription = fetch_ipo_subscription(session, symbol)
        # Fallback to overall multiple if NSE includes it directly on the Open row
        overall_fallback = to_float(row.get("noOfTime") or row.get("noOfTimes"))
        if subscription is None and overall_fallback is not None:
            subscription = {"qib": None, "nii": None, "retail": None, "total": round(overall_fallback, 2)}
        elif subscription is not None and subscription["total"] is None and overall_fallback is not None:
            subscription["total"] = round(overall_fallback, 2)
        time.sleep(0.25)

    return {
        "company_name": name,
        "symbol": symbol or None,
        "slug": make_slug(name),
        "board": board,
        "status": status,
        "open_date": row.get("issueStartDate") or row.get("openDate"),
        "close_date": row.get("issueEndDate") or row.get("closeDate"),
        "listing_date": listing_date,
        "price_band": row.get("issuePrice") or row.get("priceBand") or "TBA",
        "issue_price": issue_price,
        "listing_price": listing_price,
        "listing_gain_pct": listing_gain_pct,
        "subscription": subscription,
        "source": "NSE",
    }


def fetch_nse_ipos(max_listed: int = 25) -> list[dict]:
    records = []
    try:
        session = get_nse_session()
    except Exception as e:
        print(f"[NSE Warning] Session warmup failed: {e}")
        return records

    for status, url in NSE_ENDPOINTS.items():
        try:
            resp = session.get(url, timeout=25)
            resp.raise_for_status()
            payload = resp.json()
            rows = payload if isinstance(payload, list) else payload.get("data", [])

            count = 0
            for raw in rows:
                if status == "Listed" and count >= max_listed:
                    break
                item = normalize_nse_row(raw, status, session)
                if item:
                    records.append(item)
                    count += 1
            print(f"[NSE] Loaded {count} {status} IPOs")
        except Exception as e:
            print(f"[NSE Warning] Failed fetching {status} ({url}): {e}")
        time.sleep(1)

    return records


def sync_exchange_ipos():
    print("Fetching NSE IPO feeds + enriching listed quotes...")
    nse_records = fetch_nse_ipos()

    unified = {}
    for rec in nse_records:
        key = (rec["slug"], rec["status"])
        unified[key] = rec

    final_list = list(unified.values())
    stats = {
        "nse_raw": len(nse_records),
        "unified_total": len(final_list),
        "mainboard": sum(1 for r in final_list if r["board"] == "Mainboard"),
        "sme": sum(1 for r in final_list if r["board"] == "SME"),
    }

    out_path = Path("data/market_feed.json")
    out_path.parent.mkdir(exist_ok=True)
    output = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "stats": stats,
        "ipos": final_list,
    }
    out_path.write_text(json.dumps(output, indent=2), encoding="utf-8")
    print(f"Saved {len(final_list)} unified IPOs to {out_path} -> {stats}")


if __name__ == "__main__":
    sync_exchange_ipos()