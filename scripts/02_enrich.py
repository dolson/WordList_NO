#!/usr/bin/env python3
"""
02_enrich.py

Batch-enriches data/candidates.json via the Claude API, adding:
  - translations  (1–3 English equivalents)
  - cefr          (A1 / A2 / B1 / B2 / C1 / C2)
  - pos / inflections / reject  (only for words not matched in Ordbank)

Each batch of 50 words is saved to data/enriched_batches/batch_NNNN.json
immediately after a successful API call, making the script safely resumable.

Usage:
    export ANTHROPIC_API_KEY=sk-ant-...
    python scripts/02_enrich.py

Optional env vars:
    MODEL        — override the Claude model (default: claude-haiku-4-5-20251001)
    BATCH_SIZE   — words per API call (default: 50)
    MAX_RETRIES  — API retry attempts (default: 3)
"""

import json
import os
import re
import time
from pathlib import Path

import anthropic
from tqdm import tqdm

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

MODEL = os.environ.get("MODEL", "claude-haiku-4-5-20251001")
BATCH_SIZE = int(os.environ.get("BATCH_SIZE", "50"))
MAX_RETRIES = int(os.environ.get("MAX_RETRIES", "3"))

DATA_DIR = Path("data")
CANDIDATES_FILE = DATA_DIR / "candidates.json"
BATCHES_DIR = DATA_DIR / "enriched_batches"
FAILED_LOG = DATA_DIR / "failed_batches.txt"

VALID_CEFR = {"A1", "A2", "B1", "B2", "C1", "C2"}
VALID_POS = {
    "noun", "verb", "adjective", "adverb", "pronoun",
    "preposition", "conjunction", "interjection", "determiner",
    "numeral", "particle",
}
VALID_GENDER = {"en", "ei", "et"}

# ---------------------------------------------------------------------------
# System prompt
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """\
You are a Norwegian Bokmål linguistics expert. You will be given a JSON array of Norwegian words.

For EVERY word, return a JSON array where each object has:
  "word":         the word exactly as given
  "translations": array of 1–3 common English translations (most frequent meaning first)
  "cefr":         best-guess CEFR level: one of A1, A2, B1, B2, C1, C2

Additionally, if a word has "pos": "UNKNOWN", you must also provide:
  "pos":          one of: noun, verb, adjective, adverb, pronoun, preposition,
                  conjunction, interjection, determiner, numeral, particle
  "inflections":  object or null — schema depends on POS:
                  noun:      {"indefinite_plural": "...", "definite_plural": "..."}
                  verb:      {"present": "...", "past": "...", "past_participle": "..."}
                  adjective: {"neuter": "...", "plural": "..."}
                  other:     null
  "gender":       "en", "ei", or "et" for nouns; null for all other POS
  "reject":       true if the word is a proper noun, foreign word, abbreviation,
                  or is not a real Norwegian Bokmål word; false otherwise

For words that already have a known pos (not "UNKNOWN"), omit pos/inflections/gender/reject
from your response — those fields will be taken from the authoritative Ordbank source.

Return ONLY the JSON array, with no markdown fences, no commentary, no extra text.
"""


# ---------------------------------------------------------------------------
# Prompt builder
# ---------------------------------------------------------------------------

def build_user_message(batch: list[dict]) -> str:
    items = []
    for c in batch:
        item = {"word": c["word"]}
        if c["pos"] == "UNKNOWN":
            item["pos"] = "UNKNOWN"
        items.append(item)
    return json.dumps(items, ensure_ascii=False)


# ---------------------------------------------------------------------------
# JSON extraction
# ---------------------------------------------------------------------------

def extract_json_array(text: str) -> list:
    """Extract the first JSON array from the model's response text."""
    text = text.strip()
    # Strip markdown code fences if present
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"\s*```$", "", text, flags=re.MULTILINE)
    text = text.strip()

    # Find first '[' and last ']'
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end == -1 or end <= start:
        raise ValueError(f"No JSON array found in response:\n{text[:500]}")

    return json.loads(text[start : end + 1])


# ---------------------------------------------------------------------------
# Validation / normalisation of a single enriched entry
# ---------------------------------------------------------------------------

def normalize_entry(raw: dict, original: dict) -> dict:
    """Validate and clean up one LLM-returned entry."""
    word = original["word"]

    # translations
    translations = raw.get("translations", [])
    if not isinstance(translations, list) or not translations:
        translations = [word]  # fallback
    translations = [str(t).strip() for t in translations[:3] if t]

    # cefr
    cefr = str(raw.get("cefr", "")).strip().upper()
    if cefr not in VALID_CEFR:
        cefr = "B1"  # fallback

    result: dict = {
        "word": word,
        "translations": translations,
        "cefr": cefr,
    }

    # Fields only needed when Ordbank didn't match
    if original["pos"] == "UNKNOWN":
        pos = str(raw.get("pos", "")).strip().lower()
        if pos not in VALID_POS:
            pos = "noun"  # fallback

        gender_raw = raw.get("gender")
        gender = str(gender_raw).strip().lower() if gender_raw else None
        if gender not in VALID_GENDER:
            gender = None

        inflections = raw.get("inflections")
        if not isinstance(inflections, dict) or not inflections:
            inflections = None

        reject = bool(raw.get("reject", False))

        result["pos"] = pos
        result["gender"] = gender
        result["inflections"] = inflections
        result["reject"] = reject

    return result


# ---------------------------------------------------------------------------
# API call with retry
# ---------------------------------------------------------------------------

def call_api(client: anthropic.Anthropic, batch: list[dict]) -> list[dict]:
    user_msg = build_user_message(batch)
    last_err: Exception | None = None

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            response = client.messages.create(
                model=MODEL,
                max_tokens=4096,
                temperature=0,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": user_msg}],
            )
            text = response.content[0].text
            raw_list = extract_json_array(text)

            # Build a lookup by word so we can match even if order shifts
            raw_by_word: dict[str, dict] = {}
            for item in raw_list:
                if isinstance(item, dict) and "word" in item:
                    raw_by_word[item["word"].lower()] = item

            results = []
            for original in batch:
                raw = raw_by_word.get(original["word"].lower(), {})
                results.append(normalize_entry(raw, original))

            return results

        except (json.JSONDecodeError, ValueError, anthropic.APIError) as exc:
            last_err = exc
            wait = 2 ** attempt
            print(f"\n    Attempt {attempt}/{MAX_RETRIES} failed: {exc}. Retrying in {wait}s ...")
            time.sleep(wait)

    raise RuntimeError(
        f"All {MAX_RETRIES} attempts failed for batch. Last error: {last_err}"
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise SystemExit(
            "ERROR: ANTHROPIC_API_KEY environment variable is not set.\n"
            "  export ANTHROPIC_API_KEY=sk-ant-..."
        )

    if not CANDIDATES_FILE.exists():
        raise SystemExit(
            f"ERROR: {CANDIDATES_FILE} not found. Run 01_build_candidates.py first."
        )

    BATCHES_DIR.mkdir(parents=True, exist_ok=True)
    client = anthropic.Anthropic(api_key=api_key)

    with open(CANDIDATES_FILE, encoding="utf-8") as fh:
        candidates: list[dict] = json.load(fh)

    # Split into batches
    batches: list[list[dict]] = [
        candidates[i : i + BATCH_SIZE]
        for i in range(0, len(candidates), BATCH_SIZE)
    ]
    total_batches = len(batches)
    print(f"\nModel:        {MODEL}")
    print(f"Candidates:   {len(candidates):,}")
    print(f"Batch size:   {BATCH_SIZE}")
    print(f"Total batches:{total_batches:,}")

    failed_indices: list[int] = []
    skipped = 0
    processed = 0

    with tqdm(total=total_batches, unit="batch") as pbar:
        for idx, batch in enumerate(batches):
            batch_file = BATCHES_DIR / f"batch_{idx:04d}.json"

            # Resume: skip already-completed batches
            if batch_file.exists():
                try:
                    with open(batch_file, encoding="utf-8") as fh:
                        existing = json.load(fh)
                    if isinstance(existing, list) and len(existing) == len(batch):
                        skipped += 1
                        pbar.update(1)
                        pbar.set_postfix(skipped=skipped, processed=processed, failed=len(failed_indices))
                        continue
                except (json.JSONDecodeError, OSError):
                    pass  # Re-process corrupted file

            try:
                results = call_api(client, batch)
                with open(batch_file, "w", encoding="utf-8") as fh:
                    json.dump(results, fh, ensure_ascii=False, indent=2)
                processed += 1
            except RuntimeError as exc:
                print(f"\n  PERMANENT FAILURE batch {idx}: {exc}")
                failed_indices.append(idx)
                with open(FAILED_LOG, "a", encoding="utf-8") as fh:
                    fh.write(f"batch_{idx:04d}: {exc}\n")

            pbar.update(1)
            pbar.set_postfix(skipped=skipped, processed=processed, failed=len(failed_indices))

    print(f"\nDone.")
    print(f"  Processed: {processed:,}")
    print(f"  Skipped (cached): {skipped:,}")
    print(f"  Failed (permanent): {len(failed_indices):,}")
    if failed_indices:
        print(f"  Failed batch indices: {failed_indices}")
        print(f"  Details logged to: {FAILED_LOG}")
    print(f"\nNext step: python scripts/03_build_final.py")


if __name__ == "__main__":
    main()
