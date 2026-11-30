import sys
import time
import json
import socket
from pathlib import Path

# Prevent sockets from hanging indefinitely on network hiccups
socket.setdefaulttimeout(60.0)

# Force IPv4 to prevent connection hangs/SSL timeouts on flaky IPv6 routes
_old_getaddrinfo = socket.getaddrinfo
def _getaddrinfo_v4(host, port, family=0, type=0, proto=0, flags=0):
    return _old_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)
socket.getaddrinfo = _getaddrinfo_v4

import httpx
import pandas as pd
from google import genai
from google.genai import types

import config


# ============================================================
# CONFIG
# ============================================================

if not getattr(config, "GEMINI_API_KEYS", None) and not config.GEMINI_API_KEY:
    print("ERROR: GEMINI_API_KEY is not set.")
    print("Create a .env file (see .env.example) with your own key, or")
    print("export GEMINI_API_KEY=... before running this script.")
    sys.exit(1)

TARGET_LANGUAGE = config.TARGET_LANGUAGE
MODEL_NAME = getattr(config, "GEMINI_MODEL_NAME", "gemini-3.1-flash-lite")
FALLBACK_MODELS = getattr(config, "GEMINI_FALLBACK_MODELS", ["gemini-flash-latest"])

ALL_MODELS = [MODEL_NAME] + [m for m in FALLBACK_MODELS if m != MODEL_NAME]
API_KEYS = getattr(config, "GEMINI_API_KEYS", []) or [config.GEMINI_API_KEY]

MAX_CHARS = 10000
MAX_RETRIES = 10
DELAY_BETWEEN_CHUNKS = 1

BASE_DIR = Path(__file__).resolve().parent

CSV_FILE = config.ARTICLES_CSV
RAW_DIR = config.RAW_DIR
TRANSLATED_DIR = config.TRANSLATED_DIR

TRANSLATED_DIR.mkdir(parents=True, exist_ok=True)


class GeminiClientManager:
    def __init__(self, api_keys, models, worker_id=1):
        self.api_keys = api_keys
        self.models = models
        self.worker_id = worker_id
        self.key_idx = 0
        self.model_idx = 0
        self.exhausted_models = set()
        self.is_exhausted = False
        self._init_client()

    def _init_client(self):
        self.client = genai.Client(
            api_key=self.api_keys[self.key_idx],
            http_options=types.HttpOptions(timeout=60000)
        )
        if hasattr(self.client, "_api_client") and hasattr(self.client._api_client, "_httpx_client"):
            self.client._api_client._httpx_client.timeout = httpx.Timeout(60.0, connect=15.0)

    @property
    def current_model(self):
        return self.models[self.model_idx]

    def rotate(self, reason="Daily quota limit reached", is_daily_quota=True):
        prefix = f"[Worker {self.worker_id}] "
        if is_daily_quota:
            self.exhausted_models.add((self.key_idx, self.model_idx))

        # Find next non-exhausted model on current key
        for offset in range(1, len(self.models)):
            cand_idx = (self.model_idx + offset) % len(self.models)
            if (self.key_idx, cand_idx) not in self.exhausted_models:
                self.model_idx = cand_idx
                print(f"\n{prefix}[MODEL ROTATION] {reason}. Switched model to: {self.current_model}", flush=True)
                return True

        # If all models exhausted for this key, try next key
        if self.key_idx + 1 < len(self.api_keys):
            self.key_idx += 1
            self.model_idx = 0
            self._init_client()
            masked = self.api_keys[self.key_idx][:6] + "..." + self.api_keys[self.key_idx][-4:]
            print(f"\n{prefix}[KEY ROTATION] {reason}. Switched to next API key ({masked}) with model: {self.current_model}", flush=True)
            return True
        if is_daily_quota:
            self.is_exhausted = True
        return False


gemini_mgr = GeminiClientManager(API_KEYS, ALL_MODELS, worker_id=1)


# ============================================================
# TRANSLATION PROMPTS
# ============================================================

SYSTEM_PROMPT = f"""
You are a professional {TARGET_LANGUAGE} scientific translator.

Translate ONLY the provided Wikipedia article text into natural,
professional {TARGET_LANGUAGE}.

Rules:

1. Do NOT summarize.
2. Do NOT shorten the content.
3. Do NOT add new information.
4. Preserve all names, numbers, dates, equations and scientific facts.
5. Preserve scientific terminology accurately.
6. Keep important scientific acronyms such as NASA, HST, ESA, etc.
7. Preserve headings and paragraph structure as much as possible.
8. Preserve Wikipedia markup, templates, references, links and formatting.
9. Do not write an introduction or conclusion.
10. Output ONLY the {TARGET_LANGUAGE} translation.
11. Do not mention that the text is a chunk.
12. Do not repeat content from previous chunks.
13. NEVER alter or translate <ref name="..."> or <ref group="..."> attribute strings, and always keep matching </ref> tags.
14. Keep [[File:...]] / [[Image:...]] filenames intact; translate only the caption text.
"""


# ============================================================
# FIRST CHUNK PROMPT
# ============================================================

FIRST_CHUNK_PROMPT = f"""
You are translating a Wikipedia scientific article into {TARGET_LANGUAGE}.

In addition to translating the article, identify the MAIN ARTICLE TITLE.

The title must be the actual title of the article, NOT:
- a section heading
- a subsection heading
- a caption
- a person's name appearing inside the article
- a random bold phrase
- an infobox field that is not the article title
- an HTML comment (text between <!-- and -->)

Return the result EXACTLY in this format:

TITLE:
<{TARGET_LANGUAGE} article title>

ARTICLE:
<{TARGET_LANGUAGE} translated article>

Rules for the title:

1. Translate the English article title naturally into {TARGET_LANGUAGE}.
2. Preserve proper names, scientific names, abbreviations and catalogue names where appropriate.
3. For astronomical catalogue/object names, preserve the scientific identifier.
4. Do not include explanations in the title.
5. Do not put quotation marks around the title.
6. NEVER mix {TARGET_LANGUAGE} and English scripts inside a single word; translate descriptive concepts completely into {TARGET_LANGUAGE}.

Rules for the article:

- Translate the complete provided text.
- Do NOT summarize.
- Do NOT shorten.
- Do NOT add information.
- Preserve numbers, names, dates, equations and scientific facts.
- Preserve Wikipedia markup, templates, references, links and formatting (including exact <ref name="..."> attributes and [[File:...]] filenames).
- Output only the requested TITLE and ARTICLE sections.
"""


# ============================================================
# SPLIT ARTICLE INTO PARAGRAPH-AWARE CHUNKS
# ============================================================

def split_into_chunks(text, max_chars=MAX_CHARS):

    paragraphs = text.split("\n\n")

    chunks = []
    current = ""

    for paragraph in paragraphs:

        # ----------------------------------------------------
        # Very large paragraph
        # ----------------------------------------------------

        if len(paragraph) > max_chars:

            if current:
                chunks.append(current)
                current = ""

            start = 0

            while start < len(paragraph):

                end = start + max_chars

                chunks.append(
                    paragraph[start:end]
                )

                start = end

            continue

        # ----------------------------------------------------
        # Add paragraph to current chunk
        # ----------------------------------------------------

        if len(current) + len(paragraph) + 2 <= max_chars:

            if current:
                current += "\n\n" + paragraph

            else:
                current = paragraph

        else:

            if current:
                chunks.append(current)

            current = paragraph

    if current:
        chunks.append(current)

    return chunks


# ============================================================
# STREAMLINE RAW ARTICLE (KEEP ESSENTIAL CITATIONS & IMAGES, DROP BLOAT)
# ============================================================

def streamline_raw_article(text, max_refs_per_para=1):
    """
    Streamlines raw English wikitext to make translation significantly faster:
    1. Removes 'See also' ('इन्हें भी देखें'), 'Further reading' ('आगे पढ़ें'), and 'External links' sections.
    2. Keeps lead, infoboxes, images, and all scientific sections/subsections intact.
    3. Keeps == References ==\n{{reflist}} and categories.
    4. Trims oversized manual bibliography dumps (=== Sources ===, etc.).
    5. Limits citation density to at most `max_refs_per_para` primary citations per paragraph,
       preventing stacked duplicate citations while preserving essential citations.
    6. Strips bloated non-essential citation parameters (archive URLs, access dates, quotes, bibcodes).
    """
    import re

    # 1. Strip unwanted sections completely: "See also", "Further reading", "External links"
    unwanted_sections = [
        r'See\s+also',
        r'इन्हें\s+भी\s+देखें',
        r'Further\s+reading',
        r'आगे\s+पढ़ें',
        r'अतिरिक्त\s+पठन',
        r'External\s+links?',
        r'बाहरी\s+कड़ियाँ',
        r'बाहरी\s+लिंक'
    ]
    for sec in unwanted_sections:
        pattern = r'==+\s*' + sec + r'\s*==+.*?(?=(?:==+|\Z))'
        text = re.sub(pattern, '', text, flags=re.IGNORECASE | re.DOTALL)

    # 2. Clean end-matter bibliography/sources after == References ==
    #    IMPORTANT: Preserve any list-defined <ref name="...">...</ref> definitions inside {{reflist|refs=...}}
    #    so they are not lost during translation!
    ref_match = re.search(r'==\s*References\s*==', text, flags=re.I)
    if ref_match:
        before_ref = text[:ref_match.start()]
        ref_rest = text[ref_match.start():]
        sources_match = re.search(
            r'(===+\s*(Sources|IPCC|Books|Bibliography|Literature)\s*===+|==\s*(External links|Further reading|See also)\s*==)',
            ref_rest,
            flags=re.I
        )
        if sources_match:
            ref_rest = ref_rest[:sources_match.start()]
        cats = re.findall(r'(\[\[Category:[^\]]+\]\]|\{\{[A-Za-z0-9_ -]+\|state=[^}]+\}\})', text[ref_match.start():])
        cat_str = '\n'.join(cats)
        # Preserve <ref ...>...</ref> definitions if {{reflist|refs=...}} was used
        list_defined_refs = re.findall(r'<ref\s+name\s*=[^>]+>.*?</ref>', ref_rest, flags=re.I | re.DOTALL)
        if list_defined_refs:
            refs_block = "\n".join(list_defined_refs)
            text = before_ref.rstrip() + f'\n\n== References ==\n{{{{reflist|refs=\n{refs_block}\n}}}}\n\n' + cat_str
        else:
            text = before_ref.rstrip() + '\n\n== References ==\n{{reflist}}\n\n' + cat_str

    # 3. Limit stacked duplicate citations safely:
    #    NEVER drop a <ref name="X">...</ref> definition if "X" is referenced elsewhere in the article!
    single_ref = r'(?:<ref(?:\s+[^>/]*)?>.*?</ref>|<ref(?:\s+[^>/]*)?/>)'
    reused_names = set(re.findall(r'<ref\s+name\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'/>]+))[^>]*/\s*>', text, flags=re.I))
    reused_names = {next((g for g in tup if g), "").strip() for tup in reused_names}

    paragraphs = text.split('\n\n')
    cleaned_paras = []

    for p in paragraphs:
        refs = list(re.finditer(single_ref, p, flags=re.DOTALL))
        if len(refs) > max_refs_per_para:
            kept = 0
            to_remove = []
            for r in refs:
                tag = r.group(0)
                m_def = re.match(r'<ref\s+name\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'/>]+))[^>]*(?<!/)>', tag, flags=re.I)
                r_name = next((g for g in m_def.groups() if g), "").strip() if m_def else ""
                if r_name and r_name in reused_names:
                    # Must keep definitions that are referenced elsewhere!
                    kept += 1
                    continue
                if kept < max_refs_per_para:
                    kept += 1
                else:
                    to_remove.append(r)
            for r in reversed(to_remove):
                p = p[:r.start()] + p[r.end():]
        cleaned_paras.append(p)

    text = '\n\n'.join(cleaned_paras)

    # 4. Strip bloated non-essential params from cite templates safely (only simple non-braced values)
    bloat_params = ['archive-url', 'archive-date', 'url-status', 'access-date', 'doi-access', 'bibcode', 's2cid', 'postscript']
    for p in bloat_params:
        text = re.sub(r'\|\s*' + p + r'\s*=[^|{}\[\]]+(?=[|}])', '', text, flags=re.I)

    return text.strip()


# ============================================================
# CLEAN TITLE
# ============================================================

def clean_title(title):

    if not title:
        return ""

    title = title.strip()

    # Remove accidental markdown/wikilink formatting
    title = title.replace("'''", "")
    title = title.replace("''", "")

    # [[English|Translated]]
    if "[[" in title and "]]" in title:

        import re

        match = re.search(
            r"\[\[[^|\]]+\|([^\]]+)\]\]",
            title
        )

        if match:
            title = match.group(1)

    # [[Translated]]
    title = title.replace("[[", "")
    title = title.replace("]]", "")

    # Remove accidental quotation marks
    title = title.strip("\"'“”‘’ ")

    return title.strip()


# ============================================================
# PARSE FIRST CHUNK RESPONSE
# ============================================================

def parse_first_chunk_response(response_text):

    if not response_text:
        return None, None

    text = response_text.strip()

    # --------------------------------------------------------
    # Find TITLE:
    # --------------------------------------------------------

    title_marker = "TITLE:"

    article_marker = "ARTICLE:"

    title_pos = text.find(title_marker)
    article_pos = text.find(article_marker)

    if title_pos == -1 or article_pos == -1:
        print("Could not find TITLE/ARTICLE sections.")
        return None, None

    title = text[
        title_pos + len(title_marker):
        article_pos
    ].strip()

    article = text[
        article_pos + len(article_marker):
    ].strip()

    title = clean_title(title)

    if not title:
        print("Empty title received.")
        return None, None

    if not article:
        print("Empty translated article received.")
        return None, None

    return title, article


# ============================================================
# ROBUST GEMINI GENERATION (WITH QUOTA ROTATION & FAILSAFE)
# ============================================================

def generate_content_robust(prompt, mgr=None, max_retries=MAX_RETRIES, worker_id=1):
    if mgr is None:
        mgr = gemini_mgr
    prefix = f"[Worker {worker_id}] "

    for attempt in range(1, max_retries + 1):
        try:
            response = mgr.client.models.generate_content(
                model=mgr.current_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.2,
                    automatic_function_calling=types.AutomaticFunctionCallingConfig(
                        disable=True
                    ),
                    safety_settings=[
                        types.SafetySetting(category="HARM_CATEGORY_SEXUALLY_EXPLICIT", threshold="BLOCK_NONE"),
                        types.SafetySetting(category="HARM_CATEGORY_HATE_SPEECH", threshold="BLOCK_NONE"),
                        types.SafetySetting(category="HARM_CATEGORY_HARASSMENT", threshold="BLOCK_NONE"),
                        types.SafetySetting(category="HARM_CATEGORY_DANGEROUS_CONTENT", threshold="BLOCK_NONE"),
                    ]
                )
            )

            result = response.text
            if result and result.strip():
                return result.strip()

            print(f"{prefix}Attempt {attempt}/{max_retries}: Empty response received.", flush=True)

        except Exception as e:
            err_str = str(e)
            print(f"{prefix}Attempt {attempt}/{max_retries} failed on {mgr.current_model}: {err_str[:140]}", flush=True)

            # Check if this is a DAILY quota exhaustion (500 RPD)
            is_daily_quota = (
                "GenerateRequestsPerDay" in err_str
                or "generate_content_free_tier_requests" in err_str
                or ("RESOURCE_EXHAUSTED" in err_str and ("retryDelay" in err_str or "Please retry in" in err_str))
            )

            if is_daily_quota:
                rotated = mgr.rotate(reason="Daily quota (500 RPD) reached", is_daily_quota=True)
                if rotated:
                    time.sleep(2)
                    continue
                else:
                    print(f"\n{prefix}EXHAUSTED DAILY QUOTA on assigned key.", flush=True)
                    return None

            # If 503 UNAVAILABLE, 504 deadline, or server disconnect occurs on attempt >= 2, try rotating model
            if attempt >= 2 and ("503" in err_str or "UNAVAILABLE" in err_str or "Server disconnected" in err_str or "504" in err_str):
                rotated = mgr.rotate(reason="Temporary 503/504 spike", is_daily_quota=False)
                if rotated:
                    time.sleep(2)
                    continue

            # Normal temporary rate limit (RPM) or server unavailable (503)
            if attempt < max_retries:
                if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                    wait_time = max(15, attempt * 5)
                elif "503" in err_str or "UNAVAILABLE" in err_str or "504" in err_str:
                    wait_time = max(6, attempt * 3)
                else:
                    wait_time = attempt * 3

                print(f"{prefix}Retrying in {wait_time}s...", flush=True)
                time.sleep(wait_time)

    return None


# ============================================================
# TRANSLATE FIRST CHUNK
# ============================================================

def translate_first_chunk(
    text,
    chunk_number,
    total_chunks,
    english_title,
    mgr=None,
    worker_id=1
):

    prompt = FIRST_CHUNK_PROMPT + f"""

The original English article title is:

{english_title}

This is chunk {chunk_number} of {total_chunks}.

Do not mention the chunk number in your output.

ARTICLE TEXT:
{text}
"""

    result = generate_content_robust(prompt, mgr=mgr, worker_id=worker_id)
    if result:
        title, article = parse_first_chunk_response(result)
        if title and article:
            return title, article
        print(f"[Worker {worker_id}] Could not parse Gemini response into title and article.", flush=True)

    return None, None


# ============================================================
# TRANSLATE NORMAL CHUNK
# ============================================================

def translate_chunk(
    text,
    chunk_number,
    total_chunks,
    mgr=None,
    worker_id=1
):

    prompt = SYSTEM_PROMPT + f"""

Translate the following article text.

This is chunk {chunk_number} of {total_chunks}.

Do not mention the chunk number in your output.

ARTICLE TEXT:
{text}
"""

    return generate_content_robust(prompt, mgr=mgr, worker_id=worker_id)


# ============================================================
# SAVE TITLE
# ============================================================

def save_translated_title(
    article_id,
    translated_title
):

    title_file = (
        TRANSLATED_DIR /
        f"{article_id}_title.txt"
    )

    title_file.write_text(
        translated_title,
        encoding="utf-8"
    )

    print(
        f"Title saved: {translated_title}"
    )


# ============================================================
# TRANSLATE ONE ARTICLE
# ============================================================

def translate_article(
    article_id,
    english_title,
    mgr=None,
    worker_id=1
):
    if mgr is None:
        mgr = gemini_mgr
    prefix = f"[Worker {worker_id}] "

    raw_file = RAW_DIR / f"{article_id}.txt"
    article_dir = (
        TRANSLATED_DIR /
        f"{article_id}_chunks"
    )
    article_dir.mkdir(
        parents=True,
        exist_ok=True
    )
    final_file = (
        TRANSLATED_DIR /
        f"{article_id}.txt"
    )
    title_file = (
        TRANSLATED_DIR /
        f"{article_id}_title.txt"
    )

    # --------------------------------------------------------
    # Already completely translated
    # --------------------------------------------------------
    if final_file.exists() and title_file.exists():
        print(
            f"{prefix}[{article_id}] Already translated. Skipping...",
            flush=True
        )
        return True

    # --------------------------------------------------------
    # Check raw article
    # --------------------------------------------------------
    if not raw_file.exists():
        print(
            f"{prefix}[{article_id}] RAW FILE NOT FOUND",
            flush=True
        )
        return False

    text = raw_file.read_text(
        encoding="utf-8"
    )
    if not text.strip():
        print(
            f"{prefix}[{article_id}] Empty article",
            flush=True
        )
        return False

    orig_len = len(text)
    text = streamline_raw_article(text)

    # --------------------------------------------------------
    # Split article
    # --------------------------------------------------------
    chunks = split_into_chunks(text)
    total_chunks = len(chunks)

    existing_chunks = list(article_dir.glob("*.txt")) if article_dir.exists() else []
    resume_note = f", resuming {len(existing_chunks)} existing chunks" if existing_chunks else ""
    print(
        f"\n{prefix}==> Article {article_id} | {english_title} | {len(text):,} chars ({total_chunks} chunks{resume_note})",
        flush=True
    )

    translated_chunks = []
    translated_title = None

    # --------------------------------------------------------
    # Translate chunks
    # --------------------------------------------------------
    for i, chunk in enumerate(
        chunks,
        start=1
    ):
        chunk_file = (
            article_dir /
            f"{i:04d}.txt"
        )

        # ====================================================
        # FIRST CHUNK
        # ====================================================
        if i == 1:
            if chunk_file.exists():
                translated = chunk_file.read_text(
                    encoding="utf-8"
                )
                if title_file.exists():
                    translated_title = (
                        title_file.read_text(
                            encoding="utf-8"
                        ).strip()
                    )
                else:
                    chunk_file.unlink()

                if translated_title and translated:
                    translated_chunks.append(translated)
                    continue

            print(
                f"{prefix}[{article_id}] [{i}/{total_chunks}] Translating + extracting title ({len(chunk):,} chars)...",
                flush=True
            )
            translated_title, translated = translate_first_chunk(
                chunk,
                i,
                total_chunks,
                english_title,
                mgr=mgr,
                worker_id=worker_id
            )

            if translated_title is None or translated is None:
                print(
                    f"{prefix}[{article_id}] FAILED: chunk {i}",
                    flush=True
                )
                return False

            chunk_file.write_text(
                translated,
                encoding="utf-8"
            )
            save_translated_title(
                article_id,
                translated_title
            )
            translated_chunks.append(translated)
            time.sleep(DELAY_BETWEEN_CHUNKS)
            continue

        # ====================================================
        # NORMAL CHUNKS
        # ====================================================
        if chunk_file.exists():
            translated = chunk_file.read_text(
                encoding="utf-8"
            )
            translated_chunks.append(translated)
            continue

        print(
            f"{prefix}[{article_id}] [{i}/{total_chunks}] Translating ({len(chunk):,} chars)...",
            flush=True
        )
        translated = translate_chunk(
            chunk,
            i,
            total_chunks,
            mgr=mgr,
            worker_id=worker_id
        )

        if translated is None:
            print(
                f"{prefix}[{article_id}] FAILED: chunk {i}",
                flush=True
            )
            return False

        chunk_file.write_text(
            translated,
            encoding="utf-8"
        )
        translated_chunks.append(translated)
        time.sleep(DELAY_BETWEEN_CHUNKS)

    # --------------------------------------------------------
    # Make sure title exists
    # --------------------------------------------------------
    if not translated_title:
        if title_file.exists():
            translated_title = (
                title_file.read_text(
                    encoding="utf-8"
                ).strip()
            )
        else:
            print(
                f"{prefix}[{article_id}] ERROR: Title was not generated.",
                flush=True
            )
            return False

    # --------------------------------------------------------
    # Combine chunks
    # --------------------------------------------------------
    final_text = "\n\n".join(
        translated_chunks
    )

    final_file.write_text(
        final_text,
        encoding="utf-8"
    )

    print(
        f"\n{prefix}✓ COMPLETED: {article_id} | {english_title} -> {translated_title}",
        flush=True
    )
    return True


# ============================================================
# MAIN
# ============================================================

def main():

    print("=" * 70)
    print(f"{TARGET_LANGUAGE.upper()} WIKIPEDIA TRANSLATION (PARALLEL MULTI-WORKER)")
    print("=" * 70)
    print(f"Primary Model  : {MODEL_NAME}")
    print(f"Fallback Models: {ALL_MODELS[1:]}")

    df = pd.read_csv(
        CSV_FILE
    )
    print(
        f"Total articles found: {len(df)}"
    )

    start_id = getattr(config, "TRANSLATE_START_ID", None)
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        start_id = int(sys.argv[1])
    if start_id:
        print(f"Starting translation from article ID >= {start_id}")

    # --------------------------------------------------------
    # Identify pending articles
    # --------------------------------------------------------
    pending_articles = []
    for index, row in df.iterrows():
        article_id = int(row["article_id"])
        if start_id and article_id < start_id:
            continue
        final_file = TRANSLATED_DIR / f"{article_id}.txt"
        title_file = TRANSLATED_DIR / f"{article_id}_title.txt"
        if final_file.exists() and title_file.exists():
            continue
        pending_articles.append((index + 1, article_id, str(row["english_title"])))

    num_keys = len(API_KEYS)
    num_workers = max(1, num_keys)
    print(f"\nConfigured API Keys : {num_keys}")
    print(f"Concurrent Workers  : {num_workers}")
    print(f"Pending Articles    : {len(pending_articles)}")

    if not pending_articles:
        print("\nAll articles are already completely translated!")
        return

    import queue
    import threading
    from concurrent.futures import ThreadPoolExecutor

    task_queue = queue.Queue()
    for item in pending_articles:
        task_queue.put(item)

    success_count = [0]
    failed_count = [0]
    count_lock = threading.Lock()

    def worker_loop(worker_id, key):
        mgr = GeminiClientManager([key], ALL_MODELS, worker_id=worker_id)
        masked = key[:6] + "..." + key[-4:]
        print(f"[Worker {worker_id}] Ready with key {masked} on {mgr.current_model}", flush=True)

        while True:
            if mgr.is_exhausted:
                print(f"[Worker {worker_id}] API key is exhausted. Stopping worker {worker_id}.", flush=True)
                break

            try:
                item = task_queue.get_nowait()
            except queue.Empty:
                break

            idx, article_id, english_title = item
            try:
                res = translate_article(article_id, english_title, mgr=mgr, worker_id=worker_id)
                if mgr.is_exhausted:
                    # Key exhausted while processing; put this item back so other workers can translate it!
                    task_queue.put(item)
                    print(f"[Worker {worker_id}] Key quota exhausted on Article {article_id}. Requeued for other workers.", flush=True)
                    break

                with count_lock:
                    if res:
                        success_count[0] += 1
                    else:
                        failed_count[0] += 1
                    completed = success_count[0] + failed_count[0]
                    print(
                        f"--- [Overall Progress: {completed}/{len(pending_articles)} ({success_count[0]} succeeded, {failed_count[0]} failed)] ---",
                        flush=True
                    )
            except Exception as e:
                print(f"[Worker {worker_id}] Unexpected error on {article_id}: {e}", flush=True)
                with count_lock:
                    failed_count[0] += 1
            finally:
                if not mgr.is_exhausted:
                    task_queue.task_done()

    print(f"\nLaunching {num_workers} parallel workers...\n" + "-" * 70)
    with ThreadPoolExecutor(max_workers=num_workers) as executor:
        futures = [
            executor.submit(worker_loop, i + 1, API_KEYS[i])
            for i in range(num_workers)
        ]
        for f in futures:
            try:
                f.result()
            except KeyboardInterrupt:
                print("\nStopped by user.")
                break

    print("\n" + "=" * 70)
    print("TRANSLATION BATCH FINISHED")
    print("=" * 70)
    print(f"Successful : {success_count[0]}")
    print(f"Failed     : {failed_count[0]}")
    print(f"Output     : {TRANSLATED_DIR}")
    print("=" * 70)


# ============================================================
# RUN
# ============================================================

if __name__ == "__main__":
    main()