#!/usr/bin/env python3
"""
01_build_candidates.py

Downloads two open data sources and produces data/candidates.json:
  - hermitdave/FrequencyWords (Norwegian, OpenSubtitles 2018) -- frequency ranking
  - Norsk Ordbank 2022 (Spraakbanken / NB.no) -- authoritative Bokmal lemmas,
    noun gender, and inflected forms (CC BY 4.0)

Ordbank file schemas (actual, from inspection):
  lemma.txt          : LOEPENR | LEMMA_ID | GRUNNFORM | BM_ORDBOK
  paradigme.txt      : LOEPENR | PARADIGME_ID | BOY_GRUPPE | ORDKLASSE | ...
  boying.txt         : LOEPENR | BOY_NUMMER | BOY_GRUPPE | BOY_TEKST | ORDBOK_TEKST
  fullformsliste.txt : LOEPENR | LEMMA_ID | OPPSLAG | TAG | PARADIGME_ID | BOY_NUMMER | ...

Matching strategy (two passes of fullformsliste.txt):
  Pass 1 -- lemma match:  frequency word == GRUNNFORM in lemma.txt
  Pass 2 -- oppslag match: frequency word == OPPSLAG (inflected form) in fullformsliste.txt
            (catches high-frequency inflected forms like "har", "kan", "vil")

Output: data/candidates.json
"""

import json
import re
import tarfile
from pathlib import Path

import requests
from tqdm import tqdm

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

FREQ_URL = (
    "https://raw.githubusercontent.com/hermitdave/FrequencyWords"
    "/master/content/2018/no/no_full.txt"
)
ORDBANK_URL = (
    "https://www.nb.no/sbfil/leksikalske_databaser/ordbank"
    "/20220201_norsk_ordbank_nob_2005.tar.gz"
)

OVERSAMPLE = 18_000

DATA_DIR = Path("data")
ORDBANK_DIR = DATA_DIR / "ordbank"
FREQ_FILE = DATA_DIR / "frequency_raw.txt"
ORDBANK_ARCHIVE = DATA_DIR / "ordbank.tar.gz"
CANDIDATES_FILE = DATA_DIR / "candidates.json"
ENC = "windows-1252"

# ORDKLASSE first-token (from paradigme.txt) -> English POS
ORDKLASSE_TO_POS: dict[str, str] = {
    "subst":      "noun",
    "verb":       "verb",
    "adj":        "adjective",
    "adv":        "adverb",
    "prep":       "preposition",
    "konj":       "conjunction",
    "sbu":        "conjunction",
    "subjunksjon":"conjunction",
    "pron":       "pronoun",
    "det":        "determiner",
    "interj":     "interjection",
    "num":        "numeral",
    "inf-merke":  "particle",
}

# ORDKLASSE first-tokens that should be filtered out
REJECT_ORDKLASSE = {
    "fork", "forkorting",   # abbreviations
    "prefiks", "pref",      # prefixes
    "symbol", "symb",       # symbols
    "clb",                  # clause boundary markers
    "i",                    # "i sammensetting" (in-compound marker)
}

# BOY_TEKST (from boying.txt) -> inflection field name in our output schema.
# Covers "verb, normal" and "verb, s-verb" paradigm groups.
BOY_TEKST_TO_FIELD: dict[str, str] = {
    # Nouns (BOY_GRUPPE = "substantiv")
    "fl ub":              "indefinite_plural",
    "fl be":              "definite_plural",
    # Verbs -- normal paradigm
    "pres":               "present",
    "pret":               "past",
    "perf-part":          "past_participle",
    # Verbs -- s-verb paradigm
    "pres <s-verb>":      "present",
    "pret <s-verb>":      "past",
    "perf-part <s-verb>": "past_participle",
    # Adjectives
    "pos fl":             "plural",
    "pos n\u00f8yt ub ent": "neuter",   # nøyt
}

VALID_WORD_RE = re.compile(
    r"^[a-zA-Z\xe6\xf8\xe5\xc6\xd8\xc5\xe9\xe0\xfc\xe4\xf6\-]+$"
)
SINGLE_CHAR_KEEP = {"i", "\xe5", "e", "o", "a"}   # å = \xe5


# ---------------------------------------------------------------------------
# Download / extract
# ---------------------------------------------------------------------------

def download_file(url: str, dest: Path, label: str) -> None:
    if dest.exists():
        print(f"  Already exists, skipping: {dest}")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    resp = requests.get(url, stream=True, timeout=120)
    resp.raise_for_status()
    total = int(resp.headers.get("content-length", 0))
    with open(dest, "wb") as fh, tqdm(
        total=total, unit="B", unit_scale=True, unit_divisor=1024, desc=label[:40]
    ) as bar:
        for chunk in resp.iter_content(chunk_size=65_536):
            fh.write(chunk)
            bar.update(len(chunk))


def extract_ordbank() -> None:
    if ORDBANK_DIR.exists() and any(ORDBANK_DIR.iterdir()):
        print(f"  Already extracted: {ORDBANK_DIR}")
        return
    ORDBANK_DIR.mkdir(parents=True, exist_ok=True)
    with tarfile.open(ORDBANK_ARCHIVE, "r:gz") as tf:
        tf.extractall(ORDBANK_DIR)
    print("  Extracted files:")
    for p in sorted(ORDBANK_DIR.rglob("*")):
        if p.is_file():
            print(f"    {p.relative_to(ORDBANK_DIR)}")


def find_file(name: str, root: Path) -> Path:
    matches = sorted(root.rglob(name))
    if not matches:
        raise FileNotFoundError(f"Could not find '{name}' under {root}")
    return matches[0]


# ---------------------------------------------------------------------------
# Ordbank parsers
# ---------------------------------------------------------------------------

def parse_lemma(path: Path) -> dict[str, list[str]]:
    """
    lemma.txt: LOEPENR | LEMMA_ID | GRUNNFORM | BM_ORDBOK
    Returns: grunnform_lower -> [LEMMA_ID, ...]  (in file order)
    """
    result: dict[str, list[str]] = {}
    with open(path, encoding=ENC) as fh:
        next(fh)
        for line in fh:
            cols = line.rstrip("\n\r").split("\t")
            if len(cols) < 3:
                continue
            lemma_id = cols[1].strip()
            grunnform = cols[2].strip().lower()
            if grunnform and VALID_WORD_RE.match(grunnform):
                result.setdefault(grunnform, []).append(lemma_id)
    print(f"  {len(result):,} unique grunnforms in lemma.txt")
    return result


def parse_paradigme(path: Path) -> dict[str, dict]:
    """
    paradigme.txt: LOEPENR | PARADIGME_ID | BOY_GRUPPE | ORDKLASSE | ...
    Returns: paradigme_id -> {boy_gruppe, pos, gender, reject}

    ORDKLASSE examples: "subst mask appell", "subst fem appell",
                        "subst noyt appell", "verb", "adj", "symb", ...
    """
    result: dict[str, dict] = {}
    with open(path, encoding=ENC) as fh:
        next(fh)
        for line in fh:
            cols = line.rstrip("\n\r").split("\t")
            if len(cols) < 4:
                continue
            paradigme_id = cols[1].strip()
            boy_gruppe    = cols[2].strip()
            ordklasse_raw = cols[3].strip().lower()
            tokens = ordklasse_raw.split()
            first  = tokens[0] if tokens else ""

            reject = first in REJECT_ORDKLASSE
            pos    = ORDKLASSE_TO_POS.get(first)

            gender = None
            if first == "subst":
                if "mask" in tokens:
                    gender = "en"
                elif "fem" in tokens:
                    gender = "ei"
                elif "n\u00f8yt" in tokens:
                    gender = "et"

            result[paradigme_id] = {
                "boy_gruppe": boy_gruppe,
                "pos":        pos,
                "gender":     gender,
                "reject":     reject,
            }
    print(f"  {len(result):,} paradigms in paradigme.txt")
    return result


def parse_boying(path: Path) -> dict[tuple, str]:
    """
    boying.txt: LOEPENR | BOY_NUMMER | BOY_GRUPPE | BOY_TEKST | ORDBOK_TEKST
    Returns: (boy_gruppe, boy_nummer_str) -> field_name  (only for fields we want)
    """
    result: dict[tuple, str] = {}
    with open(path, encoding=ENC) as fh:
        next(fh)
        for line in fh:
            cols = line.rstrip("\n\r").split("\t")
            if len(cols) < 4:
                continue
            boy_nummer = cols[1].strip()
            boy_gruppe  = cols[2].strip()
            boy_tekst   = cols[3].strip()
            field = BOY_TEKST_TO_FIELD.get(boy_tekst)
            if field:
                result[(boy_gruppe, boy_nummer)] = field
    print(f"  {len(result):,} boying entries captured")
    return result


def parse_fullforms(
    path: Path,
    wanted_lemma_ids: set[str],
    paradigme_info: dict[str, dict],
    boying_map: dict[tuple, str],
    label: str = "",
) -> dict[str, dict]:
    """
    fullformsliste.txt: LOEPENR | LEMMA_ID | OPPSLAG | TAG | PARADIGME_ID | BOY_NUMMER | ...
    Extracts inflection data for the given lemma IDs.
    Returns: lemma_id -> {pos, gender, reject, inflections}
    """
    data: dict[str, dict] = {}

    with open(path, encoding=ENC, errors="replace") as fh:
        next(fh)
        for line in fh:
            cols = line.rstrip("\n\r").split("\t")
            if len(cols) < 6:
                continue

            lemma_id    = cols[1].strip()
            if lemma_id not in wanted_lemma_ids:
                continue

            oppslag     = cols[2].strip()
            paradigme_id = cols[4].strip()
            boy_nummer  = cols[5].strip()

            if not oppslag or boy_nummer == "0":
                continue

            pinfo      = paradigme_info.get(paradigme_id, {})
            boy_gruppe = pinfo.get("boy_gruppe", "")

            if lemma_id not in data:
                data[lemma_id] = {
                    "pos":        pinfo.get("pos"),
                    "gender":     pinfo.get("gender"),
                    "reject":     pinfo.get("reject", False),
                    "inflections": {},
                }

            field = boying_map.get((boy_gruppe, boy_nummer))
            if field:
                data[lemma_id]["inflections"].setdefault(field, oppslag)

    tag = f" ({label})" if label else ""
    print(f"  Extracted data for {len(data):,} lemma IDs{tag}")
    return data


def build_oppslag_index(
    path: Path,
    target_words: set[str],
    paradigme_info: dict[str, dict],
) -> dict[str, str]:
    """
    Scan fullformsliste.txt to find LEMMA_IDs for words that appear as
    inflected forms (OPPSLAG) rather than GRUNNFORM in lemma.txt.

    Skips entries whose paradigm maps to a rejected or unknown word class
    (e.g. symbol "Er" would otherwise be the first hit for "er").

    Returns: word_lower -> best LEMMA_ID found in OPPSLAG column
    """
    oppslag_to_lemma: dict[str, str] = {}
    remaining = set(target_words)
    with open(path, encoding=ENC, errors="replace") as fh:
        next(fh)
        for line in fh:
            if not remaining:
                break
            cols = line.rstrip("\n\r").split("\t")
            if len(cols) < 5:
                continue
            oppslag = cols[2].strip().lower()
            if oppslag not in remaining:
                continue
            paradigme_id = cols[4].strip()
            pinfo = paradigme_info.get(paradigme_id, {})
            if pinfo.get("reject") or pinfo.get("pos") is None:
                continue   # skip symbol, prefix, unknown-class entries
            oppslag_to_lemma[oppslag] = cols[1].strip()   # LEMMA_ID
            remaining.discard(oppslag)
    print(f"  Found {len(oppslag_to_lemma):,} / {len(target_words):,} unmatched words via OPPSLAG")
    return oppslag_to_lemma


# ---------------------------------------------------------------------------
# Frequency list filter
# ---------------------------------------------------------------------------

def keep_word(word: str) -> bool:
    if not word:
        return False
    if any(ch.isdigit() for ch in word):
        return False
    if word == word.upper() and len(word) > 1:
        return False
    if not VALID_WORD_RE.match(word):
        return False
    if len(word) == 1:
        return word in SINGLE_CHAR_KEEP
    return True


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    for d in [DATA_DIR, DATA_DIR / "enriched_batches", ORDBANK_DIR, Path("output")]:
        d.mkdir(parents=True, exist_ok=True)

    # ---- 1. Frequency list ----
    print("\n[1] Frequency list (hermitdave/FrequencyWords)")
    download_file(FREQ_URL, FREQ_FILE, "FrequencyWords Norwegian")

    candidates_raw: list[str] = []
    with open(FREQ_FILE, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            parts = line.strip().split()
            if parts:
                word = parts[0].lower()
                if keep_word(word):
                    candidates_raw.append(word)
    candidates_raw = candidates_raw[:OVERSAMPLE]
    print(f"  Kept {len(candidates_raw):,} candidates (top {OVERSAMPLE})")

    # ---- 2. Ordbank download + extract ----
    print("\n[2] Norsk Ordbank (Spraakbanken / nb.no)")
    download_file(ORDBANK_URL, ORDBANK_ARCHIVE, "Norsk Ordbank 2022")
    extract_ordbank()

    # ---- 3. Parse Ordbank tables ----
    print("\n[3] Parsing Ordbank tables ...")

    paradigme_info = parse_paradigme(find_file("paradigme.txt", ORDBANK_DIR))
    boying_map     = parse_boying(find_file("boying.txt", ORDBANK_DIR))
    lemma_by_word  = parse_lemma(find_file("lemma.txt", ORDBANK_DIR))

    fullform_path = find_file("fullformsliste.txt", ORDBANK_DIR)

    # ---- 4. Pass 1: lemma-matched words ----
    freq_word_set = set(candidates_raw)
    lemma_wanted_ids: set[str] = set()
    for word in candidates_raw:
        for lid in lemma_by_word.get(word, []):
            lemma_wanted_ids.add(lid)
    print(f"  {len(lemma_wanted_ids):,} lemma IDs from GRUNNFORM matches")

    print("  fullformsliste.txt pass 1 (lemma matches) ...")
    fullform_data = parse_fullforms(
        fullform_path, lemma_wanted_ids, paradigme_info, boying_map,
        label="lemma match"
    )

    # ---- 5. Pass 2: oppslag reverse lookup for unmatched words ----
    # Determine which frequency words weren't successfully matched in pass 1.
    def best_match(word: str) -> dict | None:
        for lid in lemma_by_word.get(word, []):
            ff = fullform_data.get(lid)
            if ff and not ff.get("reject") and ff.get("pos"):
                return ff
        return None

    unmatched_words = {w for w in candidates_raw if best_match(w) is None}
    print(f"  {len(unmatched_words):,} words still unmatched -- trying OPPSLAG reverse lookup ...")

    oppslag_matches = build_oppslag_index(fullform_path, unmatched_words, paradigme_info)

    new_ids = set(oppslag_matches.values()) - lemma_wanted_ids
    if new_ids:
        print(f"  fullformsliste.txt pass 2 ({len(new_ids):,} new lemma IDs) ...")
        new_data = parse_fullforms(
            fullform_path, new_ids, paradigme_info, boying_map,
            label="oppslag match"
        )
        fullform_data.update(new_data)

    # ---- 6. Build candidates list ----
    print("\n[4] Building candidates list ...")
    candidates: list[dict] = []
    matched_lemma = matched_oppslag = pre_rejected = 0

    for raw_rank, word in enumerate(candidates_raw, start=1):
        entry: dict = {
            "raw_rank":       raw_rank,
            "word":           word,
            "pos":            "UNKNOWN",
            "gender":         None,
            "inflections":    None,
            "ordbank_matched": False,
            "reject":         False,
        }

        # --- Try lemma match first ---
        chosen_ff = None
        for lid in lemma_by_word.get(word, []):
            ff = fullform_data.get(lid)
            if ff is None:
                continue
            if ff.get("reject"):
                continue
            if ff.get("pos") is None:
                continue   # skip symbol / unknown-class entries
            chosen_ff = ff
            break

        if chosen_ff is not None:
            entry["ordbank_matched"] = True
            entry["pos"]    = chosen_ff["pos"]
            entry["gender"] = chosen_ff.get("gender")
            infl = chosen_ff.get("inflections", {})
            entry["inflections"] = infl if infl else None
            matched_lemma += 1

        # --- Fallback: oppslag reverse lookup ---
        elif word in oppslag_matches:
            lid = oppslag_matches[word]
            ff  = fullform_data.get(lid, {})
            if not ff.get("reject") and ff.get("pos"):
                entry["ordbank_matched"] = True
                entry["pos"]    = ff["pos"]
                entry["gender"] = ff.get("gender")
                infl = ff.get("inflections", {})
                entry["inflections"] = infl if infl else None
                matched_oppslag += 1

        # --- Check if all matches are abbreviations (pre-reject) ---
        elif lemma_by_word.get(word):
            all_reject = all(
                fullform_data.get(lid, {}).get("reject", False)
                for lid in lemma_by_word[word]
            )
            if all_reject:
                entry["reject"] = True
                pre_rejected += 1

        candidates.append(entry)

    total     = len(candidates)
    matched   = matched_lemma + matched_oppslag
    print(f"  Total candidates:          {total:,}")
    print(f"  Ordbank matched (lemma):   {matched_lemma:,}")
    print(f"  Ordbank matched (oppslag): {matched_oppslag:,}")
    print(f"  Total matched:             {matched:,} ({matched/total*100:.1f}%)")
    print(f"  Pre-rejected (abbrevs):    {pre_rejected:,}")
    print(f"  Unmatched (no Ordbank):    {total - matched - pre_rejected:,}")

    with open(CANDIDATES_FILE, "w", encoding="utf-8") as fh:
        json.dump(candidates, fh, ensure_ascii=False, indent=2)

    print(f"\n  Done. Written {total:,} candidates -> {CANDIDATES_FILE}")


if __name__ == "__main__":
    main()
