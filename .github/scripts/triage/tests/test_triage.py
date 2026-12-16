import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from render import MARKER, clean, comment, difficulty, parse_doi, safe_url  # noqa: E402
from retrieve import Paper, parse_jats  # noqa: E402
from triage import build_messages, disease_groups, schema  # noqa: E402

@pytest.fixture(autouse=True)
def _no_rules(monkeypatch):
    """main() reads triage-rules.yml; these tests do not depend on it."""
    import triage as t
    monkeypatch.setattr(t, "load_rules", lambda names: [])


DOI_FORM = """### The Digital Object Identifier (DOI)

{}

### Code of Conduct Agreement

- [x] I agree to follow this project's Code of Conduct"""

FULL_FORM = """### Study Title

A study citing 10.9999/not-this-one

### Pubmed ID

123

### The Digital Object Identifier (DOI)

https://doi.org/10.1016/S0140-6736(20)30183-5

### First Author

Wang Y."""


@pytest.mark.parametrize(
    "value,expected",
    [
        ("10.1089/chi.2015.0194", "10.1089/chi.2015.0194"),
        ("https://doi.org/10.1089/chi.2015.0194", "10.1089/chi.2015.0194"),
        ("http://dx.doi.org/10.1089/chi.2015.0194", "10.1089/chi.2015.0194"),
        ("doi: 10.1089/chi.2015.0194.", "10.1089/chi.2015.0194"),
        ("10.1002/(SICI)1097-0258(19980815/30)17:15/16<1661::AID-SIM968>3.0.CO;2-2",
         "10.1002/(SICI)1097-0258(19980815/30)17:15/16<1661::AID-SIM968>3.0.CO;2-2"),
        ("not a doi", None),
        ("_No response_", None),
        ("10.1089/a b", None),
    ],
)
def test_parse_doi(value, expected):
    assert parse_doi(DOI_FORM.format(value)) == expected


def test_parse_doi_full_form_uses_doi_section():
    assert parse_doi(FULL_FORM) == "10.1016/S0140-6736(20)30183-5"


def test_parse_doi_needs_form():
    assert parse_doi("see 10.1089/chi.2015.0194") is None
    assert parse_doi("") is None


def test_difficulty_range_and_bands():
    assert difficulty(1, 0, 0, 1000) == (1, "easy")
    assert difficulty(3, 5, 2, 5000) == (5, "medium")
    assert difficulty(1, 5, 1, 5000) == (4, "easy")
    assert difficulty(50, 20, 10, 20000) == (10, "hard")
    assert difficulty(0, 0, 0, 0)[0] == 1


def test_clean_blocks_markup_and_mentions():
    s = clean("<b>Table 2</b> @someone #12 [x](https://evil.example) `code`\n**bold**")
    assert "<" not in s and "[" not in s and "`" not in s and "*" not in s
    assert "http" not in s
    assert "@someone" not in s and "#12" not in s
    assert "\n" not in s
    assert len(clean("x" * 500, 40)) == 40


def test_safe_url():
    assert safe_url("https://example.org/a.pdf") == "https://example.org/a.pdf"
    assert safe_url("http://example.org/a.pdf") is None
    assert safe_url("javascript:alert(1)") is None
    assert safe_url("https://example.org/a) [x](https://evil") is None
    assert safe_url("") is None


def _answer(**kw):
    a = {
        "host": "human",
        "disease_groups": ["Metabolic", "Not a group"],
        "experiments": [
            {"comparison": "obese vs lean", "direction": "both"},
            {"comparison": "obese vs lean, saliva", "direction": "increased"},
        ],
        "result_locations": [
            {"kind": "main_table", "name": "Table 2"},
            {"kind": "supplement", "name": "Table S4 @mention"},
        ],
        "word_count": 5000,
        "n_figures": 3,
        "n_tables": 2,
        "n_supplementary": 1,
    }
    a.update(kw)
    return a


def test_comment_full_text():
    p = Paper(doi="10.1/x(y)", pmid="123", pmcid="PMC9", source="jats",
              counts={"word_count": 4200, "n_figures": 4, "n_tables": 2, "n_supplementary": 6},
              unpaywall_url="https://example.org/paper")
    body = comment(p, _answer(), "claude-x", ["Metabolic"])
    assert body.startswith(MARKER)
    assert "**Disease groups:** Metabolic\n" in body
    assert "Likely experiments: 2 (1 increased and decreased taxa, 1 increased taxa only)" in body
    assert "about 4,200 words; 4 figures, 2 tables, 6 supplementary files" in body  # JATS wins
    assert "Table 2 (table in main text)" in body
    assert "@\u200bmention" in body
    assert "https://doi.org/10.1/x%28y%29" in body
    assert "[PubMed Central](https://pmc.ncbi.nlm.nih.gov/articles/PMC9/)" in body
    # 1 + exp 2 -> 1, figs+tables 6 -> 1, supps 6 -> 2, words 4200 -> 1
    assert "Difficulty index: **6/10 (medium)**" in body


def test_comment_abstract_only_has_no_counts():
    p = Paper(doi="10.1/x", source="abstract")
    body = comment(p, _answer(), "claude-x", ["Metabolic"])
    assert "Difficulty index" not in body.split("<details>")[0]
    assert "none are given" in body


def test_parse_jats_counts():
    xml = b"""<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta>
    <title-group><article-title>T</article-title></title-group>
    <abstract><p>Abs</p></abstract></article-meta></front>
    <body><sec><title>Results</title><p>one two three</p>
    <fig id="f1"><label>Figure 1</label><caption><p>cap</p></caption></fig>
    <table-wrap><label>Table 1</label><table><tr><td>a</td><td>b</td></tr></table></table-wrap>
    </sec></body>
    <back><ref-list><ref>Reference text</ref></ref-list>
    <sec><supplementary-material><label>Table S1</label><caption><p>taxa</p></caption>
    <media xlink:href="s1.xlsx"/></supplementary-material>
    <supplementary-material><media xlink:href="s2.pdf"/></supplementary-material></sec></back>
    </article>"""
    text, counts = parse_jats(xml)
    assert counts["n_figures"] == 1
    assert counts["n_tables"] == 1
    assert counts["n_supplementary"] == 2
    assert "Reference text" not in text
    assert "Table S1" in text and "s2.pdf" in text
    assert "a\tb" in text


def test_schema_uses_disease_groups():
    names = [g["name"] for g in disease_groups()]
    assert len(names) == 17 and "CRC" in names and "Other" in names
    s = schema(names)
    assert s["properties"]["disease_groups"]["items"]["enum"] == names


def test_build_messages_wraps_paper():
    p = Paper(doi="10.1/x", source="jats", text="hello")
    msg = build_messages(p)[0]["content"][0]["text"]
    assert "<paper>\nhello\n</paper>" in msg
    p = Paper(doi="10.1/x", source="pdf", pdf=b"%PDF-1.4")
    assert build_messages(p)[0]["content"][0]["type"] == "document"


# --- added after review ------------------------------------------------------

import httpx  # noqa: E402

import triage  # noqa: E402
from retrieve import europepmc_record  # noqa: E402


def _runs_api(pages):
    def handler(request):
        page = int(request.url.params.get("page", "1"))
        return httpx.Response(200, json={"workflow_runs": pages[page - 1] if page <= len(pages) else []})
    return httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))


def test_runs_last_day_counts_and_paginates(monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "1")
    page1 = [{"id": 1, "conclusion": None}]  # this run
    page1 += [{"id": 100 + i, "conclusion": "skipped"} for i in range(90)]
    page1 += [{"id": 200 + i, "conclusion": "success"} for i in range(5)]
    page1 += [{"id": 300 + i, "conclusion": "cancelled"} for i in range(2)]
    page1 += [{"id": 400 + i, "conclusion": None} for i in range(2)]  # in progress
    assert len(page1) == 100
    page2 = [{"id": 500 + i, "conclusion": "failure"} for i in range(3)]
    assert triage.runs_last_day(_runs_api([page1, page2]), "o/r") == 10
    assert triage.runs_last_day(_runs_api([page1, page2]), "o/r", stop_at=5) == 7


def test_europepmc_record_requires_matching_doi():
    def handler(request):
        return httpx.Response(200, json={"resultList": {"result": [{"doi": "10.1/other"}, {"doi": "10.1/ABC"}]}})
    http = httpx.Client(transport=httpx.MockTransport(handler))
    assert europepmc_record(http, "10.1/abc")["doi"] == "10.1/ABC"
    assert europepmc_record(http, "10.1/zzz") is None


def test_parse_jats_fig_group_and_sub_article():
    xml = b"""<article><body><p>words here</p>
    <fig-group><fig><label>1A</label></fig><fig><label>1B</label></fig></fig-group>
    <fig><label>2</label></fig>
    <table-wrap><table><tr><td>cell cell cell</td></tr></table></table-wrap></body>
    <sub-article><body><fig><label>R1</label></fig></body></sub-article></article>"""
    _, counts = parse_jats(xml)
    assert counts["n_figures"] == 2
    assert counts["n_tables"] == 1
    assert counts["word_count"] == 5  # "words here" + 3 labels, not table cells


# --- added after second review ----------------------------------------------

from types import SimpleNamespace  # noqa: E402

import anthropic  # noqa: E402


def test_upsert_edits_only_the_bots_comment():
    calls = []
    comments = [
        {"id": 1, "user": {"login": "someone"}, "body": MARKER + " copied"},
        {"id": 2, "user": {"login": "github-actions[bot]"}, "body": "metadata comment"},
        {"id": 3, "user": {"login": "github-actions[bot]"}, "body": MARKER + "\nold"},
    ]

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json=comments)
        return httpx.Response(200, json={"html_url": "u"})

    api = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))
    triage.upsert_comment(api, "o/r", 5, MARKER + "\nnew")
    assert calls[-1] == ("PATCH", "/repos/o/r/issues/comments/3")
    comments.pop()
    triage.upsert_comment(api, "o/r", 5, MARKER + "\nnew")
    assert calls[-1] == ("POST", "/repos/o/r/issues/5/comments")


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.sent = []
        self.messages = self

    def create(self, **kw):
        self.sent.append(kw)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def _resp(text, stop="end_turn"):
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)], stop_reason=stop,
        usage=SimpleNamespace(input_tokens=1, output_tokens=1), model="m")


def test_ask_with_fallback_drops_rejected_pdf():
    bad = anthropic.BadRequestError(
        "too large", response=httpx.Response(400, request=httpx.Request("POST", "https://x")), body=None)
    c = FakeClient([bad, _resp(json.dumps(_answer()))])
    p = Paper(doi="10.1/x", source="pdf", pdf=b"%PDF", title="T", abstract="A")
    answer, _ = triage.ask_with_fallback(p, "m", c)
    assert p.source == "abstract" and p.pdf == b""
    assert c.sent[1]["messages"][0]["content"][0]["type"] == "text"
    assert answer["host"] == "human"


def test_truncated_answer_raises():
    c = FakeClient([_resp('{"host": "hu', stop="max_tokens")])
    with pytest.raises(RuntimeError, match="max_tokens"):
        triage.ask_model(Paper(doi="10.1/x", title="T"), "m", c)


# --- PDFs attached to the issue ---------------------------------------------

from render import triage_source  # noqa: E402

PDF_URL = "https://github.com/user-attachments/files/35855680/chi.2015.0194.pdf"


def _c(id_, body, assoc="MEMBER", login="curator", type_="User"):
    return {"id": id_, "body": body, "author_association": assoc,
            "user": {"login": login, "type": type_}}


def test_attached_pdfs_trusted_only():
    comments = [
        _c(1, f"Here is the pdf: [x.pdf]({PDF_URL})"),
        _c(2, "https://github.com/user-attachments/files/9/evil.pdf", assoc="NONE"),
        _c(3, "https://github.com/user-attachments/files/8/a.pdf", login="x[bot]", type_="Bot"),
        _c(4, "old style https://github.com/waldronlab/BugSigDBcuration/files/77/p.PDF and "
              "https://github.com/user-attachments/files/78/second.pdf", assoc="COLLABORATOR"),
        _c(5, "https://github.com/user-attachments/files/79/table.xlsx"),
    ]
    got = triage.attached_pdfs(comments)
    assert [(a["id"], a["comment_id"]) for a in got] == [("35855680", 1), ("77", 4)]
    assert got[0]["url"] == PDF_URL


def test_triage_source():
    assert triage_source(MARKER + "\n<!-- source: attachment 123 -->\n") == ("attachment", "123")
    assert triage_source(MARKER + "\n<!-- source: jats -->\n") == ("jats", "")
    # comments from before the source line
    assert triage_source(MARKER + "\n(title and abstract only; the full text could not be read)") == ("abstract", "")
    assert triage_source(MARKER + "\n(full text from PubMed Central)") == ("full text", "")


def test_comment_records_attachment():
    p = Paper(doi="10.1/x", source="pdf", attachment_id="35855680")
    body = comment(p, _answer(), "m", ["Metabolic"])
    assert "<!-- source: attachment 35855680 -->" in body
    assert "full text from a PDF attached to this issue" in body
    assert triage_source(body) == ("attachment", "35855680")


class _Issue:
    """Fake GitHub API for main(): one issue, its comments, and writes."""

    def __init__(self, comments, search=None, body=None, permission="write", title="[Study]: New Curation",
                 labels=("paper to curate",), label_status=200):
        self.comments = comments
        self.labels = list(labels)
        self.label_status = label_status
        self.permission = permission
        self.title = title
        self.search = search or {}  # term -> [items]
        self.body = body or DOI_FORM.format("10.1089/chi.2015.0194")
        self.writes = []
        self.difficulty = []  # (method, path, content) of difficulty label writes, kept apart
        self.queries = []

    def client(self):
        def handler(request):
            path = request.url.path
            if request.method == "GET" and path.endswith("/comments"):
                return httpx.Response(200, json=self.comments)
            if request.method == "GET" and path.endswith("/permission"):
                if self.permission is None:
                    return httpx.Response(404, json={})
                return httpx.Response(200, json={"permission": self.permission})
            if request.method == "GET" and path == "/search/issues":
                q = request.url.params["q"]
                self.queries.append(q)
                items = {}
                for term, hits in self.search.items():
                    if f'"{term}"' in q:
                        items.update({h["number"]: h for h in hits})
                return httpx.Response(200, json={"items": list(items.values())})
            if request.method == "GET":
                return httpx.Response(200, json={
                    "labels": [{"name": n} for n in self.labels], "user": {"type": "User"},
                    "body": self.body, "title": self.title})
            if "/labels" in path and b"difficulty" in (request.content or path.encode()):
                self.difficulty.append((request.method, path, request.content))
                if self.label_status != 200:
                    return httpx.Response(self.label_status, json={})
                if request.method == "POST":
                    for n in json.loads(request.content)["labels"]:
                        if n not in self.labels:
                            self.labels.append(n)
                else:
                    self.labels.remove(request.url.path.rsplit("/", 1)[1])
                return httpx.Response(200, json=[{"name": n} for n in self.labels])
            self.writes.append((request.method, path, request.content))
            return httpx.Response(200, json={"html_url": "u"})
        return httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))


def _run_main(monkeypatch, comments, comment_id, paper=None):
    fake = _Issue(comments)
    monkeypatch.setattr(triage, "gh", fake.client)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    calls = []

    monkeypatch.setattr(triage, "load_export", lambda: None)

    def fake_triage_doi(doi, model, attachment=None, require_attachment=False, export=None, form_pmid="", rules=None):
        calls.append(attachment)
        p = paper or Paper(doi=doi, source="pdf", attachment_id=attachment["id"] if attachment else "")
        if require_attachment and not p.attachment_id:
            return p, None, None, None
        return p, {}, {}, MARKER + "\nnew"

    monkeypatch.setattr(triage, "triage_doi", fake_triage_doi)
    assert triage.main(["--issue", "2222", "--post", "--comment", str(comment_id)]) == 0
    return fake.writes, calls


BOT = "github-actions[bot]"


def test_comment_without_pdf_ends_silently(monkeypatch):
    comments = [_c(10, "Thanks, I will review this")]
    writes, calls = _run_main(monkeypatch, comments, 10)
    assert writes == [] and calls == []


def test_same_attachment_ends_silently(monkeypatch):
    comments = [
        _c(1, MARKER + "\n<!-- source: attachment 35855680 -->", login=BOT, type_="Bot", assoc="NONE"),
        _c(10, f"again {PDF_URL}"),
    ]
    writes, calls = _run_main(monkeypatch, comments, 10)
    assert writes == [] and calls == []


def test_full_text_triage_ends_silently(monkeypatch):
    comments = [
        _c(1, MARKER + "\n<!-- source: jats -->", login=BOT, type_="Bot", assoc="NONE"),
        _c(10, f"pdf {PDF_URL}"),
    ]
    writes, calls = _run_main(monkeypatch, comments, 10)
    assert writes == [] and calls == []


def test_new_pdf_redoes_abstract_triage(monkeypatch):
    comments = [
        _c(1, MARKER + "\n(title and abstract only; the full text could not be read)",
           login=BOT, type_="Bot", assoc="NONE"),
        _c(10, f"pdf {PDF_URL}"),
    ]
    writes, calls = _run_main(monkeypatch, comments, 10)
    assert calls[0]["id"] == "35855680"
    assert [w[:2] for w in writes] == [("PATCH", "/repos/waldronlab/BugSigDBcuration/issues/comments/1")]


def test_unreadable_pdf_ends_silently(monkeypatch):
    comments = [
        _c(1, MARKER + "\n<!-- source: abstract -->", login=BOT, type_="Bot", assoc="NONE"),
        _c(10, f"pdf {PDF_URL}"),
    ]
    writes, calls = _run_main(monkeypatch, comments, 10, paper=Paper(doi="10.1/x", source="abstract"))
    assert len(calls) == 1 and writes == []


def test_use_attachment_only_without_full_text(monkeypatch):
    monkeypatch.setattr(triage, "download_pdf", lambda http, url: b"%PDF-1.4")
    att = {"id": "5", "url": PDF_URL}
    p = Paper(doi="10.1/x", source="jats", text="t")
    assert not triage.use_attachment(p, att, http=object())
    p = Paper(doi="10.1/x", source="abstract")
    assert triage.use_attachment(p, att, http=object())
    assert p.source == "pdf" and p.attachment_id == "5"


def test_attachment_url_must_be_a_plain_github_file():
    bad = [
        "https://github.com/user-attachments/files/1/../../../evil/repo/raw/main/x.pdf",
        "https://github.com/user-attachments/files/1/x.pdf?y.pdf",
        "https://github.com.evil.com/user-attachments/files/1/x.pdf",
        "https://github.com/user-attachments/files/1/x.pdf.zip",
        "https://github.com/someone/else/files/1/x.pdf",
    ]
    for url in bad:
        assert triage.attached_pdfs([_c(1, url)]) == [], url
    assert triage.attached_pdfs([_c(1, f"({PDF_URL})")])[0]["url"] == PDF_URL


def test_supplements_are_skipped():
    body = ("https://github.com/user-attachments/files/1/Supplementary_Table_S1.pdf "
            "https://github.com/user-attachments/files/2/article.pdf")
    got = triage.attached_pdfs([_c(1, body), _c(2, "https://github.com/user-attachments/files/3/12345_ESM.pdf")])
    assert [a["id"] for a in got] == ["2"]


def test_newest_trusted_pdf_used_on_dispatch(monkeypatch):
    comments = [_c(1, "https://github.com/user-attachments/files/1/a.pdf"),
                _c(2, "https://github.com/user-attachments/files/2/b.pdf"),
                _c(3, "https://github.com/user-attachments/files/3/c.pdf", assoc="NONE")]
    fake = _Issue(comments)
    monkeypatch.setattr(triage, "gh", fake.client)
    seen = []
    monkeypatch.setattr(triage, "load_export", lambda: None)
    monkeypatch.setattr(triage, "triage_doi", lambda doi, model, attachment=None, require_attachment=False, export=None, form_pmid="", rules=None:
                        (seen.append((attachment["id"], require_attachment)),
                         Paper(doi=doi), {}, {}, MARKER)[1:])
    assert triage.main(["--issue", "1", "--post"]) == 0
    assert seen == [("2", False)]
    assert [w[:2] for w in fake.writes] == [("POST", "/repos/waldronlab/BugSigDBcuration/issues/1/comments")]
    # the comment gives no difficulty index
    assert fake.difficulty == [
        ("POST", "/repos/waldronlab/BugSigDBcuration/issues/1/labels", b'{"labels":["difficulty: unknown"]}')]


def test_comment_run_ignores_own_full_text(monkeypatch):
    """No triage yet, paper has full text: the comment run must not post."""
    monkeypatch.setattr(triage, "fetch_paper", lambda doi, http=None, allow_pdf=True: Paper(doi=doi, source="jats", text="t"))
    called = []
    monkeypatch.setattr(triage, "ask_model", lambda *a, **k: called.append(1))
    paper, answer, usage, body = triage.triage_doi(
        "10.1/x", "m", attachment={"id": "5", "url": PDF_URL}, require_attachment=True)
    assert body is None and called == []


def test_comment_run_rejected_pdf_posts_nothing(monkeypatch):
    monkeypatch.setattr(triage, "fetch_paper", lambda doi, http=None, allow_pdf=True: Paper(doi=doi, source="abstract", title="T"))
    monkeypatch.setattr(triage, "download_pdf", lambda http, url: b"%PDF-1.4")
    bad = anthropic.BadRequestError(
        "too many pages", response=httpx.Response(400, request=httpx.Request("POST", "https://x")), body=None)
    c = FakeClient([bad])
    paper, answer, usage, body = triage.triage_doi(
        "10.1/x", "m", anthropic_client=c, http=object(),
        attachment={"id": "5", "url": PDF_URL}, require_attachment=True)
    assert body is None and len(c.sent) == 1
    assert "rejected" in paper.notes[-1]


def test_download_failure_is_noted(monkeypatch):
    monkeypatch.setattr(triage, "download_pdf", lambda http, url: None)
    p = Paper(doi="10.1/x", source="abstract")
    assert not triage.use_attachment(p, {"id": "5", "url": PDF_URL}, http=object())
    assert p.source == "abstract" and "could not be downloaded" in p.notes[-1]


def test_new_pdf_replaces_earlier_attachment(monkeypatch):
    comments = [
        _c(1, MARKER + "\n<!-- source: attachment 111 -->", login=BOT, type_="Bot", assoc="NONE"),
        _c(10, f"better copy {PDF_URL}"),
    ]
    writes, calls = _run_main(monkeypatch, comments, 10)
    assert calls[0]["id"] == "35855680" and writes[0][0] == "PATCH"


# --- Papers already in BugSigDB ----------------------------------------------

from bugsigdb import parse_export  # noqa: E402
from render import curated_comment  # noqa: E402

EXPORT = """# BugSigDB 2026-12-04_16:04_UTC, License: CC BY 4.0, URL: https://bugsigdb.org
BSDB ID,Study,PMID,DOI,Experiment,Signature page name,Review state,Curator,Description
bsdb:27007700/1/1,27007700,27007700,https://doi.org/10.1089/CHI.2015.0194,Experiment 1,Signature 1,NA,Marianthi Thomatos,"a, b"
bsdb:27007700/1/2,27007700,27007700,https://doi.org/10.1089/CHI.2015.0194,Experiment 1,Signature 2,NA,Uchechukwu,"line
two"
bsdb:27007700/2/1,27007700,27007700,https://doi.org/10.1089/CHI.2015.0194,Experiment 2,Signature 1,NA,Uchechukwu,x
bsdb:27007700/3/NA,27007700,27007700,https://doi.org/10.1089/CHI.2015.0194,Experiment 3,NA,NA,@someone,x
bsdb:11/1/1,Study 11,NA,doi: 10.1234/ABC.,Experiment 1,Signature 1,Reviewed,NA,x
bsdb:12/1/NA,Study 12,NA,10.2345/empty,Experiment 1,NA,Incorrect,NA,x
bsdb:13/1/1,10.1038 s41522-026-01144-y,555,10.1234/abc,Experiment 1,Signature 1,Reviewed,NA,x
"""


def test_parse_export_counts():
    e = parse_export(EXPORT)
    assert e.stamp == "2026-12-04_16:04_UTC"
    [s] = e.find(doi="10.1089/chi.2015.0194")
    assert (s.experiments, s.signatures, s.review) == (3, 3, "not yet reviewed")
    assert s.curators == ["Marianthi Thomatos", "Uchechukwu", "@someone"]
    assert s.url == "https://bugsigdb.org/27007700"
    assert e.find(pmid="27007700") == [s]
    # prefixed DOIs; two studies from one paper
    assert [x.name for x in e.find(doi="10.1234/abc")] == ["Study 11", "10.1038 s41522-026-01144-y"]
    assert e.studies["Study 11"].url == "https://bugsigdb.org/Study_11"
    assert e.studies["10.1038 s41522-026-01144-y"].url == "https://bugsigdb.org/10.1038_s41522-026-01144-y"
    # a study without signatures keeps its review state
    [z] = e.find(doi="10.2345/empty")
    assert (z.signatures, z.review) == (0, "marked incorrect")
    assert e.find(doi="10.1/none") == [] and e.find(pmid="NA") == []


def test_parse_export_rejects_changed_format():
    with pytest.raises(ValueError, match="lacks columns"):
        parse_export("# BugSigDB x\nStudy,Doi\n1,2\n")
    with pytest.raises(ValueError, match="no studies"):
        parse_export("BSDB ID,Study,PMID,DOI,Experiment,Signature page name,Review state,Curator\n")


def test_load_export_http_error():
    from bugsigdb import load_export
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    with pytest.raises(httpx.HTTPStatusError):
        load_export(http)


def test_curated_comment():
    e = parse_export(EXPORT)
    p = Paper(doi="10.1089/chi.2015.0194", pmid="27007700")
    body = curated_comment(p, e.find(pmid="27007700"), "2026-12-04_16:04_UTC", {"id": "1", "url": PDF_URL})
    assert body.startswith(MARKER + "\n<!-- source: bugsigdb -->")
    assert "[27007700](https://bugsigdb.org/27007700)" in body
    assert "3 experiments and 3 signatures; study page review state: not yet reviewed" in body
    assert "study page only" in body
    assert "@someone" not in body and "@\u200bsomeone" in body
    assert f"[PDF attached to this issue]({PDF_URL})" in body
    assert "export of 2026-12-04 16:04 UTC," in body
    assert triage_source(body) == ("bugsigdb", "")
    body = curated_comment(Paper(doi="10.1234/abc"), e.find(doi="10.1234/abc"), "")
    assert "Also in BugSigDB as [10.1038 s41522-026-01144-y](https://bugsigdb.org/10.1038_s41522-026-01144-y)" in body


def test_curated_paper_skips_model(monkeypatch):
    e = parse_export(EXPORT)
    seen = []

    def fake_fetch(doi, http=None, allow_pdf=True):
        seen.append(allow_pdf)
        return Paper(doi=doi, pmid="27007700")

    monkeypatch.setattr(triage, "fetch_paper", fake_fetch)
    monkeypatch.setattr(triage, "ask_model", lambda *a, **k: pytest.fail("model called"))
    paper, answer, usage, body = triage.triage_doi("10.1089/chi.2015.0194", "m", export=e)
    assert "Already in BugSigDB" in body and seen == [False]
    # found by PMID when the DOI differs
    paper, answer, usage, body = triage.triage_doi("10.9/other", "m", export=e)
    assert "Already in BugSigDB" in body
    # a comment with a PDF on a curated paper does nothing
    paper, answer, usage, body = triage.triage_doi(
        "10.1089/chi.2015.0194", "m", export=e, attachment={"id": "1", "url": PDF_URL},
        require_attachment=True)
    assert body is None


def test_comment_on_curated_triage_ends_silently(monkeypatch):
    comments = [
        _c(1, MARKER + "\n<!-- source: bugsigdb -->", login=BOT, type_="Bot", assoc="NONE"),
        _c(10, f"pdf {PDF_URL}"),
    ]
    writes, calls = _run_main(monkeypatch, comments, 10)
    assert writes == [] and calls == []


def test_main_triages_without_export(monkeypatch, capsys):
    fake = _Issue([])
    monkeypatch.setattr(triage, "gh", fake.client)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)

    def broken():
        raise httpx.ConnectError("down")

    monkeypatch.setattr(triage, "load_export", broken)
    got = {}

    def fake_triage_doi(doi, model, attachment=None, require_attachment=False, export="unset", form_pmid="", rules=None):
        got["export"] = export
        return Paper(doi=doi), {}, {}, MARKER

    monkeypatch.setattr(triage, "triage_doi", fake_triage_doi)
    assert triage.main(["--issue", "1", "--post"]) == 0
    assert got["export"] is None
    assert "::warning::BugSigDB export not available" in capsys.readouterr().out
    assert fake.writes and fake.writes[0][0] == "POST"


def test_normalize_doi_matches_bugsigdbexports():
    # cases from BugSigDBExports inst/tests/test-release_qc.R
    from bugsigdb import doi_key, normalize_doi
    got = [normalize_doi(x) for x in [
        "doi: 10.1186/s40168-024-01758-4.", "https://doi.org/10.1186/abc",
        "http://dx.doi.org/10.1186/abc", "10.3389%2Ffmicb.2022.875101",
        "10.1038/ s41531-026-01332-9", "  ", None]]
    assert got == ["10.1186/s40168-024-01758-4", "10.1186/abc", "10.1186/abc",
                   "10.3389/fmicb.2022.875101", "10.1038/s41531-026-01332-9", "", ""]
    assert doi_key("https://doi.org/10.1089/CHI.2015.0194") == "10.1089/chi.2015.0194"
    assert doi_key("NA") == ""


# --- Other issues about the same paper -----------------------------------------

from render import add_duplicates, parse_form_pmid  # noqa: E402


def test_parse_form_pmid():
    assert parse_form_pmid(FULL_FORM.replace("\n123\n", "\n27007700\n")) == "27007700"
    assert parse_form_pmid(FULL_FORM.replace("\n123\n", "\nPMID: 27007700\n")) == "27007700"
    assert parse_form_pmid(FULL_FORM.replace("\n123\n", "\nhttps://pubmed.ncbi.nlm.nih.gov/27007700/\n")) == "27007700"
    assert parse_form_pmid(FULL_FORM) == ""  # "123" is not a PMID
    assert parse_form_pmid(FULL_FORM.replace("\n123\n", "\n_No response_\n")) == ""
    assert parse_form_pmid(DOI_FORM.format("10.1/x")) == ""


def test_add_duplicates():
    body = "x\n\n**Links:** [DOI](u)\n"
    out = add_duplicates(body, [{"number": 5, "state": "open"}, {"number": 9, "state": "closed"}])
    assert "**Possibly the same paper as:** #5 (open), #9 (closed)\n\n**Links:**" in out
    assert add_duplicates(body, []) == body


def _dup_main(monkeypatch, search, body=None, pmid="27007700"):
    fake = _Issue([], search=search, body=body)
    monkeypatch.setattr(triage, "gh", fake.client)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(triage, "load_export", lambda: None)
    got = {}

    def fake_triage_doi(doi, model, attachment=None, require_attachment=False, export=None, form_pmid="", rules=None):
        got["form_pmid"] = form_pmid
        return Paper(doi=doi, pmid=pmid), {}, {}, "x\n\n**Links:** l\n"

    monkeypatch.setattr(triage, "triage_doi", fake_triage_doi)
    assert triage.main(["--issue", "2222", "--post"]) == 0
    return fake, got


def test_same_paper_by_doi_or_pmid_labels_and_notes(monkeypatch):
    search = {
        "10.1089/chi.2015.0194": [
            {"number": 2222, "state": "open", "body": "self"},
            {"number": 100, "state": "closed", "body": DOI_FORM.format("https://doi.org/10.1089/CHI.2015.0194")},
            # a longer DOI that search would also return
            {"number": 101, "state": "open", "body": DOI_FORM.format("10.1089/chi.2015.0194.s001")},
        ],
        "27007700": [
            {"number": 50, "state": "open", "body": "### Pubmed ID\n\n27007700\n"},
            # an attachment id that happens to equal the PMID
            {"number": 60, "state": "open", "body": "https://github.com/user-attachments/files/27007700/x.pdf"},
        ],
    }
    fake, _ = _dup_main(monkeypatch, search)
    assert len(fake.queries) == 1
    assert '("10.1089/chi.2015.0194" OR "27007700")' in fake.queries[0]
    assert 'label:"paper to curate"' in fake.queries[0]
    post = [w for w in fake.writes if w[1].endswith("/comments")][0]
    assert b"#50 (open), #100 (closed)" in post[2]
    assert b"#2222" not in post[2] and b"#101" not in post[2] and b"#60" not in post[2]
    writes = [w[1] for w in fake.writes]
    assert writes.index("/repos/waldronlab/BugSigDBcuration/issues/2222/comments") < \
        writes.index("/repos/waldronlab/BugSigDBcuration/issues/2222/labels")
    label = [w for w in fake.writes if w[1].endswith("/labels")]
    assert b"possible duplicate" in label[0][2]


def test_pmid_found_in_curation_comment(monkeypatch):
    """Old issues give the PMID only in curation.yml's old comment."""
    search = {"27007700": [{"number": 70, "state": "closed", "body": "### Study Title\n\nx"}]}
    fake = _Issue([{"id": 1, "body": "\n  ### PMID\n  27007700\n", "author_association": "NONE",
                    "user": {"login": "github-actions[bot]", "type": "Bot"}}], search=search)
    monkeypatch.setattr(triage, "gh", fake.client)
    assert triage.same_paper_issues(fake.client(), "o/r", 2222, "10.9999/none", "27007700") == \
        [{"number": 70, "state": "closed"}]


def test_mentions_bounds():
    m = triage._mentions
    assert m("https://doi.org/10.1000/abc", "10.1000/abc", "")
    assert m("DOI 10.1000/ABC.", "10.1000/abc", "")
    assert not m("10.1000/abc.2", "10.1000/abc", "")
    assert not m("10.1000/abcd", "10.1000/abc", "")
    assert m("PMID: 27007700", "", "27007700")
    assert m("https://pubmed.ncbi.nlm.nih.gov/27007700/", "", "27007700")
    assert not m("files/27007700/x.pdf", "", "27007700")
    assert not m("PMID: 270077001", "", "27007700")


def test_label_failure_keeps_comment(monkeypatch, capsys):
    search = {"10.1089/chi.2015.0194": [{"number": 100, "state": "closed",
                                         "body": DOI_FORM.format("10.1089/chi.2015.0194")}]}
    fake = _Issue([], search=search)

    def client():
        def handler(request):
            if request.url.path.endswith("/labels"):
                return httpx.Response(403, json={})
            return fake.client()._transport.handle_request(request)
        return httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))

    monkeypatch.setattr(triage, "gh", client)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(triage, "load_export", lambda: None)
    monkeypatch.setattr(triage, "triage_doi", lambda doi, model, **kw: (Paper(doi=doi), {}, {}, "b **Links:** l"))
    assert triage.main(["--issue", "2222", "--post"]) == 0
    assert "Could not add the 'possible duplicate' label" in capsys.readouterr().out
    assert [w for w in fake.writes if w[1].endswith("/comments")]


def test_search_retries_once_when_rate_limited(monkeypatch):
    n = {"calls": 0}

    def handler(request):
        n["calls"] += 1
        if n["calls"] == 1:
            return httpx.Response(403, headers={"retry-after": "1"}, json={})
        return httpx.Response(200, json={"items": [{"number": 5}]})

    monkeypatch.setattr(triage.time, "sleep", lambda s: None)
    api = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))
    assert triage._search(api, "q") == [{"number": 5}] and n["calls"] == 2


def test_add_duplicates_without_links_line():
    out = add_duplicates("x\n<details>y", [{"number": 5, "state": "open"}])
    assert out.startswith("x\n**Possibly the same paper as:** #5 (open)")
    assert add_duplicates("x", [{"number": 5, "state": "open"}]).endswith("#5 (open)\n\n")


def test_search_failure_still_posts(monkeypatch, capsys):
    fake = _Issue([])
    real = fake.client

    def client():
        c = real()
        orig = c.get

        def get(url, **kw):
            if url == "/search/issues":
                raise httpx.ConnectError("down")
            return orig(url, **kw)
        c.get = get
        return c

    monkeypatch.setattr(triage, "gh", client)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(triage, "load_export", lambda: None)
    monkeypatch.setattr(triage, "triage_doi", lambda doi, model, **kw: (Paper(doi=doi, pmid="27007700"), {}, {}, "b **Links:** l"))
    assert triage.main(["--issue", "2222", "--post"]) == 0
    assert "::warning::Search for other issues" in capsys.readouterr().out
    assert [w for w in fake.writes if w[1].endswith("/comments")]


def test_form_pmid_only_when_europe_pmc_has_none(monkeypatch):
    e = parse_export(EXPORT)
    monkeypatch.setattr(triage, "fetch_paper", lambda doi, http=None, allow_pdf=True: Paper(doi=doi))
    monkeypatch.setattr(triage, "ask_model", lambda *a, **k: pytest.fail("model called"))
    paper, answer, usage, body = triage.triage_doi("10.9999/wrong", "m", export=e, form_pmid="27007700")
    assert "Already in BugSigDB" in body and paper.pmid == "27007700"
    # a form PMID that disagrees with Europe PMC is ignored
    monkeypatch.setattr(triage, "fetch_paper",
                        lambda doi, http=None, allow_pdf=True: Paper(doi=doi, pmid="11111111", title="T"))
    monkeypatch.setattr(triage, "ask_model", lambda *a, **k: (_answer(), {}))
    paper, answer, usage, body = triage.triage_doi("10.9999/wrong", "m", export=e, form_pmid="27007700")
    assert "Already in BugSigDB" not in body and paper.pmid == "11111111"


def test_study_review_values():
    from bugsigdb import Study
    assert Study("s", states={"Reviewed"}).review == "reviewed"
    assert Study("s", states={"NA"}).review == "not yet reviewed"
    assert Study("s", states={"Reviewed", "Incorrect"}).review == "marked incorrect"
    assert Study("s", states={"Reviewed", "NA"}).review == "reviewed"  # one page's state; mixed would be an export glitch


# --- Paper details and /triage (curation.yml merged in) ---------------------

from render import HEADING, NOT_IN_CROSSREF, details_comment  # noqa: E402
from retrieve import crossref_details  # noqa: E402


def test_crossref_details():
    cr = {"author": [{"given": "Michael", "family": "Zimmermann"}, {"family": "B"}],
          "container-title": ["Nature"], "issued": {"date-parts": [[2019, 6, 3]]}}
    assert crossref_details(cr) == ("Michael Zimmermann", 2, "Nature", "2019")
    # #2233: preprints have no journal; consortia only a name; family only
    assert crossref_details({"author": [{"name": "The HMP Consortium"}], "container-title": [],
                             "issued": {"date-parts": [[None]]}}) == ("The HMP Consortium", 1, "", "")
    assert crossref_details({"author": [{"family": "Smith"}]}) == ("Smith", 1, "", "")
    assert crossref_details({}) == ("", 0, "", "")


def _fetch_with(routes):
    from retrieve import fetch_paper

    def handler(request):
        for key, resp in routes.items():
            if key in str(request.url):
                return resp
        return httpx.Response(404)
    return fetch_paper("10.1/x", http=httpx.Client(transport=httpx.MockTransport(handler)))


def test_fetch_reads_crossref_and_pubmed(monkeypatch):
    monkeypatch.setattr("retrieve.time.sleep", lambda s: None)
    p = _fetch_with({
        "europepmc": httpx.Response(200, json={"resultList": {"result": []}}),
        "api.crossref.org": httpx.Response(200, json={"message": {
            "title": ["A <i>title</i>"], "author": [{"given": "A", "family": "B"}],
            "container-title": ["J"], "issued": {"date-parts": [[2020]]}}}),
        "esearch": httpx.Response(200, json={"esearchresult": {"idlist": ["12345678"]}}),
    })
    assert (p.title, p.first_author, p.journal, p.year, p.pmid, p.in_crossref) == \
        ("A title", "A B", "J", "2020", "12345678", True)


def test_fetch_doi_not_in_crossref(monkeypatch):
    monkeypatch.setattr("retrieve.time.sleep", lambda s: None)
    p = _fetch_with({"europepmc": httpx.Response(200, json={"resultList": {"result": []}}),
                     "esearch": httpx.Response(200, json={"esearchresult": {"idlist": ["1", "2"]}})})
    assert p.in_crossref is False and p.pmid == ""  # two hits: no PMID
    p = _fetch_with({"europepmc": httpx.Response(200, json={"resultList": {"result": []}}),
                     "api.crossref.org": httpx.Response(503)})
    assert p.in_crossref is None and "Crossref lookup failed" in p.notes


def _paper(**kw):
    d = dict(doi="10.1089/chi.2015.0194", pmid="27007700", title="Gut <b>microbes</b> @someone",
             first_author="Ann Lee", n_authors=3, journal="Child*Obes", year="2016", in_crossref=True)
    d.update(kw)
    return Paper(**d)


def test_header_in_triage_comment():
    body = comment(_paper(source="jats"), _answer(), "m", ["Metabolic"])
    head = body[: body.index("**Host:**")]
    assert body.count("### ") == 1 and head.startswith(MARKER) and HEADING in head
    assert "Thanks" not in body
    assert "**Gut microbes @​someone**" in head
    assert "Ann Lee et al. · *ChildObes* · 2016" in head
    assert "DOI: `10.1089/chi.2015.0194` · PMID: 27007700" in head
    assert NOT_IN_CROSSREF not in body and "`/triage`" in body
    # what the search for other issues about the paper reads
    assert triage._mentions(body, "10.1089/chi.2015.0194", "") and triage._mentions(body, "", "27007700")


def test_details_comment():
    body = details_comment(_paper(title="", first_author="", n_authors=0, journal="", year="",
                                  pmid="", in_crossref=False), "the automated triage failed")
    assert body.startswith(MARKER) and triage_source(body) == ("none", "")
    assert "Title not found" in body and NOT_IN_CROSSREF in body and "PMID" not in body
    assert "**Triage not done:** the automated triage failed." in body and "**Links:**" in body
    assert "Ann Lee" not in body and " et al." not in body


def test_rerun_re():
    assert triage.RERUN_RE.search("/triage")
    assert triage.RERUN_RE.search("Thanks!\n  /triage please")
    assert not triage.RERUN_RE.search("see /triage")
    assert not triage.RERUN_RE.search("/triaged")
    assert not triage.RERUN_RE.search("@triage")


def test_issue_title():
    assert triage.issue_title(" A\n title ") == "[Study]: A title"
    assert len(triage.issue_title("x" * 400)) == 256


def _rerun(monkeypatch, comments, permission="write", fail=False, body=MARKER + "\nnew", title="T"):
    fake = _Issue(comments, permission=permission)
    monkeypatch.setattr(triage, "gh", fake.client)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(triage, "load_export", lambda: None)
    monkeypatch.setattr(triage, "fetch_paper", lambda doi, http=None, allow_pdf=True: _paper(title=title))
    calls = []

    def fake_triage_doi(doi, model, attachment=None, require_attachment=False, export=None, form_pmid="", rules=None):
        calls.append((attachment, require_attachment))
        if fail:
            raise RuntimeError("model stopped")
        return _paper(title=title), {}, {}, body

    monkeypatch.setattr(triage, "triage_doi", fake_triage_doi)
    code = triage.main(["--issue", "2222", "--post", "--comment", "10"])
    return code, fake.writes, calls


def test_rerun_by_writer(monkeypatch):
    comments = [_c(1, MARKER + "\n<!-- source: jats -->", login=BOT, type_="Bot", assoc="NONE"),
                _c(5, f"pdf {PDF_URL}"), _c(10, "/triage")]
    code, writes, calls = _rerun(monkeypatch, comments)
    assert code == 0 and calls == [({"id": "35855680", "url": PDF_URL, "comment_id": 5}, False)]
    # the triage is replaced; the title is left alone on a rerun
    assert [w[:2] for w in writes] == [("PATCH", "/repos/waldronlab/BugSigDBcuration/issues/comments/1")]


@pytest.mark.parametrize("permission", ["read", "triage", None])
def test_rerun_needs_write_access(monkeypatch, permission):
    code, writes, calls = _rerun(monkeypatch, [_c(10, "/triage")], permission=permission)
    assert code == 0 and writes == [] and calls == []


def test_first_comment_sets_issue_title(monkeypatch):
    code, writes, calls = _rerun(monkeypatch, [_c(10, "/triage")], title="Gut  microbes")
    assert [w[:2] for w in writes] == [
        ("POST", "/repos/waldronlab/BugSigDBcuration/issues/2222/comments"),
        ("PATCH", "/repos/waldronlab/BugSigDBcuration/issues/2222")]
    assert json.loads(writes[1][2]) == {"title": "[Study]: Gut microbes"}


def test_failed_triage_still_gives_details(monkeypatch, capsys):
    code, writes, calls = _rerun(monkeypatch, [_c(10, "/triage")], fail=True)
    assert code == 1 and "Triage failed: RuntimeError" in capsys.readouterr().out
    posted = json.loads(writes[0][2])["body"]
    assert "<!-- source: none -->" in posted and "Triage not done:** the automated triage failed" in posted


def test_failed_triage_keeps_existing_triage(monkeypatch):
    comments = [_c(1, MARKER + "\n<!-- source: jats -->", login=BOT, type_="Bot", assoc="NONE"),
                _c(10, "/triage")]
    code, writes, calls = _rerun(monkeypatch, comments, fail=True)
    assert code == 1 and writes == []


def test_no_abstract_gives_details(monkeypatch):
    code, writes, calls = _rerun(monkeypatch, [_c(10, "/triage")], body=None)
    assert code == 0
    assert "Triage not done:** no title or abstract was found" in json.loads(writes[0][2])["body"]


def test_pdf_after_details_only_comment_redoes_triage(monkeypatch):
    comments = [_c(1, MARKER + "\n<!-- source: none -->", login=BOT, type_="Bot", assoc="NONE"),
                _c(10, f"pdf {PDF_URL}")]
    writes, calls = _run_main(monkeypatch, comments, 10)
    assert calls[0]["id"] == "35855680"
    assert [w[:2] for w in writes] == [("PATCH", "/repos/waldronlab/BugSigDBcuration/issues/comments/1")]


def test_cap_gives_details_once(monkeypatch):
    fake = _Issue([])
    monkeypatch.setattr(triage, "gh", fake.client)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("MAX_RUNS_PER_DAY", "5")
    monkeypatch.setattr(triage, "runs_last_day", lambda api, repo, stop_at=None: 5)
    monkeypatch.setattr(triage, "fetch_paper", lambda doi, http=None, allow_pdf=True: _paper())
    monkeypatch.setattr(triage, "triage_doi", lambda *a, **k: pytest.fail("no triage at the cap"))
    assert triage.main(["--issue", "2222", "--post"]) == 0
    assert "daily limit" in json.loads(fake.writes[0][2])["body"]


def test_links_sit_with_the_identifiers():
    body = comment(_paper(source="jats"), _answer(), "m", ["Metabolic"])
    assert body.count("**Links:**") == 1
    assert body.index("PMID: 27007700") < body.index("**Links:**") < body.index("**Host:**")
    dup = add_duplicates(body, [{"number": 5, "state": "open"}])
    assert dup.index("#5 (open)") < dup.index("**Host:**")


def test_byline_cannot_make_a_heading():
    body = details_comment(_paper(first_author="===", n_authors=1, journal="", year=""), "x")
    assert "\n\\===\n" in body


def test_written_title_is_kept(monkeypatch):
    fake = _Issue([_c(10, "/triage")], title="[Study]: My own title")
    monkeypatch.setattr(triage, "gh", fake.client)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(triage, "load_export", lambda: None)
    monkeypatch.setattr(triage, "triage_doi", lambda doi, model, **kw: (_paper(), {}, {}, MARKER))
    assert triage.main(["--issue", "2222", "--post", "--comment", "10"]) == 0
    assert [w[0] for w in fake.writes] == ["POST"]


def test_triage_without_write_access_still_reads_pdf(monkeypatch):
    comments = [_c(1, MARKER + "\n<!-- source: abstract -->", login=BOT, type_="Bot", assoc="NONE"),
                _c(10, f"/triage\n{PDF_URL}")]
    code, writes, calls = _rerun(monkeypatch, comments, permission="read")
    assert code == 0 and calls[0][1] is True  # the PDF path, not a rerun


def test_rerun_skips_daily_cap(monkeypatch):
    monkeypatch.setattr(triage, "runs_last_day", lambda *a, **k: pytest.fail("cap checked"))
    fake = _Issue([_c(10, "/triage")])
    monkeypatch.setattr(triage, "gh", fake.client)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("MAX_RUNS_PER_DAY", "5")
    monkeypatch.setattr(triage, "load_export", lambda: None)
    monkeypatch.setattr(triage, "triage_doi", lambda doi, model, **kw: (_paper(), {}, {}, MARKER))
    assert triage.main(["--issue", "2222", "--post", "--comment", "10"]) == 0
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    assert triage.main(["--issue", "2222", "--post"]) == 0


def test_details_failure_after_triage_failure(monkeypatch, capsys):
    fake = _Issue([])
    monkeypatch.setattr(triage, "gh", fake.client)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(triage, "load_export", lambda: None)

    def boom(*a, **k):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(triage, "triage_doi", boom)
    monkeypatch.setattr(triage, "fetch_paper", boom)
    assert triage.main(["--issue", "2222", "--post"]) == 1
    assert "Could not post the paper's details either" in capsys.readouterr().out
    assert fake.writes == []


def test_no_experiments_no_difficulty():
    """#2172: 0 experiments found must not read as an easy paper."""
    p = Paper(doi="10.1/x", source="pdf", attachment_id="1")
    body = comment(p, _answer(experiments=[], result_locations=[]), "m", ["Metabolic"])
    assert "Difficulty index: unknown, as no experiments were found" in body
    assert "/10 (" not in body


from render import details_comment, difficulty_label  # noqa: E402


def test_difficulty_label():
    full = comment(Paper(doi="10.1/x", source="jats",
                         counts={"word_count": 4200, "n_figures": 4, "n_tables": 2,
                                 "n_supplementary": 6}),
                   _answer(), "claude-x", ["Metabolic"])
    assert difficulty_label(full) == "difficulty: medium"
    no_exp = comment(Paper(doi="10.1/x", source="jats"), _answer(experiments=[]), "c", [])
    assert difficulty_label(no_exp) == "difficulty: unknown"
    abstract = comment(Paper(doi="10.1/x", source="abstract"), _answer(), "c", [])
    assert difficulty_label(abstract) == "difficulty: unknown"
    assert difficulty_label(details_comment(Paper(doi="10.1/x"), "why")) == "difficulty: unknown"
    assert difficulty_label("") == "difficulty: unknown"


def test_difficulty_label_all_bands():
    def body(n_exp, figs, supps, words):
        p = Paper(doi="10.1/x", source="jats", counts={
            "word_count": words, "n_figures": figs, "n_tables": 0, "n_supplementary": supps})
        exps = [{"comparison": f"c{i}", "direction": "both"} for i in range(n_exp)]
        return comment(p, _answer(experiments=exps), "c", [])
    assert difficulty_label(body(1, 0, 0, 1000)) == "difficulty: easy"      # 1
    assert difficulty_label(body(4, 5, 1, 5000)) == "difficulty: medium"    # 1+2+1+1+1
    assert difficulty_label(body(10, 9, 4, 9000)) == "difficulty: hard"     # 1+3+2+2+2


DIFF = "- Difficulty index: **8/10 (hard)**"


def _label_run(monkeypatch, labels, body=MARKER + "\n" + DIFF + "\n", label_status=200):
    fake = _Issue([_c(10, "/triage")], labels=labels, label_status=label_status)
    monkeypatch.setattr(triage, "gh", fake.client)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(triage, "load_export", lambda: None)
    monkeypatch.setattr(triage, "triage_doi", lambda doi, model, **kw: (_paper(), {}, {}, body))
    code = triage.main(["--issue", "2222", "--post", "--comment", "10"])
    return code, fake


def test_main_sets_difficulty_label_and_drops_the_old_one(monkeypatch):
    code, fake = _label_run(monkeypatch, ["paper to curate", "difficulty: unknown"])
    path = "/repos/waldronlab/BugSigDBcuration/issues/2222/labels"
    assert code == 0
    assert fake.difficulty == [("POST", path, b'{"labels":["difficulty: hard"]}'),
                               ("DELETE", path + "/difficulty: unknown", b"")]
    assert fake.labels == ["paper to curate", "difficulty: hard"]


def test_main_keeps_a_label_that_is_right(monkeypatch):
    code, fake = _label_run(monkeypatch, ["paper to curate", "difficulty: hard"])
    assert [d[0] for d in fake.difficulty] == ["POST"]  # adding is idempotent; nothing removed
    assert fake.labels == ["paper to curate", "difficulty: hard"]


def test_label_failure_still_posts_and_titles(monkeypatch, capsys):
    code, fake = _label_run(monkeypatch, ["paper to curate"], label_status=500)
    assert code == 0
    assert "Could not set the difficulty label" in capsys.readouterr().out
    assert [w[:2] for w in fake.writes] == [
        ("POST", "/repos/waldronlab/BugSigDBcuration/issues/2222/comments"),
        ("PATCH", "/repos/waldronlab/BugSigDBcuration/issues/2222")]  # comment, then title


def test_set_difficulty_label_adds_before_removing():
    calls = []

    def handler(request):
        calls.append((request.method, request.url.raw_path.decode()))
        if request.method == "POST":
            return httpx.Response(200, json=[{"name": "difficulty: unknown"}, {"name": "difficulty: hard"}])
        return httpx.Response(404, json={})  # already gone: tolerated

    api = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))
    triage.set_difficulty_label(api, "o/r", 5, "difficulty: hard")
    assert calls == [("POST", "/repos/o/r/issues/5/labels"),
                     ("DELETE", "/repos/o/r/issues/5/labels/difficulty%3A%20unknown")]


FEDERATION = {
    "ANTHROPIC_FEDERATION_RULE_ID": "fdrl_x",
    "ANTHROPIC_ORGANIZATION_ID": "org-uuid",
    "ANTHROPIC_SERVICE_ACCOUNT_ID": "svac_x",
    "ANTHROPIC_WORKSPACE_ID": "wrkspc_x",
}


def _credential_env(monkeypatch, key=None, **federation):
    for v in ("ANTHROPIC_API_KEY", *FEDERATION):
        monkeypatch.delenv(v, raising=False)
    if key:
        monkeypatch.setenv("ANTHROPIC_API_KEY", key)
    for k, v in federation.items():
        monkeypatch.setenv(k, v)
    made = []
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: made.append(kw) or kw)
    monkeypatch.setattr(anthropic, "WorkloadIdentityCredentials", lambda **kw: ("wif", kw))
    return made


def test_model_client_uses_federation_when_configured(monkeypatch):
    made = _credential_env(monkeypatch, **FEDERATION)
    triage.model_client()
    kind, kw = made[0]["credentials"]
    assert kind == "wif" and kw["identity_token_provider"] is triage.github_identity_token
    assert (kw["federation_rule_id"], kw["organization_id"], kw["service_account_id"],
            kw["workspace_id"]) == ("fdrl_x", "org-uuid", "svac_x", "wrkspc_x")


def test_model_client_uses_the_key_when_given(monkeypatch):
    # A key wins: the workflow passes one only when federation is not configured
    made = _credential_env(monkeypatch, key="sk-test", **FEDERATION)
    triage.model_client()
    assert made == [{}]  # the SDK's default, which reads ANTHROPIC_API_KEY
    made = _credential_env(monkeypatch, key="sk-test")
    triage.model_client()
    assert made == [{}]


def test_model_client_refuses_part_of_federation(monkeypatch):
    _credential_env(monkeypatch, ANTHROPIC_FEDERATION_RULE_ID="fdrl_x")
    with pytest.raises(RuntimeError, match="ANTHROPIC_WORKSPACE_ID"):
        triage.model_client()


def _oidc_env(monkeypatch):
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://gh.test/idtoken?api-version=2.0")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "request-secret")


def test_github_identity_token_asks_for_the_api_audience(monkeypatch):
    _oidc_env(monkeypatch)
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"value": "jwt-1"})

    assert triage.github_identity_token(httpx.MockTransport(handler)) == "jwt-1"
    (r,) = seen
    assert dict(r.url.params) == {"api-version": "2.0", "audience": "https://api.anthropic.com"}
    assert r.headers["authorization"] == "Bearer request-secret"


@pytest.mark.parametrize("response", [
    httpx.Response(403, json={"message": "no"}),
    httpx.Response(200, json={}),
    httpx.Response(200, text="not json"),
])
def test_github_identity_token_failures_hold_no_token(monkeypatch, response):
    _oidc_env(monkeypatch)
    with pytest.raises(RuntimeError) as e:
        triage.github_identity_token(httpx.MockTransport(lambda request: response))
    assert "request-secret" not in str(e.value)


def test_github_identity_token_needs_the_permission(monkeypatch):
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_URL", raising=False)
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="id-token: write"):
        triage.github_identity_token()


def test_sdk_exchanges_a_fresh_github_token(monkeypatch):
    """The real SDK credential, with GitHub and the token endpoint mocked."""
    import httpx2

    _oidc_env(monkeypatch)
    jwts = iter(["jwt-1", "jwt-2"])
    monkeypatch.setattr(triage, "github_identity_token", lambda: next(jwts))
    sent = []

    def endpoint(request):
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json={"access_token": "at", "expires_in": 600, "token_type": "Bearer"})

    creds = anthropic.WorkloadIdentityCredentials(
        identity_token_provider=lambda: triage.github_identity_token(),
        http_client=httpx2.Client(transport=httpx2.MockTransport(endpoint)),
        federation_rule_id="fdrl_x", organization_id="org-uuid",
        service_account_id="svac_x", workspace_id="wrkspc_x")
    creds(); creds()
    assert [b["assertion"] for b in sent] == ["jwt-1", "jwt-2"]
    assert sent[0]["federation_rule_id"] == "fdrl_x" and sent[0]["workspace_id"] == "wrkspc_x"


def _caused(cause):
    try:
        raise anthropic.APIConnectionError(request=httpx.Request("POST", "https://x")) from cause
    except anthropic.APIConnectionError as e:
        return e


def test_failure_shows_why_federation_failed():
    shown = triage.failure(_caused(triage.FederationError("GitHub gave no OIDC token (403)")))
    assert shown.endswith("(FederationError: GitHub gave no OIDC token (403))")


def test_failure_hides_other_causes_text():
    shown = triage.failure(_caused(ValueError("Illegal header value b'Bearer at-secret'")))
    assert "at-secret" not in shown and shown.endswith("(ValueError)")
