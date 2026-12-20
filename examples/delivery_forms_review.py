"""Replay a frozen two-policy experiment. Labels stay in the scoring process."""

from argparse import ArgumentParser
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs/delivery-forms"
GROUPS = {"names": 12, "tables": 12, "exploration": 8}


def verify_inputs():
    for name in ("policy.sha256", "sample.sha256"):
        for line in (DOCS / name).read_text().splitlines():
            digest, path = line.split()
            if hashlib.sha256((ROOT / path).read_bytes()).hexdigest() != digest:
                raise ValueError(f"changed study file: {path}")


def prepare(cases):
    records = []
    ids = set()
    texts = set()
    for case in cases:
        group = case["group"]
        key = case["id"]
        docs = case["documents"]
        if key in ids or group not in GROUPS or len(docs) != 2:
            raise ValueError("duplicate id, invalid group or wrong document count")
        if len(set(docs.values()) - texts) != 2:
            raise ValueError("a document was reused")
        ids.add(key)
        texts.update(docs.values())
        answers = case["candidates"]
        if len(answers) != 2 or sum(c["supported"] is True for c in answers) != 1:
            raise ValueError("one supported and one unsupported claim required")
        if answers[0]["text"] == answers[1]["text"]:
            raise ValueError("identical candidate text")
        for k in (1, 2):
            for candidate in answers:
                request = {
                    "question": case["question"],
                    "documents": docs,
                    "text": candidate["text"],
                    "citation": candidate["citation"],
                    "k": k,
                }
                if request["citation"] not in docs or case["source"] not in docs:
                    raise ValueError("unknown source")
                if candidate["supported"] and request["citation"] != case["source"]:
                    raise ValueError("bad source label")
                records.append((key, candidate["supported"], request))
    for group, count in GROUPS.items():
        if sum(c["group"] == group for c in cases) != count:
            raise ValueError("unexpected sample size")
    random.Random(703).shuffle(records)
    return records


def predict(requests):
    env = {
        "PATH": os.environ["PATH"],
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    response = subprocess.run(
        [sys.executable, "-m", "examples.delivery_forms_infer"],
        cwd=ROOT,
        env=env,
        input=json.dumps(requests).encode(),
        stdout=subprocess.PIPE,
        check=True,
        timeout=300,
    )
    return json.loads(response.stdout)


def grade(cases, records, predictions):
    grouped = {}
    for (key, supported, req), response in zip(records, predictions, strict=True):
        group = grouped.setdefault((key, req["k"]), {})
        if supported in group:
            raise ValueError("duplicate result")
        for row in response.values():
            ranking = row["ranking"]
            if (
                len(set(ranking)) != req["k"]
                or not set(ranking) <= req["documents"].keys()
            ):
                raise ValueError("invalid retrieval")
            sources = [req["citation"]] if row["answered"] else []
            if row["sources"] != sources or not set(sources) <= set(ranking):
                raise ValueError("unretrieved source accepted")
        group[supported] = response

    report = {}
    for name in GROUPS:
        part = [c for c in cases if c["group"] == name]
        for k in (2, 1):
            results = {}
            for case in part:
                answers = grouped[(case["id"], k)]
                good, bad = answers[True], answers[False]
                ranking = good["base"]["ranking"]
                if any(
                    row["ranking"] != ranking
                    for pair in (good, bad)
                    for row in pair.values()
                ):
                    raise ValueError("retrieval changed between controls")
                results[case["id"]] = {
                    "retrieved": case["source"] in ranking,
                    "positive": good,
                    "negative": bad,
                    "mutation": case["mutation"],
                }
            scores = {}
            for policy in ("base", "forms"):
                accepted = {
                    i for i, r in results.items() if r["positive"][policy]["answered"]
                }
                false = {
                    i for i, r in results.items() if r["negative"][policy]["answered"]
                }
                retrieved = {i for i, r in results.items() if r["retrieved"]}
                scores[policy] = {
                    "pairs": len(part),
                    "retrieved": len(retrieved),
                    "valid_kept": len(accepted),
                    "valid_refused": len(part) - len(accepted),
                    "refused_with_source": len(retrieved - accepted),
                    "false_accepted": len(false),
                    "both_correct": len(accepted - false),
                    "failures": sorted(false | (results.keys() - accepted)),
                }
            lost = sorted(
                i
                for i, r in results.items()
                if r["positive"]["base"]["answered"]
                and not r["positive"]["forms"]["answered"]
            )
            report[f"{name}_k{k}"] = {
                "scores": scores,
                "lost": lost,
                "details": results,
            }
    primary = [report[f"{g}_k2"] for g in ("names", "tables")]
    conditions = {
        "no_false_accepts": all(
            report[f"{g}_k{k}"]["scores"]["forms"]["false_accepted"] == 0
            for g in ("names", "tables")
            for k in (2, 1)
        ),
        "no_grounded_loss": all(not row["lost"] for row in primary),
        "more_complete_pairs": sum(
            row["scores"]["forms"]["both_correct"]
            - row["scores"]["base"]["both_correct"]
            for row in primary
        )
        > 0,
    }
    return {"conditions": conditions, "panels": report}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args()
    verify_inputs()
    from examples.delivery_forms_cases import build

    cases = build()
    records = prepare(cases)
    report = grade(cases, records, predict([request for _, _, request in records]))
    if not args.details:
        for panel in report["panels"].values():
            panel.pop("details")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not all(report["conditions"].values()):
        raise SystemExit("predeclared adoption criteria not met")


if __name__ == "__main__":
    main()
