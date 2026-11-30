import csv
import os
import sys
import time
import json
import urllib.parse
import requests
from collections import deque

import config


# ============================================================
# CONFIG
# ============================================================

API_URL = "https://en.wikipedia.org/w/api.php"

ROOT_TITLE = config.TOPIC

START_ID = config.START_ID
TARGET_ARTICLES = config.MAX_ARTICLES

OUTPUT_DIR = str(config.DATA_DIR)
OUTPUT_FILE = str(config.ARTICLES_CSV)

WIKI_BASE = "https://en.wikipedia.org"

HEADERS = {
    "User-Agent": (
        "WikipediaToSciWikiCollector/1.0 "
        "(IIIT Hyderabad student project)"
    )
}


# ============================================================
# SESSION
# ============================================================

session = requests.Session()
session.headers.update(HEADERS)


# ============================================================
# API REQUEST WITH RETRY
# ============================================================

def api_request(params, base_url=API_URL):

    for attempt in range(5):

        try:

            response = session.get(
                base_url,
                params=params,
                timeout=30
            )

            # Wikipedia rate limit
            if response.status_code == 429:

                wait_time = 5 * (attempt + 1)

                print(
                    f"    Rate limited. "
                    f"Waiting {wait_time} seconds..."
                )

                time.sleep(wait_time)

                continue

            response.raise_for_status()

            return response.json()

        except requests.RequestException as e:

            print(
                f"    Request failed: {e}"
            )

            if attempt < 4:

                wait_time = 3 * (attempt + 1)

                print(
                    f"    Retrying in "
                    f"{wait_time} seconds..."
                )

                time.sleep(wait_time)

            else:

                print(
                    "    Giving up on this request."
                )

    return None


# ============================================================
# GET LINKS FROM A WIKIPEDIA PAGE
# ============================================================

def get_links(page_title):

    params = {
        "action": "parse",
        "page": page_title,
        "prop": "links",
        "format": "json",
        "formatversion": "2"
    }

    data = api_request(params)

    if data is None:
        return []

    if "error" in data:

        print(
            "    API error:",
            data["error"]
        )

        return []

    return data.get(
        "parse",
        {}
    ).get(
        "links",
        []
    )


# ============================================================
# GET ARTICLE TEXT
# ============================================================

def get_page_info(page_title):

    params = {
        "action": "query",
        "prop": "extracts",
        "exintro": "1",
        "explaintext": "1",
        "titles": page_title,
        "format": "json",
        "formatversion": "2"
    }

    data = api_request(params)

    if data is None:
        return None

    pages = data.get(
        "query",
        {}
    ).get(
        "pages",
        []
    )

    if not pages:
        return None

    return pages[0]


def get_pages_batch_info(page_titles):

    if not page_titles:
        return {}

    props = ["extracts"]
    if getattr(config, "EXCLUDE_EXISTING_REGIONAL_WIKI", False):
        props.append("langlinks")

    params = {
        "action": "query",
        "prop": "|".join(props),
        "exintro": "1",
        "explaintext": "1",
        "titles": "|".join(page_titles),
        "format": "json",
        "formatversion": "2"
    }

    if getattr(config, "EXCLUDE_EXISTING_REGIONAL_WIKI", False):
        params["lllang"] = getattr(config, "TARGET_LANG_CODE", "hi")

    data = api_request(params)

    if data is None:
        return {}

    pages = data.get(
        "query",
        {}
    ).get(
        "pages",
        []
    )

    return {p.get("title"): p for p in pages if p.get("title")}


# ============================================================
# LOAD EXISTING SCIWIKI ARTICLES (EXCLUSIVITY CHECK)
# ============================================================

def load_sciwiki_existing(api_url=None, cache_path=None):

    if not getattr(config, "EXCLUDE_EXISTING_SCIWIKI", False):
        return set()

    if api_url is None:
        api_url = getattr(config, "SCIWIKI_API_URL", "https://ltrc.sciwiki.in/api.php")

    if cache_path is None:
        cache_path = os.path.join(OUTPUT_DIR, ".sciwiki_cache.json")

    # Use existing cache if fresh (< 2 hours)
    if os.path.exists(cache_path) and (time.time() - os.path.getmtime(cache_path) < 7200):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                cached = set(json.load(f))
                print(f"Loaded {len(cached):,} existing SciWiki articles from local cache.")
                return cached
        except Exception:
            pass

    print("\nQuerying SciWiki API for existing articles to ensure zero duplicate uploads...")
    existing = set()

    # 1. Fetch exturlusage (links pointing to English Wikipedia articles)
    eucontinue = ""
    while True:
        params = {
            "action": "query",
            "list": "exturlusage",
            "euquery": "en.wikipedia.org/wiki/",
            "eulimit": "500",
            "format": "json"
        }
        if eucontinue:
            params["eucontinue"] = eucontinue

        data = api_request(params, base_url=api_url)
        if not data:
            break

        for item in data.get("query", {}).get("exturlusage", []):
            url = item.get("url", "")
            if "/wiki/" in url:
                raw_title = url.split("/wiki/")[-1]
                clean = urllib.parse.unquote(raw_title).replace("_", " ").strip().lower()
                if clean:
                    existing.add(clean)

        if "continue" in data and "eucontinue" in data["continue"]:
            eucontinue = data["continue"]["eucontinue"]
        else:
            break

    # 2. Fetch all direct page titles on SciWiki
    apcontinue = ""
    while True:
        params = {
            "action": "query",
            "list": "allpages",
            "aplimit": "500",
            "apnamespace": "0",
            "format": "json"
        }
        if apcontinue:
            params["apcontinue"] = apcontinue

        data = api_request(params, base_url=api_url)
        if not data:
            break

        for page in data.get("query", {}).get("allpages", []):
            title = page.get("title", "").strip().lower()
            if title:
                existing.add(title)

        if "continue" in data and "apcontinue" in data["continue"]:
            apcontinue = data["continue"]["apcontinue"]
        else:
            break

    # Save to cache
    try:
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(list(existing), f)
    except Exception:
        pass

    print(f"✓ Indexed {len(existing):,} existing articles from SciWiki.")
    return existing


# ============================================================
# CHECK IF PAGE IS A REAL ARTICLE
# ============================================================

def is_good_article(page_title):

    # Pages we definitely don't want
    ignored_pages = {
        "Main Page",
        ROOT_TITLE
    }

    if page_title in ignored_pages:
        return False

    page = get_page_info(page_title)

    if page is None:
        return False

    # Page does not exist
    if page.get("missing"):
        return False

    text = page.get(
        "extract",
        ""
    ).strip()

    # Require meaningful textual content
    if len(text) < 300:
        return False

    return True


# ============================================================
# CREATE WIKIPEDIA URL
# ============================================================

def make_wikipedia_url(title):

    return (
        WIKI_BASE
        + "/wiki/"
        + title.replace(" ", "_")
    )


# ============================================================
# SAVE CSV
# ============================================================

def save_articles(articles):

    os.makedirs(
        OUTPUT_DIR,
        exist_ok=True
    )

    with open(
        OUTPUT_FILE,
        "w",
        newline="",
        encoding="utf-8"
    ) as file:

        writer = csv.writer(file)

        writer.writerow([
            "article_id",
            "english_title",
            "wikipedia_url",
            "translation_status",
            "upload_status"
        ])

        for index, title in enumerate(articles):

            article_id = START_ID + index

            writer.writerow([
                article_id,
                title,
                make_wikipedia_url(title),
                "pending",
                "pending"
            ])


# ============================================================
# LOAD EXISTING ARTICLES
# ============================================================

def load_existing_articles():

    if not os.path.exists(OUTPUT_FILE):
        return []

    existing = []

    try:
        with open(OUTPUT_FILE, "r", newline="", encoding="utf-8") as file:
            reader = csv.DictReader(file)
            for row in reader:
                title = row.get("english_title")
                if title:
                    existing.append(title.strip())
    except Exception as e:
        print(f"Warning: Could not read existing articles: {e}")
        return []

    return existing


# ============================================================
# COLLECT ARTICLES
# ============================================================

def collect_articles():

    print("=" * 60)
    print("WIKIPEDIA SCIENTIFIC ARTICLE COLLECTOR")
    print("=" * 60)

    existing_articles = load_existing_articles()

    if len(existing_articles) >= TARGET_ARTICLES:
        print(
            f"Already collected {len(existing_articles)} articles "
            f"(target: {TARGET_ARTICLES}). Nothing to collect."
        )
        return existing_articles[:TARGET_ARTICLES]

    queue = deque()

    queue.append(ROOT_TITLE)

    visited_pages = set()

    selected_articles = list(existing_articles)
    selected_set = set(existing_articles)

    if existing_articles:
        print(
            f"Loaded {len(existing_articles)} previously collected articles."
        )
        print(
            f"Collecting {TARGET_ARTICLES - len(existing_articles)} additional articles "
            f"to reach {TARGET_ARTICLES} total..."
        )

    # Pages that are clearly list/index pages.
    # We can explore them but don't count them
    # as final articles.
    list_words = (
        "list of ",
        "lists of ",
        "outline of "
    )

    # Load existing SciWiki articles if exclusivity filter is enabled
    sciwiki_existing = load_sciwiki_existing()
    skipped_sciwiki = 0
    skipped_regional_wiki = 0
    skipped_short = 0

    try:
        while queue and len(selected_articles) < TARGET_ARTICLES:

            current_page = queue.popleft()

            if current_page in visited_pages:
                continue

            visited_pages.add(current_page)

            print()
            print("-" * 60)
            print(
                f"Exploring: {current_page}"
            )

            links = get_links(current_page)

            print(
                f"Found {len(links)} links"
            )

            candidate_titles = []

            for link in links:

                title = link.get("title")

                if not title:
                    continue

                # Only main namespace pages
                if link.get("ns", 0) != 0:
                    continue

                if title in visited_pages:
                    continue

                if title in selected_set:
                    continue

                # ------------------------------------------------
                # Do not count obvious list/index pages.
                # But explore them because they may contain
                # individual scientific articles.
                # ------------------------------------------------

                lower_title = title.lower()

                if lower_title.startswith(list_words):

                    queue.append(title)

                    continue

                if title in {"Main Page", ROOT_TITLE} or "|" in title:
                    continue

                candidate_titles.append(title)

            print(
                f"Checking {len(candidate_titles)} candidate articles in batches..."
            )

            # Evaluate candidate articles in batches of 50
            batch_size = 50
            for i in range(0, len(candidate_titles), batch_size):
                chunk = candidate_titles[i:i + batch_size]
                page_map = get_pages_batch_info(chunk)

                for title in chunk:
                    page = page_map.get(title)
                    if not page or page.get("missing"):
                        continue

                    clean_title = title.strip()
                    lower_title = clean_title.lower()

                    # 1. Exclusivity check against SciWiki
                    if getattr(config, "EXCLUDE_EXISTING_SCIWIKI", False):
                        if lower_title in sciwiki_existing:
                            skipped_sciwiki += 1
                            continue

                    # 2. Exclusivity check against Target Language Wikipedia
                    if getattr(config, "EXCLUDE_EXISTING_REGIONAL_WIKI", False):
                        if page.get("langlinks"):
                            skipped_regional_wiki += 1
                            continue

                    # 3. Text length check (skip stubs)
                    text = page.get("extract", "").strip()
                    if len(text) < 300:
                        skipped_short += 1
                        continue

                    selected_articles.append(clean_title)
                    selected_set.add(clean_title)

                    print(
                        f"  ✓ ARTICLE "
                        f"{len(selected_articles)}/"
                        f"{TARGET_ARTICLES}: "
                        f"{clean_title}"
                    )

                    # Periodically save to CSV so progress is never lost
                    if len(selected_articles) % 10 == 0:
                        save_articles(selected_articles)

                    if len(selected_articles) >= TARGET_ARTICLES:
                        break

                if len(selected_articles) >= TARGET_ARTICLES:
                    break

                # Polite delay between batches
                time.sleep(0.5)

    except KeyboardInterrupt:
        print("\nCollection stopped by user. Saving articles found so far...")
    finally:
        save_articles(selected_articles)

    if skipped_regional_wiki > 0 or skipped_sciwiki > 0 or skipped_short > 0:
        print(
            f"\n[Exclusivity Summary] Filtered out during search:\n"
            f"  - {skipped_regional_wiki} already on {config.TARGET_LANGUAGE} Wikipedia\n"
            f"  - {skipped_sciwiki} already on SciWiki\n"
            f"  - {skipped_short} stubs (< 300 chars)"
        )

    return selected_articles


# ============================================================
# MAIN
# ============================================================

def main():

    errors = config.validate()

    if errors:

        print("CONFIG ERROR:")

        for e in errors:
            print(f"  - {e}")

        sys.exit(1)

    print(f"Topic          : {ROOT_TITLE}")
    print(f"ID range       : {START_ID}-{config.END_ID}")
    print(f"Articles wanted: {TARGET_ARTICLES}")
    print(f"Language       : {config.TARGET_LANGUAGE} (code: '{getattr(config, 'TARGET_LANG_CODE', 'hi')}')")
    print(f"Exclusivity    : Regional Wiki filter = {getattr(config, 'EXCLUDE_EXISTING_REGIONAL_WIKI', False)} | SciWiki filter = {getattr(config, 'EXCLUDE_EXISTING_SCIWIKI', False)}")
    print()

    articles = collect_articles()

    print()
    print("=" * 60)

    print(
        f"TOTAL ARTICLES COLLECTED: "
        f"{len(articles)}"
    )

    if len(articles) < TARGET_ARTICLES:

        print()
        print(
            f"WARNING: Fewer than {TARGET_ARTICLES} articles "
            "were found."
        )

    save_articles(articles)

    print()
    print(
        f"✓ CSV saved to:"
    )

    print(
        f"  {OUTPUT_FILE}"
    )

    print()
    print("Collected articles:")

    for index, title in enumerate(articles):

        article_id = START_ID + index

        print(
            f"{article_id} | {title}"
        )

    print()
    print("=" * 60)
    print("COLLECTION FINISHED")
    print("=" * 60)


# ============================================================
# RUN
# ============================================================

if __name__ == "__main__":
    main()