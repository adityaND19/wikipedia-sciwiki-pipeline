"""
sanitize.py

Converts English-Wikipedia-flavoured wikitext (translated into Hindi/regional language,
templates/markup left untouched by the translator) into markup that renders cleanly
on LTRC SciWiki (MediaWiki 1.43) with ZERO Cite errors and full Infobox/Image support.

Why this exists:
SciWiki (MediaWiki 1.43) has the Cite extension (<ref>/<references /> work natively)
and InstantCommons enabled ([[File:...]] renders Wikimedia Commons images natively),
but NONE of Wikipedia's citation/infobox templates exist there (Template:Cite journal,
Template:Reflist, Template:Infobox, Template:Chembox, Template:Taxobox, Template:Speciesbox,
Module:Citation/CS1 all return "missing"). When MediaWiki hits an unresolved {{template}},
it drops parameters and displays a red link.

This module resolves every {{template}} bottom-up using a brace-depth parser, converts
Infoboxes/Chembox/Taxobox/Speciesbox/Starbox/Planetbox into native MediaWiki tables
(preserving images and captions), formats citations into readable text with links/DOIs,
and runs a comprehensive <ref>/<references /> repair pass to guarantee zero Cite errors.
"""

import re


# ============================================================
# Brace / bracket aware parsing helpers
# ============================================================

def _find_template_end(text, start):
    """start points at the opening '{{'. Returns index right after the matching '}}'."""
    depth = 0
    i = start
    n = len(text)
    while i < n:
        if text[i:i + 2] == "{{":
            depth += 1
            i += 2
            continue
        if text[i:i + 2] == "}}":
            depth -= 1
            i += 2
            if depth == 0:
                return i
            continue
        i += 1
    return n


def _find_link_end(text, start):
    """start points at the opening '[['. Returns index right after the matching ']]'."""
    depth = 0
    i = start
    n = len(text)
    while i < n:
        if text[i:i + 2] == "[[":
            depth += 1
            i += 2
            continue
        if text[i:i + 2] == "]]":
            depth -= 1
            i += 2
            if depth == 0:
                return i
            continue
        i += 1
    return n


def _split_top_level(s, sep="|"):
    """Split on `sep` but skip over anything nested inside {{..}} or [[..]]."""
    parts = []
    current = []
    depth_brace = 0
    depth_bracket = 0
    i = 0
    n = len(s)
    while i < n:
        two = s[i:i + 2]
        if two == "{{":
            depth_brace += 1
            current.append(two)
            i += 2
            continue
        if two == "}}":
            depth_brace = max(0, depth_brace - 1)
            current.append(two)
            i += 2
            continue
        if two == "[[":
            depth_bracket += 1
            current.append(two)
            i += 2
            continue
        if two == "]]":
            depth_bracket = max(0, depth_bracket - 1)
            current.append(two)
            i += 2
            continue
        ch = s[i]
        if ch == sep and depth_brace == 0 and depth_bracket == 0:
            parts.append("".join(current))
            current = []
            i += 1
            continue
        current.append(ch)
        i += 1
    parts.append("".join(current))
    return parts


_NAMED_RE = re.compile(r"^\s*([A-Za-z0-9_ -]{1,50})\s*=(?!=)(.*)$", re.DOTALL)


def _is_named(param):
    m = _NAMED_RE.match(param)
    if not m:
        return False
    key = m.group(1).strip()
    # Treat pure numbers like "1=foo" as named only if short key, else require letter
    return bool(re.match(r"^[A-Za-z][A-Za-z0-9_ -]*$", key))


def _split_named(param):
    if not _is_named(param):
        return None, param.strip()
    m = _NAMED_RE.match(param)
    return m.group(1).strip().lower(), m.group(2).strip()


def _positional_only(params):
    return [p.strip() for p in params if not _is_named(p)]


def _named_dict(params):
    out = {}
    for p in params:
        k, v = _split_named(p)
        if k is not None and v:
            out[k] = v
    return out


_NUMERIC_RE = re.compile(r"^[+\-−]?[\d०-९০-৯][\d०-९০-৯,.]*$")


def _looks_numeric(tok):
    return bool(_NUMERIC_RE.match(tok.strip()))


# ============================================================
# Template category tables
# ============================================================

MAGIC_WORDS = {
    "defaultsort", "displaytitle", "pagename", "basepagename", "namespace",
    "fullpagename", "currentyear", "currentmonth", "currentday", "currentday2",
    "currenttime", "sitename", "server", "revisionid", "lc", "uc", "ucfirst",
    "lcfirst", "padleft", "padright", "formatnum", "plural", "ns",
}

DROP_ALWAYS = {
    "short description", "use dmy dates", "use mdy dates", "use british english", "use american english",
    "use australian english", "use indian english", "use canadian english", "use oxford spelling",
    "featured article", "good article", "authority control", "portal bar",
    "portal", "commons category", "commonscat", "commons", "pd-notice",
    "div col", "div col end", "colend", "col-begin", "col-break", "col-end", "columns-list", "collist",
    "clear", "clr", "catalogs", "sfnref", "multiple image", "image frame", "legend", "redirect",
    "redirect2", "redirect-distinguish", "distinguish", "for", "otheruses",
    "otheruses4", "other uses", "about", "self-published inline",
    "citation needed", "cn", "when", "who", "clarify", "better source needed",
    "page needed", "failed verification", "verify source", "dead link", "cbignore",
    "image", "gallery", "stack", "stack begin", "stack end", "refbegin", "refend",
    "cascite", "ebicite", "chemspidercite", "keggcite", "pubchem", "drugbank",
    "starbox end", "planetbox end", "pp-semi-indef", "pp-vandalism", "pp-move-indef", "pp",
    "cs1 config", "cite-needed", "toc limit", "notoc", "forcetoc",
}

HATNOTE_LABELS = {
    "main": "मुख्य लेख",
    "further": "अधिक देखें",
    "see also": "यह भी देखें",
    "main article": "मुख्य लेख",
}

CITATION_NAMES = {
    "cite journal", "cite web", "cite book", "cite news", "citation",
    "cite magazine", "cite encyclopedia", "cite conference", "cite av media",
    "cite press release", "cite arxiv", "cite arxiv2", "cite simbad",
    "cite thesis", "cite report", "cite interview", "cite court",
    "cite speech", "cite podcast", "cite techreport", "cite document",
    "cite iucn", "cite gnis", "cite nps", "cite doi", "cite pmid", "cite pmc",
    "cite s2cid", "cite map", "cite episode", "cite mailing list", "cite sign",
    "cite video", "cite comic", "cite newsgroup",
    "vcite journal", "vcite web", "vcite book", "vcite2 journal",
}

INFOBOX_EXACT_OR_PREFIXES = (
    "infobox", "chembox", "taxobox", "speciesbox", "automatic taxobox",
    "subspeciesbox", "infraspeciesbox", "virusbox", "drugbox", "proteinbox",
    "starbox", "planetbox", "galaxybox", "mineralbox", "mycomorphbox",
)


def _passthrough_inline_fmt(open_tag, close_tag):
    def fn(params):
        pos = _positional_only(params)
        return f"{open_tag}{pos[0]}{close_tag}" if pos else ""
    return fn


def _format_convert(params):
    pos = _positional_only(params)
    if not pos:
        return ""
    tokens = []
    i = 0
    while i < len(pos) and (_looks_numeric(pos[i]) or pos[i].lower() in ("x", "×", "to", "-")):
        tokens.append(pos[i])
        i += 1
    if i < len(pos):
        tokens.append(pos[i])
    return " ".join(tokens) if tokens else pos[-1]


def _format_val(params):
    pos = _positional_only(params)
    named = _named_dict(params)
    if len(pos) >= 2 and pos[1]:
        main = f"{pos[0]} ± {pos[1]}"
    elif pos:
        main = pos[0]
    else:
        main = ""
    if named.get("e"):
        main += f"×10^{named['e']}"
    unit = named.get("u") or named.get("ul")
    if unit:
        main += f" {unit}"
    return main.strip()


def _format_chem(params):
    """Formats {{chem|H|2|O}} or {{chem|SO|4|2-}} into H<sub>2</sub>O / SO<sub>4</sub><sup>2-</sup>."""
    pos = _positional_only(params)
    if not pos:
        return ""
    out = []
    for i, tok in enumerate(pos):
        t = tok.strip()
        if not t:
            continue
        if i % 2 == 1:
            if t.endswith(("+", "-")):
                out.append(f"<sup>{t}</sup>")
            else:
                out.append(f"<sub>{t}</sub>")
        else:
            out.append(t)
    return "".join(out)


def _format_list(sep=" • "):
    def fn(params):
        pos = [p for p in _positional_only(params) if p]
        return sep.join(pos)
    return fn


def _format_ra(params):
    pos = _positional_only(params)
    labels = ["h", "m", "s"]
    out = []
    for i, p in enumerate(pos[:3]):
        out.append(p + labels[i])
    return " ".join(out)


def _format_dec(params):
    pos = _positional_only(params)
    labels = ["°", "′", "″"]
    out = []
    for i, p in enumerate(pos[:3]):
        out.append(p + labels[i])
    return " ".join(out)


def _format_ipa(params):
    pos = _positional_only(params)
    tokens = ["" if p.strip() == "-" else p for p in pos]
    joined = "".join(tokens)
    return f"IPA: /{joined}/" if joined else ""


def _format_r(params):
    pos = _positional_only(params)
    out = []
    for p in pos:
        p = p.strip()
        if not p or re.fullmatch(r"[A-Za-z]", p):
            continue
        out.append(f'<ref name="{p}" />')
    return "".join(out)


def _clean_ref_name(name):
    if name is None:
        return None
    return name.strip().strip('"').strip("'").strip() or None


def _format_ref_template(default_group=None):
    """Shared renderer for {{efn}} and {{refn}}."""
    def fn(params):
        named = _named_dict(params)
        pos = _positional_only(params)
        name = _clean_ref_name(named.get("name"))
        group = _clean_ref_name(named.get("group")) or default_group
        content = pos[0] if pos else ""
        attrs = ""
        if group:
            attrs += f' group="{group}"'
        if name:
            attrs += f' name="{name}"'
        if content:
            return f"<ref{attrs}>{content}</ref>"
        if name:
            return f"<ref{attrs} />"
        return ""
    return fn


def _format_reflist(default_group=None):
    def fn(params):
        named = _named_dict(params)
        group = _clean_ref_name(named.get("group")) or default_group
        group_attr = f' group="{group}"' if group else ""
        tag = f"<references{group_attr} />"
        refs_val = named.get("refs") or named.get("notes")
        if refs_val and group:
            # Propagate list group onto inner <ref ...> tags that lack explicit group=
            def add_grp(m):
                attrs = m.group(1)
                if re.search(r'\bgroup\s*=', attrs, re.I):
                    return m.group(0)
                return f'<ref group="{group}"{attrs}>'
            refs_val = re.sub(r'<ref\b([^>]*)>', add_grp, refs_val, flags=re.I)
        return f"{refs_val}\n{tag}" if refs_val else tag
    return fn


_YEAR_RE = re.compile(r"^[\d०-९০-৯]{4}[a-z]?$")


def _format_harv(params):
    pos = _positional_only(params)
    named = _named_dict(params)
    authors = list(pos)
    year = None
    if authors and _YEAR_RE.match(authors[-1]):
        year = authors.pop()
    pieces = []
    if authors:
        pieces.append(", ".join(authors))
    if year:
        pieces.append(year)
    if named.get("p"):
        pieces.append(f"p. {named['p']}")
    if named.get("pp"):
        pieces.append(f"pp. {named['pp']}")
    if named.get("loc"):
        pieces.append(named["loc"])
    return f"({', '.join(pieces)})" if pieces else ""


def _format_hatnote(label):
    def fn(params):
        pos = _positional_only(params)
        if not pos:
            return ""
        return f"''{label}: {', '.join(pos)}''"
    return fn


def _format_webarchive(params):
    named = _named_dict(params)
    url = named.get("url")
    if not url:
        return ""
    return f"[{url} संगृहीत संस्करण]"


def _prettify_infobox_name(name_raw):
    low = name_raw.strip().lower()
    if low == "chembox":
        return "रासायनिक गुणधर्म (Chembox)"
    if low in ("taxobox", "speciesbox", "automatic taxobox"):
        return "वैज्ञानिक वर्गीकरण"
    if low == "drugbox":
        return "औषधीय विवरण (Drugbox)"
    rest = name_raw.split(None, 1)
    label = rest[1] if len(rest) > 1 else ""
    return label.strip().title() if label else "सूचना पट्ट"


_IMAGE_EXT_RE = re.compile(r"^(?:file:|image:)?([^|\[\]\n]+\.(?:jpe?g|png|svg|gif|webp|tiff?))$", re.I)

_INFOBOX_IMAGE_KEYS = {
    "image", "image_name", "image1", "image2", "image_skyline",
    "imagefile", "imagefile1", "imagefile2", "imagefilel1", "imagefiler1",
    "imagefilel2", "imagefiler2", "photo", "map", "image_map", "logo"
}

_INFOBOX_CAPTION_KEYS = {
    "caption", "image_caption", "caption1", "caption2",
    "imagecaption", "imagename", "imagenamel1", "imagenamer1",
    "map_caption", "photo_caption"
}

_SKIP_INFOBOX_EXACT = {
    "alt", "alt1", "alt2", "image_alt", "image_size", "image_width",
    "imagesize", "imagesize1", "imagesize2", "imagesizel1", "imagesizer1",
    "imageclass", "imageclass1", "imageclassl1", "imageclassr1",
    "width", "upright", "border", "thumbtime", "box_width",
    "verifiedfields", "watchedfields", "verifiedrevid", "footnotes",
    "casno_ref", "chebi_ref", "chembl_ref", "pubchem_ref", "chemspiderid_ref",
    "drugbank_ref", "kegg_ref", "unii_ref", "inchikey_ref", "stdinchikey_ref",
    "stdinchi_ref", "smiles_ref", "ec_number_ref", "rtecs_ref",
}


def _render_infobox_image(val):
    val_s = val.strip()
    if not val_s:
        return None
    if "[[" in val_s and ("File:" in val_s or "Image:" in val_s or "file:" in val_s or "image:" in val_s):
        return val_s
    m = _IMAGE_EXT_RE.match(val_s)
    if m:
        fname = m.group(1).strip()
        return f"[[File:{fname}|center|240px]]"
    return None


def _format_infobox(name_raw, params):
    named_order = []
    for p in params:
        k, v = _split_named(p)
        if k and v:
            named_order.append((k, v))

    header = None
    image_rows = []
    rows = []

    for k, v in named_order:
        if k in ("name", "title", "box_name"):
            if header is None:
                header = v
            continue
        if k in _SKIP_INFOBOX_EXACT or k.endswith("_ref") or k.endswith("_alt") or k.endswith("_size") or k.endswith("_upright") or k.startswith("image_size"):
            continue
        if k in _INFOBOX_IMAGE_KEYS:
            img_wiki = _render_infobox_image(v)
            if img_wiki:
                image_rows.append(("img", img_wiki))
            continue
        if k in _INFOBOX_CAPTION_KEYS:
            image_rows.append(("cap", v))
            continue
        rows.append((k, v))

    if not rows and not image_rows and not header:
        return ""
    if header is None:
        header = _prettify_infobox_name(name_raw)

    low = name_raw.strip().lower()
    is_subbox = low.startswith("chembox ") or any(
        k in ("subbox", "child", "embed") and v.strip().lower() in ("yes", "1")
        for k, v in named_order
    )

    if is_subbox:
        table_open = '{| class="wikitable" style="width: 100%; margin: 0;"'
        header_row = f'! colspan="2" style="text-align:center;" | {header}'
    else:
        table_open = '{| class="wikitable" style="float: right; margin: 0 0 1em 1.5em; clear: right; width: 300px; max-width: 320px; font-size: 90%;"'
        header_row = f'! colspan="2" style="text-align:center; font-size: 110%;" | {header}'

    out = [table_open, header_row]
    for kind, content in image_rows:
        out.append("|-")
        if kind == "img":
            out.append(f'| colspan="2" style="text-align:center;" | {content}')
        else:
            out.append(f'| colspan="2" style="text-align:center;" | <small>{content}</small>')

    for k, v in rows:
        out.append("|-")
        # If nested value contains a wikitable, ensure it doesn't float right inside an inner cell
        if v.lstrip().startswith("{|"):
            v_nested = v.replace(
                'style="float: right; margin: 0 0 1em 1.5em; clear: right; width: 300px; max-width: 320px; font-size: 90%;"',
                'style="width: 100%; margin: 0;"'
            )
            out.append(f"| '''{k}''' ||\n{v_nested}")
        else:
            out.append(f"| '''{k}''' || {v}")
    out.append("|}")
    return "\n".join(out)


def _format_citation(params):
    named = _named_dict(params)

    def get(*keys):
        for k in keys:
            if named.get(k):
                return named[k]
        return None

    title = get("title", "chapter", "article")
    url = get("url", "archive-url", "chapter-url", "article-url")
    journal = get("journal", "work", "website", "newspaper", "magazine", "encyclopedia", "book-title")
    publisher = get("publisher")
    date = get("date", "year")
    volume = get("volume")
    issue = get("issue", "number")
    pages = get("pages", "page")
    isbn = get("isbn")
    doi = get("doi")
    pmid = get("pmid")
    pmc = get("pmc")
    arxiv = get("arxiv")
    bibcode = get("bibcode")

    authors = []
    if named.get("author"):
        authors.append(named["author"])
    elif named.get("authors"):
        authors.append(named["authors"])
    elif named.get("vauthors"):
        authors.append(named["vauthors"])
    elif named.get("editor"):
        authors.append(named["editor"] + " (ed.)")
    else:
        for i in range(1, 10):
            suffix = "" if i == 1 else str(i)
            last = named.get(f"last{suffix}")
            first = named.get(f"first{suffix}")
            if not last and not first:
                break
            authors.append(", ".join(x for x in (last, first) if x))

    title_part = f'"{title}"' if title else ""
    if url and title:
        title_part = f"[{url} {title}]"
    elif url and not title:
        title_part = url

    pieces = []
    if authors:
        pieces.append("; ".join(authors))
    if date:
        pieces.append(f"({date})")
    if title_part:
        pieces.append(title_part)
    if journal:
        pieces.append(f"''{journal}''")
    vip = [x for x in (volume, f"({issue})" if issue else None, pages) if x]
    if vip:
        pieces.append(" ".join(vip))
    if publisher and not journal:
        pieces.append(publisher)
    if isbn:
        pieces.append(f"ISBN {isbn}")
    if doi:
        pieces.append(f"doi:[https://doi.org/{doi} {doi}]")
    if pmid:
        pieces.append(f"PMID [https://pubmed.ncbi.nlm.nih.gov/{pmid} {pmid}]")
    if pmc:
        pmc_clean = pmc.lstrip("PMC")
        pieces.append(f"PMC [https://pmc.ncbi.nlm.nih.gov/articles/PMC{pmc_clean} {pmc}]")
    if arxiv:
        pieces.append(f"arXiv:[https://arxiv.org/abs/{arxiv} {arxiv}]")
    if bibcode:
        pieces.append(f"Bibcode: {bibcode}")

    return ". ".join(pieces) + ("." if pieces else "")


_DISPATCH = None


def _build_dispatch():
    d = {}
    for name in DROP_ALWAYS:
        d[name] = lambda params: ""
    for name in CITATION_NAMES:
        d[name] = _format_citation
    d["reflist"] = _format_reflist(None)
    for name in ("notelist", "notelist-ua", "notelist-lr", "notelist-ur"):
        d[name] = _format_reflist("note")
    for name in ("efn", "efn-ua", "efn-lr", "efn-ur"):
        d[name] = _format_ref_template("note")
    d["refn"] = _format_ref_template(None)
    for name in ("sfn", "sfnm", "harvnb", "harv", "sfnp", "harvtxt", "harvs"):
        d[name] = _format_harv
    d["r"] = _format_r
    d["rp"] = lambda params: f"<sup>:{(_positional_only(params) or [''])[0]}</sup>" if _positional_only(params) else ""
    for name in ("nobr", "nowrap", "nobreak", "wrap"):
        d[name] = lambda params: (_positional_only(params) or [""])[0]
    d["small"] = _passthrough_inline_fmt("<small>", "</small>")
    d["sup"] = _passthrough_inline_fmt("<sup>", "</sup>")
    d["sub"] = _passthrough_inline_fmt("<sub>", "</sub>")
    d["chem"] = _format_chem
    d["chem2"] = lambda params: (_positional_only(params) or [""])[0]
    for name in ("unbulleted list", "ubl", "plainlist", "flatlist", "hlist"):
        d[name] = _format_list(" • ")
    d["bulleted list"] = _format_list(", ")
    for name in ("convert", "cvt"):
        d[name] = _format_convert
    d["val"] = _format_val
    d["ra"] = _format_ra
    d["dec"] = _format_dec
    d["ipac-en"] = _format_ipa
    d["lang"] = lambda params: (_positional_only(params) or [""])[-1]
    d["langx"] = lambda params: (_positional_only(params) or [""])[-1]
    d["ill"] = lambda params: (_positional_only(params) or [""])[0]
    d["abbr"] = lambda params: (_positional_only(params) or [""])[0]
    d["tooltip"] = lambda params: (_positional_only(params) or [""])[0]
    d["sfrac"] = lambda params: "/".join(_positional_only(params))
    d["nbsp"] = lambda params: "&nbsp;"
    for name in ("snd", "spaced en dash", "spaced ndash", "ndash"):
        d[name] = lambda params: " – "
    for name in ("mdash", "em dash"):
        d[name] = lambda params: "—"
    d["url"] = lambda params: f"[{_positional_only(params)[0]}]" if _positional_only(params) else ""
    d["doi"] = lambda params: f"doi:[https://doi.org/{_positional_only(params)[0]} {_positional_only(params)[0]}]" if _positional_only(params) else ""
    d["pmid"] = lambda params: f"PMID [https://pubmed.ncbi.nlm.nih.gov/{_positional_only(params)[0]} {_positional_only(params)[0]}]" if _positional_only(params) else ""
    d["pmc"] = lambda params: f"PMC {_positional_only(params)[0]}" if _positional_only(params) else ""
    d["isbn"] = lambda params: f"ISBN {_positional_only(params)[0]}" if _positional_only(params) else ""
    d["issn"] = lambda params: f"ISSN {_positional_only(params)[0]}" if _positional_only(params) else ""
    d["arxiv"] = lambda params: f"arXiv:[https://arxiv.org/abs/{_positional_only(params)[0]} {_positional_only(params)[0]}]" if _positional_only(params) else ""
    d["webarchive"] = _format_webarchive
    for name, label in HATNOTE_LABELS.items():
        d[name] = _format_hatnote(label)
    return d


def _normalize_name(name_raw):
    return re.sub(r"[_\s]+", " ", name_raw.strip()).lower()


def _generic_fallback(params):
    pos = [p for p in _positional_only(params) if p]
    if pos:
        return pos[-1]
    named = _named_dict(params)
    if named:
        return next(iter(named.values()))
    return ""


def _render_template(raw_inner):
    global _DISPATCH
    if _DISPATCH is None:
        _DISPATCH = _build_dispatch()

    parts = _split_top_level(raw_inner, "|")
    name_raw = parts[0].strip()
    params_raw = parts[1:]

    resolved_params = [_resolve_templates(p) for p in params_raw]

    first_segment = name_raw.split(":", 1)[0].strip().lower()
    if first_segment == "#tag" and name_raw.lower().startswith("#tag:ref"):
        return _format_ref_template(None)(resolved_params)

    if name_raw.startswith("#") or first_segment in MAGIC_WORDS:
        if ":" in parts[0]:
            p_head, p_tail = parts[0].split(":", 1)
            head_resolved = p_head + ":" + _resolve_templates(p_tail)
        else:
            head_resolved = parts[0]
        if resolved_params:
            return "{{" + head_resolved + "|" + "|".join(resolved_params) + "}}"
        return "{{" + head_resolved + "}}"

    if name_raw == "!":
        return "|"
    if name_raw == "=":
        return "="
    if name_raw == "'":
        return "'"

    name = _normalize_name(name_raw)

    if name in DROP_ALWAYS:
        return ""

    if name.startswith(INFOBOX_EXACT_OR_PREFIXES):
        return _format_infobox(name_raw, resolved_params)

    if name.startswith("lang-"):
        pos = _positional_only(resolved_params)
        return pos[0] if pos else ""

    handler = _DISPATCH.get(name)
    if handler is not None:
        return handler(resolved_params)

    return _generic_fallback(resolved_params)


def _resolve_templates(text):
    out = []
    i = 0
    n = len(text)
    while i < n:
        if text[i:i + 2] == "{{":
            end = _find_template_end(text, i)
            raw_inner = text[i + 2:end - 2]
            out.append(_render_template(raw_inner))
            i = end
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


# ============================================================
# Images: optional strip helper (InstantCommons is enabled by default)
# ============================================================

_FILE_PREFIX_RE = re.compile(r"^\[\[\s*(file|image)\s*:", re.IGNORECASE)
_REF_TAG_RE = re.compile(r"<ref\b[^>]*(?<!/)>.*?</ref>|<ref\b[^>]*/\s*>", re.IGNORECASE | re.DOTALL)


def _strip_images(text):
    out = []
    i = 0
    n = len(text)
    while i < n:
        if text[i:i + 2] == "[[":
            end = _find_link_end(text, i)
            chunk = text[i:end]
            if _FILE_PREFIX_RE.match(chunk):
                rescued_refs = _REF_TAG_RE.findall(chunk)
                if rescued_refs:
                    out.append("".join(rescued_refs))
                i = end
                continue
            out.append(chunk)
            i = end
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


# ============================================================
# Comprehensive <ref> and <references /> repair pass (ZERO Cite errors)
# ============================================================

_INDIC_DIGIT_BLOCKS = [
    "০১২৩৪৫৬৭৮৯",  # Bengali
    "०१२३४५६७८९",  # Devanagari (Hindi, Marathi, Nepali)
    "੦੧੨੩੪੫੬੭੮੯",  # Gurmukhi (Punjabi)
    "૦૧૨૩૪૫૬૭૮૯",  # Gujarati
    "୦୧୨୩୪୫୬୭୮୯",  # Oriya
    "౦౧౨౩౪౫౬౭౮౯",  # Telugu
    "೦೧೨೩೪೫೬೭೮೯",  # Kannada
    "൦൧൨൩൪൫൬൭൮൯",  # Malayalam
    "௦௧௨௩௪௫௬௭௮௯",  # Tamil
]
_INDIC_DIGITS = str.maketrans(
    "".join(_INDIC_DIGIT_BLOCKS),
    "0123456789" * len(_INDIC_DIGIT_BLOCKS),
)

_FULL_REF_RE = re.compile(
    r'<ref\b([^>]*?)(?<!/)>(.*?)</ref>',
    re.IGNORECASE | re.DOTALL,
)
_SELF_REF_RE = re.compile(
    r'<ref\b([^>]*?)/\s*>',
    re.IGNORECASE,
)


def _parse_ref_attrs(attr_str):
    """Extracts clean name and group attributes from a <ref ...> attribute string."""
    name = None
    group = None
    if not attr_str:
        return name, group
    m_name = re.search(r'(?:name|नाम)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'/>]+))', attr_str, re.I)
    if m_name:
        name = (m_name.group(1) or m_name.group(2) or m_name.group(3) or "").strip()
        if re.fullmatch(r'\d+', name):
            name = f"r_{name}"
    m_grp = re.search(r'(?:group|समूह)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'/>]+))', attr_str, re.I)
    if m_grp:
        group = (m_grp.group(1) or m_grp.group(2) or m_grp.group(3) or "").strip()
    return name or None, group or None


def _build_ref_open(name, group, self_closing=False):
    attrs = ""
    if group:
        attrs += f' group="{group}"'
    if name:
        attrs += f' name="{name}"'
    return f"<ref{attrs} />" if self_closing else f"<ref{attrs}>"


def _norm_ref_name(name):
    return re.sub(r'\s+', ' ', name.translate(_INDIC_DIGITS)).strip().lower()


def _sanitize_unclosed_and_nested_refs(text):
    """Prevents 'Closing </ref> missing' and '<ref> cannot be inside another <ref>'."""
    def norm_paragraph(p):
        out = []
        pos = 0
        token_re = re.compile(r'(<ref\b[^>]*?/>|<ref\b[^>]*?>|</ref\s*>)', re.I)
        depth = 0
        for m in token_re.finditer(p):
            tok = m.group(0)
            out.append(p[pos:m.start()])
            pos = m.end()
            if tok.lower().startswith("</ref"):
                if depth > 0:
                    depth -= 1
                    if depth == 0:
                        out.append("</ref>")
                # Ignore stray unmatched </ref>
            elif tok.endswith("/>"):
                if depth == 0:
                    name, grp = _parse_ref_attrs(tok[4:-2])
                    if name:
                        out.append(_build_ref_open(name, grp, self_closing=True))
                # Strip nested self-closing <ref/> inside an open <ref>
            else:
                if depth == 0:
                    name, grp = _parse_ref_attrs(tok[4:-1])
                    out.append(_build_ref_open(name, grp, self_closing=False))
                    depth = 1
                else:
                    # Nested <ref> inside <ref> -> drop inner tag wrapper, keep text
                    depth += 1
        out.append(p[pos:])
        if depth > 0:
            out.append("</ref>")
        return "".join(out)

    # Process paragraph-by-paragraph so an unclosed <ref> never swallows subsequent paragraphs
    return "\n\n".join(norm_paragraph(p) for p in text.split("\n\n"))


def _repair_refs(text, raw_text=None):
    # 1. Normalize open/close balance, nested refs, pure-integer names, and translated attributes
    text = _sanitize_unclosed_and_nested_refs(text)

    # 2. Clean empty <ref> bodies:
    #    - Unnamed empty <ref></ref> -> delete ""
    #    - Named empty <ref name="X"></ref> -> convert to <ref name="X" />
    def clean_empty_ref(m):
        name, grp = _parse_ref_attrs(m.group(1))
        body = m.group(2).strip()
        if not body:
            if name:
                return _build_ref_open(name, grp, self_closing=True)
            return ""
        return _build_ref_open(name, grp, self_closing=False) + body + "</ref>"

    text = _FULL_REF_RE.sub(clean_empty_ref, text)

    # 3. Collect all defined non-empty reference names in `text` scoped by (group, name)
    def collect_defined(t):
        exact = set()
        norm_map = {}
        body_by_name = {}
        for m in _FULL_REF_RE.finditer(t):
            name, grp = _parse_ref_attrs(m.group(1))
            body = m.group(2).strip()
            if name and body:
                gkey = grp or ""
                exact.add((gkey, name))
                norm_map.setdefault((gkey, _norm_ref_name(name)), name)
                body_by_name.setdefault(name, body)
        return exact, norm_map, body_by_name

    defined, defined_norm, text_bodies = collect_defined(text)

    # 4. Fix Indic-digit / case / spacing drift on self-closing <ref name="X" />
    def fix_drift(m):
        name, grp = _parse_ref_attrs(m.group(1))
        if not name:
            return ""
        gkey = grp or ""
        if (gkey, name) in defined:
            return _build_ref_open(name, grp, self_closing=True)
        target = defined_norm.get((gkey, _norm_ref_name(name)))
        if target:
            return _build_ref_open(target, grp, self_closing=True)
        return m.group(0)

    text = _SELF_REF_RE.sub(fix_drift, text)

    # 5. Recover missing definitions from `text_bodies` (cross-group mismatch) or original English `raw_text`
    raw_by_key = {}
    raw_by_norm = {}
    raw_by_name = {}
    if raw_text:
        clean_raw = _sanitize_unclosed_and_nested_refs(raw_text)
        for m in _FULL_REF_RE.finditer(clean_raw):
            r_name, r_grp = _parse_ref_attrs(m.group(1))
            r_body = m.group(2).strip()
            if r_name and r_body:
                rg = r_grp or ""
                raw_by_key.setdefault((rg, r_name), r_body)
                raw_by_norm.setdefault((rg, _norm_ref_name(r_name)), r_body)
                raw_by_name.setdefault(r_name, r_body)

    defined, _, text_bodies = collect_defined(text)
    filled = set()

    def fill_missing(m):
        name, grp = _parse_ref_attrs(m.group(1))
        if not name:
            return ""
        gkey = grp or ""
        if (gkey, name) in defined or (gkey, name) in filled:
            return _build_ref_open(name, grp, self_closing=True)
        content = (
            raw_by_key.get((gkey, name))
            or raw_by_norm.get((gkey, _norm_ref_name(name)))
            or text_bodies.get(name)
            or raw_by_name.get(name)
        )
        if not content:
            return m.group(0)
        filled.add((gkey, name))
        return _build_ref_open(name, grp, self_closing=False) + content + "</ref>"

    text = _SELF_REF_RE.sub(fill_missing, text)

    # 6. Last resort: drop any self-closing <ref name="X" /> that STILL has no definition in its group
    defined, _, _ = collect_defined(text)

    def drop_unrecoverable(m):
        name, grp = _parse_ref_attrs(m.group(1))
        if name and (grp or "", name) in defined:
            return _build_ref_open(name, grp, self_closing=True)
        return ""

    text = _SELF_REF_RE.sub(drop_unrecoverable, text)
    return text


def _ensure_references_tags(text):
    """Guarantees every <ref> group (default and named) has a matching <references /> tag."""
    used_groups = set()
    has_default_ref = False

    for m in re.finditer(r'<ref\b([^>]*)>', text, re.I):
        _, grp = _parse_ref_attrs(m.group(1))
        if grp:
            used_groups.add(grp)
        else:
            has_default_ref = True

    # Normalize empty <references group="" /> -> <references />
    text = re.sub(r'<references\s+group\s*=\s*(?:""|\'\')\s*/?\s*>', '<references />', text, flags=re.I)

    # Find existing <references ... /> tags
    existing_groups = set()
    has_default_references = False
    for m in re.finditer(r'<references\b([^>]*)/?\s*>', text, re.I):
        attrs = m.group(1)
        m_grp = re.search(r'group\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'/>]+))', attrs, re.I)
        grp_val = ((m_grp.group(1) or m_grp.group(2) or m_grp.group(3) or "").strip()) if m_grp else ""
        if grp_val:
            existing_groups.add(grp_val)
        else:
            has_default_references = True

    # Append missing default <references />
    if has_default_ref and not has_default_references:
        # Check if there is already a References/संदर्भ heading without <references />
        ref_hdr = re.search(r'(==+\s*(?:References|संदर्भ|सन्दर्भ)\s*==+)', text, re.I)
        if ref_hdr:
            idx = ref_hdr.end()
            text = text[:idx] + "\n<references />\n" + text[idx:]
        else:
            text = text.rstrip() + "\n\n== संदर्भ ==\n<references />"

    # Append missing named group <references group="X" />
    missing_groups = sorted(used_groups - existing_groups)
    if missing_groups:
        additions = [f'<references group="{g}" />' for g in missing_groups]
        text = text.rstrip() + "\n\n" + "\n".join(additions)

    return text


# ============================================================
# Cleanup passes
# ============================================================

def _collapse_blank_lines(text):
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n"


def sanitize_for_sciwiki(text, raw_text=None):
    """
    Convert translated Wikipedia wikitext into SciWiki-compatible markup with ZERO Cite errors.
    """
    text = _resolve_templates(text)
    resolved_raw = _resolve_templates(raw_text) if raw_text else None

    STRIP_IMAGES = False
    if STRIP_IMAGES:
        text = _strip_images(text)

    # Strip unwanted sections: "See also", "Further reading", "External links"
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

    # Repair all <ref> tags (digit drift, missing defs from raw_text, empty/unclosed/nested refs)
    text = _repair_refs(text, raw_text=resolved_raw)

    # Ensure matching <references /> exists for default & named groups
    text = _ensure_references_tags(text)

    text = _collapse_blank_lines(text)
    return text
