"""Rules from triage-rules.yml: mechanical actions on `paper to curate`
issues, decided from facts the triage comment already gives (journal, DOI,
host, disease groups, ...), so they never need the LLM again.

Each rule acts on an issue once. The names of the rules applied are kept in
a hidden line of the triage comment, which a /triage rerun carries over, so
a label someone removes, or an issue someone reopens, stays that way.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import yaml

from render import clean, difficulty_label, triage_source

RULES_FILE = Path(__file__).resolve().parents[3] / "triage-rules.yml"

# Conditions on the paper's details, known before any model call; only
# these may decide skip_llm
BIBLIOGRAPHIC = {"journal", "journal_regex", "doi_prefix", "year"}
FROM_TRIAGE = {"disease_groups", "host", "difficulty", "source"}
CONDITIONS = BIBLIOGRAPHIC | FROM_TRIAGE
ACTIONS = {"add_labels", "remove_labels", "comment", "close", "skip_llm"}
CLOSE_REASONS = {"not_planned", "completed"}
ALLOWED = {
    "host": {"human", "animal", "other", "unclear"},
    "difficulty": {"easy", "medium", "hard", "unknown"},
    "source": {"jats", "pdf", "abstract", "attachment", "bugsigdb", "none"},
}
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,59}$")
APPLIED_RE = re.compile(r"^<!-- rules-applied: ([a-z0-9, -]*) -->$", re.M)
RULE_COMMENT = "<!-- triage-rule: {} -->"


class RulesError(ValueError):
    pass


@dataclass
class Rule:
    name: str
    when: dict[str, list[str]]
    add_labels: list[str] = field(default_factory=list)
    remove_labels: list[str] = field(default_factory=list)
    comment: str = ""
    close: str = ""  # "", "not_planned" or "completed"
    skip_llm: bool = False
    existing_issues: bool = True

    def matches(self, facts: dict) -> bool:
        return all(_holds(k, v, facts) for k, v in self.when.items())

    def bibliographic(self) -> bool:
        return set(self.when) <= BIBLIOGRAPHIC


# --- Loading ----------------------------------------------------------------


def _strings(where: str, v) -> list[str]:
    if isinstance(v, (str, int)) and not isinstance(v, bool):
        v = [v]
    if not isinstance(v, list) or not v or not all(
            isinstance(x, (str, int)) and not isinstance(x, bool) and str(x).strip() for x in v):
        raise RulesError(f"{where}: give a value or a list of values")
    return [str(x).strip() for x in v]


def parse_rules(data, group_names: list[str]) -> list[Rule]:
    if data is None:
        return []
    if not isinstance(data, dict) or set(data) - {"rules"}:
        raise RulesError("the file should have one key, `rules:`, holding a list of rules")
    raw = data.get("rules") or []
    if not isinstance(raw, list):
        raise RulesError("`rules:` should be a list")
    rules, seen = [], set()
    for i, r in enumerate(raw, 1):
        if not isinstance(r, dict):
            raise RulesError(f"rule {i}: should be a mapping with name, when and then")
        name = str(r.get("name") or "")
        where = f"rule {i} ({name or 'no name'})"
        if not NAME_RE.match(name):
            raise RulesError(f"{where}: name should be lower case letters, digits and -")
        if name in seen:
            raise RulesError(f"{where}: another rule has this name")
        seen.add(name)
        if extra := set(r) - {"name", "when", "then", "existing_issues"}:
            raise RulesError(f"{where}: unknown key(s) {sorted(extra)}")
        when, then = r.get("when"), r.get("then")
        if not isinstance(when, dict) or not when:
            raise RulesError(f"{where}: `when:` should give at least one condition")
        if not isinstance(then, dict) or not then:
            raise RulesError(f"{where}: `then:` should give at least one action")
        if bad := set(when) - CONDITIONS:
            raise RulesError(f"{where}: unknown condition(s) {sorted(bad)}; use {sorted(CONDITIONS)}")
        if bad := set(then) - ACTIONS:
            raise RulesError(f"{where}: unknown action(s) {sorted(bad)}; use {sorted(ACTIONS)}")
        conds = {k: _strings(f"{where}, {k}", v) for k, v in when.items()}
        for k, vals in conds.items():
            allowed = set(group_names) if k == "disease_groups" else ALLOWED.get(k)
            if allowed and (bad := [x for x in vals if x not in allowed]):
                raise RulesError(f"{where}, {k}: {bad} not among {sorted(allowed)}")
            if k == "journal_regex":
                for x in vals:
                    try:
                        re.compile(x)
                    except re.error as e:
                        raise RulesError(f"{where}, journal_regex {x!r}: {e}") from None
            if k == "doi_prefix" and (bad := [x for x in vals if not x.startswith("10.")]):
                raise RulesError(f"{where}, doi_prefix: {bad} should start with 10.")
        close = then.get("close") or ""
        if close not in CLOSE_REASONS | {""}:
            raise RulesError(f"{where}, close: should be one of {sorted(CLOSE_REASONS)}, or left out")
        comment = then.get("comment") or ""
        if not isinstance(comment, str):
            raise RulesError(f"{where}, comment: should be text")
        skip_llm = then.get("skip_llm", False)
        existing = r.get("existing_issues", True)
        for k, v in (("skip_llm", skip_llm), ("existing_issues", existing)):
            if not isinstance(v, bool):
                raise RulesError(f"{where}, {k}: should be true or false")
        rule = Rule(
            name=name, when=conds,
            add_labels=_strings(f"{where}, add_labels", then["add_labels"]) if "add_labels" in then else [],
            remove_labels=_strings(f"{where}, remove_labels", then["remove_labels"])
            if "remove_labels" in then else [],
            comment=comment.strip(), close=close, skip_llm=skip_llm, existing_issues=existing,
        )
        if skip_llm and not rule.bibliographic():
            raise RulesError(f"{where}: skip_llm is decided before the LLM is asked, so its "
                             f"conditions can only be {sorted(BIBLIOGRAPHIC)}")
        if not (rule.add_labels or rule.remove_labels or rule.comment or rule.close or skip_llm):
            raise RulesError(f"{where}: `then:` does nothing")
        rules.append(rule)
    return rules


def load_rules(group_names: list[str], path: Path = RULES_FILE) -> list[Rule]:
    """The rules, [] when there is no file. Raises RulesError if the file is
    not valid."""
    if not path.exists():
        return []
    try:
        data = yaml.safe_load(path.read_text())
    except yaml.YAMLError as e:
        raise RulesError(f"not valid YAML: {e}") from None
    return parse_rules(data, group_names)


# --- Facts ------------------------------------------------------------------


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().casefold()


def _holds(cond: str, values: list[str], facts: dict) -> bool:
    if cond == "journal":
        j = _norm(facts.get("journal") or "")
        return bool(j) and j in {_norm(clean(v, 100)) for v in values}
    if cond == "journal_regex":
        j = facts.get("journal") or ""
        return bool(j) and any(re.search(v, j, re.I) for v in values)
    if cond == "doi_prefix":
        doi = (facts.get("doi") or "").lower()
        return any(doi.startswith(v.lower() if "/" in v else v.lower() + "/") for v in values)
    if cond == "disease_groups":
        return bool(set(values) & set(facts.get("disease_groups") or []))
    return (facts.get(cond) or "") in values  # year, host, difficulty, source


def facts_from_paper(paper) -> dict:
    """The bibliographic facts, as the comment will give them."""
    return {
        "journal": clean(paper.journal, 100),
        "doi": paper.doi,
        "year": paper.year if re.fullmatch(r"\d{4}", paper.year or "") else "",
    }


def _groups(text: str, names: list[str]) -> list[str]:
    """Split "A, B" into known group names; names may contain commas."""
    out, rest = [], text.strip()
    by_length = sorted(names, key=len, reverse=True)
    while rest:
        name = next((n for n in by_length if rest.startswith(n)
                     and (len(rest) == len(n) or rest[len(n):].startswith(", "))), None)
        if name is None:
            break
        out.append(name)
        rest = rest[len(name) + 2:]
    return out


def _lf(body: str) -> str:
    """A comment edited in the web page may have CRLF line ends."""
    return (body or "").replace("\r\n", "\n")


def facts_from_comment(body: str, group_names: list[str]) -> dict:
    """What a triage comment says about the paper. Facts it does not give
    are "" (or [] for disease groups), and no condition on them holds."""
    body = _lf(body)
    lines = (body or "").splitlines()
    facts = {"journal": "", "doi": "", "year": "", "host": "", "disease_groups": [],
             "difficulty": "", "source": ""}
    for i, line in enumerate(lines):
        m = re.match(r"^DOI: `([^`]+)`", line)
        if m:
            facts["doi"] = m.group(1)
            prev = lines[i - 1] if i else ""
            if prev and not prev.startswith(("**", "Title not found", "### ")):
                for part in prev.lstrip("\\").split(" · "):
                    if re.fullmatch(r"\*[^*]+\*", part):
                        facts["journal"] = part[1:-1]
                    elif re.fullmatch(r"\d{4}", part):
                        facts["year"] = part
            break
    m = re.search(r"^\*\*Host:\*\* (\w+)$", body or "", re.M)
    if m:
        facts["host"] = m.group(1)
    m = re.search(r"^\*\*Disease groups:\*\* (.*)$", body or "", re.M)
    if m:
        facts["disease_groups"] = _groups(m.group(1), group_names)
    facts["difficulty"] = difficulty_label(body).removeprefix("difficulty: ")
    source = triage_source(body)[0]
    facts["source"] = source if source in ALLOWED["source"] else ""
    return facts


# --- Applied rules, kept in the triage comment ------------------------------


def applied_rules(body: str) -> set[str]:
    m = APPLIED_RE.search(_lf(body))
    return {x.strip() for x in m.group(1).split(",") if x.strip()} if m else set()


def with_applied(body: str, names: set[str]) -> str:
    """The comment with its hidden line listing these rules (none: no line),
    after its other hidden lines (marker, source), where readers never see it."""
    lines = [ln for ln in _lf(body).split("\n") if not APPLIED_RE.fullmatch(ln)]
    if names:
        k = 0
        while k < len(lines) and lines[k].startswith("<!-- "):
            k += 1
        lines.insert(k, f"<!-- rules-applied: {', '.join(sorted(names))} -->")
    return "\n".join(lines)


def due(rules: list[Rule], facts: dict, done: set[str], existing_only: bool = False) -> list[Rule]:
    """Rules that match and have not acted on this issue yet."""
    return [r for r in rules if r.name not in done and (r.existing_issues or not existing_only)
            and r.matches(facts)]


# --- Actions ----------------------------------------------------------------


def rule_comment(rule: Rule, repo: str) -> str:
    return (f"{RULE_COMMENT.format(rule.name)}\n{rule.comment}\n\n"
            f"<sub>Rule `{rule.name}` in [triage-rules.yml](https://github.com/{repo}/blob/main/"
            "triage-rules.yml), "
            "applied by the triage workflow.</sub>\n")


def labels_used(rules: list[Rule]) -> set[str]:
    return {x for r in rules for x in r.add_labels + r.remove_labels}


def describe(rule: Rule) -> str:
    parts = []
    if rule.add_labels:
        parts.append("add " + ", ".join(f"'{x}'" for x in rule.add_labels))
    if rule.remove_labels:
        parts.append("remove " + ", ".join(f"'{x}'" for x in rule.remove_labels))
    if rule.comment:
        parts.append("comment")
    if rule.close:
        parts.append(f"close as {rule.close.replace('_', ' ')}")
    return "; ".join(parts) or "no action on the issue"


def apply(api, repo: str, number: int, rule: Rule, labels: set[str]) -> list[str]:
    """Carry out a rule's actions on an issue whose labels are `labels`
    (updated in place). Returns warnings; one failing action does not stop
    the others."""
    warnings = []

    def attempt(what, fn, missing_ok=False):
        try:
            r = fn()
            if not (missing_ok and r.status_code == 404):
                r.raise_for_status()
            return r
        except Exception as e:  # noqa: BLE001
            warnings.append(f"rule {rule.name}: could not {what}: {e}")
            return None

    add = [x for x in rule.add_labels if x not in labels]
    if add:
        r = attempt("add labels", lambda: api.post(
            f"/repos/{repo}/issues/{number}/labels", json={"labels": add}))
        if r is not None:
            labels |= set(add)
    for lab in rule.remove_labels:
        if lab in labels:
            r = attempt(f"remove label {lab}", lambda lab=lab: api.delete(
                f"/repos/{repo}/issues/{number}/labels/{quote(lab, safe='')}"), missing_ok=True)
            labels.discard(lab)
    if rule.comment:
        attempt("comment", lambda: api.post(
            f"/repos/{repo}/issues/{number}/comments", json={"body": rule_comment(rule, repo)}))
    if rule.close:
        attempt("close the issue", lambda: api.patch(
            f"/repos/{repo}/issues/{number}", json={"state": "closed", "state_reason": rule.close}))
    return warnings
