"""
config.py

Central configuration for the Wikipedia -> regional-language SciWiki
translation pipeline. Edit the values below before running the pipeline:

    01_collect.py -> 02_download.py -> 03_translate.py -> 04_upload.py

Secrets (Gemini API key, SciWiki password) are NOT set in this file.
The Gemini key is read from a ".env" file (see .env.example) or an
environment variable; the SciWiki password is always typed interactively
by 04_upload.py and never stored anywhere.
"""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


# ============================================================
# 1. TOPIC
# ============================================================
# The Wikipedia page to start exploring from. Pick a subtopic from
# Wikipedia's "List of lists of lists", e.g.:
#   "Lists of astronomical objects", "Lists of computer scientists",
#   "Lists of rivers", "Lists of mountains"
TOPIC = "Outline of biology"


# ============================================================
# 2. TARGET LANGUAGE & EXCLUSIVITY
# ============================================================
# Human-readable language name, used directly in the Gemini translation
# prompt, e.g. "Bengali", "Hindi", "Tamil", "Telugu", "Marathi", "Kannada".
TARGET_LANGUAGE = "Hindi"

# ISO code mapping for Wikipedia langlinks check
LANGUAGE_CODES = {
    "hindi": "hi",
    "bengali": "bn",
    "tamil": "ta",
    "telugu": "te",
    "marathi": "mr",
    "kannada": "kn",
    "malayalam": "ml",
    "gujarati": "gu",
    "punjabi": "pa",
    "odia": "or",
    "urdu": "ur",
    "assamese": "as",
    "sanskrit": "sa",
    "nepali": "ne",
    "spanish": "es",
    "french": "fr",
    "german": "de",
    "japanese": "ja",
    "chinese": "zh",
    "russian": "ru",
    "arabic": "ar",
    "portuguese": "pt",
    "italian": "it",
}

# Wikipedia regional language code (e.g. 'hi' for Hindi, 'bn' for Bengali)
TARGET_LANG_CODE = LANGUAGE_CODES.get(TARGET_LANGUAGE.lower(), TARGET_LANGUAGE.lower()[:2])

# When True, 01_collect.py automatically skips any English article that
# already has an existing page on the TARGET_LANGUAGE Wikipedia.
EXCLUDE_EXISTING_REGIONAL_WIKI = True

# When True, 01_collect.py automatically skips any article that has
# already been uploaded to SciWiki by any contributor.
EXCLUDE_EXISTING_SCIWIKI = True


# ============================================================
# 3. ARTICLE ID RANGE
# ============================================================
# Each team member is assigned a non-overlapping range so uploads never
# collide with each other. See README.md for the full team assignment
# table before changing these.
START_ID = 20001
END_ID = 25000  # inclusive

# How many articles to actually fetch/translate/upload in this run.
# Must be <= (END_ID - START_ID + 1).
MAX_ARTICLES = 5000


# ============================================================
# 4. SCIWIKI
# ============================================================
SCIWIKI_API_URL = "https://ltrc.sciwiki.in/api.php"
SCIWIKI_USERNAME = "Aditya N Dwivedi"


# ============================================================
# 5. ATTRIBUTION TEMPLATE
# ============================================================
# Appended to the bottom of every uploaded page. Translate these three
# lines into TARGET_LANGUAGE once when you set this file up, then leave it
# alone -- {english_title} and {english_title_url} are filled in per
# article automatically.
ATTRIBUTION_TEMPLATE = """----
''स्रोत:'' अंग्रेज़ी विकिपीडिया के “{english_title}” लेख का अनुवाद।
''मूल लेख:'' {english_title_url}
''यह अनुवाद स्वचालित रूप से तैयार किया गया है।''"""


# ============================================================
# 6. GEMINI MODEL
# ============================================================
GEMINI_MODEL_NAME = "gemini-3.1-flash-lite"
# Fallback models if primary model exhausts daily quota:
GEMINI_FALLBACK_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.5-flash",
    "gemini-3.8-flash",
]

# Starting article ID for translation (defaults to START_ID)
TRANSLATE_START_ID = START_ID


# ============================================================
# PATHS (no need to change)
# ============================================================
DATA_DIR = BASE_DIR / "data"
ARTICLES_CSV = DATA_DIR / "articles.csv"
RAW_DIR = DATA_DIR / "raw"
TRANSLATED_DIR = DATA_DIR / "translated"


# ============================================================
# SECRETS -- loaded from .env, never hardcoded here
# ============================================================

def _load_dotenv(path):
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(BASE_DIR / ".env")

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")

# Supports comma-separated keys in GEMINI_API_KEYS or GEMINI_API_KEY
_raw_keys = os.environ.get("GEMINI_API_KEYS", "") or GEMINI_API_KEY
GEMINI_API_KEYS = [k.strip() for k in _raw_keys.split(",") if k.strip()]


# ============================================================
# VALIDATION
# ============================================================

def validate():
    errors = []
    if END_ID < START_ID:
        errors.append("END_ID must be >= START_ID.")
    range_size = END_ID - START_ID + 1
    if MAX_ARTICLES > range_size:
        errors.append(
            f"MAX_ARTICLES ({MAX_ARTICLES}) exceeds your assigned ID range "
            f"size ({range_size}). Lower MAX_ARTICLES or check your "
            f"START_ID/END_ID against the team table in README.md."
        )
    if not TOPIC.strip():
        errors.append("TOPIC is empty.")
    if not TARGET_LANGUAGE.strip():
        errors.append("TARGET_LANGUAGE is empty.")
    return errors
