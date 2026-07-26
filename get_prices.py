import time
import re
import requests
import pandas as pd
from datetime import datetime, timezone

CSFLOAT_API_KEY = "VbWPJVN4cWzTrXQtr3Qn1PF46-Biyocb"

CSFLOAT_URL = "https://csfloat.com/api/v1/listings"
STEAM_URL = "https://steamcommunity.com/market/priceoverview/"

OUT_FILE = "prices.csv"

LIMIT = 50
CSFLOAT_SLEEP = 0.4
STEAM_SLEEP = 1.2

STEAM_APPID = 730
STEAM_COUNTRY = "US"
STEAM_CURRENCY = 1

WEARS = [
    "Factory New",
    "Minimal Wear",
    "Field-Tested",
    "Well-Worn",
    "Battle-Scarred",
]

MARKET_HASH_NAMES = []

for wear in WEARS:
    MARKET_HASH_NAMES.append(f"AUG | Bengal Tiger ({wear})")
    MARKET_HASH_NAMES.append(f"StatTrak™ AUG | Bengal Tiger ({wear})")

csfloat_headers = {
    "Authorization": CSFLOAT_API_KEY,
    "Accept": "application/json",
}

csfloat_session = requests.Session()
steam_session = requests.Session()


def parse_steam_price(x):
    if not x:
        return None
    x = re.sub(r"[^\d.]", "", x)
    return float(x) if x else None


def cents_to_usd(x):
    return None if x is None else x / 100


def request_csfloat_page(params, max_retries=8):
    for attempt in range(max_retries):
        r = csfloat_session.get(
            CSFLOAT_URL,
            headers=csfloat_headers,
            params=params,
            timeout=30,
        )

        if r.status_code == 429:
            wait = float(r.headers.get("Retry-After", 2 + attempt))
            print(f"CSFloat rate limited. Sleeping {wait:.1f}s")
            time.sleep(wait)
            continue

        if 500 <= r.status_code < 600:
            wait = 2 + attempt
            print(f"CSFloat server error {r.status_code}. Sleeping {wait:.1f}s")
            time.sleep(wait)
            continue

        r.raise_for_status()
        return r.json()

    raise RuntimeError("CSFloat max retries exceeded")


def fetch_steam_price(market_hash_name, max_retries=6):
    params = {
        "appid": STEAM_APPID,
        "country": STEAM_COUNTRY,
        "currency": STEAM_CURRENCY,
        "market_hash_name": market_hash_name,
    }

    for attempt in range(max_retries):
        r = steam_session.get(STEAM_URL, params=params, timeout=30)

        if r.status_code == 429:
            wait = 5 + attempt * 2
            print(f"Steam rate limited. Sleeping {wait:.1f}s")
            time.sleep(wait)
            continue

        if 500 <= r.status_code < 600:
            wait = 3 + attempt
            print(f"Steam server error {r.status_code}. Sleeping {wait:.1f}s")
            time.sleep(wait)
            continue

        r.raise_for_status()
        data = r.json()

        if not data.get("success"):
            return {
                "steam_success": False,
                "steam_lowest_price": None,
                "steam_median_price": None,
                "steam_volume": None,
                "steam_raw_lowest_price": None,
                "steam_raw_median_price": None,
            }

        return {
            "steam_success": True,
            "steam_lowest_price": parse_steam_price(data.get("lowest_price")),
            "steam_median_price": parse_steam_price(data.get("median_price")),
            "steam_volume": int(data["volume"].replace(",", "")) if data.get("volume") else None,
            "steam_raw_lowest_price": data.get("lowest_price"),
            "steam_raw_median_price": data.get("median_price"),
        }

    return {
        "steam_success": False,
        "steam_lowest_price": None,
        "steam_median_price": None,
        "steam_volume": None,
        "steam_raw_lowest_price": None,
        "steam_raw_median_price": None,
    }


def flatten_listing(listing, queried_market_hash_name, steam_data):
    item = listing.get("item", {})
    seller = listing.get("seller", {})
    stickers = item.get("stickers", [])

    return {
        "scraped_at_utc": datetime.now(timezone.utc).isoformat(),
        "queried_market_hash_name": queried_market_hash_name,

        "listing_id": listing.get("id"),
        "created_at": listing.get("created_at"),
        "type": listing.get("type"),
        "state": listing.get("state"),

        "csfloat_price_cents": listing.get("price"),
        "csfloat_price_usd": cents_to_usd(listing.get("price")),
        "csfloat_min_offer_price_cents": listing.get("min_offer_price"),
        "csfloat_min_offer_price_usd": cents_to_usd(listing.get("min_offer_price")),
        "watchers": listing.get("watchers"),

        "steam_success": steam_data["steam_success"],
        "steam_lowest_price": steam_data["steam_lowest_price"],
        "steam_median_price": steam_data["steam_median_price"],
        "steam_volume": steam_data["steam_volume"],
        "steam_raw_lowest_price": steam_data["steam_raw_lowest_price"],
        "steam_raw_median_price": steam_data["steam_raw_median_price"],

        "csfloat_vs_steam_lowest_pct": (
            cents_to_usd(listing.get("price")) / steam_data["steam_lowest_price"] - 1
            if listing.get("price") is not None and steam_data["steam_lowest_price"]
            else None
        ),

        "market_hash_name": item.get("market_hash_name"),
        "item_name": item.get("item_name"),
        "wear_name": item.get("wear_name"),
        "float_value": item.get("float_value"),
        "paint_seed": item.get("paint_seed"),
        "paint_index": item.get("paint_index"),
        "def_index": item.get("def_index"),
        "rarity": item.get("rarity"),
        "quality": item.get("quality"),
        "is_stattrak": item.get("is_stattrak"),
        "is_souvenir": item.get("is_souvenir"),
        "tradable": item.get("tradable"),
        "has_screenshot": item.get("has_screenshot"),

        "seller_steam_id": seller.get("steam_id"),
        "seller_username": seller.get("username"),

        "stickers": "; ".join(
            s.get("name", "") for s in stickers if s.get("name")
        ),

        "inspect_link": item.get("inspect_link"),
    }


def fetch_market_hash_name(market_hash_name, steam_data):
    rows = []
    cursor = None
    page = 0

    while True:
        params = {
            "market_hash_name": market_hash_name,
            "limit": LIMIT,
            "sort_by": "lowest_price",
            "type": "buy_now",
        }

        if cursor:
            params["cursor"] = cursor

        data = request_csfloat_page(params)

        if isinstance(data, list):
            listings = data
            next_cursor = None
        elif isinstance(data, dict):
            listings = data.get("data") or data.get("listings") or data.get("results") or []
            next_cursor = data.get("cursor") or data.get("next_cursor")
        else:
            raise ValueError(f"Unexpected CSFloat response type: {type(data)}")

        if not listings:
            break

        for listing in listings:
            rows.append(flatten_listing(listing, market_hash_name, steam_data))

        page += 1
        print(f"{market_hash_name}: page={page}, got={len(listings)}, total={len(rows)}")

        if len(listings) < LIMIT:
            break

        if not next_cursor:
            break

        cursor = next_cursor
        time.sleep(CSFLOAT_SLEEP)

    return rows


def main():
    all_rows = []

    steam_cache = {}

    for name in MARKET_HASH_NAMES:
        print(f"\nFetching Steam price for {name}")
        steam_cache[name] = fetch_steam_price(name)
        time.sleep(STEAM_SLEEP)

        print(f"Fetching CSFloat listings for {name}")
        rows = fetch_market_hash_name(name, steam_cache[name])
        all_rows.extend(rows)
        time.sleep(CSFLOAT_SLEEP)

    df = pd.DataFrame(all_rows)

    if df.empty:
        print("\nNo CSFloat listings found.")
        return

    df = df.drop_duplicates("listing_id")
    df = df.sort_values(["market_hash_name", "csfloat_price_usd", "float_value"])

    df.to_csv(OUT_FILE, index=False, encoding="utf-8-sig")

    summary = df.groupby("market_hash_name").agg(
        count=("listing_id", "count"),
        min_csfloat_price=("csfloat_price_usd", "min"),
        median_csfloat_price=("csfloat_price_usd", "median"),
        max_csfloat_price=("csfloat_price_usd", "max"),
        steam_lowest_price=("steam_lowest_price", "first"),
        steam_median_price=("steam_median_price", "first"),
        steam_volume=("steam_volume", "first"),
        min_float=("float_value", "min"),
        max_float=("float_value", "max"),
    )

    print(f"\nSaved {len(df)} listings to {OUT_FILE}\n")
    print(summary)


if __name__ == "__main__":
    main()