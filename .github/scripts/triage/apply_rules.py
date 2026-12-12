"""Apply triage-rules.yml to open `paper to curate` issues that already have
a triage comment, from what that comment says: no LLM, no paper retrieval.

Usage:
  apply_rules.py --check        only check that triage-rules.yml is valid
  apply_rules.py --dry-run      say what would be done
  apply_rules.py                do it
Options:
  --all-rules   also rules with existing_issues: false (for a dry run that
                counts what they would do to past issues)
  --issue N     only this issue

Rules act on an issue once; the triage comment records which have. Issues
with no triage comment are left alone (a /triage there applies the rules).

Environment: GITHUB_TOKEN, GITHUB_REPOSITORY.
"""

from __future__ import annotations

import argparse
import collections
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from render import parse_doi  # noqa: E402
from rules import (  # noqa: E402
    RulesError, applied_rules, apply, describe, due, facts_from_comment, labels_used,
    load_rules, with_applied)
from triage import (  # noqa: E402
    COMMENT_LOGIN, DEFAULT_REPO, LABEL, disease_groups, find_triage, gh, list_comments)

PAGE = 25
QUERY = """
query($owner: String!, $name: String!, $label: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    issues(first: %d, after: $after, states: OPEN, labels: [$label],
           orderBy: {field: CREATED_AT, direction: ASC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number body
        labels(first: 100) { nodes { name } }
        comments(first: 100) {
          totalCount
          nodes { fullDatabaseId body author { login } }
        }
      }
    }
  }
}""" % PAGE


def _login(author: dict | None) -> str:
    login = (author or {}).get("login") or ""
    # GraphQL gives bots' logins without "[bot]"
    return COMMENT_LOGIN if login == COMMENT_LOGIN.removesuffix("[bot]") else login


def open_issues(api, repo: str, number: int | None = None) -> list[dict]:
    """Open `paper to curate` issues: {"number", "body", "labels", "comments"},
    comments shaped as the REST API gives them."""
    if number:
        r = api.get(f"/repos/{repo}/issues/{number}")
        r.raise_for_status()
        it = r.json()
        labels = {lab["name"] for lab in it.get("labels", [])}
        if it.get("state") != "open" or LABEL not in labels:
            return []
        return [{"number": number, "body": it.get("body") or "", "labels": labels,
                 "comments": list_comments(api, repo, number)}]
    owner, name = repo.split("/")
    out, after = [], None
    while True:
        r = api.post("/graphql", json={"query": QUERY, "variables": {
            "owner": owner, "name": name, "label": LABEL, "after": after}})
        r.raise_for_status()
        data = r.json()
        if data.get("errors"):
            raise RuntimeError(f"GraphQL: {data['errors']}")
        issues = data["data"]["repository"]["issues"]
        for n in issues["nodes"]:
            if n["comments"]["totalCount"] > len(n["comments"]["nodes"]):
                comments = list_comments(api, repo, n["number"])
            else:
                comments = [{"id": int(c["fullDatabaseId"]), "body": c["body"] or "",
                             "user": {"login": _login(c["author"])}} for c in n["comments"]["nodes"]]
            out.append({"number": n["number"], "body": n["body"] or "",
                        "labels": {lab["name"] for lab in n["labels"]["nodes"]},
                        "comments": comments})
        if not issues["pageInfo"]["hasNextPage"]:
            return out
        after = issues["pageInfo"]["endCursor"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPO))
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--all-rules", action="store_true")
    ap.add_argument("--issue", type=int)
    args = ap.parse_args(argv)

    names = [g["name"] for g in disease_groups()]
    try:
        rules = load_rules(names)
    except RulesError as e:
        print(f"::error file=triage-rules.yml::{e}")
        return 1
    print(f"triage-rules.yml: {len(rules)} rule(s): {', '.join(r.name for r in rules) or 'none'}")
    if args.check:
        try:  # a typo would make GitHub create a new label
            r = gh().get(f"/repos/{args.repo}/labels", params={"per_page": 100})
            r.raise_for_status()
            have = {lab["name"] for lab in r.json()}
            for lab in sorted(labels_used(rules) - have):
                print(f"::warning file=triage-rules.yml::label '{lab}' does not exist yet; "
                      "the first rule to add it will create it")
        except Exception as e:  # noqa: BLE001  (the check of the file itself passed)
            print(f"Could not list the repository's labels: {e}")
        return 0
    if args.all_rules and not args.dry_run:
        ap.error("--all-rules is for dry runs; set existing_issues: true in the file instead")
    if not rules:
        return 0

    api = gh()
    issues = open_issues(api, args.repo, args.issue)
    tally, no_triage, failed = collections.Counter(), [], 0

    def due_for(triage: dict, it: dict):
        """(body, rules done, rules due) for this triage comment, or None."""
        body = triage.get("body") or ""
        facts = facts_from_comment(body, names)
        facts["doi"] = facts["doi"] or parse_doi(it["body"]) or ""
        done = applied_rules(body)
        todo = due(rules, facts, done, existing_only=not args.all_rules)
        return (body, done, todo) if todo else None

    for it in issues:
        triage = find_triage(it["comments"])
        if triage is None:
            no_triage.append(it["number"])
            continue
        found = due_for(triage, it)
        if found and not args.dry_run:
            # The list may be minutes old: a triage may have changed the
            # comment since, and must not be overwritten with the old text
            r = api.get(f"/repos/{args.repo}/issues/comments/{triage['id']}")
            if r.status_code >= 400:
                print(f"::warning::#{it['number']}: could not read the triage comment "
                      f"({r.status_code}); skipped")
                failed += 1
                continue
            triage = r.json()
            found = due_for(triage, it)
        if not found:
            continue
        body, done, todo = found
        for r in todo:
            tally[r.name] += 1
            print(f"#{it['number']}: {r.name}: {describe(r)}")
        if args.dry_run:
            continue
        # Record first, so a failure part-way never makes a rule act twice
        rec = api.patch(f"/repos/{args.repo}/issues/comments/{triage['id']}",
                        json={"body": with_applied(body, done | {r.name for r in todo})})
        if rec.status_code >= 400:
            print(f"::warning::#{it['number']}: could not record the rules ({rec.status_code}); skipped")
            failed += 1
            continue
        labels = set(it["labels"])
        for r in todo:
            for w in apply(api, args.repo, it["number"], r, labels):
                print(f"::warning::#{it['number']}: {w}")
                failed += 1

    verb = "would apply" if args.dry_run else "applied"
    print(f"\n{len(issues)} open '{LABEL}' issues; {len(no_triage)} have no triage comment "
          "and were left alone.")
    for r in rules:
        if r.name in tally:
            print(f"{r.name}: {verb} to {tally[r.name]} issue(s) ({describe(r)})")
        elif not r.existing_issues and not args.all_rules:
            print(f"{r.name}: existing_issues is false; new issues only")
        else:
            print(f"{r.name}: nothing to do")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
