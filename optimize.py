import pandas as pd
import numpy as np
from scipy.optimize import milp, LinearConstraint, Bounds

INPUT_CSV = "prices.csv"
OUTPUT_CSV = "best_basket.csv"

MARKET_HASH_FILTER = "AUG | Bengal Tiger"

# Set these for the skin you are normalizing.
# AUG | Bengal Tiger is commonly treated as 0.06 to 0.80.
FLOAT_MIN = 0.06
FLOAT_MAX = 0.80

SOLVER_TIME_LIMIT_SECONDS = 60
PRICE_COL = "direct_listing_price_usd"
SOURCE_COL = "marketplace"


def pick_col(df, candidates):
    for c in candidates:
        if c in df.columns:
            return c
    raise ValueError(f"None of these columns found: {candidates}")


def build_direct_listing_candidates(df, name_col, float_col):
    candidates = []

    source_price_cols = [
        ("csfloat", "csfloat_price_usd"),
        ("steam", "steam_lowest_price"),
    ]

    if "price_usd" in df.columns and "csfloat_price_usd" not in df.columns:
        source_price_cols.append(("unknown", "price_usd"))

    for source, price_col in source_price_cols:
        if price_col not in df.columns:
            continue

        source_df = df.copy()
        source_df[PRICE_COL] = pd.to_numeric(source_df[price_col], errors="coerce")
        source_df[SOURCE_COL] = source
        source_df["source_price_column"] = price_col

        candidates.append(source_df)

    if not candidates:
        raise ValueError("No direct listing price columns found in prices.csv.")

    return pd.concat(candidates, ignore_index=True)


def main():
    target_avg_norm = float(input("Desired average normalized float, e.g. 0.05: ").strip())
    k = int(input("How many skins do you need to buy? ").strip())

    df = pd.read_csv(INPUT_CSV)

    float_col = pick_col(df, ["float_value"])
    name_col = pick_col(df, ["market_hash_name", "queried_market_hash_name"])

    df = df.copy()
    df = df[df[name_col].astype(str).str.contains(MARKET_HASH_FILTER, regex=False, na=False)]

    df[float_col] = pd.to_numeric(df[float_col], errors="coerce")
    df = build_direct_listing_candidates(df, name_col, float_col)

    df = df.dropna(subset=[PRICE_COL, float_col])
    df = df[df[PRICE_COL] > 0]

    df["normalized_float"] = (df[float_col] - FLOAT_MIN) / (FLOAT_MAX - FLOAT_MIN)
    df["normalized_float"] = df["normalized_float"].clip(0, 1)

    if len(df) < k:
        raise ValueError(f"Only {len(df)} valid listings found, but you asked for {k}.")

    prices_cents = np.round(df[PRICE_COL].to_numpy() * 100).astype(float)
    norm_floats = df["normalized_float"].to_numpy()
    n = len(df)

    c = prices_cents - 1e-6 * norm_floats

    constraint_rows = [
        np.ones(n),
        norm_floats,
    ]
    lower_bounds = [k, -np.inf]
    upper_bounds = [k, target_avg_norm * k]

    if "listing_id" in df.columns:
        for listing_id, idx in df.groupby("listing_id").groups.items():
            if pd.isna(listing_id) or len(idx) <= 1:
                continue

            row = np.zeros(n)
            row[list(idx)] = 1
            constraint_rows.append(row)
            lower_bounds.append(0)
            upper_bounds.append(1)

    constraints = LinearConstraint(
        np.vstack(constraint_rows),
        lb=np.array(lower_bounds),
        ub=np.array(upper_bounds),
    )

    result = milp(
        c=c,
        integrality=np.ones(n),
        bounds=Bounds(0, 1),
        constraints=constraints,
        options={
            "time_limit": SOLVER_TIME_LIMIT_SECONDS,
            "mip_rel_gap": 0,
        },
    )

    if not result.success:
        print("\nNo feasible basket found.")
        print(f"Reason: {result.message}")
        print(f"Cheapest possible avg norm, ignoring price:")

        cheapest_float_idx = np.argsort(norm_floats)[:k]
        best_possible_avg = norm_floats[cheapest_float_idx].mean()
        print(f"{best_possible_avg:.8f}")

        return

    selected_idx = np.where(result.x > 0.5)[0]

    if len(selected_idx) != k:
        selected_idx = np.argsort(-result.x)[:k]

    basket = df.iloc[selected_idx].copy()
    basket = basket.sort_values(["normalized_float", PRICE_COL])

    total_cost = basket[PRICE_COL].sum()
    avg_raw_float = basket[float_col].mean()
    avg_norm_float = basket["normalized_float"].mean()

    print("\nBEST BASKET")
    print("=" * 80)
    print(f"Target avg normalized float: {target_avg_norm:.8f}")
    print(f"Actual avg normalized float: {avg_norm_float:.8f}")
    print(f"Actual avg raw float:        {avg_raw_float:.8f}")
    print(f"Total cost:                  ${total_cost:,.2f}")
    print(f"Average cost per skin:        ${total_cost / k:,.2f}")
    print("=" * 80)

    cols = [
        name_col,
        "listing_id",
        SOURCE_COL,
        PRICE_COL,
        float_col,
        "normalized_float",
    ]

    optional_cols = [
        "inspect_link",
        "steam_lowest_price",
        "steam_median_price",
        "csfloat_vs_steam_lowest_pct",
    ]

    cols = [c for c in cols if c in basket.columns]
    cols += [c for c in optional_cols if c in basket.columns and c not in cols]

    output = basket[cols].copy()
    print(output.to_string(index=False))

    output.to_csv(OUTPUT_CSV, index=False, encoding="utf-8-sig")
    print(f"\nSaved basket to {OUTPUT_CSV}")


if __name__ == "__main__":
    main()
