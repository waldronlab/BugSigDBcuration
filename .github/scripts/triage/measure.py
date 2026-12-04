"""Measure the triage script against curated BugSigDB studies (issue #2220).

Not used by the workflow. Run locally:

  measure.py sample --dump full_dump.csv --out sample.jsonl [--per-band 15]
  measure.py run --sample sample.jsonl --out results-haiku.jsonl --model claude-haiku-5-5
  measure.py run ... --no-llm            (retrieval only, no API key needed)
  measure.py report results-haiku.jsonl [--price-in 1 --price-out 5]

`run` resumes: studies already in --out are skipped.

`run --local-papers papers.tsv --store DIR` reads full text already on disk
(e.g. fetched by the BugSigDB curator dashboard) instead of fetching it.
papers.tsv is tab-separated without a header: doi, pmcid, role
(article_xml or article_pdf), acquisition, sha256; files are at
DIR/<sha256[:2]>/<sha256>.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import random
import re
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

BANDS = [(1, 1, "1"), (2, 3, "2-3"), (4, 9, "4-9"), (10, 10**6, "10+")]

# Rough keyword mapping from BugSigDB conditions to the disease groups, as in
# the table in issue #2220. Used only to score the model.
GROUP_KEYWORDS = {
    "CRC": r"colorectal|colon cancer|rectal cancer|colorectal adenoma|colon adenoma",
    "Women Health": r"polycystic ovary|pcos|papillomavirus|hpv|pregnan|endometriosis|bacterial vaginosis|preterm|gestational|vagin|cervical intraepithelial|menopaus|infertil|miscarriage|preeclampsia",
    "MASLD": r"fatty liver|nafld|nash|steatohepatitis|masld|mash|steatosis",
    "Cancer (other than CRC)": r"cancer|carcinoma|tumou?r|neoplasm|lymphoma|leukemia|melanoma|chemotherapy|immunotherapy|adenoma",
    "Metabolic": r"obes|diabet|body mass index|\bbmi\b|lipid|cholesterol|metabolic syndrome|insulin|glucose|triglycer|overweight|adipos",
    "Neurological and psychiatric": r"parkinson|alzheimer|schizophren|autis|depress|bipolar|anxiety|multiple sclerosis|epilep|dementia|cognitive|adhd|attention deficit|stroke|migraine|neuro|psychiatr|mental",
    "Infectious disease": r"covid|sars-cov|hiv|tuberculosis|infection|infectious|sepsis|malaria|hepatitis b|hepatitis c|influenza|helicobacter|clostridi|cholera|virus|viral",
    "Gastrointestinal": r"irritable bowel|\bibs\b|crohn|ulcerative colitis|inflammatory bowel|constipation|diarrh|celiac|coeliac|gastritis|necrotizing enterocolitis|pancreatitis|cirrhosis|gastro",
    "Autoimmune, allergic and skin": r"rheumatoid|allerg|eczema|atopic|dermatitis|psoriasis|graves|lupus|ankylosing|spondyl|autoimmun|acne|rosacea|hashimoto|sjogren|vitiligo|urticaria|type 1 diabetes",
    "Oral and dental": r"periodont|gingiv|caries|oral|dental|tooth|peri-implant",
    "Respiratory": r"asthma|copd|chronic obstructive|cystic fibrosis|pneumon|bronchi|respiratory|lung disease",
    "Cardiovascular": r"hypertension|blood pressure|coronary|cardiovascular|heart|atheroscl|stroke|myocard|atrial",
    "Kidney and urinary": r"kidney|renal|urinary|nephr|bladder|kidney stone|urolith|dialysis",
    "Diet and nutrition": r"diet|nutri|breastfeed|breast milk|feeding|fiber|fibre|fasting|food|vitamin|probiotic|supplement|formula",
    "Medication and treatment": r"antibiotic|antimicrobial|drug|treatment|therapy|metformin|proton pump|medication|surgery|transplant",
    "Lifestyle, environment and demographics": r"\bage\b|aging|ageing|smok|ethnic|socioeconomic|air pollution|exercise|physical activity|sex\b|gender|urban|rural|geograph|alcohol|sleep|delivery mode|caesarean|cesarean|birth mode|country|season",
}


def groups_for(conditions: set[str]) -> set[str]:
    out = set()
    for c in conditions:
        c = c.lower()
        hit = False
        for g, pat in GROUP_KEYWORDS.items():
            if re.search(pat, c):
                out.add(g)
                hit = True
        if not hit and c not in ("na", ""):
            out.add("Other")
    if "CRC" in out:
        # CRC and its adenomas are not "Cancer (other than CRC)" unless another cancer appears
        others = [c for c in conditions if re.search(GROUP_KEYWORDS["Cancer (other than CRC)"], c.lower())
                  and not re.search(GROUP_KEYWORDS["CRC"], c.lower())]
        if not others:
            out.discard("Cancer (other than CRC)")
    return out


def location_kinds(source: str) -> set[str]:
    kinds = set()
    for piece in re.split(r",|;|\band\b|&", source or ""):
        s = piece.strip().lower()
        if not s or s == "na":
            continue
        if re.search(r"supp|additional file|appendix|\bs\d|extended data|online resource|esm", s):
            kinds.add("supplement")
        elif re.search(r"fig", s):
            kinds.add("main_figure")
        elif re.search(r"tab", s):
            kinds.add("main_table")
        elif re.search(r"text|result", s):
            kinds.add("text")
    return kinds


def band_of(n: int) -> str:
    for lo, hi, name in BANDS:
        if lo <= n <= hi:
            return name
    return "0"


# --- Sample -----------------------------------------------------------------


def read_dump(path: str) -> list[dict]:
    text = Path(path).read_text(encoding="utf-8")
    if text.startswith("#"):
        text = text.split("\n", 1)[1]
    return list(csv.DictReader(io.StringIO(text)))


def truth_by_study(rows: list[dict]) -> dict:
    studies: dict = defaultdict(lambda: {
        "experiments": defaultdict(set), "signatures": 0, "states": set(),
        "hosts": set(), "conditions": set(), "sources": set(),
    })
    for r in rows:
        s = studies[r["Study"]]
        s["doi"], s["pmid"], s["title"] = r["DOI"], r["PMID"], r["Title"]
        if r["Review state"] != "NA":
            s["states"].add(r["Review state"])
        exp = s["experiments"][r["Experiment"]]
        if r["Signature page name"] not in ("", "NA"):
            s["signatures"] += 1
            exp.add(r["Abundance in Group 1"])
            s["sources"].add(r["Source"])
        s["hosts"].add(r["Host species"])
        s["conditions"].add(r["Condition"])
    out = {}
    for study, s in studies.items():
        dirs = []
        for d in s["experiments"].values():
            d = d - {"NA", ""}
            dirs.append("both" if len(d) == 2 else (next(iter(d)) if d else "none"))
        hosts = s["hosts"] - {"NA", "Not specified", ""}
        host = "human" if hosts == {"Homo sapiens"} else ("animal" if hosts and "Homo sapiens" not in hosts else ("mixed" if hosts else "unknown"))
        kinds = set()
        for src in s["sources"]:
            kinds |= location_kinds(src)
        out[study] = {
            "study": study, "doi": s["doi"], "pmid": s["pmid"], "title": s["title"],
            "n_experiments": len(s["experiments"]),
            "n_experiments_with_signatures": sum(1 for d in s["experiments"].values() if d - {"NA", ""}),
            "n_signatures": s["signatures"],
            "directions": dirs, "host": host, "conditions": sorted(s["conditions"] - {"NA"}),
            "groups": sorted(groups_for(s["conditions"] - {"NA"})),
            "location_kinds": sorted(kinds), "states": sorted(s["states"]),
        }
    return out


def cmd_sample(a):
    truth = truth_by_study(read_dump(a.dump))
    eligible = [t for t in truth.values()
                if t["states"] == ["Reviewed"] and t["doi"] not in ("", "NA")]
    rng = random.Random(a.seed)
    picked = []
    for _, _, name in BANDS:
        pool = [t for t in eligible if band_of(t["n_experiments"]) == name]
        picked += rng.sample(pool, min(a.per_band, len(pool)))
    with open(a.out, "w") as f:
        for t in picked:
            f.write(json.dumps(t) + "\n")
    print(f"{len(picked)} studies from {len(eligible)} eligible -> {a.out}")


# --- Run --------------------------------------------------------------------


def load_local(path: str | None) -> dict:
    out: dict = defaultdict(dict)
    if path:
        for line in open(path):
            doi, pmcid, role, _acq, sha = line.rstrip("\n").split("\t")
            out[doi]["pmcid"] = pmcid
            out[doi][role] = sha
    return out


def local_paper(t: dict, entry: dict, store: Path):
    """A Paper from the dashboard's stored files, or None."""
    from retrieve import Paper, parse_jats

    p = Paper(doi=t["doi"], pmid=t.get("pmid", ""), pmcid=entry.get("pmcid", ""),
              title=t.get("title", ""))
    if "article_xml" in entry:
        sha = entry["article_xml"]
        p.text, p.counts = parse_jats((store / sha[:2] / sha).read_bytes())
        p.source = "jats"
        p.notes.append("local JATS")
        return p
    if "article_pdf" in entry:
        sha = entry["article_pdf"]
        p.pdf = (store / sha[:2] / sha).read_bytes()
        p.source = "pdf"
        p.notes.append("local PDF")
        return p
    return None


def cmd_run(a):
    from retrieve import client, fetch_paper
    from triage import ask_with_fallback

    local = load_local(a.local_papers)
    store = Path(a.store) if a.store else None

    done = set()
    if Path(a.out).exists():
        done = {r["study"] for r in map(json.loads, open(a.out)) if "error" not in r}
    http = client()
    anth = None
    if not a.no_llm:
        import anthropic
        anth = anthropic.Anthropic()
    sample = [json.loads(line) for line in open(a.sample)]
    with open(a.out, "a") as f:
        for t in sample:
            if t["study"] in done:
                continue
            rec = dict(t)
            t0 = time.time()
            try:
                entry = local.get(t["doi"].lower())
                p = local_paper(t, entry, store) if entry and store else None
                p = p or fetch_paper(t["doi"], http=http)
                rec.update(source=p.source, notes=p.notes, jats_counts=p.counts,
                           pdf_url=p.pdf_url, unpaywall_url=p.unpaywall_url)
                if not a.no_llm:
                    answer, usage = ask_with_fallback(p, a.model, anth)
                    rec.update(answer=answer, usage=usage)
            except Exception as e:  # keep going; record the failure
                rec["error"] = f"{type(e).__name__}: {e}"[:300]
            rec["seconds"] = round(time.time() - t0, 1)
            f.write(json.dumps(rec) + "\n")
            f.flush()
            print(t["study"], rec.get("source"), rec.get("error", ""), rec["seconds"], file=sys.stderr)


# --- Report -----------------------------------------------------------------


def spearman(x, y):
    if len(x) < 3:
        return float("nan")

    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(v):
            j = i
            while j + 1 < len(v) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2 + 1
            i = j + 1
        return r

    rx, ry = ranks(x), ranks(y)
    mx, my = statistics.mean(rx), statistics.mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    return num / den if den else float("nan")


def pred_signatures(answer):
    return sum(2 if e["direction"] == "both" else 1 for e in answer.get("experiments", []))


def summarise(recs, price_in, price_out):
    from render import difficulty, merged_counts
    from retrieve import Paper

    out = {"n": len(recs)}
    ok = [r for r in recs if "answer" in r]
    out["answered"] = len(ok)
    if not ok:
        return out
    hosts = [r for r in ok if r["host"] in ("human", "animal")]
    out["host_accuracy"] = round(sum(r["answer"]["host"] == r["host"] for r in hosts) / max(1, len(hosts)), 2)
    jac, rec_ = [], []
    for r in ok:
        t, p = set(r["groups"]), set(r["answer"]["disease_groups"])
        if t:
            jac.append(len(t & p) / len(t | p))
            rec_.append(len(t & p) / len(t))
    out["group_jaccard"] = round(statistics.mean(jac), 2) if jac else None
    out["group_recall"] = round(statistics.mean(rec_), 2) if rec_ else None
    full = [r for r in ok if r["source"] != "abstract"]
    out["n_full_text"] = len(full)
    if full:
        # the prompt excludes comparisons without significant taxa
        te = [r.get("n_experiments_with_signatures", r["n_experiments"]) for r in full]
        pe = [len(r["answer"]["experiments"]) for r in full]
        ts = [r["n_signatures"] for r in full]
        ps = [pred_signatures(r["answer"]) for r in full]
        out["experiments_spearman"] = round(spearman(te, pe), 2)
        out["experiments_band_agreement"] = round(sum(band_of(a) == band_of(b) for a, b in zip(te, pe)) / len(full), 2)
        out["experiments_within_1"] = round(sum(abs(a - b) <= 1 for a, b in zip(te, pe)) / len(full), 2)
        out["experiments_median_error"] = statistics.median(b - a for a, b in zip(te, pe))
        out["signatures_spearman"] = round(spearman(ts, ps), 2)
        out["signatures_median_error"] = statistics.median(b - a for a, b in zip(ts, ps))
        lr = []
        for r in full:
            t = set(r["location_kinds"])
            p = {x["kind"] for x in r["answer"]["result_locations"]}
            if t:
                lr.append(len(t & p) / len(t))
        out["location_kind_recall"] = round(statistics.mean(lr), 2) if lr else None
        # Difficulty index vs true experiments
        idx = []
        for r in full:
            p = Paper(doi=r["doi"], source=r["source"], counts=r.get("jats_counts") or {})
            c = merged_counts(p, r["answer"])
            idx.append(difficulty(len(r["answer"]["experiments"]), c["n_figures"] + c["n_tables"],
                                  c["n_supplementary"], c["word_count"])[0])
        out["difficulty_vs_true_experiments_spearman"] = round(spearman(idx, te), 2)
        out["difficulty_distribution"] = {k: sum(1 for i in idx if lo <= i <= hi)
                                          for k, lo, hi in (("easy", 1, 4), ("medium", 5, 6), ("hard", 7, 10))}
    tin = [r["usage"]["input_tokens"] for r in ok]
    tout = [r["usage"]["output_tokens"] for r in ok]
    out["mean_input_tokens"] = round(statistics.mean(tin))
    out["max_input_tokens"] = max(tin)
    out["mean_output_tokens"] = round(statistics.mean(tout))
    out["mean_seconds"] = round(statistics.mean(r["seconds"] for r in ok), 1)
    if price_in is not None and price_out is not None:
        costs = [(i * price_in + o * price_out) / 1e6 for i, o in zip(tin, tout)]
        out["mean_cost_usd"] = round(statistics.mean(costs), 4)
        out["max_cost_usd"] = round(max(costs), 4)
    return out


def cmd_report(a):
    recs = [json.loads(line) for line in open(a.results)]
    report = {"retrieval": {}, "errors": sum(1 for r in recs if "error" in r)}
    for r in recs:
        report["retrieval"][r.get("source", "error")] = report["retrieval"].get(r.get("source", "error"), 0) + 1
    report["all"] = summarise(recs, a.price_in, a.price_out)
    for src in ("jats", "pdf", "abstract"):
        sub = [r for r in recs if r.get("source") == src]
        if sub:
            report[src] = summarise(sub, a.price_in, a.price_out)
    print(json.dumps(report, indent=2))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample")
    s.add_argument("--dump", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--per-band", type=int, default=15)
    s.add_argument("--seed", type=int, default=2220)
    r = sub.add_parser("run")
    r.add_argument("--sample", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--model", default="claude-sonnet-5-5")
    r.add_argument("--no-llm", action="store_true")
    r.add_argument("--local-papers", help="TSV of files fetched by the curator dashboard")
    r.add_argument("--store", help="the dashboard's data/papers directory")
    p = sub.add_parser("report")
    p.add_argument("results")
    p.add_argument("--price-in", type=float, help="USD per million input tokens")
    p.add_argument("--price-out", type=float, help="USD per million output tokens")
    a = ap.parse_args(argv)
    {"sample": cmd_sample, "run": cmd_run, "report": cmd_report}[a.cmd](a)


if __name__ == "__main__":
    main()
