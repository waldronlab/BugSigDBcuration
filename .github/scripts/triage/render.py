"""DOI parsing, difficulty index, sanitising and the comment text."""

from __future__ import annotations

import re
from urllib.parse import quote, urlsplit

MARKER = "<!-- bugsigdb-triage v1 -->"
DOI_HEADING = "### The Digital Object Identifier (DOI)"
DOI_RE = re.compile(r'^10\.\d{4,9}/[^\s"]+$')

SOURCE_RE = re.compile(r"^<!-- source: (jats|pdf|abstract|bugsigdb|none|attachment (\d+)) -->$", re.M)


def triage_source(body: str) -> tuple[str, str]:
    """(source, attachment id) recorded in an earlier triage comment.
    Comments made before the source line existed are read from their text."""
    m = SOURCE_RE.search(body or "")
    if m:
        return ("attachment", m.group(2)) if m.group(2) else (m.group(1), "")
    for source, label in SOURCE_LABEL.items():
        if f"({label})" in (body or ""):
            return ("abstract" if source == "abstract" else "full text"), ""
    return "unknown", ""


# --- DOI --------------------------------------------------------------------


def parse_form_pmid(body: str) -> str:
    """PMID (8 digits) from the full form's "Pubmed ID" section, or "".
    Accepts "PMID: 12345678" or a PubMed link there too."""
    m = re.search(r"^### Pubmed ID[ \t]*\n(.*?)(?=^### |\Z)", body or "", re.M | re.S)
    if not m:
        return ""
    found = re.search(r"(?<!\d)(\d{8})(?!\d)", m.group(1))
    return found.group(1) if found else ""


def add_duplicates(body: str, others: list[dict]) -> str:
    """Note other issues about the same paper, before the links."""
    if not others:
        return body
    refs = ", ".join(f"#{o['number']} ({o['state']})" for o in others[:10])
    line = f"**Possibly the same paper as:** {refs}\n\n"
    for anchor in ("**Links:**", "<details>"):
        if anchor in body:
            return body.replace(anchor, line + anchor, 1)
    return body.rstrip("\n") + "\n\n" + line


def parse_doi(body: str) -> str | None:
    """Read the DOI from the issue form's DOI section. None if absent or
    not a DOI."""
    if not body or DOI_HEADING not in body:
        return None
    after = body.split(DOI_HEADING, 1)[1]
    section = after.split("\n### ", 1)[0]
    for line in section.splitlines():
        line = line.strip().strip("<>").strip()
        if not line or line == "_No response_":
            continue
        doi = re.sub(r"^(https?://)?(dx\.)?doi\.org/", "", line, flags=re.I)
        doi = re.sub(r"^doi:\s*", "", doi, flags=re.I).strip().rstrip(".")
        return doi if DOI_RE.match(doi) else None
    return None


# --- Difficulty index -------------------------------------------------------

DIFFICULTY_EXPLAINED = (
    "1 + points for likely experiments (0-1: 0, 2-3: 1, 4-9: 2, 10+: 3), "
    "main-text figures and tables (0-4: 0, 5-8: 1, 9+: 2), "
    "supplementary files (0: 0, 1-3: 1, 4+: 2) and "
    "length (<4,000 words: 0, 4,000-8,000: 1, >8,000: 2)"
)


def _band(x: int, cuts: list[int]) -> int:
    """Number of cut-offs that x reaches."""
    return sum(x >= c for c in cuts)


def difficulty(experiments: int, figs_tables: int, supps: int, words: int) -> tuple[int, str]:
    score = 1
    score += _band(experiments, [2, 4, 10])
    score += _band(figs_tables, [5, 9])
    score += _band(supps, [1, 4])
    score += _band(words, [4000, 8001])
    label = "easy" if score <= 4 else "medium" if score <= 6 else "hard"
    return score, label


DIFFICULTY_LABELS = tuple(f"difficulty: {x}" for x in ("easy", "medium", "hard", "unknown"))
DIFFICULTY_RE = re.compile(r"^- Difficulty index: \*\*\d+/10 \((easy|medium|hard)\)\*\*$", re.M)


def difficulty_label(body: str) -> str:
    """The issue label for a triage comment: easy, medium or hard as its
    difficulty index says, unknown when it gives none (abstract only, no
    experiments found, already in BugSigDB, or no triage)."""
    m = DIFFICULTY_RE.search(body or "")
    return f"difficulty: {m.group(1) if m else 'unknown'}"


# --- Sanitising -------------------------------------------------------------


def clean(s, limit: int = 80) -> str:
    """Make an outside string safe to put in a comment: no HTML, no markdown
    or link syntax, no @mentions, no #refs, one line, length-limited."""
    s = str(s or "")
    s = re.sub(r"<[^>]*>", " ", s)
    s = re.sub(r"[\x00-\x1f\x7f]", " ", s)
    s = re.sub(r"[`*_\[\]<>|~\\!]", "", s)
    s = re.sub(r"https?://\S+|\bwww\.\S+", "", s, flags=re.I)
    s = s.replace("@", "@\u200b").replace("#", "#\u200b")
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s


def safe_url(url: str) -> str | None:
    """Return url if it is a plain https URL safe to put in a markdown link."""
    if not url or len(url) > 500:
        return None
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.netloc:
        return None
    if re.search(r"[\s()<>\[\]\"'`]", url):
        return None
    return url


# --- Comment ----------------------------------------------------------------

HEADING = "### Automated triage"
RERUN = "Anyone with write access can comment `/triage` to run it again."
NOT_IN_CROSSREF = (
    "⚠️ Crossref has no record of this DOI. Please check that it is correct; if it is, "
    "it may be registered elsewhere, so please add the paper's details by hand."
)

LOCATION_LABEL = {
    "main_table": "table in main text",
    "main_figure": "figure in main text",
    "supplement": "supplementary file",
    "text": "text",
}

SOURCE_LABEL = {
    "jats": "full text from PubMed Central",
    "pdf": "full text from an open-access PDF found by Unpaywall",
    "abstract": "title and abstract only; the full text could not be read",
    "attachment": "full text from a PDF attached to this issue",
}


def links(paper) -> list[str]:
    out = [f"[DOI](https://doi.org/{quote(paper.doi, safe='/')})"]
    if re.fullmatch(r"\d+", paper.pmid or ""):
        out.append(f"[PubMed](https://pubmed.ncbi.nlm.nih.gov/{paper.pmid}/)")
    if re.fullmatch(r"PMC\d+", paper.pmcid or ""):
        out.append(f"[PubMed Central](https://pmc.ncbi.nlm.nih.gov/articles/{paper.pmcid}/)")
    if re.fullmatch(r"\d+", paper.pmid or ""):
        out.append(f"[Europe PMC](https://europepmc.org/article/MED/{paper.pmid})")
    elif re.fullmatch(r"PMC\d+", paper.pmcid or ""):
        out.append(f"[Europe PMC](https://europepmc.org/article/PMC/{paper.pmcid})")
    up = safe_url(paper.unpaywall_url)
    if up:
        out.append(f"[Open-access copy (Unpaywall)]({up})")
    return out


def paper_header(paper) -> list[str]:
    """The heading and the paper's details, as the old curation.yml comment
    gave them: title,
    first author, journal, year, DOI and PMID. Also what the search for
    other issues about the same paper reads (the DOI and "PMID: ")."""
    title = clean(paper.title, 300)
    author = clean(paper.first_author, 60)
    if author and paper.n_authors > 1:
        author += " et al."
    journal = clean(paper.journal, 100)
    byline = [x for x in (author, f"*{journal}*" if journal else "",
                          clean(paper.year, 4) if re.fullmatch(r"\d{4}", paper.year or "") else "") if x]
    ids = [f"DOI: `{paper.doi.replace('`', '')}`"]
    if re.fullmatch(r"\d+", paper.pmid or ""):
        ids.append(f"PMID: {paper.pmid}")
    lines = [HEADING]
    lines.append(f"**{title}**" if title else "Title not found")
    if byline:
        # escaped so a line of - or = cannot make the title a heading
        lines.append(re.sub(r"^([-=+])", r"\\\1", " · ".join(byline)))
    lines.append(" · ".join(ids))
    lines.append(f"**Links:** {' · '.join(links(paper))}")
    if paper.in_crossref is False:
        lines += ["", NOT_IN_CROSSREF]
    return lines + [""]


def details_comment(paper, reason: str) -> str:
    """Comment with the paper's details only, when no triage was made."""
    lines = [
        MARKER,
        "<!-- source: none -->",
        *paper_header(paper),
        f"**Triage not done:** {reason}. {RERUN}",
    ]
    return "\n".join(lines) + "\n"


def _direction_summary(experiments: list[dict]) -> str:
    n = {"both": 0, "increased": 0, "decreased": 0, "unclear": 0}
    for e in experiments:
        n[e.get("direction", "unclear")] = n.get(e.get("direction", "unclear"), 0) + 1
    words = {
        "both": "increased and decreased taxa",
        "increased": "increased taxa only",
        "decreased": "decreased taxa only",
        "unclear": "direction unclear",
    }
    parts = [f"{n[k]} {words[k]}" for k in ("both", "increased", "decreased", "unclear") if n[k]]
    return ", ".join(parts)


def _n(k: int, word: str) -> str:
    return f"{k} {word}" + ("" if k == 1 else "s")


def merged_counts(paper, answer: dict) -> dict:
    """Counts from JATS where we have them, otherwise the model's."""
    c = {k: answer.get(k) for k in ("word_count", "n_figures", "n_tables", "n_supplementary")}
    c.update({k: v for k, v in (paper.counts or {}).items() if v is not None})
    return {k: max(0, int(v or 0)) for k, v in c.items()}


def comment(paper, answer: dict, model: str, valid_groups: list[str]) -> str:
    host = answer.get("host")
    host = host if host in ("human", "animal", "other") else "unclear"
    groups = list(dict.fromkeys(g for g in answer.get("disease_groups", []) if g in valid_groups))
    source = "attachment" if paper.attachment_id else paper.source
    lines = [
        MARKER,
        f"<!-- source: {source}{' ' + paper.attachment_id if paper.attachment_id else ''} -->",
        *paper_header(paper),
        f"**Host:** {host}",
        f"**Disease groups:** {', '.join(groups) if groups else 'none chosen'}",
        "",
    ]

    if paper.source == "abstract":
        lines += [
            f"**LLM estimate of what there is to curate** ({SOURCE_LABEL['abstract']})",
            "- Counts need the full text, so none are given. A member of this repository "
            "can attach the paper's PDF in a new comment, and the triage will be redone from it.",
        ]
    else:
        exps = answer.get("experiments") or []
        c = merged_counts(paper, answer)
        locs = []
        for loc in answer.get("result_locations") or []:
            kind = LOCATION_LABEL.get(loc.get("kind"), "")
            name = clean(loc.get("name"), 40)
            item = name if kind == "text" and "text" in name.lower() else f"{name} ({kind})"
            if name and kind and item not in locs:
                locs.append(item)
        score, label = difficulty(
            len(exps), c["n_figures"] + c["n_tables"], c["n_supplementary"], c["word_count"]
        )
        n_exp = len(exps)
        exp_line = f"- Likely experiments: {n_exp}"
        if n_exp:
            exp_line += f" ({_direction_summary(exps)})"
        lines += [
            f"**LLM estimate of what there is to curate** ({SOURCE_LABEL[source]})",
            exp_line,
            f"- Results in: {'; '.join(locs[:12]) if locs else 'not found'}",
            f"- Length: about {c['word_count']:,} words; {_n(c['n_figures'], 'figure')}, "
            f"{_n(c['n_tables'], 'table')}, {_n(c['n_supplementary'], 'supplementary file')}",
            # With no experiments found the score would say "easy" for want of
            # anything to count, so give none
            f"- Difficulty index: **{score}/10 ({label})**" if n_exp
            else "- Difficulty index: unknown, as no experiments were found",
        ]
    lines += [
        "",
        "<details><summary>How this was made</summary>",
        "",
        f"Written by a script using {clean(model, 40)} "
        "([#2220](https://github.com/waldronlab/BugSigDBcuration/issues/2220)). "
        "Counts are estimates to help choose papers; check them against the paper. "
        f"Difficulty index = {DIFFICULTY_EXPLAINED}; 1-4 easy, 5-6 medium, 7-10 hard. {RERUN}",
        "</details>",
    ]
    return "\n".join(lines) + "\n"


def curated_comment(paper, studies: list, export_stamp: str, attachment: dict | None = None) -> str:
    """Comment for a paper that is already in BugSigDB: what is curated and
    the study page's review state, instead of estimates."""
    study = studies[0]
    curators = ", ".join(clean(c, 40) for c in study.curators[:6]) or "not recorded"
    if len(study.curators) > 6:
        curators += f" and {len(study.curators) - 6} more"
    lines = [
        MARKER,
        "<!-- source: bugsigdb -->",
        *paper_header(paper),
        f"**Already in BugSigDB:** [{clean(study.name, 60)}]({study.url}). "
        "This issue is probably for reviewing it, or a duplicate of an earlier one.",
        "",
        f"- {_n(study.experiments, 'experiment')} and {_n(study.signatures, 'signature')}; "
        f"study page review state: {study.review}",
        f"- Curated by: {curators}",
    ]
    if len(studies) > 1:
        others = ", ".join(f"[{clean(s.name, 60)}]({s.url})" for s in studies[1:5])
        lines.append(f"- Also in BugSigDB as {others}: the paper may have been curated twice")
    if attachment and safe_url(attachment.get("url", "")):
        lines.append(f"- [PDF attached to this issue]({attachment['url']})")
    lines += [
        "",
        "<details><summary>How this was made</summary>",
        "",
        f"From the BugSigDB export of {clean(export_stamp.replace('_', ' '), 30) or 'today'}, by a script "
        "([#2220](https://github.com/waldronlab/BugSigDBcuration/issues/2220)). "
        "The export gives the review state of the study page only, not of its experiments and "
        "signatures ([BugSigDBExports#80](https://github.com/waldronlab/BugSigDBExports/issues/80)). "
        f"{RERUN}",
        "</details>",
    ]
    return "\n".join(lines) + "\n"
