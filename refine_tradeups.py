import argparse
import sys

import numpy as np
import pandas as pd

import get_prices


INPUT_CSV = "same_skin_tradeups.csv"
OUTPUT_CSV = "same_skin_tradeups_refined.csv"
DEFAULT_TOP_TRADEUPS = 100
STEAM_FEE = 0.13
CSFLOAT_FEE = 0.02
PRICE_SLEEP = 0.35


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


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
    return sorted(price for price in prices if price and np.isfinite(price) and price > 0)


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
    get_prices.time.sleep(PRICE_SLEEP)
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


def tradeup_sort_key(group):
    return (
        pd.to_numeric(group["net_ev_after_fee"], errors="coerce").max(),
        pd.to_numeric(group["roi_after_fee"], errors="coerce").max(),
    )


def top_tradeup_groups(df, limit):
    grouped = list(df.groupby("tradeup_rank", sort=False))
    grouped.sort(key=lambda item: tradeup_sort_key(item[1]), reverse=True)
    return grouped[:limit]


def weighted_std(values, probabilities):
    values = np.asarray(values, dtype=float)
    probabilities = np.asarray(probabilities, dtype=float)
    total_probability = probabilities.sum()

    if total_probability <= 0:
        return np.nan

    probabilities = probabilities / total_probability
    mean = np.sum(probabilities * values)
    variance = np.sum(probabilities * (values - mean) ** 2)
    return float(np.sqrt(variance))


def refine_tradeup(original_rank, group, price_cache):
    first = group.iloc[0]
    input_name = first["input_name"]
    n_inputs = int(first["n_inputs"])

    buy = best_buy_cost(input_name, n_inputs, price_cache)

    if buy is None:
        print(f"Skipping rank {original_rank}: no Steam/CSFloat input ask for {input_name}")
        return []

    output_rows = []
    missing_outputs = []

    for _, row in group.iterrows():
        output_name = row["exact_output"]
        sell = best_sell_ask(output_name, price_cache)

        if sell is None:
            missing_outputs.append(output_name)
            continue

        probability = float(row["probability"])
        output_rows.append(
            {
                "exact_output": output_name,
                "output_float": row["output_float"],
                "output_condition": row["output_condition"],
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

    if missing_outputs or not output_rows:
        print(
            f"Skipping rank {original_rank}: missing output ask(s): "
            + "; ".join(map(str, missing_outputs[:5]))
        )
        return []

    outputs = pd.DataFrame(output_rows)
    total_input_cost = buy["total_cost"]
    gross_ev_best_ask = outputs["gross_ev_contribution"].sum()
    net_ev_after_fee = outputs["net_ev_contribution"].sum()
    gross_profit_best_ask = gross_ev_best_ask - total_input_cost
    net_profit_after_fee = net_ev_after_fee - total_input_cost
    roi_after_fee = net_profit_after_fee / total_input_cost if total_input_cost > 0 else np.nan
    outputs["net_profit_outcome_after_fee"] = outputs["net_sell_price_after_fee"] - total_input_cost
    std_net_profit_after_fee = weighted_std(
        outputs["net_profit_outcome_after_fee"],
        outputs["probability"],
    )
    ev_std_ratio = (
        net_profit_after_fee / std_net_profit_after_fee
        if std_net_profit_after_fee and np.isfinite(std_net_profit_after_fee)
        else np.nan
    )

    refined_rows = []

    for _, output in outputs.sort_values("net_ev_contribution", ascending=False).iterrows():
        refined_rows.append(
            {
                "original_tradeup_rank": original_rank,
                "input_name": input_name,
                "buy_at": buy["marketplaces"],
                "buy_price_type": "best_ask",
                "input_rarity": first["input_rarity"],
                "output_rarity": first["output_rarity"],
                "input_condition": first["input_condition"],
                "input_float_assumed": first["input_float_assumed"],
                "input_normalized_float": first["input_normalized_float"],
                "input_min_float": first["input_min_float"],
                "input_max_float": first["input_max_float"],
                "input_price_each": buy["average_price"],
                "input_unit_prices": "; ".join(f"{price:.2f}" for price in buy["unit_prices"]),
                "n_inputs": n_inputs,
                "total_input_cost": total_input_cost,
                "collection": first["collection"],
                "gross_ev_best_ask": gross_ev_best_ask,
                "gross_profit_best_ask": gross_profit_best_ask,
                "net_ev_after_fee": net_ev_after_fee,
                "net_profit_after_fee": net_profit_after_fee,
                "std_net_profit_after_fee": std_net_profit_after_fee,
                "ev_std_ratio": ev_std_ratio,
                "roi_after_fee": roi_after_fee,
                "num_outputs_priced": len(outputs),
                "num_possible_outputs": first["num_possible_outputs"],
                "exact_output": output["exact_output"],
                "output_float": output["output_float"],
                "output_condition": output["output_condition"],
                "probability": output["probability"],
                "sell_at": output["sell_at"],
                "sell_price_type": output["sell_price_type"],
                "sell_price": output["sell_price"],
                "sell_fee": output["sell_fee"],
                "net_sell_price_after_fee": output["net_sell_price_after_fee"],
                "net_profit_outcome_after_fee": output["net_profit_outcome_after_fee"],
                "gross_ev_contribution": output["gross_ev_contribution"],
                "net_ev_contribution": output["net_ev_contribution"],
                "original_input_price_each": first["input_price_each"],
                "original_total_input_cost": first["total_input_cost"],
                "original_net_ev_after_fee": first["net_ev_after_fee"],
                "original_roi_after_fee": first["roi_after_fee"],
            }
        )

    return refined_rows


def main():
    parser = argparse.ArgumentParser(
        description="Refine top same-skin tradeups using live Steam and CSFloat best asks."
    )
    parser.add_argument("--input", default=INPUT_CSV)
    parser.add_argument("--output", default=OUTPUT_CSV)
    parser.add_argument("--top", type=int, default=DEFAULT_TOP_TRADEUPS)
    args = parser.parse_args()

    df = pd.read_csv(args.input)
    required_cols = {"tradeup_rank", "input_name", "exact_output", "probability", "n_inputs"}
    missing_cols = required_cols - set(df.columns)

    if missing_cols:
        raise ValueError(f"{args.input} is missing required columns: {sorted(missing_cols)}")

    price_cache = {}
    refined_rows = []
    groups = top_tradeup_groups(df, args.top)

    for i, (original_rank, group) in enumerate(groups, start=1):
        print(f"\nRefining {i}/{len(groups)}: original rank {original_rank}")
        refined_rows.extend(refine_tradeup(original_rank, group, price_cache))

    if not refined_rows:
        print("No refined tradeups found.")
        return

    refined = pd.DataFrame(refined_rows)
    ranking = (
        refined.groupby("original_tradeup_rank", as_index=False)
        .agg(
            net_profit_after_fee=("net_profit_after_fee", "first"),
            ev_std_ratio=("ev_std_ratio", "first"),
        )
        .sort_values(["net_profit_after_fee", "ev_std_ratio"], ascending=False)
        .reset_index(drop=True)
    )
    rank_map = {
        row["original_tradeup_rank"]: rank
        for rank, row in enumerate(ranking.to_dict("records"), start=1)
    }

    refined.insert(0, "refined_rank", refined["original_tradeup_rank"].map(rank_map))
    refined = refined.sort_values(
        ["refined_rank", "net_ev_contribution"],
        ascending=[True, False],
    )
    refined.to_csv(args.output, index=False, encoding="utf-8-sig")

    summary_cols = [
        "refined_rank",
        "original_tradeup_rank",
        "input_name",
        "buy_at",
        "input_price_each",
        "total_input_cost",
        "net_ev_after_fee",
        "net_profit_after_fee",
        "std_net_profit_after_fee",
        "ev_std_ratio",
        "roi_after_fee",
    ]
    summary = refined[summary_cols].drop_duplicates("refined_rank").head(25)
    print(summary.to_string(index=False))
    print(f"\nSaved refined tradeups to {args.output}")


if __name__ == "__main__":
    main()
