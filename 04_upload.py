import sys
import os
import re
import requests
import getpass
import csv
import time
import socket
from pathlib import Path

import config
from sanitize import sanitize_for_sciwiki

# Prevent sockets from blocking indefinitely
socket.setdefaulttimeout(60.0)
REQUEST_TIMEOUT = (10, 60)

# ============================================================
# CONFIG
# ============================================================

API_URL = config.SCIWIKI_API_URL

USERNAME = config.SCIWIKI_USERNAME

# IMPORTANT:
# Keep True for the first run.
# Change to False only after checking the dry-run output.
DRY_RUN = False

ARTICLES_CSV = config.ARTICLES_CSV
TRANSLATED_DIR = config.TRANSLATED_DIR
RAW_DIR = config.RAW_DIR

MAX_ARTICLES = config.MAX_ARTICLES

# Parse CLI flags (--missing, --dry-run) and optional START END IDs
_cli_args = sys.argv[1:]
ONLY_MISSING = "--missing" in _cli_args
if "--dry-run" in _cli_args:
    DRY_RUN = True
_pos_args = [a for a in _cli_args if not a.startswith("--")]

DEFAULT_START = config.START_ID
DEFAULT_END = config.END_ID

if len(_pos_args) >= 2:
    START_ARTICLE_ID = int(_pos_args[0])
    END_ARTICLE_ID = int(_pos_args[1])
elif len(_pos_args) == 1:
    START_ARTICLE_ID = int(_pos_args[0])
    END_ARTICLE_ID = DEFAULT_END
else:
    START_ARTICLE_ID = int(os.environ.get("START_ARTICLE_ID", DEFAULT_START))
    END_ARTICLE_ID = int(os.environ.get("END_ARTICLE_ID", DEFAULT_END))

# TEST_MODE restricts processing to only the article IDs listed in
# TEST_ARTICLES, regardless of MAX_ARTICLES.
TEST_MODE = False
TEST_ARTICLES = [str(config.START_ID + i) for i in range(min(3, config.MAX_ARTICLES))]


# ============================================================
# SESSION
# ============================================================

session = requests.Session()

session.headers.update({
    "User-Agent": "WikipediaToSciWikiUploader/1.0"
})


# ============================================================
# LOGIN
# ============================================================

def get_login_token():

    response = session.get(
        API_URL,
        params={
            "action": "query",
            "meta": "tokens",
            "type": "login",
            "format": "json"
        },
        timeout=REQUEST_TIMEOUT
    )

    response.raise_for_status()

    data = response.json()

    return data["query"]["tokens"]["logintoken"]


def login(password):

    login_token = get_login_token()

    response = session.post(
        API_URL,
        data={
            "action": "clientlogin",
            "username": USERNAME,
            "password": password,
            "loginreturnurl": "https://ltrc.sciwiki.in/",
            "logintoken": login_token,
            "format": "json"
        },
        timeout=REQUEST_TIMEOUT
    )

    response.raise_for_status()

    data = response.json()

    if data.get("clientlogin", {}).get("status") != "PASS":

        print("\nLOGIN FAILED")
        print(data)

        return False

    print("\nLOGIN SUCCESSFUL")

    return True


# ============================================================
# CSRF TOKEN
# ============================================================

def get_csrf_token():

    response = session.get(
        API_URL,
        params={
            "action": "query",
            "meta": "tokens",
            "format": "json"
        },
        timeout=REQUEST_TIMEOUT
    )

    response.raise_for_status()

    data = response.json()

    return data["query"]["tokens"]["csrftoken"]


# ============================================================
# READ TRANSLATED TITLE
# ============================================================

def get_translated_title(article_id):

    title_file = (
        TRANSLATED_DIR /
        f"{article_id}_title.txt"
    )

    if not title_file.exists():

        print(
            f"ERROR: Translated title file not found:"
        )

        print(title_file)

        return None

    title = title_file.read_text(
        encoding="utf-8"
    ).strip()

    if not title:

        print(
            f"ERROR: Translated title file is empty:"
        )

        print(title_file)

        return None

    return title


# ============================================================
# BUILD SCIWIKI CONTENT
# ============================================================

def build_content(
    translated_text,
    english_title
):

    attribution = config.ATTRIBUTION_TEMPLATE.format(
        english_title=english_title,
        english_title_url=(
            "https://en.wikipedia.org/wiki/"
            + english_title.replace(" ", "_")
        )
    )

    return (
        translated_text.rstrip()
        + "\n\n"
        + attribution.strip()
    )


# ============================================================
# UPLOAD ONE ARTICLE
# ============================================================

def upload_article(
    csrf_token,
    page_title,
    content,
    english_title,
    max_retries=3
):
    current_token = csrf_token

    for attempt in range(1, max_retries + 1):
        try:
            response = session.post(
                API_URL,
                data={
                    "action": "edit",

                    # THIS IS THE ACTUAL SCIWIKI PAGE TITLE
                    "title": page_title,

                    # Regional language translated article
                    "text": content,

                    "summary": (
                        f"Imported {config.TARGET_LANGUAGE} translation of "
                        f"Wikipedia article '{english_title}'"
                    ),

                    "token": current_token,

                    "format": "json"
                },
                timeout=REQUEST_TIMEOUT
            )

            response.raise_for_status()

            data = response.json()

            if "error" in data:
                err = data.get("error", {})
                err_code = err.get("code")
                print(f"\nUPLOAD ERROR ({err_code}): {err.get('info')}")

                # Automatically refresh CSRF token if expired/invalid
                if err_code in ("badtoken", "notoken", "assertuserfailed"):
                    print("Refreshing CSRF token and retrying...")
                    time.sleep(2)
                    current_token = get_csrf_token()
                    continue

                return False, current_token

            edit_res = data.get("edit", {})
            if edit_res.get("result") == "Success":
                if "nochange" in edit_res:
                    print(
                        "ACTION        : ALREADY UPLOADED (no changes)"
                    )
                else:
                    print(
                        "ACTION        : UPLOADED"
                    )
                return True, current_token

            print("\nUNKNOWN RESPONSE:")
            print(data)
            return False, current_token

        except (requests.exceptions.RequestException, socket.timeout, TimeoutError) as e:
            print(
                f"\n[Warning] Network/Timeout error on attempt {attempt}/{max_retries} for '{page_title}': {e}"
            )
            if attempt < max_retries:
                sleep_time = attempt * 5
                print(f"Retrying in {sleep_time}s...")
                time.sleep(sleep_time)
            else:
                print(f"All {max_retries} attempts failed for '{page_title}'.")
                return False, current_token

        except Exception as e:
            print(f"\nUnexpected error during upload: {e}")
            return False, current_token

    return False, current_token


# ============================================================
# MAIN
# ============================================================

def main():

    errors = config.validate()

    if errors:

        print("CONFIG ERROR:")

        for e in errors:
            print(f"  - {e}")

        return

    print("=" * 70)
    print("SCIWIKI UPLOADER")
    print("=" * 70)

    print(f"\nTarget language : {config.TARGET_LANGUAGE}")
    print(f"SciWiki user    : {USERNAME}")
    print(f"DRY_RUN         = {DRY_RUN}")

    if DRY_RUN:

        print(
            "No articles will be uploaded."
        )

    else:

        print(
            "WARNING: Articles WILL be uploaded."
        )


    # ========================================================
    # READ CSV
    # ========================================================

    if not ARTICLES_CSV.exists():

        print(
            f"\nERROR: CSV not found:"
        )

        print(
            ARTICLES_CSV
        )

        return


    with open(
        ARTICLES_CSV,
        "r",
        encoding="utf-8",
        newline=""
    ) as f:

        rows = list(
            csv.DictReader(f)
        )


    # ========================================================
    # LIMIT TO TEST ARTICLES OR FIRST N
    # ========================================================

    if TEST_MODE:

        wanted = set(TEST_ARTICLES)

        rows = [
            row for row in rows
            if str(row["article_id"]) in wanted
        ]

        print(
            f"\nTEST_MODE enabled — restricting to: {TEST_ARTICLES}"
        )

    else:

        rows = [
            row for row in rows
            if START_ARTICLE_ID <= int(row["article_id"]) <= END_ARTICLE_ID
        ]

    if ONLY_MISSING:
        print("\nQuerying SciWiki API for already-uploaded articles...")
        params = {
            "action": "query",
            "list": "usercontribs",
            "ucuser": USERNAME,
            "uclimit": "max",
            "format": "json"
        }
        contribs = []
        while True:
            resp = session.get(API_URL, params=params, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            data = resp.json()
            contribs.extend(data.get("query", {}).get("usercontribs", []))
            if "continue" in data:
                params.update(data["continue"])
            else:
                break

        uploaded_en = set()
        comment_pat = re.compile(r'अंग्रेज़ी विकिपीडिया के [“"](.+?)[”"] लेख')
        for c in contribs:
            m = comment_pat.search(c.get("comment", ""))
            if m:
                uploaded_en.add(m.group(1).strip())
        uploaded_titles = {c["title"] for c in contribs}

        filtered = []
        seen_en = set(uploaded_en)
        seen_tr = set(uploaded_titles)
        for row in rows:
            aid = str(row["article_id"])
            en = str(row["english_title"]).strip()
            tf_title = TRANSLATED_DIR / f"{aid}_title.txt"
            tr_title = tf_title.read_text(encoding="utf-8").strip() if tf_title.exists() else ""
            if en in seen_en or (tr_title and tr_title in seen_tr):
                continue
            seen_en.add(en)
            if tr_title:
                seen_tr.add(tr_title)
            filtered.append(row)

        print(f"Skipping {len(rows) - len(filtered)} already-uploaded / duplicate articles.")
        rows = filtered

    print(
        f"\nArticles to process ({START_ARTICLE_ID} to {END_ARTICLE_ID}): {len(rows)}"
    )


    # ========================================================
    # LOGIN
    # ========================================================

    if not DRY_RUN:

        password = os.environ.get("SCIWIKI_PASSWORD")
        if not password:
            password = getpass.getpass(
                "SciWiki password: "
            )

        if not login(password):

            return

        csrf_token = get_csrf_token()

        print(
            "CSRF token obtained."
        )

    else:

        csrf_token = None


    # ========================================================
    # PROCESS ARTICLES
    # ========================================================

    successful = 0
    failed = 0

    for index, row in enumerate(
        rows,
        start=1
    ):

        article_id = str(
            row["article_id"]
        )

        english_title = str(
            row["english_title"]
        )


        print(
            "\n" + "=" * 70
        )

        print(
            f"[{index}/{len(rows)}] "
            f"{article_id} - {english_title}"
        )


        # ====================================================
        # CHECK TRANSLATED ARTICLE
        # ====================================================

        translated_file = (
            TRANSLATED_DIR /
            f"{article_id}.txt"
        )

        if not translated_file.exists():

            print(
                "ERROR: Translation file not found:"
            )

            print(
                translated_file
            )

            failed += 1

            continue


        # ====================================================
        # CHECK TRANSLATED TITLE
        # ====================================================

        page_title = get_translated_title(
            article_id
        )

        if page_title is None:

            failed += 1

            continue


        print(
            f"English title : {english_title}"
        )

        print(
            f"Translated title : {page_title}"
        )

        print(
            f"SCIWIKI PAGE  : {page_title}"
        )


        # ====================================================
        # READ TRANSLATED ARTICLE
        # ====================================================

        try:

            translated_text = (
                translated_file.read_text(
                    encoding="utf-8"
                )
            )

        except Exception as e:

            print(
                f"ERROR reading article: {e}"
            )

            failed += 1

            continue


        if not translated_text.strip():

            print(
                "ERROR: Translated article is empty."
            )

            failed += 1

            continue


        # ====================================================
        # SANITIZE + BUILD CONTENT
        # ====================================================

        raw_file = (
            RAW_DIR /
            f"{article_id}.txt"
        )

        raw_text = (
            raw_file.read_text(encoding="utf-8")
            if raw_file.exists()
            else None
        )

        clean_text = sanitize_for_sciwiki(
            translated_text,
            raw_text=raw_text
        )

        content = build_content(
            clean_text,
            english_title
        )


        # ====================================================
        # DRY RUN
        # ====================================================

        if DRY_RUN:

            print(
                "ACTION        : "
                "DRY RUN - NOT UPLOADED"
            )

            successful += 1

            continue


        # ====================================================
        # ACTUAL UPLOAD
        # ====================================================

        try:

            result, csrf_token = upload_article(
                csrf_token,
                page_title,
                content,
                english_title
            )

            if result:

                successful += 1

            else:

                print(
                    "ACTION        : FAILED"
                )

                failed += 1

        except Exception as e:

            print(
                f"UPLOAD EXCEPTION: {e}"
            )

            failed += 1


        # ====================================================
        # SMALL DELAY
        # ====================================================

        time.sleep(1)


    # ========================================================
    # SUMMARY
    # ========================================================

    print(
        "\n" + "=" * 70
    )

    print(
        "PROCESS FINISHED"
    )

    print(
        f"Successful : {successful}"
    )

    print(
        f"Failed     : {failed}"
    )

    print(
        "=" * 70
    )


# ============================================================
# RUN
# ============================================================

if __name__ == "__main__":

    main()