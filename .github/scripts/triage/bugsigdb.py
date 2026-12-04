"""Look a paper up in the hourly BugSigDB export.

A paper that is already curated gets a summary of its curation instead of
an estimate: the issue is then usually a review, or a duplicate.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from urllib.parse import quote

import httpx

EXPORT_URL = "https://raw.githubusercontent.com/waldronlab/BugSigDBExports/devel/full_dump.csv"
REQUIRED = {"Study", "DOI", "PMID", "Experiment", "Signature page name", "Review state", "Curator"}
# Same as normalize_doi() in waldronlab/BugSigDBExports inst/scripts/release_qc.R
DOI_PREFIX = re.compile(r"^[\s:]*(doi:\s*|(https?://)?(dx\.)?doi\.org[/_])?", re.I)


def normalize_doi(raw: str | None) -> str:
    """Strip "doi:" and doi.org URL prefixes, a trailing period and
    whitespace, and decode URL-encoded slashes, as BugSigDBExports does:
    "doi: 10.1186/s40168-024-01758-4." becomes "10.1186/s40168-024-01758-4".
    "" for nothing left."""
    x = (raw or "").strip()
    x = DOI_PREFIX.sub("", x, count=1)
    x = re.sub("%2F", "/", x, flags=re.I)
    x = re.sub(r"\s+", "", x)
    x = re.sub(r"\.$", "", x)
    return x


def doi_key(raw: str | None) -> str:
    """Key for matching DOIs: normalized and lower case (DOIs ignore case)."""
    x = normalize_doi(raw).lower()
    return "" if x == "na" else x


@dataclass
class Study:
    name: str  # "27007700", "Study 11" or "10.1038 s41522-026-01144-y"
    experiments: int = 0
    signatures: int = 0
    states: set = field(default_factory=set)  # "Reviewed", "Incorrect", "NA"
    curators: list = field(default_factory=list)

    @property
    def review(self) -> str:
        """Review state of the study. The wiki sets it for the whole study."""
        if "Incorrect" in self.states:
            return "marked incorrect"
        if self.states == {"Reviewed"}:
            return "reviewed"
        if "Reviewed" in self.states:
            return "partly reviewed"
        return "not yet reviewed"

    @property
    def url(self) -> str:
        return "https://bugsigdb.org/" + quote(self.name.replace(" ", "_"))


@dataclass
class Export:
    stamp: str  # from the export's first line, e.g. "2026-12-04_16:04_UTC"
    by_doi: dict  # DOI -> [study names]
    by_pmid: dict  # PMID -> [study names]
    studies: dict

    def find(self, doi: str = "", pmid: str = "") -> list[Study]:
        """Studies curated from this paper, by DOI, else by PMID."""
        names = self.by_doi.get(doi_key(doi)) or self.by_pmid.get((pmid or "").strip()) or []
        return [self.studies[n] for n in names]


def parse_export(text: str) -> Export:
    stamp = ""
    if text.startswith("#"):
        first, text = text.split("\n", 1)
        m = re.search(r"BugSigDB ([^\s,]+)", first)
        stamp = m.group(1) if m else ""
    csv.field_size_limit(1 << 30)
    reader = csv.DictReader(io.StringIO(text))
    missing = REQUIRED - set(reader.fieldnames or [])
    if missing:
        raise ValueError(f"BugSigDB export lacks columns: {sorted(missing)}")
    studies: dict[str, Study] = {}
    experiments: dict[str, set] = {}
    by_doi: dict[str, list] = {}
    by_pmid: dict[str, list] = {}
    for r in reader:
        name = r["Study"] or ""
        if not name:
            continue
        s = studies.get(name)
        if s is None:
            s = studies[name] = Study(name=name)
            doi = doi_key(r["DOI"])
            if doi:
                by_doi.setdefault(doi, []).append(name)
            pmid = (r["PMID"] or "").strip()
            if pmid.isdigit():
                by_pmid.setdefault(pmid, []).append(name)
        experiments.setdefault(name, set()).add(r["Experiment"])
        s.states.add(r["Review state"] or "NA")
        if r["Signature page name"] not in ("", "NA"):
            s.signatures += 1
        curator = (r["Curator"] or "").strip()
        if curator and curator != "NA" and curator not in s.curators:
            s.curators.append(curator)
    if not studies:
        raise ValueError("BugSigDB export has no studies")
    for name, s in studies.items():
        s.experiments = len(experiments[name])
    return Export(stamp=stamp, by_doi=by_doi, by_pmid=by_pmid, studies=studies)


def load_export(http: httpx.Client | None = None) -> Export:
    own = http is None
    http = http or httpx.Client(timeout=httpx.Timeout(120.0, connect=10.0), follow_redirects=True)
    try:
        r = http.get(EXPORT_URL)
        r.raise_for_status()
        return parse_export(r.content.decode("utf-8"))
    finally:
        if own:
            http.close()
