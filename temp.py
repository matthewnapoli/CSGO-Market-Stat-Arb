import re
import sys
import requests
import numpy as np
import pandas as pd
from tqdm import tqdm

CS2SH_API_KEY = "demo_awvekAooDuzolfJCClwysYkoUwamNAAY"
STEAM_FEE = 0.13
ALLOW_STATTRAK = False
TOP_N_DISPLAY = 100
OUTPUT_CSV = "same_skin_tradeups.csv"
EXCLUDED_COLLECTIONS = {"Limited Edition Item"}

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

try:
    display
except NameError:
    def display(x):
        print(x.to_string() if isinstance(x, pd.DataFrame) else x)

headers = {
    "Authorization": f"Bearer {CS2SH_API_KEY}",
    "Accept-Encoding": "gzip",
}

response = requests.get(
    "https://api.cs2.sh/v1/prices/latest",
    headers=headers,
    timeout=30,
)

response.raise_for_status()
data = response.json()

rows = []

for market_hash_name, item in data["items"].items():
    for source, vals in item.items():
        if source == "market_hash_name":
            continue
        row = {"market_hash_name": market_hash_name, "source": source}
        row.update(vals)
        rows.append(row)

prices_raw = pd.DataFrame(rows)
prices_raw["ask"] = pd.to_numeric(prices_raw["ask"], errors="coerce")
prices_raw["bid"] = pd.to_numeric(prices_raw["bid"], errors="coerce")
prices_raw["ask_volume"] = pd.to_numeric(prices_raw["ask_volume"], errors="coerce")
prices_raw["bid_volume"] = pd.to_numeric(prices_raw["bid_volume"], errors="coerce")

WEAR_RANGES = {
    "Factory New": (0.00, 0.07),
    "Minimal Wear": (0.07, 0.15),
    "Field-Tested": (0.15, 0.38),
    "Well-Worn": (0.38, 0.45),
    "Battle-Scarred": (0.45, 1.00),
}

WEAR_MIDPOINT = {k: (lo + hi) / 2 for k, (lo, hi) in WEAR_RANGES.items()}

RARITY_ORDER = {
    "Consumer Grade": 0,
    "Industrial Grade": 1,
    "Mil-Spec Grade": 2,
    "Restricted": 3,
    "Classified": 4,
    "Covert": 5,
}

RARITY_FROM_RANK = {v: k for k, v in RARITY_ORDER.items()}

def extract_wear(x):
    m = re.search(r"\((Factory New|Minimal Wear|Field-Tested|Well-Worn|Battle-Scarred)\)$", str(x))
    return m.group(1) if m else None

def base_skin_name(x):
    x = str(x)
    x = x.replace("StatTrak™ ", "")
    x = x.replace("Souvenir ", "")
    x = re.sub(r"\s+\((Factory New|Minimal Wear|Field-Tested|Well-Worn|Battle-Scarred)\)$", "", x)
    return x.strip()

def is_stattrak(x):
    return str(x).startswith("StatTrak™ ")

def is_souvenir(x):
    return str(x).startswith("Souvenir ")

def condition_from_float(x):
    if pd.isna(x):
        return None
    if x < 0.07:
        return "Factory New"
    if x < 0.15:
        return "Minimal Wear"
    if x < 0.38:
        return "Field-Tested"
    if x < 0.45:
        return "Well-Worn"
    if x <= 1.00:
        return "Battle-Scarred"
    return None

def normalized_float(item_float, item_min, item_max):
    float_range = float(item_max) - float(item_min)
    if float_range <= 0:
        return None
    return (float(item_float) - float(item_min)) / float_range

def output_float(avg_normalized_float, out_min, out_max):
    return avg_normalized_float * (out_max - out_min) + out_min

def valid_input_float(condition, skin_min, skin_max):
    """Return a representative float that is possible for this skin and wear."""
    wear_min, wear_max = WEAR_RANGES[condition]
    valid_min = max(float(skin_min), wear_min)
    valid_max = min(float(skin_max), wear_max)

    # Wear upper bounds are exclusive except for Battle-Scarred.
    if condition != "Battle-Scarred":
        valid_max = np.nextafter(valid_max, -np.inf)

    if valid_min > valid_max:
        return None

    return (valid_min + valid_max) / 2

def output_market_name(base_name, condition, stattrak=False):
    return f"{'StatTrak™ ' if stattrak else ''}{base_name} ({condition})"

def input_count_for_rarity(rarity_rank):
    return 5 if rarity_rank == 5 else 10

skins_url = "https://raw.githubusercontent.com/ByMykel/CSGO-API/main/public/api/en/skins.json"
skins = requests.get(skins_url, timeout=30).json()

meta_rows = []

for skin in skins:
    raw_base = skin.get("market_hash_name") or skin.get("name")
    base_name = base_skin_name(raw_base)
    rarity = skin.get("rarity") or {}
    category = skin.get("category") or {}
    collections = skin.get("collections") or []
    min_float = skin.get("min_float")
    max_float = skin.get("max_float")

    for c in collections:
        meta_rows.append({
            "base_name": base_name,
            "rarity": rarity.get("name"),
            "rarity_id": rarity.get("id"),
            "category": category.get("name"),
            "category_id": category.get("id"),
            "collection": c.get("name"),
            "collection_id": c.get("id"),
            "min_float": min_float,
            "max_float": max_float,
        })

meta = pd.DataFrame(meta_rows).drop_duplicates()

meta["rarity_rank"] = meta["rarity"].map(RARITY_ORDER)
meta["min_float"] = pd.to_numeric(meta["min_float"], errors="coerce")
meta["max_float"] = pd.to_numeric(meta["max_float"], errors="coerce")

meta = meta[
    meta["base_name"].notna()
    & meta["collection"].notna()
    & meta["min_float"].notna()
    & meta["max_float"].notna()
    & ~meta["collection"].isin(EXCLUDED_COLLECTIONS)
].copy()

market_prices = prices_raw.copy()
market_prices["wear"] = market_prices["market_hash_name"].apply(extract_wear)
market_prices["base_name"] = market_prices["market_hash_name"].apply(base_skin_name)
market_prices["is_stattrak"] = market_prices["market_hash_name"].apply(is_stattrak)
market_prices["is_souvenir"] = market_prices["market_hash_name"].apply(is_souvenir)

market_prices = market_prices[market_prices["wear"].notna()].copy()
market_prices = market_prices[~market_prices["is_souvenir"]].copy()

if not ALLOW_STATTRAK:
    market_prices = market_prices[~market_prices["is_stattrak"]].copy()

ask_prices = market_prices[
    market_prices["ask"].notna()
    & np.isfinite(market_prices["ask"])
    & (market_prices["ask"] > 0)
    & (market_prices["ask_volume"].isna() | (market_prices["ask_volume"] > 0))
].copy()

bid_prices = market_prices[
    market_prices["bid"].notna()
    & np.isfinite(market_prices["bid"])
    & (market_prices["bid"] > 0)
    & (market_prices["bid_volume"].isna() | (market_prices["bid_volume"] > 0))
    & (
        market_prices["ask"].isna()
        | (market_prices["ask"] <= 0)
        | (market_prices["bid"] <= market_prices["ask"])
    )
].copy()

best_asks = (
    ask_prices
    .sort_values("ask")
    .groupby("market_hash_name", as_index=False)
    .first()
)

best_bids = (
    bid_prices
    .sort_values("bid", ascending=False)
    .groupby("market_hash_name", as_index=False)
    .first()
)

bid_map = dict(zip(best_bids["market_hash_name"], best_bids["bid"]))
bid_source_map = dict(zip(best_bids["market_hash_name"], best_bids["source"]))

normal_meta = meta[
    meta["rarity_rank"].notna()
    & ~meta["category"].fillna("").str.contains("Knife|Knives|Glove|Gloves", case=False, regex=True)
].copy()

rare_meta = meta[
    meta["category"].fillna("").str.contains("Knife|Knives|Glove|Gloves", case=False, regex=True)
].copy()

input_rows = []

for _, row in best_asks.iterrows():
    matches = normal_meta[normal_meta["base_name"] == row["base_name"]]

    if matches.empty:
        continue

    for _, m in matches.iterrows():
        rr = int(m["rarity_rank"])
        input_float = valid_input_float(
            row["wear"],
            m["min_float"],
            m["max_float"],
        )

        if input_float is None:
            continue

        input_rows.append({
            "market_hash_name": row["market_hash_name"],
            "base_name": row["base_name"],
            "condition": row["wear"],
            "input_float": input_float,
            "input_min_float": float(m["min_float"]),
            "input_max_float": float(m["max_float"]),
            "price": float(row["ask"]),
            "source": row["source"],
            "collection": m["collection"],
            "rarity": m["rarity"],
            "rarity_rank": rr,
            "is_stattrak": bool(row["is_stattrak"]),
        })

inputs = pd.DataFrame(input_rows)

normal_outputs_by_key = {
    (int(rarity_rank), collection): group.drop_duplicates("base_name").copy()
    for (rarity_rank, collection), group in normal_meta.groupby(["rarity_rank", "collection"])
}

rare_outputs_by_collection = {
    collection: group.drop_duplicates("base_name").copy()
    for collection, group in rare_meta.groupby("collection")
}

results = []

for _, inp in tqdm(inputs.iterrows(), total=len(inputs), desc="Checking same-skin tradeups"):
    input_rarity_rank = int(inp["rarity_rank"])
    collection = inp["collection"]
    stattrak = bool(inp["is_stattrak"])
    n_inputs = input_count_for_rarity(input_rarity_rank)

    if input_rarity_rank < 5:
        output_rarity_rank = input_rarity_rank + 1
        eligible_outputs = normal_outputs_by_key.get((output_rarity_rank, collection))
        output_rarity = RARITY_FROM_RANK[output_rarity_rank]
    else:
        eligible_outputs = rare_outputs_by_collection.get(collection)
        output_rarity = "Knife/Gloves"

    if eligible_outputs is None or eligible_outputs.empty:
        continue

    avg_input_float = float(inp["input_float"])
    avg_normalized_float = normalized_float(
        avg_input_float,
        inp["input_min_float"],
        inp["input_max_float"],
    )

    if avg_normalized_float is None:
        continue

    cost = float(inp["price"]) * n_inputs
    num_possible_outputs = len(eligible_outputs)
    prob = 1 / num_possible_outputs

    output_rows = []
    missing_output_prices = []

    for _, out in eligible_outputs.iterrows():
        out_float = output_float(
            avg_normalized_float,
            out["min_float"],
            out["max_float"],
        )
        out_condition = condition_from_float(out_float)

        if out_condition is None:
            continue

        out_name = output_market_name(out["base_name"], out_condition, stattrak=stattrak)
        out_price = bid_map.get(out_name, np.nan)
        out_source = bid_source_map.get(out_name)

        if pd.isna(out_price) or not np.isfinite(out_price) or out_price <= 0:
            missing_output_prices.append(out_name)
            continue

        net_out_price = out_price * (1 - STEAM_FEE)

        output_rows.append({
            "output_name": out_name,
            "output_collection": collection,
            "prob": prob,
            "output_float": out_float,
            "output_condition": out_condition,
            "sell_at": out_source,
            "sell_price_type": "bid",
            "output_price": out_price,
            "net_output_price": net_out_price,
            "ev_contribution": prob * net_out_price,
        })

    # Missing prices must not turn unevaluated outcomes into apparent profit.
    if not output_rows or missing_output_prices:
        continue

    outputs = pd.DataFrame(output_rows)
    gross_ev_after_fee = outputs["ev_contribution"].sum()
    net_ev_after_fee = gross_ev_after_fee - cost
    roi_after_fee = net_ev_after_fee / cost if cost > 0 else np.nan

    results.append({
        "input_name": inp["market_hash_name"],
        "input_source": inp["source"],
        "input_rarity": RARITY_FROM_RANK[input_rarity_rank],
        "output_rarity": output_rarity,
        "n_inputs": n_inputs,
        "collection": collection,
        "input_condition": inp["condition"],
        "input_float_assumed": avg_input_float,
        "input_normalized_float": avg_normalized_float,
        "input_min_float": inp["input_min_float"],
        "input_max_float": inp["input_max_float"],
        "input_price": inp["price"],
        "cost": cost,
        "gross_ev_after_fee": gross_ev_after_fee,
        "net_ev_after_fee": net_ev_after_fee,
        "roi_after_fee": roi_after_fee,
        "num_outputs_priced": len(outputs),
        "num_possible_outputs": num_possible_outputs,
        "outputs": outputs.sort_values("ev_contribution", ascending=False),
    })

results = sorted(results, key=lambda x: x["net_ev_after_fee"], reverse=True)

summary = pd.DataFrame([
    {
        "rank": i + 1,
        "input_name": r["input_name"],
        "input_source": r["input_source"],
        "input_rarity": r["input_rarity"],
        "output_rarity": r["output_rarity"],
        "n_inputs": r["n_inputs"],
        "collection": r["collection"],
        "input_condition": r["input_condition"],
        "input_float_assumed": r["input_float_assumed"],
        "input_normalized_float": r["input_normalized_float"],
        "input_min_float": r["input_min_float"],
        "input_max_float": r["input_max_float"],
        "input_price": r["input_price"],
        "cost": r["cost"],
        "gross_ev_after_fee": r["gross_ev_after_fee"],
        "net_ev_after_fee": r["net_ev_after_fee"],
        "roi_after_fee": r["roi_after_fee"],
        "num_outputs_priced": r["num_outputs_priced"],
        "num_possible_outputs": r["num_possible_outputs"],
    }
    for i, r in enumerate(results)
])

display(summary.head(TOP_N_DISPLAY))

if results:
    detailed_output_rows = []

    for rank, result in enumerate(results, start=1):
        for _, output in result["outputs"].iterrows():
            detailed_output_rows.append({
                "tradeup_rank": rank,
                "input_name": result["input_name"],
                "buy_at": result["input_source"],
                "buy_price_type": "ask",
                "input_rarity": result["input_rarity"],
                "output_rarity": result["output_rarity"],
                "input_condition": result["input_condition"],
                "input_float_assumed": result["input_float_assumed"],
                "input_normalized_float": result["input_normalized_float"],
                "input_min_float": result["input_min_float"],
                "input_max_float": result["input_max_float"],
                "input_price_each": result["input_price"],
                "n_inputs": result["n_inputs"],
                "total_input_cost": result["cost"],
                "collection": result["collection"],
                "gross_ev_after_fee": result["gross_ev_after_fee"],
                "net_ev_after_fee": result["net_ev_after_fee"],
                "roi_after_fee": result["roi_after_fee"],
                "num_outputs_priced": result["num_outputs_priced"],
                "num_possible_outputs": result["num_possible_outputs"],
                "exact_output": output["output_name"],
                "output_float": output["output_float"],
                "output_condition": output["output_condition"],
                "probability": output["prob"],
                "sell_at": output["sell_at"],
                "sell_price_type": output["sell_price_type"],
                "sell_price": output["output_price"],
                "net_sell_price_after_fee": output["net_output_price"],
                "ev_contribution": output["ev_contribution"],
            })

    detailed_outputs = pd.DataFrame(detailed_output_rows)
    detailed_outputs.to_csv(OUTPUT_CSV, index=False)

    print(f"\nExact outputs for the #1 ranked trade-up:")
    display(results[0]["outputs"])
    print(f"\nSaved all trade-up and exact outcome information to {OUTPUT_CSV}")
else:
    print("No same-skin tradeups found.")
