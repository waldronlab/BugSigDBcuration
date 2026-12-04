"""Find a paper's metadata, abstract and, where allowed, full text.

Order: Europe PMC (metadata, abstract, open-access JATS XML), then an
Unpaywall copy that has a licence, then the abstract only.
"""

from __future__ import annotations

import html
import os
import re
import time
from dataclasses import dataclass, field
from urllib.parse import quote

import httpx
from lxml import etree

# Unpaywall wants a contact address with each request; kept out of the code.
UNPAYWALL_EMAIL = os.environ.get("UNPAYWALL_EMAIL", "").strip()
USER_AGENT = "BugSigDB-triage (https://github.com/waldronlab/BugSigDBcuration)"
MAX_PDF_BYTES = 15 * 1024 * 1024  # base64 must stay under the API's 32 MB request limit
TIMEOUT = httpx.Timeout(30.0, connect=10.0)

EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"
# PMC Open Access subset on S3: much faster than Europe PMC's fullTextXML
# (measured in bugsigdb-curator-dashboard ADR 0015).
PMC_BUCKET = "https://pmc-oa-opendata.s3.amazonaws.com"
MAX_XML_BYTES = 20 * 1024 * 1024


@dataclass
class Paper:
    doi: str
    title: str = ""
    pmid: str = ""
    pmcid: str = ""
    abstract: str = ""
    # "jats" (Europe PMC XML), "pdf" (licensed Unpaywall copy) or "abstract"
    source: str = "abstract"
    text: str = ""  # full text for source == "jats"
    pdf: bytes = b""  # PDF for source == "pdf"
    pdf_url: str = ""
    unpaywall_url: str = ""  # any open copy Unpaywall knows, for the link
    unpaywall_licence: str = ""
    # Counts read from JATS XML; None means "ask the model"
    counts: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)
    # GitHub file id of a PDF attached to the issue, when that was the full text
    attachment_id: str = ""
    # From Crossref, for the comment's header; in_crossref is None when
    # Crossref could not be asked, False when it has no record of the DOI
    first_author: str = ""
    n_authors: int = 0
    journal: str = ""
    year: str = ""
    in_crossref: bool | None = None


def client() -> httpx.Client:
    return httpx.Client(
        headers={"User-Agent": USER_AGENT},
        timeout=TIMEOUT,
        follow_redirects=True,
    )


def get(http: httpx.Client, url: str, tries: int = 3, **kw) -> httpx.Response:
    """GET with retries on timeouts and 5xx."""
    for i in range(tries):
        try:
            r = http.get(url, **kw)
            if r.status_code < 500 or i == tries - 1:
                return r
        except (httpx.TimeoutException, httpx.ConnectError):
            if i == tries - 1:
                raise
        time.sleep(2 * (i + 1))
    raise AssertionError("unreachable")


def strip_html(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


# --- Europe PMC -------------------------------------------------------------


def europepmc_record(http: httpx.Client, doi: str) -> dict | None:
    r = get(
        http,
        f"{EPMC}/search",
        params={
            "query": f'DOI:"{doi}"',
            "resultType": "core",
            "format": "json",
            "pageSize": 5,
        },
    )
    r.raise_for_status()
    results = r.json().get("resultList", {}).get("result", [])
    for rec in results:
        if (rec.get("doi") or "").lower() == doi.lower():
            return rec
    return None


BLOCK_TAGS = {
    "p", "title", "sec", "tr", "label", "caption", "fig", "table-wrap",
    "list-item", "supplementary-material", "disp-quote", "abstract",
}
CELL_TAGS = {"td", "th"}


def _jats_text(el) -> str:
    """Text of a JATS element with line breaks between blocks and tabs
    between table cells."""
    parts: list[str] = []

    def walk(e):
        tag = e.tag if isinstance(e.tag, str) else ""
        if e.text:
            parts.append(e.text)
        for child in e:
            walk(child)
            if child.tail:
                parts.append(child.tail)
        if tag in BLOCK_TAGS:
            parts.append("\n")
        elif tag in CELL_TAGS:
            parts.append("\t")

    walk(el)
    text = "".join(parts)
    text = re.sub("[ \u00a0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def parse_jats(xml: bytes) -> tuple[str, dict]:
    """Return (text to send to the model, counts)."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
    root = etree.fromstring(xml, parser)

    def keep(nodes, extra=""):
        # not in supplements, reviewer responses (sub-article), or groups
        anc = "ancestor::supplementary-material or ancestor::sub-article" + extra
        return [n for n in nodes if not n.xpath(anc)]

    figs = keep(root.xpath("//fig-group | //fig"), " or ancestor::fig-group")
    tables = keep(root.xpath("//table-wrap-group | //table-wrap"), " or ancestor::table-wrap-group")
    supps = keep(root.xpath("//supplementary-material"))

    body = root.find("body")
    body_text = _jats_text(body) if body is not None else ""

    title = " ".join(root.xpath("string(//article-meta/title-group/article-title)").split())
    abstract = "\n".join(_jats_text(a) for a in root.xpath("//article-meta/abstract"))

    # Floats and supplementary material that live outside <body>
    extra = []
    for n in root.xpath("//floats-group/* | //back//fig | //back//table-wrap"):
        extra.append(_jats_text(n))
    supp_text = []
    for n in supps:
        bits = [_jats_text(x) for x in n.xpath("label | caption")]
        if not any(bits):
            bits = n.xpath("@xlink:href | .//media/@xlink:href",
                           namespaces={"xlink": "http://www.w3.org/1999/xlink"})[:1]
        supp_text.append(" ".join(b for b in bits if b))

    text = "\n\n".join(
        x for x in [
            f"TITLE: {title}",
            f"ABSTRACT:\n{abstract}",
            f"MAIN TEXT:\n{body_text}",
            ("FIGURES AND TABLES OUTSIDE THE MAIN TEXT:\n" + "\n\n".join(extra)) if extra else "",
            ("SUPPLEMENTARY MATERIAL:\n" + "\n\n".join(supp_text)) if supp_text else "",
        ] if x
    )
    # Word count without table cells
    words = 0
    if body is not None:
        for t in body.xpath(".//text()[not(ancestor::table)]"):
            words += len(t.split())
    counts = {
        "word_count": words if body is not None else None,  # None: ask the model
        "n_figures": len(figs),
        "n_tables": len(tables),
        "n_supplementary": len(supps),
    }
    return text, counts


def pmc_bucket_xml(http: httpx.Client, pmcid: str) -> bytes | None:
    """JATS XML of the latest version of an article in the PMC OA bucket."""
    if not re.fullmatch(r"PMC\d+", pmcid):
        return None
    r = get(http, PMC_BUCKET + "/", params={"list-type": "2", "prefix": pmcid + "."})
    if r.status_code != 200:
        return None
    keys = re.findall(rf"<Key>({pmcid}\.(\d+)/{pmcid}\.\2\.xml)</Key>", r.text)
    if not keys:
        return None
    key = max(keys, key=lambda k: int(k[1]))[0]
    r = get(http, f"{PMC_BUCKET}/{key}")
    if r.status_code != 200 or len(r.content) > MAX_XML_BYTES:
        return None
    return r.content


def europepmc_fulltext(http: httpx.Client, pmcid: str) -> bytes | None:
    r = get(http, f"{EPMC}/{pmcid}/fullTextXML")
    if r.status_code != 200 or not r.content.lstrip().startswith(b"<"):
        return None
    return r.content


# --- Unpaywall --------------------------------------------------------------


def unpaywall(http: httpx.Client, doi: str) -> dict | None:
    if not UNPAYWALL_EMAIL:
        return None
    r = get(
        http,
        f"https://api.unpaywall.org/v2/{quote(doi, safe='/')}",
        params={"email": UNPAYWALL_EMAIL},
    )
    if r.status_code != 200:
        return None
    return r.json()


def pick_unpaywall(data: dict) -> tuple[str, str, str]:
    """Return (link for people, licensed PDF url or "", licence)."""
    locs = data.get("oa_locations") or []
    best = data.get("best_oa_location") or {}
    link = best.get("url") or ""
    for loc in [best] + locs:
        if loc and loc.get("license") and loc.get("url_for_pdf"):
            return link or loc["url_for_pdf"], loc["url_for_pdf"], loc["license"]
    return link, "", ""


def download_pdf(http: httpx.Client, url: str) -> bytes | None:
    try:
        with http.stream("GET", url) as r:
            if r.status_code != 200:
                return None
            buf = bytearray()
            for chunk in r.iter_bytes():
                buf.extend(chunk)
                if len(buf) > MAX_PDF_BYTES:
                    return None
    except httpx.HTTPError:
        return None
    data = bytes(buf)
    return data if data.startswith(b"%PDF") else None


# --- Crossref (header details, abstract fallback) ---------------------------


def crossref(http: httpx.Client, doi: str) -> dict | None:
    """Crossref's record; {} when Crossref has none (a typo, or a DOI from
    another agency such as mEDRA or CNKI, #2234); None when it failed."""
    r = get(http, f"https://api.crossref.org/works/{quote(doi, safe='/')}")
    if r.status_code == 404:
        return {}
    if r.status_code != 200:
        return None
    return r.json().get("message") or {}


def _first(x) -> str:
    """First item of a Crossref list field, or "" (#2233)."""
    return strip_html(str(x[0])) if isinstance(x, list) and x and x[0] is not None else ""


def crossref_details(cr: dict) -> tuple[str, int, str, str]:
    """(first author, number of authors, journal, year) from a Crossref
    record; "" for any that are missing. Organisations such as consortia have only a name."""
    author = ""
    authors = [a for a in cr.get("author") or [] if isinstance(a, dict)]
    if authors:
        a = authors[0]
        author = " ".join(strip_html(a.get(k) or "") for k in ("given", "family") if a.get(k)) \
            or strip_html(a.get("name") or "")
    parts = (cr.get("issued") or {}).get("date-parts") or []
    year = _first(parts[0]) if parts and isinstance(parts[0], list) else ""
    return author, len(authors), _first(cr.get("container-title")), year


def pubmed_pmid(http: httpx.Client, doi: str) -> str:
    """PMID for a DOI from PubMed, when Europe PMC has none; "" if not one
    unambiguous hit."""
    r = get(http, "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
            params={"db": "pubmed", "term": f"{doi}[DOI]", "retmode": "json"})
    if r.status_code != 200:
        return ""
    ids = (r.json().get("esearchresult") or {}).get("idlist") or []
    return ids[0] if len(ids) == 1 and re.fullmatch(r"\d+", ids[0]) else ""


# --- Main entry -------------------------------------------------------------


def fetch_paper(doi: str, http: httpx.Client | None = None, allow_pdf: bool = True) -> Paper:
    own = http is None
    http = http or client()
    try:
        return _fetch(doi, http, allow_pdf)
    finally:
        if own:
            http.close()


def _fetch(doi: str, http: httpx.Client, allow_pdf: bool) -> Paper:
    p = Paper(doi=doi)

    try:
        rec = europepmc_record(http, doi)
    except httpx.HTTPError as e:
        rec = None
        p.notes.append(f"Europe PMC search failed: {type(e).__name__}")
    if rec:
        p.title = strip_html(rec.get("title", ""))
        p.pmid = rec.get("pmid") or ""
        p.pmcid = rec.get("pmcid") or ""
        p.abstract = strip_html(rec.get("abstractText", ""))
        if p.pmcid:
            xml = None
            try:
                xml = pmc_bucket_xml(http, p.pmcid)
                if not xml and rec.get("isOpenAccess") == "Y":
                    xml = europepmc_fulltext(http, p.pmcid)
            except httpx.HTTPError:
                pass
            if xml:
                try:
                    p.text, p.counts = parse_jats(xml)
                    p.source = "jats"
                except etree.XMLSyntaxError:
                    p.notes.append("Europe PMC XML could not be parsed")

    try:
        up = unpaywall(http, doi)
    except httpx.HTTPError:
        up = None
    if up:
        p.unpaywall_url, p.pdf_url, p.unpaywall_licence = pick_unpaywall(up)
        if not p.title:
            p.title = up.get("title") or ""

    if p.source != "jats" and allow_pdf and p.pdf_url:
        pdf = download_pdf(http, p.pdf_url)
        if pdf:
            p.pdf = pdf
            p.source = "pdf"
        else:
            p.notes.append("open-access PDF could not be downloaded")

    try:
        cr = crossref(http, doi)
    except (httpx.HTTPError, ValueError):  # ValueError: a 200 that is not JSON
        cr = None
    if cr is None:
        p.notes.append("Crossref lookup failed")
    else:
        p.in_crossref = bool(cr)
        p.first_author, p.n_authors, p.journal, p.year = crossref_details(cr)
        if not p.title:
            p.title = _first(cr.get("title"))
        if not p.abstract and cr.get("abstract"):
            p.abstract = strip_html(cr["abstract"])

    if not p.pmid:
        try:
            p.pmid = pubmed_pmid(http, doi)
        except (httpx.HTTPError, ValueError):
            p.notes.append("PubMed lookup failed")

    return p
