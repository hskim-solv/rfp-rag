"""Synthetic retrieval lab: eligibility before top-k. No production dependencies.

Run python effective_dates.py. Input order simulates descending relevance.
The example assumes a complete candidate set, inclusive dates, no supersession
rules and already authorized records. It does not measure embedding quality.
"""
from datetime import date
from typing import NamedTuple


class Rule(NamedTuple):
    doc: str
    site: str
    start: date
    end: date | None
    color: str


def decide(ranked, site, day):
    if not site:
        return "clarify", ()
    eligible = [r for r in ranked if r.site == site and r.start <= day
                and (r.end is None or day <= r.end)]
    if not eligible:
        return "missing", ()
    if len({r.color for r in eligible}) > 1:
        return "conflict", tuple(sorted(r.doc for r in eligible))
    return eligible[0].color, (eligible[0].doc,)


if __name__ == "__main__":
    def dec(n):
        return date(2026, 12, n)

    docs = [Rule("C", "east", dec(30), None, "yellow"),
            Rule("B", "main", dec(29), None, "green"),
            Rule("A", "main", dec(1), dec(28), "blue")]
    cases = [("main", dec(28), ("blue", ("A",))),
             ("main", dec(29), ("green", ("B",))),
             ("east", dec(29), ("missing", ())),
             (None, dec(30), ("clarify", ())),
             ("east", dec(30), ("yellow", ("C",)))]
    for limit in (1, len(docs)):
        hits = sum(decide(docs[:limit], s, d) == answer for s, d, answer in cases)
        print(f"Candidates examined: {limit}, correct decisions: {hits}/{len(cases)}")
        if hits != {1: 3, 3: 5}[limit]:
            raise RuntimeError("Boundary behavior changed")
    docs.append(Rule("D", "main", dec(29), None, "white"))
    if decide(docs, "main", dec(29)) != ("conflict", ("B", "D")):
        raise RuntimeError("Conflicting sources require review")
    print("Conflict detected before selecting a single source")
