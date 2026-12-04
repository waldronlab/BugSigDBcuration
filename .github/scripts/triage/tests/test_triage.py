import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from render import MARKER, clean, comment, difficulty, parse_doi, safe_url  # noqa: E402
from retrieve import Paper, parse_jats  # noqa: E402
from triage import build_messages, disease_groups, schema  # noqa: E402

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
