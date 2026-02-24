#!/usr/bin/env python3
"""
03_build_final.py

Reads data/candidates.json (produced by 01_build_candidates.py), filters and
validates entries, then writes the final word list.

No LLM enrichment is required. POS, gender, and inflections come entirely from
Norsk Ordbank. Words not matched in Ordbank are included with pos: null.

Output: output/norwegian_words.json — 15,000 entries sorted by frequency rank.
"""

import json
from collections import Counter
from pathlib import Path

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

FINAL_SIZE = 15_000

DATA_DIR = Path("data")
CANDIDATES_FILE = DATA_DIR / "candidates.json"
OUTPUT_FILE = Path("output") / "norwegian_words.json"

VALID_GENDER = {"en", "ei", "et"}


# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------

def load_candidates() -> list[dict]:
    if not CANDIDATES_FILE.exists():
        raise SystemExit(f"ERROR: {CANDIDATES_FILE} not found. Run 01_build_candidates.py first.")
    with open(CANDIDATES_FILE, encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------------------
# Build entry
# ---------------------------------------------------------------------------

def build_entry(candidate: dict) -> dict | None:
    """Return a final entry dict, or None if the entry should be rejected."""
    if candidate.get("reject"):
        return None

    pos = candidate["pos"] if candidate["pos"] != "UNKNOWN" else None

    gender = candidate.get("gender")
    if gender not in VALID_GENDER:
        gender = None

    inflections = candidate.get("inflections")
    if not isinstance(inflections, dict) or not inflections:
        inflections = None

    return {
        "raw_rank": candidate["raw_rank"],
        "word": candidate["word"],
        "pos": pos,
        "gender": gender,
        "inflections": inflections,
    }


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------

def print_stats(words: list[dict]) -> None:
    pos_counts: Counter = Counter(w["pos"] for w in words)
    with_gender = sum(1 for w in words if w.get("gender"))
    with_inflections = sum(1 for w in words if w.get("inflections"))
    ordbank_matched = sum(1 for w in words if w.get("pos") is not None)

    print("\n  POS distribution:")
    for pos, count in pos_counts.most_common():
        label = pos or "(unknown)"
        bar = "#" * (count * 30 // len(words))
        print(f"    {label:<15} {count:>6,}  {bar}")

    print(f"\n  Ordbank-matched POS: {ordbank_matched:,} ({ordbank_matched/len(words)*100:.1f}%)")
    print(f"  With gender:         {with_gender:,} ({with_gender/len(words)*100:.1f}%)")
    print(f"  With inflections:    {with_inflections:,} ({with_inflections/len(words)*100:.1f}%)")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    print(f"\n[1] Loading candidates from {CANDIDATES_FILE} ...")
    candidates = load_candidates()
    print(f"  {len(candidates):,} candidates loaded")

    print("\n[2] Building and filtering entries ...")
    valid: list[dict] = []
    rejected = 0

    for candidate in candidates:
        result = build_entry(candidate)
        if result is None:
            rejected += 1
        else:
            valid.append(result)

    print(f"  Valid:    {len(valid):,}")
    print(f"  Rejected: {rejected:,}")

    if len(valid) < FINAL_SIZE:
        print(
            f"\n  WARNING: Only {len(valid):,} valid entries available, "
            f"fewer than the target {FINAL_SIZE:,}.\n"
            f"  Consider increasing OVERSAMPLE in 01_build_candidates.py "
            f"and re-running the pipeline."
        )

    # Sort by original frequency rank (ascending = most frequent first)
    valid.sort(key=lambda x: x["raw_rank"])

    # Truncate and assign final sequential ranks
    final = valid[:FINAL_SIZE]
    for new_rank, entry in enumerate(final, start=1):
        entry["rank"] = new_rank

    # Write clean output (drop raw_rank, enforce field order)
    ordered_final: list[dict] = [
        {
            "rank": e["rank"],
            "word": e["word"],
            "pos": e["pos"],
            "gender": e["gender"],
            "inflections": e["inflections"],
        }
        for e in final
    ]

    print(f"\n[3] Writing {len(ordered_final):,} entries to {OUTPUT_FILE} ...")
    Path("output").mkdir(exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as fh:
        json.dump(ordered_final, fh, ensure_ascii=False, indent=2)

    size_kb = OUTPUT_FILE.stat().st_size / 1024
    print(f"  Written: {OUTPUT_FILE}  ({size_kb:,.0f} KB)")

    print("\n[4] Statistics:")
    print_stats(ordered_final)

    print("\n  Top 10 words:")
    for w in ordered_final[:10]:
        print(f"    {w['rank']:>4}. {w['word']:<20} {str(w['pos']):<15} gender={w['gender']}")

    print(f"\nDone. Final word list: {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
