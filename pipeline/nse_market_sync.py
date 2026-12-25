import json
import re
from datetime import datetime, timezone
from pathlib import Path
import requests

NSE_BASE = "https://www.nseindia.com"
ENDPOINTS = {
    "Open": f"{NSE_BASE}/api/ipo-current-issue",
    "Upcoming": f"{NSE_BASE}/api/ipo-upcoming-issues",
    "Listed": f"{NSE_BASE}/api/public-past-issues",
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": f"{NSE_BASE}/market-data/all-upcoming-issues-ipo",
}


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
    session = requests.Session()
    session.headers.update(HEADERS)
    # Warm up cookies on NSE homepage + IPO page
    session.get(NSE_BASE, timeout=20)
    session.get(f"{NSE_BASE}/market-data/all-upcoming-issues-ipo", timeout=20)
    return session


def normalize_row(row: dict, status: str) -> dict | None:
    name = row.get("companyName") or row.get("symbol")
    if not name:
        return None

    series = str(row.get("series") or row.get("issueType") or "").upper()
    board = "SME" if "SME" in series or "EMERGE" in series else "Mainboard"

    issue_price = to_float(row.get("issuePrice") or row.get("priceBand"))
    listing_price = to_float(
        row.get("listingPrice") or row.get("openPrice") or row.get("listPrice")
    )

    # Calculate factual % listing gain if both prices exist
    listing_gain_pct = None
    if issue_price and listing_price and issue_price > 0:
        listing_gain_pct = round(((listing_price - issue_price) / issue_price) * 100, 2)

    return {
        "company_name": name.strip(),
        "symbol": row.get("symbol"),
        "slug": make_slug(name),
        "board": board,
        "status": status,  # "Open" | "Upcoming" | "Listed"
        "open_date": row.get("issueStartDate") or row.get("openDate"),
        "close_date": row.get("issueEndDate") or row.get("closeDate"),
        "listing_date": row.get("listingDate") or row.get("dateOfListing"),
        "price_band": row.get("issuePrice") or row.get("priceBand") or "TBA",
        "issue_price": issue_price,
        "listing_price": listing_price,
        "listing_gain_pct": listing_gain_pct,
    }


def sync_nse_ipos(max_listed: int = 30):
    session = get_nse_session()
    all_records = []

    for status, url in ENDPOINTS.items():
        print(f"Fetching NSE {status} IPOs...")
        try:
            resp = session.get(url, timeout=25)
            resp.raise_for_status()
            payload = resp.json()
            rows = payload if isinstance(payload, list) else payload.get("data", [])

            if status == "Listed":
                rows = rows[:max_listed]  # Keep the 30 most recent listings

            count = 0
            for raw in rows:
                item = normalize_row(raw, status)
                if item:
                    all_records.append(item)
                    count += 1
            print(f"  -> Loaded {count} {status} IPOs")
        except Exception as e:
            print(f"  -> Warning: Failed to fetch {status} from NSE: {e}")

    if not all_records:
        raise RuntimeError("No records fetched from NSE. Keeping previous market_feed.json intact.")

    out_path = Path("data/market_feed.json")
    out_path.parent.mkdir(exist_ok=True)
    output = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(all_records),
        "ipos": all_records,
    }
    out_path.write_text(json.dumps(output, indent=2), encoding="utf-8")
    print(f"\nSaved {len(all_records)} IPOs to {out_path}")


if __name__ == "__main__":
    sync_nse_ipos()