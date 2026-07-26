import re
import sys
import time

import numpy as np
import pandas as pd
import requests

import get_prices


STEAM_FEE = 0.13
CSFLOAT_FEE = 0.02
ALLOW_STATTRAK = False
TOP_N_DISPLAY = 100
OUTPUT_CSV = "same_skin_tradeups_realistic.csv"
EXCLUDED_COLLECTIONS = {"Limited Edition Item"}
PRICE_SLEEP = 0.35

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def display(x):
    print(x.to_string(index=False) if isinstance(x, pd.DataFrame) else x)


WEAR_RANGES = {
    "Factory New": (0.00, 0.07),
    "Minimal Wear": (0.07, 0.15),
    "Field-Tested": (0.15, 0.38),
    "Well-Worn": (0.38, 0.45),
    "Battle-Scarred": (0.45, 1.00),
}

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
    x = x.replace("StatTrakâ„¢ ", "")
    x = x.replace("Souvenir ", "")
    x = re.sub(r"\s+\((Factory New|Minimal Wear|Field-Tested|Well-Worn|Battle-Scarred)\)$", "", x)
    return x.strip()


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
    wear_min, wear_max = WEAR_RANGES[condition]
    valid_min = max(float(skin_min), wear_min)
    valid_max = min(float(skin_max), wear_max)

    if condition != "Battle-Scarred":
        valid_max = np.nextafter(valid_max, -np.inf)

    if valid_min > valid_max:
        return None

    return (valid_min + valid_max) / 2


def output_market_name(base_name, condition, stattrak=False):
    return f"{'StatTrak™ ' if stattrak else ''}{base_name} ({condition})"


def input_count_for_rarity(_rarity_rank):
    return 10


def fetch_csfloat_asks(market_hash_name):
    try:
        data = get_prices.request_csfloat_page(
            {
                "market_hash_name": market_hash_name,
                "limit": get_prices.LIMIT,
                "sort_by": "lowest_price",
                "type": "buy_now",
            }
        )
    except Exception as exc:
        print(f"CSFloat failed for {market_hash_name}: {exc}")
        return []

    if isinstance(data, list):
        listings = data
    elif isinstance(data, dict):
        listings = data.get("data") or data.get("listings") or data.get("results") or []
    else:
        listings = []

    prices = [
        get_prices.cents_to_usd(listing.get("price"))
        for listing in listings
        if listing.get("price") is not None
    ]
    prices = [price for price in prices if price and np.isfinite(price) and price > 0]

    return sorted(prices)


def fetch_market_asks(market_hash_name, cache):
    if market_hash_name in cache:
        return cache[market_hash_name]

    print(f"Pricing {market_hash_name}")

    try:
        steam = get_prices.fetch_steam_price(market_hash_name)
    except Exception as exc:
        print(f"Steam failed for {market_hash_name}: {exc}")
        steam = {}
    steam_ask = steam.get("steam_lowest_price")
    csfloat_asks = fetch_csfloat_asks(market_hash_name)

    rows = []

    if steam_ask and np.isfinite(steam_ask) and steam_ask > 0:
        rows.append(
            {
                "marketplace": "steam",
                "ask": float(steam_ask),
                "ask_prices": [float(steam_ask)],
                "fee": STEAM_FEE,
                "net_sell": float(steam_ask) * (1 - STEAM_FEE),
            }
        )

    if csfloat_asks:
        best_csfloat_ask = csfloat_asks[0]
        rows.append(
            {
                "marketplace": "csfloat",
                "ask": float(best_csfloat_ask),
                "ask_prices": csfloat_asks,
                "fee": CSFLOAT_FEE,
                "net_sell": float(best_csfloat_ask) * (1 - CSFLOAT_FEE),
            }
        )

    cache[market_hash_name] = rows
    time.sleep(PRICE_SLEEP)
    return rows


def best_buy_cost(market_hash_name, n_inputs, cache):
    asks = fetch_market_asks(market_hash_name, cache)

    if not asks:
        return None

    units = []

    for ask in asks:
        prices = ask["ask_prices"]

        if ask["marketplace"] == "steam":
            prices = prices * n_inputs

        for price in prices:
            units.append({"marketplace": ask["marketplace"], "ask": float(price)})

    if len(units) < n_inputs:
        return None

    units = sorted(units, key=lambda x: x["ask"])[:n_inputs]
    total_cost = sum(unit["ask"] for unit in units)

    return {
        "marketplaces": ", ".join(sorted(set(unit["marketplace"] for unit in units))),
        "unit_prices": [unit["ask"] for unit in units],
        "total_cost": total_cost,
        "average_price": total_cost / n_inputs,
    }


def best_sell_ask(market_hash_name, cache):
    asks = fetch_market_asks(market_hash_name, cache)
    return max(asks, key=lambda x: x["net_sell"]) if asks else None


def load_skin_meta():
    skins_url = "https://raw.githubusercontent.com/ByMykel/CSGO-API/main/public/api/en/skins.json"
    skins = requests.get(skins_url, timeout=30).json()

    rows = []

    for skin in skins:
        raw_base = skin.get("market_hash_name") or skin.get("name")
        base_name = base_skin_name(raw_base)
        rarity = skin.get("rarity") or {}
        category = skin.get("category") or {}
        collections = skin.get("collections") or []
        min_float = skin.get("min_float")
        max_float = skin.get("max_float")
        has_stattrak = bool(skin.get("stattrak"))

        for c in collections:
            rows.append(
                {
                    "base_name": base_name,
                    "rarity": rarity.get("name"),
                    "category": category.get("name"),
                    "collection": c.get("name"),
                    "min_float": min_float,
                    "max_float": max_float,
                    "has_stattrak": has_stattrak,
                }
            )

    meta = pd.DataFrame(rows).drop_duplicates()
    meta["rarity_rank"] = meta["rarity"].map(RARITY_ORDER)
    meta["min_float"] = pd.to_numeric(meta["min_float"], errors="coerce")
    meta["max_float"] = pd.to_numeric(meta["max_float"], errors="coerce")

    return meta[
        meta["base_name"].notna()
        & meta["collection"].notna()
        & meta["min_float"].notna()
        & meta["max_float"].notna()
        & meta["rarity_rank"].notna()
        & ~meta["collection"].isin(EXCLUDED_COLLECTIONS)
    ].copy()


def main():
    meta = load_skin_meta()
    normal_meta = meta[
        ~meta["category"].fillna("").str.contains("Knife|Knives|Glove|Gloves", case=False, regex=True)
    ].copy()

    input_meta = normal_meta[normal_meta["rarity_rank"] < 5].copy()

    outputs_by_key = {
        (int(rarity_rank), collection): group.drop_duplicates("base_name").copy()
        for (rarity_rank, collection), group in normal_meta.groupby(["rarity_rank", "collection"])
    }

    price_cache = {}
    results = []
    detailed_rows = []

    input_candidates = []

    for _, row in input_meta.iterrows():
        stattrak_options = [False]

        if ALLOW_STATTRAK and bool(row["has_stattrak"]):
            stattrak_options.append(True)

        for condition in WEAR_RANGES:
            input_float = valid_input_float(condition, row["min_float"], row["max_float"])

            if input_float is None:
                continue

            for stattrak in stattrak_options:
                input_candidates.append((row, condition, input_float, stattrak))

    total = len(input_candidates)

    for i, (inp, condition, input_float, stattrak) in enumerate(input_candidates, start=1):
        print(f"\nChecking {i}/{total}")

        input_rarity_rank = int(inp["rarity_rank"])
        output_rarity_rank = input_rarity_rank + 1
        collection = inp["collection"]
        outputs = outputs_by_key.get((output_rarity_rank, collection))

        if outputs is None or outputs.empty:
            continue

        input_name = output_market_name(inp["base_name"], condition, stattrak=stattrak)
        n_inputs = input_count_for_rarity(input_rarity_rank)
        buy = best_buy_cost(input_name, n_inputs, price_cache)

        if buy is None:
            continue

        avg_normalized_float = normalized_float(input_float, inp["min_float"], inp["max_float"])

        if avg_normalized_float is None:
            continue

        cost = buy["total_cost"]
        probability = 1 / len(outputs)
        output_rows = []
        missing_output_prices = []

        for _, out in outputs.iterrows():
            out_float = output_float(avg_normalized_float, out["min_float"], out["max_float"])
            out_condition = condition_from_float(out_float)

            if out_condition is None:
                continue

            out_name = output_market_name(out["base_name"], out_condition, stattrak=stattrak)
            sell = best_sell_ask(out_name, price_cache)

            if sell is None:
                missing_output_prices.append(out_name)
                continue

            output_rows.append(
                {
                    "exact_output": out_name,
                    "output_float": out_float,
                    "output_condition": out_condition,
                    "probability": probability,
                    "sell_at": sell["marketplace"],
                    "sell_price_type": "best_ask",
                    "sell_price": sell["ask"],
                    "sell_fee": sell["fee"],
                    "net_sell_price_after_fee": sell["net_sell"],
                    "gross_ev_contribution": probability * sell["ask"],
                    "net_ev_contribution": probability * sell["net_sell"],
                }
            )

        if not output_rows or missing_output_prices:
            continue

        outputs_df = pd.DataFrame(output_rows)
        gross_ev = outputs_df["gross_ev_contribution"].sum()
        net_ev_after_fee = outputs_df["net_ev_contribution"].sum()
        gross_profit = gross_ev - cost
        net_profit_after_fee = net_ev_after_fee - cost
        roi_after_fee = net_profit_after_fee / cost if cost > 0 else np.nan

        tradeup_rank = len(results) + 1
        results.append(
            {
                "rank": tradeup_rank,
                "input_name": input_name,
                "buy_at": buy["marketplaces"],
                "buy_price_type": "best_ask",
                "input_rarity": RARITY_FROM_RANK[input_rarity_rank],
                "output_rarity": RARITY_FROM_RANK[output_rarity_rank],
                "n_inputs": n_inputs,
                "collection": collection,
                "input_condition": condition,
                "input_float_assumed": input_float,
                "input_normalized_float": avg_normalized_float,
                "input_min_float": inp["min_float"],
                "input_max_float": inp["max_float"],
                "input_price_each": buy["average_price"],
                "input_unit_prices": "; ".join(f"{price:.2f}" for price in buy["unit_prices"]),
                "total_input_cost": cost,
                "gross_ev_best_ask": gross_ev,
                "gross_profit_best_ask": gross_profit,
                "net_ev_after_fee": net_ev_after_fee,
                "net_profit_after_fee": net_profit_after_fee,
                "roi_after_fee": roi_after_fee,
                "num_outputs_priced": len(outputs_df),
                "num_possible_outputs": len(outputs),
            }
        )

        for _, output in outputs_df.sort_values("net_ev_contribution", ascending=False).iterrows():
            detailed_rows.append(
                {
                    "tradeup_rank": tradeup_rank,
                    "input_name": input_name,
                    "buy_at": buy["marketplaces"],
                    "buy_price_type": "best_ask",
                    "input_rarity": RARITY_FROM_RANK[input_rarity_rank],
                    "output_rarity": RARITY_FROM_RANK[output_rarity_rank],
                    "input_condition": condition,
                    "input_float_assumed": input_float,
                    "input_normalized_float": avg_normalized_float,
                    "input_min_float": inp["min_float"],
                    "input_max_float": inp["max_float"],
                    "input_price_each": buy["average_price"],
                    "input_unit_prices": "; ".join(f"{price:.2f}" for price in buy["unit_prices"]),
                    "n_inputs": n_inputs,
                    "total_input_cost": cost,
                    "collection": collection,
                    "gross_ev_best_ask": gross_ev,
                    "gross_profit_best_ask": gross_profit,
                    "net_ev_after_fee": net_ev_after_fee,
                    "net_profit_after_fee": net_profit_after_fee,
                    "roi_after_fee": roi_after_fee,
                    "num_outputs_priced": len(outputs_df),
                    "num_possible_outputs": len(outputs),
                    "exact_output": output["exact_output"],
                    "output_float": output["output_float"],
                    "output_condition": output["output_condition"],
                    "probability": output["probability"],
                    "sell_at": output["sell_at"],
                    "sell_price_type": output["sell_price_type"],
                    "sell_price": output["sell_price"],
                    "sell_fee": output["sell_fee"],
                    "net_sell_price_after_fee": output["net_sell_price_after_fee"],
                    "gross_ev_contribution": output["gross_ev_contribution"],
                    "net_ev_contribution": output["net_ev_contribution"],
                }
            )

    if not results:
        print("No realistic same-skin tradeups found.")
        return

    summary = pd.DataFrame(results).sort_values("net_profit_after_fee", ascending=False)
    rank_map = {
        old_rank: new_rank
        for new_rank, old_rank in enumerate(summary["rank"].tolist(), start=1)
    }
    summary["rank"] = [rank_map[old_rank] for old_rank in summary["rank"]]
    summary = summary.sort_values("rank")

    detailed = pd.DataFrame(detailed_rows)
    detailed["tradeup_rank"] = detailed["tradeup_rank"].map(rank_map)
    detailed = detailed.sort_values(["tradeup_rank", "net_ev_contribution"], ascending=[True, False])
    detailed.to_csv(OUTPUT_CSV, index=False, encoding="utf-8-sig")

    display(summary.head(TOP_N_DISPLAY))
    print(f"\nSaved all trade-up and exact outcome information to {OUTPUT_CSV}")


if __name__ == "__main__":
    main()
