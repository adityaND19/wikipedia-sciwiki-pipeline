# Wikipedia → SciWiki Translation Pipeline

An automated, production-ready pipeline developed for **LTRC SciWiki** (MediaWiki 1.43). It harvests English Wikipedia articles under any chosen scientific topic, verifies exclusivity against both regional Wikipedias and SciWiki, translates them into a regional language using Google Gemini API with multi-worker parallel execution, sanitizes the wikitext into native MediaWiki tables with zero Cite errors, and publishes them live to SciWiki.

---

## Architecture Overview

```
                      ┌────────────────────────┐
                      │     Wikipedia API      │
                      └───────────┬────────────┘
                                  │
                                  ▼
 01_collect.py      Discovers substantive articles under a chosen topic.
                    Enforces dual exclusivity (skips articles already on
                    target regional Wikipedia and already on SciWiki).
                    ──> Output: data/articles.csv
                                  │
                                  ▼
 02_download.py     Downloads raw English wikitext revisions in batches.
                    ──> Output: data/raw/{article_id}.txt
                                  │
                                  ▼
 03_translate.py    Paragraph-aware chunking, multi-key parallel translation,
                    model quota fallback rotation, and title extraction.
                    ──> Output: data/translated/{article_id}.txt
                                data/translated/{article_id}_title.txt
                                  │
                                  ▼
 04_upload.py       Converts templates to native MediaWiki tables & repairs
 (via sanitize.py)  citations (0 Cite errors), then publishes to SciWiki.
                    ──> Live on https://ltrc.sciwiki.in/
```

Every stage is **fully resumable**: re-running any script automatically skips already-completed articles and processes only remaining work.

---

## Repository Structure

```
wikipedia-sciwiki-pipeline/
├── 01_collect.py        # Stage 1: Article crawler with dual exclusivity filters
├── 02_download.py       # Stage 2: Batch raw wikitext downloader
├── 03_translate.py      # Stage 3: Multi-worker parallel Gemini translator
├── 04_upload.py         # Stage 4: Live SciWiki uploader with CSRF auth
├── sanitize.py          # Core engine: Infobox-to-table converter & <ref> repair
├── config.py            # Central pipeline configuration (topic, IDs, language)
├── requirements.txt     # Python dependencies
├── .env.example         # Template for Gemini API credentials
├── .gitignore           # Ignores .env, venv, local cache, and data directories
└── README.md            # Comprehensive project documentation
```

---

## Quickstart Guide

### Step 1: Environment Setup

Clone the repository and install dependencies in a Python 3.10+ virtual environment:

```bash
# Create and activate virtual environment
python3 -m venv venv
source venv/bin/activate       # On Windows: venv\Scripts\activate

# Install required packages
pip install -r requirements.txt
```

### Step 2: Configure Secrets (`.env`)

Obtain a free Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey).

```bash
cp .env.example .env
```

Edit `.env` and set your key:
```env
GEMINI_API_KEY=your_gemini_api_key_here
```

> **High-Performance Multi-Worker Acceleration:**  
> You can pass multiple comma-separated keys in `.env` (e.g. `GEMINI_API_KEYS=key1,key2,key3`). `03_translate.py` will automatically launch one dedicated concurrent thread per key with automatic quota-exhaustion fallback.

### Step 3: Configure `config.py`

Open `config.py` and customize settings for your assigned topic and language:

| Setting | Description | Example |
| :--- | :--- | :--- |
| `TOPIC` | Root Wikipedia outline/page to explore | `"Outline of biology"` or `"Lists of astronomical objects"` |
| `TARGET_LANGUAGE` | Regional target language name | `"Hindi"`, `"Bengali"`, `"Tamil"`, `"Telugu"` |
| `TARGET_LANG_CODE` | Wikipedia language code (auto-detected) | `'hi'`, `'bn'`, `'ta'`, `'te'` |
| `START_ID` / `END_ID` | Assigned non-overlapping ID range | `20001` / `25000` |
| `MAX_ARTICLES` | Number of articles to collect/translate | `100` (up to your range limit) |
| `SCIWIKI_USERNAME` | Your SciWiki contributor account name | `"YourUsername"` |
| `ATTRIBUTION_TEMPLATE`| 3-line attribution footer added to pages | Translated into your target language |
| `EXCLUDE_EXISTING_REGIONAL_WIKI` | Skip articles already on target Wikipedia | `True` |
| `EXCLUDE_EXISTING_SCIWIKI` | Skip articles already uploaded to SciWiki | `True` |

---

## Running the Pipeline

### Stage 1: Collect Articles
```bash
python3 01_collect.py
```
- Performs a breadth-first search (BFS) starting from `TOPIC`.
- **Automatic Exclusivity Checks**:
  - Checks Wikipedia's Wikidata `langlinks` database for `TARGET_LANG_CODE` to skip articles that already exist on that regional Wikipedia.
  - Queries SciWiki's page index and external link references to skip articles already uploaded by any contributor.
- Filters out stubs (< 300 characters extract) and index/list pages.
- Writes metadata to `data/articles.csv`.

### Stage 2: Download Raw Wikitext
```bash
python3 02_download.py
```
- Downloads full revision wikitext for all collected articles in batches of 10.
- Handles rate-limiting and connection retries automatically.
- Saves raw wikitext to `data/raw/{article_id}.txt`.

### Stage 3: Translate with Gemini
```bash
python3 03_translate.py
```
- Splits long articles into paragraph-aware chunks ($\le 10,000$ characters) to prevent API truncation.
- First chunk extracts and translates the main article title; subsequent chunks preserve context and markup.
- Preserves all mathematical formulas, scientific acronyms, image filenames, and references.
- Auto-rotates across models (`gemini-3.1-flash-lite`, `gemini-3.5-flash-lite`, etc.) upon daily quota limits.
- Supports optional starting ID: `python3 03_translate.py 21000`.
- Saves translated articles to `data/translated/{article_id}.txt` and titles to `{article_id}_title.txt`.

### Stage 4: Sanitize & Upload to SciWiki
```bash
# Recommended: Run a dry run first to preview output without making live edits
python3 04_upload.py --dry-run 20001 20005

# Live upload across your assigned ID range:
python3 04_upload.py
```
- Requests your SciWiki password interactively via `getpass` (passwords are **never** stored on disk).
- Acquires login and CSRF edit tokens.
- Sanitizes wikitext via `sanitize.py` before uploading.
- Appends source attribution footer to each article.

#### Useful Upload CLI Flags:
```bash
# Upload a specific ID range:
python3 04_upload.py 20001 20100

# Dry-run check for a specific range:
python3 04_upload.py --dry-run 20001 20010

# Only upload missing articles (skips already live pages on SciWiki):
python3 04_upload.py --missing
```

---

## What the Sanitizer (`sanitize.py`) Does

SciWiki runs MediaWiki 1.43 with the Cite extension (`<ref>`/`<references />`) and InstantCommons enabled (`[[File:...]]` renders Wikimedia Commons images natively). However, none of Wikipedia's complex templates exist on SciWiki (e.g. `Template:Cite journal`, `Template:Taxobox`, `Template:Infobox`, `Template:Speciesbox`). Left unhandled, raw wikitext results in red links and broken citations.

Before publishing, `sanitize_for_sciwiki()` performs:
1. **Infobox & Taxobox Conversion**: Parses nested template braces and converts `{{Infobox ...}}`, `{{Taxobox}}`, `{{Speciesbox}}`, and `{{Chembox}}` into clean, native MediaWiki tables while preserving image parameters, captions, and data rows.
2. **Citation Formatting**: Converts Wikipedia citation templates (`{{cite journal}}`, `{{cite web}}`, `{{cite book}}`, etc.) into readable formatted text with URLs and DOIs preserved as clickable links.
3. **Reference Tag Repair**: Detects reference names altered by translation drift, recovers missing citation definitions from the raw English article, and ensures every reference group has a matching `<references />` tag.
4. **Zero Cite Errors**: Eliminates unclosed tags, duplicate definitions, and missing reference groups.
5. **Markup Preservation**: Keeps standard MediaWiki tables, section headings, bold/italic markup, internal wikilinks, and Wikimedia Commons images intact.

---

## Team Article ID Allocation

Each team member is assigned a non-overlapping 5,000-article block so uploads never collide:

| Member | Assigned Range | Range Size |
| :--- | :--- | :--- |
| Member 1 (Sourav) | `10001` – `15000` | 5,000 |
| Member 2 | `15001` – `20000` | 5,000 |
| Member 3 (Aditya) | `20001` – `25000` | 5,000 |
| Member 4 | `25001` – `30000` | 5,000 |
| Member 5 | `30001` – `35000` | 5,000 |

---

## Security & Best Practices

- **Never Commit Secrets:** Real API keys stay in `.env` (which is git-ignored). `.env.example` provides a clean placeholder template.
- **Passwords are Interactive:** SciWiki passwords are never stored in config files, environment variables, or disk; they are entered interactively at runtime.
- **Data Isolation:** All generated datasets (`data/articles.csv`, `data/raw/`, `data/translated/`) are excluded by `.gitignore` to keep the code repository lightweight and clean.
