# WordList_NO — Norwegian Bokmål Frequency Word List

A 15,000-word frequency list for Norwegian Bokmål, enriched with linguistic metadata.

## Output

`output/norwegian_words.json` — one JSON array of 15,000 objects:

```json
{
  "rank": 1,
  "word": "og",
  "pos": "conjunction",
  "gender": null,
  "inflections": null
}
```

| Field | Type | Description |
|---|---|---|
| `rank` | int | 1–15000, most frequent first |
| `word` | string | Bokmål lemma (base/dictionary form) |
| `pos` | string\|null | Part of speech (null if not in Ordbank) |
| `gender` | string\|null | Noun gender: `"en"`, `"ei"`, or `"et"` |
| `inflections` | object\|null | Key inflected forms (see below) |

**Inflections by POS:**
- **noun:** `{ "indefinite_plural": "...", "definite_plural": "..." }`
- **verb:** `{ "present": "...", "past": "...", "past_participle": "..." }`
- **adjective:** `{ "neuter": "...", "plural": "..." }`

## Data Sources

| Source | Used for | License |
|---|---|---|
| [hermitdave/FrequencyWords](https://github.com/hermitdave/FrequencyWords) (Norwegian, OpenSubtitles 2018) | Frequency ranking | CC BY-SA 4.0 |
| [Norsk Ordbank 2022](https://www.nb.no/sprakbanken/en/resource-catalogue/oai-nb-no-sbr-5/) (Språkbanken / nb.no) | POS, gender, inflections | CC BY 4.0 |

No API key required.

## Setup

```bash
pip install -r requirements.txt
```

## Pipeline

```bash
# Step 1: Download frequency list + Norsk Ordbank, build candidates (~1–2 min)
python scripts/01_build_candidates.py

# Step 2: Validate and write final JSON (~5 sec)
python scripts/03_build_final.py
```

### Optional: adding translations and CEFR levels later

`scripts/02_enrich.py` is included for when you want to enrich the word list via the Claude API. It adds `translations` (1–3 English equivalents) and `cefr` (A1–C2) per word, writing results in resumable per-batch checkpoints.

```bash
export ANTHROPIC_API_KEY=sk-ant-...
python scripts/02_enrich.py   # ~30–60 min, safely resumable
```

After running it, update `03_build_final.py` to load and merge the batch files.

## Project Structure

```
WordList_NO/
├── scripts/
│   ├── 01_build_candidates.py   # Download + Ordbank matching
│   ├── 02_enrich.py             # (Optional) LLM enrichment for translations + CEFR
│   └── 03_build_final.py        # Assemble and validate final JSON
├── data/
│   ├── frequency_raw.txt        # Raw frequency download
│   ├── ordbank/                 # Extracted Norsk Ordbank files
│   ├── candidates.json          # Intermediate: 18k candidates with Ordbank data
│   └── enriched_batches/        # (Optional) checkpoint cache for LLM enrichment
├── output/
│   └── norwegian_words.json     # Final deliverable
└── requirements.txt
```
