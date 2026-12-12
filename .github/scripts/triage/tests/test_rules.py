import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import apply_rules  # noqa: E402
import triage  # noqa: E402
from render import (  # noqa: E402
    MARKER, comment, curated_comment, details_comment, difficulty_label, triage_source)
from retrieve import Paper  # noqa: E402
from rules import (  # noqa: E402
    RULES_FILE, Rule, RulesError, applied_rules, apply, due, facts_from_comment,
    facts_from_paper, load_rules, parse_rules, with_applied)

GROUPS = [g["name"] for g in triage.disease_groups()]


def _paper(**kw):
    d = dict(doi="10.3389/fmicb.2024.1", source="jats", title="A study", first_author="Ann Lee",
             n_authors=3, journal="Frontiers in Microbiology", year="2024", pmid="12345678")
    d.update(kw)
    return Paper(**d)


def _answer(groups=("Women Health",)):
    return {"host": "human", "disease_groups": list(groups),
            "experiments": [{"comparison": "a vs b", "direction": "both"}] * 3,
            "result_locations": [], "word_count": 3000, "n_figures": 2, "n_tables": 1,
            "n_supplementary": 0}


def _rules(*raw):
    return parse_rules({"rules": list(raw)}, GROUPS)


FRONTIERS = {"name": "frontiers", "when": {"journal": "frontiers in MICROBIOLOGY"},
             "then": {"skip_llm": True, "add_labels": "not curating", "comment": "Not now.",
                      "close": "not_planned"}, "existing_issues": False}
WOMEN = {"name": "women", "when": {"disease_groups": ["Women Health"]},
         "then": {"add_labels": ["Women Health"]}}


# --- The file ---------------------------------------------------------------


def test_repository_rules_file_is_valid():
    rules = load_rules(GROUPS)
    assert RULES_FILE.name == "triage-rules.yml" and rules
    assert all(not r.skip_llm or r.bibliographic() for r in rules)


def test_missing_file_means_no_rules(tmp_path):
    assert load_rules(GROUPS, tmp_path / "none.yml") == []


@pytest.mark.parametrize("rule,message", [
    ({"name": "x", "when": {"journl": "J"}, "then": {"close": "completed"}}, "unknown condition"),
    ({"name": "x", "when": {"journal": "J"}, "then": {"shut": True}}, "unknown action"),
    ({"name": "x", "when": {"journal": "J"}, "then": {"close": "wontfix"}}, "close"),
    ({"name": "x", "when": {"disease_groups": "Womens Health"}, "then": {"add_labels": "W"}}, "not among"),
    ({"name": "x", "when": {"host": "mouse"}, "then": {"add_labels": "W"}}, "not among"),
    ({"name": "x", "when": {"disease_groups": "CRC"}, "then": {"skip_llm": True}}, "skip_llm"),
    ({"name": "x", "when": {"journal_regex": "("}, "then": {"add_labels": "W"}}, "journal_regex"),
    ({"name": "x", "when": {"doi_prefix": "3389"}, "then": {"add_labels": "W"}}, "10."),
    ({"name": "Has Spaces", "when": {"journal": "J"}, "then": {"add_labels": "W"}}, "name"),
    ({"name": "x", "when": {}, "then": {"add_labels": "W"}}, "condition"),
    ({"name": "x", "when": {"journal": "J"}, "then": {"skip_llm": False}}, "does nothing"),
    ({"name": "x", "when": {"journal": "J"}, "then": {"add_labels": []}}, "value"),
    ({"name": "x", "when": {"journal": "J"}, "then": {"add_labels": "W"}, "existing_issues": "no"}, "true or false"),
])
def test_invalid_rules_are_rejected(rule, message):
    with pytest.raises(RulesError, match=message):
        _rules(rule)


def test_duplicate_names_rejected():
    with pytest.raises(RulesError, match="another rule"):
        _rules(WOMEN, WOMEN)


def test_bad_yaml(tmp_path):
    f = tmp_path / "r.yml"
    f.write_text("rules: [\n")
    with pytest.raises(RulesError, match="YAML"):
        load_rules(GROUPS, f)


# --- Facts and matching -----------------------------------------------------


def test_facts_from_full_triage_comment():
    groups = ["Autoimmune, allergic and skin", "Cancer (other than CRC)"]
    body = comment(_paper(), _answer(groups), "m", GROUPS)
    f = facts_from_comment(body, GROUPS)
    assert f["journal"] == "Frontiers in Microbiology" and f["year"] == "2024"
    assert f["doi"] == "10.3389/fmicb.2024.1"
    assert f["disease_groups"] == groups  # commas in names, and no CRC
    assert f["host"] == "human" and f["difficulty"] == "easy" and f["source"] == "jats"


def test_facts_from_other_comments():
    f = facts_from_comment(details_comment(_paper(), "no reason"), GROUPS)
    assert f["journal"] == "Frontiers in Microbiology" and f["source"] == "none"
    assert f["difficulty"] == "unknown" and f["host"] == ""
    study = type("S", (), dict(name="Study 1", url="https://bugsigdb.org/Study_1", curators=["a"],
                               experiments=1, signatures=2, review="Reviewed"))()
    f = facts_from_comment(curated_comment(_paper(), [study], "x"), GROUPS)
    assert f["source"] == "bugsigdb" and f["journal"] == "Frontiers in Microbiology"
    # no byline: no journal or year
    f = facts_from_comment(details_comment(_paper(first_author="", journal="", year=""), "r"), GROUPS)
    assert f["journal"] == "" and f["year"] == "" and f["doi"] == "10.3389/fmicb.2024.1"


def test_matching():
    f = facts_from_paper(_paper())
    assert _rules(FRONTIERS)[0].matches(f)
    assert not _rules(FRONTIERS)[0].matches(facts_from_paper(_paper(journal="Frontiers in Immunology")))
    regex, = _rules({"name": "r", "when": {"journal_regex": "^frontiers in "}, "then": {"add_labels": "F"}})
    assert regex.matches(f) and not regex.matches({"journal": ""})
    prefix, = _rules({"name": "p", "when": {"doi_prefix": "10.3389", "year": 2024},
                      "then": {"add_labels": "F"}})
    assert prefix.matches(f)
    assert not prefix.matches({**f, "doi": "10.33890/x"})
    assert not prefix.matches({**f, "year": "2023"})
    assert not prefix.matches({**f, "doi": ""})


def test_due_respects_applied_and_existing_issues():
    rules = _rules(FRONTIERS, WOMEN)
    f = facts_from_comment(comment(_paper(), _answer(), "m", GROUPS), GROUPS)
    assert [r.name for r in due(rules, f, set())] == ["frontiers", "women"]
    assert [r.name for r in due(rules, f, {"women"})] == ["frontiers"]
    assert [r.name for r in due(rules, f, set(), existing_only=True)] == ["women"]


def test_applied_line_round_trip():
    body = comment(_paper(), _answer(), "m", GROUPS)
    b1 = with_applied(body, {"women", "frontiers"})
    assert b1.startswith(MARKER + "\n") and "<!-- rules-applied: frontiers, women -->" in b1
    assert applied_rules(b1) == {"frontiers", "women"}
    assert triage_source(b1) == triage_source(body) and difficulty_label(b1) == difficulty_label(body)
    assert with_applied(with_applied(b1, {"x"}), set()) == body
    assert applied_rules(body) == set()


# --- Skipping the LLM -------------------------------------------------------


def test_skip_llm_gives_details_only(monkeypatch):
    monkeypatch.setattr(triage, "fetch_paper", lambda doi, http=None, allow_pdf=True: _paper(doi=doi))
    monkeypatch.setattr(triage, "ask_model", lambda *a, **k: pytest.fail("model called"))
    paper, answer, usage, body = triage.triage_doi("10.3389/fmicb.2024.1", "m", rules=_rules(FRONTIERS))
    assert answer is None and "rule `frontiers`" in body and triage_source(body)[0] == "none"
    # an attached PDF does not change that
    out = triage.triage_doi("10.3389/fmicb.2024.1", "m", rules=_rules(FRONTIERS),
                            attachment={"id": "1", "url": "u"}, require_attachment=True)
    assert out[3] is None


def test_other_journals_still_go_to_the_model(monkeypatch):
    monkeypatch.setattr(triage, "fetch_paper",
                        lambda doi, http=None, allow_pdf=True: _paper(doi=doi, journal="Gut"))
    monkeypatch.setattr(triage, "ask_model", lambda *a, **k: (_answer(), {}))
    assert triage.triage_doi("10.1/x", "m", rules=_rules(FRONTIERS))[1] is not None


# --- Acting on issues -------------------------------------------------------


class _Api:
    def __init__(self, status=200):
        self.calls, self.status = [], status
        self.comment_bodies = {}  # id -> body, for GET of one comment
        self.comment_lists = []  # successive answers to GET of an issue's comments

    def client(self):
        def handler(request):
            body = json.loads(request.content) if request.content else None
            self.calls.append((request.method, request.url.path, body))
            if request.method == "GET" and request.url.path.endswith("/comments"):
                return httpx.Response(200, json=self.comment_lists.pop(0) if self.comment_lists
                                      else self.comments)
            if request.method == "GET" and "/issues/comments/" in request.url.path:
                cid = int(request.url.path.rsplit("/", 1)[1])
                return httpx.Response(200, json={"id": cid, "body": self.comment_bodies[cid]})
            if request.method == "GET" and request.url.path.endswith("/issues/7"):
                return httpx.Response(200, json=self.issue)
            if request.method == "GET":
                return httpx.Response(200, json={"items": [], "workflow_runs": []})
            if "/labels" in request.url.path:
                return httpx.Response(self.status, json=[])
            return httpx.Response(self.status, json={"html_url": "u"})
        return httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))


def test_apply_does_each_action_in_order():
    api = _Api()
    rule, = _rules(FRONTIERS)
    rule.remove_labels = ["difficulty: easy", "absent"]
    labels = {"paper to curate", "difficulty: easy"}
    assert apply(api.client(), "o/r", 7, rule, labels) == []
    kinds = [(m, p.rsplit("/", 1)[-1]) for m, p, _ in api.calls]
    assert kinds == [("POST", "labels"), ("DELETE", "difficulty: easy"), ("POST", "comments"), ("PATCH", "7")]
    assert api.calls[0][2] == {"labels": ["not curating"]}
    assert "<!-- triage-rule: frontiers -->" in api.calls[2][2]["body"] and "Not now." in api.calls[2][2]["body"]
    assert api.calls[3][2] == {"state": "closed", "state_reason": "not_planned"}
    assert labels == {"paper to curate", "not curating"}


def test_apply_reports_failures_and_carries_on():
    api = _Api(status=500)
    warnings = apply(api.client(), "o/r", 7, _rules(FRONTIERS)[0], set())
    assert len(warnings) == 3 and len(api.calls) >= 3


def _main_with(monkeypatch, comments, rules, later_comments=None, journal="Gut"):
    api = _Api()
    api.comments = comments
    if later_comments is not None:
        api.comment_lists = [comments, later_comments]
    api.issue = {"labels": [{"name": "paper to curate"}], "user": {"type": "User"}, "title": "[Study]: x",
                 "body": "### The Digital Object Identifier (DOI)\n\n10.1000/x\n"}
    monkeypatch.setattr(triage, "gh", api.client)
    monkeypatch.setattr(triage, "load_rules", lambda names: rules)
    monkeypatch.setattr(triage, "load_export", lambda: None)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    seen = {}

    def fake_triage_doi(doi, model, **kw):
        seen["rules"] = kw.get("rules")
        p = _paper(doi=doi, journal=journal)
        return p, {}, {}, comment(p, _answer(), "m", GROUPS)
    monkeypatch.setattr(triage, "triage_doi", fake_triage_doi)
    assert triage.main(["--issue", "7", "--post", "--force"]) == 0
    api.seen = seen
    return api.calls


def test_main_applies_rules_and_records_them(monkeypatch):
    calls = _main_with(monkeypatch, [], _rules(FRONTIERS, WOMEN))
    posted = next(b["body"] for m, p, b in calls if m == "POST" and p.endswith("/comments"))
    assert applied_rules(posted) == {"women"}
    assert ("POST", "/repos/waldronlab/BugSigDBcuration/issues/7/labels", {"labels": ["Women Health"]}) in calls
    assert not any(m == "PATCH" and p.endswith("/issues/7") for m, p, _ in calls)  # not closed


def test_rerun_keeps_applied_rules_and_does_not_repeat_them(monkeypatch):
    old = with_applied(MARKER + "\n<!-- source: jats -->\nold", {"women", "retired-rule"})
    calls = _main_with(monkeypatch, [{"id": 1, "body": old, "user": {"login": triage.COMMENT_LOGIN}}],
                       _rules(WOMEN))
    edited = next(b["body"] for m, p, b in calls if m == "PATCH" and p.endswith("/comments/1"))
    assert applied_rules(edited) == {"women", "retired-rule"}
    assert not any(b == {"labels": ["Women Health"]} for _, _, b in calls)


def test_existing_issue_gets_rules_for_existing_issues_only(monkeypatch):
    """A rerun or a PDF on an issue triaged before: no skip_llm, and no
    rule marked existing_issues: false."""
    old = MARKER + "\n<!-- source: abstract -->\nold"
    rules = _rules(FRONTIERS, WOMEN)
    calls = _main_with(monkeypatch, [{"id": 1, "body": old, "user": {"login": triage.COMMENT_LOGIN}}],
                       rules, journal="Frontiers in Microbiology")
    edited = next(b["body"] for m, p, b in calls if m == "PATCH" and p.endswith("/comments/1"))
    assert applied_rules(edited) == {"women"}
    assert not any(m == "PATCH" and p.endswith("/issues/7") for m, p, _ in calls)  # not closed


def test_new_issue_gets_skip_llm_rules(monkeypatch):
    rules = _rules(FRONTIERS, WOMEN)

    calls = _main_with(monkeypatch, [], rules, journal="Frontiers in Microbiology")
    assert ("PATCH", "/repos/waldronlab/BugSigDBcuration/issues/7",
            {"state": "closed", "state_reason": "not_planned"}) in calls


def test_rules_recorded_during_the_run_are_not_repeated(monkeypatch):
    """The rules workflow recorded a rule while the triage was running."""
    old = MARKER + "\n<!-- source: abstract -->\nold"
    later = with_applied(old, {"women"})
    calls = _main_with(monkeypatch, [{"id": 1, "body": old, "user": {"login": triage.COMMENT_LOGIN}}],
                       _rules(WOMEN),
                       later_comments=[{"id": 1, "body": later, "user": {"login": triage.COMMENT_LOGIN}}])
    edited = next(b["body"] for m, p, b in calls if m == "PATCH" and p.endswith("/comments/1"))
    assert applied_rules(edited) == {"women"}
    assert not any(b == {"labels": ["Women Health"]} for _, _, b in calls)


def test_crlf_comment():
    body = with_applied(comment(_paper(), _answer(), "m", GROUPS), {"women"}).replace("\n", "\r\n")
    assert applied_rules(body) == {"women"}
    assert facts_from_comment(body, GROUPS)["disease_groups"] == ["Women Health"]
    assert with_applied(body, {"women", "x"}).count("rules-applied") == 1


def test_invalid_rules_file_stops_triage(monkeypatch, capsys):
    def broken(names):
        raise RulesError("bad")
    api = _Api()
    api.comments, api.issue = [], {"labels": [{"name": "paper to curate"}], "user": {"type": "User"},
                                   "body": "### The Digital Object Identifier (DOI)\n\n10.1000/x\n"}
    monkeypatch.setattr(triage, "gh", api.client)
    monkeypatch.setattr(triage, "load_rules", broken)
    monkeypatch.setattr(triage, "load_export", lambda: None)
    monkeypatch.setattr(triage, "triage_doi", lambda doi, model, **kw: (
        _paper(doi=doi), {}, {}, comment(_paper(doi=doi), _answer(), "m", GROUPS)))
    assert triage.main(["--issue", "7", "--post", "--force"]) == 1
    assert "::error file=triage-rules.yml::bad" in capsys.readouterr().out
    assert not [c for c in api.calls if c[0] != "GET"]


# --- Backfill ---------------------------------------------------------------


def _backfill(monkeypatch, argv, rules, issues):
    api = _Api()
    monkeypatch.setattr(apply_rules, "gh", api.client)
    monkeypatch.setattr(apply_rules, "load_rules", lambda names: rules)
    monkeypatch.setattr(apply_rules, "open_issues", lambda api, repo, number=None: issues)
    api.comment_bodies = {c["id"]: c["body"] for it in issues for c in it["comments"]}
    return apply_rules.main(argv), api.calls


def _issue(n, body, labels=("paper to curate",)):
    return {"number": n, "body": "", "labels": set(labels),
            "comments": [{"id": 100 + n, "body": body, "user": {"login": triage.COMMENT_LOGIN}}]}


def test_backfill(monkeypatch, capsys):
    women = comment(_paper(), _answer(), "m", GROUPS)
    issues = [_issue(1, women), _issue(2, with_applied(women, {"women"})),
              _issue(3, comment(_paper(), _answer(["CRC"]), "m", GROUPS)),
              {"number": 4, "body": "", "labels": set(), "comments": []}]
    rules = _rules(FRONTIERS, WOMEN)

    code, calls = _backfill(monkeypatch, ["--dry-run", "--all-rules"], rules, issues)
    out = capsys.readouterr().out
    assert code == 0 and not [c for c in calls if c[0] != "GET"]
    assert "frontiers: would apply to 3 issue(s)" in out and "women: would apply to 1 issue(s)" in out
    assert "1 have no triage comment" in out

    code, calls = _backfill(monkeypatch, [], rules, issues)
    out = capsys.readouterr().out
    assert code == 0 and "frontiers: existing_issues is false" in out
    writes = [(m, p) for m, p, _ in calls if m != "GET"]
    assert writes == [("PATCH", "/repos/waldronlab/BugSigDBcuration/issues/comments/101"),
                      ("POST", "/repos/waldronlab/BugSigDBcuration/issues/1/labels")]
    assert applied_rules(next(b for m, _, b in calls if m == "PATCH")["body"]) == {"women"}


def test_backfill_does_not_overwrite_a_newer_comment(monkeypatch, capsys):
    women = comment(_paper(), _answer(), "m", GROUPS)
    api = _Api()
    newer = with_applied(women.replace("Host:** human", "Host:** animal"), {"women"})
    api.comment_bodies = {101: newer}
    monkeypatch.setattr(apply_rules, "gh", api.client)
    monkeypatch.setattr(apply_rules, "load_rules", lambda names: _rules(WOMEN))
    monkeypatch.setattr(apply_rules, "open_issues", lambda api, repo, number=None: [_issue(1, women)])
    assert apply_rules.main([]) == 0
    assert not [c for c in api.calls if c[0] != "GET"]  # already done, per the newer comment


def test_backfill_all_rules_needs_dry_run(monkeypatch):
    with pytest.raises(SystemExit):
        _backfill(monkeypatch, ["--all-rules"], _rules(WOMEN), [])


def test_graphql_issues_are_read(monkeypatch):
    page = {"data": {"repository": {"issues": {
        "pageInfo": {"hasNextPage": False, "endCursor": None},
        "nodes": [{"number": 5, "body": "b", "labels": {"nodes": [{"name": "paper to curate"}]},
                   "comments": {"totalCount": 1, "nodes": [
                       {"fullDatabaseId": "3600000000", "body": MARKER, "author": {"login": "github-actions"}}]}}],
    }}}}
    client = httpx.Client(base_url="https://api.github.com",
                          transport=httpx.MockTransport(lambda r: httpx.Response(200, json=page)))
    issues = apply_rules.open_issues(client, "o/r")
    assert issues[0]["comments"][0] == {"id": 3600000000, "body": MARKER, "user": {"login": triage.COMMENT_LOGIN}}
    assert triage.find_triage(issues[0]["comments"])["id"] == 3600000000


def test_rule_dataclass_defaults():
    r = Rule(name="x", when={"journal": ["J"]}, add_labels=["L"])
    assert r.existing_issues and not r.skip_llm and r.bibliographic()
