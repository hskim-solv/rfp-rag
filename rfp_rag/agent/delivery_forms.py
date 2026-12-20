"""Opt-in delivery review for a single named item, a literal row or a receipt term."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from ..providers import TemplateAnswerGenerator
from .delivery import _body
from .nodes import AgentRuntime
from .state import AgentState

# Keep the original characters, leading zeroes and word boundaries in product names.
_LABEL = r"(?:제품|장비|품목|모델|부품)"
_NAME = r"[가-힣a-zA-Z0-9][가-힣a-zA-Z0-9_-]{0,39}?"
_ITEM = rf"(?P<item>{_NAME}(?: +{_NAME}){{0,3}}?)"
_FIELD = r"(?:납기|납품 *(?:기한|시한)|반입 *(?:기한|시한))"
_FIELD_QUESTION = re.compile(
    rf"{_ITEM}(?:의)? *(?P<field>{_FIELD})(?:은|는|가|이|을|를)?"
    r" *(?:어떻게 *되나요|며칠인가요|확인해 *주세요|알려 *주세요)?"
)
_RECEIPT_QUESTION = re.compile(
    rf"{_ITEM}(?:은|는|이|가) *언제까지 *(?:들어와야|반입해야) *(?:하나요|합니까)"
)
_DAYS = r"(?P<count>[0-9]{1,6}) *(?P<unit>영업일|일)"
_EVENT = r"(?:(?P<start>요청 *접수일|계약일|발주일|승인일|착수일) *(?:로)?부터 *)?"
_DURATION = re.compile(_DAYS)
_ACTION = re.compile(
    rf"{_EVENT}{_DAYS} *(?:안|이?내)(?:에)? *(?P<verb>반입|납품)"
    r"(?:한다|합니다|해야 *합니다|하여야 *한다)?"
)
_TERM = re.compile(
    rf"{_ITEM}(?:의)? *(?P<field>{_FIELD})(?:은|는|이|가)? *[：:]? *"
    rf"{_DAYS}(?:입니다|이다|(?:으)?로 *정(?:한다|해졌습니다))?"
)
_SUBJECT = re.compile(rf"{_ITEM}(?:은|는|이|가) +(?P<rest>.+)")
_REFERENCE = re.compile(r" *\[([A-Za-z0-9_.:-]+)\]\.?$")
_INTENT = re.compile(rf"(?:(?<!\w)|(?<=의)){_FIELD}|언제까지 *(?:들어와야|반입해야)")
_QUALIFIER = re.compile(
    r"잠정|미정|미확정|승인 *대기|협의 *중|검토 *중|변경 *예정|취소|정정"
)
_SUBJECT_HEADERS = {
    "품명",
    "품목",
    "품목명",
    "제품명",
    "장비명",
    "모델",
    "모델명",
    "제품코드",
    "품목코드",
}
_AUXILIARY = {"수량", "번호", "순번", "검수기간", "보증기간"}


@dataclass(frozen=True)
class Target:
    name: str
    verb: str


@dataclass(frozen=True)
class Period:
    days: int
    unit: str
    start: str | None = None


def _name(raw: str) -> str:
    words = raw.split()
    # A descriptor in a Korean name can identify the item itself. Only strip
    # labels next to a code, or the explicit "product" prefix on a name.
    if len(words) == 2:
        first, last = words
        if re.fullmatch(_LABEL, first) and last.isascii():
            return last
        if re.fullmatch(_LABEL, last) and first.isascii():
            return first
    if len(words) > 1 and words[0] == "제품":
        return " ".join(words[1:])
    return " ".join(words)


def _verb(field: str) -> str:
    return "반입" if field.startswith("반입") else "납품"


def _target(question: str) -> Target | None:
    text = question.strip().removesuffix("보고서로 저장해줘").rstrip(" ?.")
    text = re.sub(r"^(?:혹시|현재) +", "", text)
    if re.search(r"(?:과|와|및) +|[,/·]", text):
        return None
    if match := _FIELD_QUESTION.fullmatch(text):
        return Target(_name(match["item"]), _verb(match["field"]))
    if match := _RECEIPT_QUESTION.fullmatch(text):
        return Target(_name(match["item"]), "반입")
    return None


def _period(match: re.Match) -> Period:
    start = match.groupdict().get("start")
    return Period(
        int(match["count"]), match["unit"], start.replace(" ", "") if start else None
    )


def _read_sentence(text: str, target: Target, *, answer: bool) -> Period | None:
    """Consume the entire statement. A bare duration is only valid in an answer."""
    text = text.strip().removesuffix(".")
    if match := _TERM.fullmatch(text):
        if Target(_name(match["item"]), _verb(match["field"])) == target:
            return _period(match)
        return None
    if answer:
        text = re.sub(r"^(?:인용한 |해당 )?(?:계약|공고) 조건상 +", "", text)
    if subject := _SUBJECT.fullmatch(text):
        if _name(subject["item"]) != target.name:
            return None
        text = subject["rest"]
    elif not answer:
        return None
    if match := _ACTION.fullmatch(text):
        return _period(match) if match["verb"] == target.verb else None
    if answer and (match := _DURATION.fullmatch(text.removesuffix("입니다"))):
        return _period(match)
    return None


def _table(lines: list[str], target: Target) -> list[Period]:
    """Read a rectangular pipe/TSV table, locating columns by header, never by number."""
    sep = "|" if "|" in lines[0] else "\t"

    def cells(line: str) -> list[str]:
        row = line.strip() if sep == "|" else line.strip(" ")
        if sep == "|":
            row = row.removeprefix("|").removesuffix("|")
        return [cell.strip() for cell in row.split(sep)]

    header = [c.replace(" ", "") for c in cells(lines[0])]
    names = [i for i, h in enumerate(header) if h in _SUBJECT_HEADERS]
    terms = [i for i, h in enumerate(header) if re.fullmatch(_FIELD, h)]
    if (
        len(names) != 1
        or len(terms) != 1
        or len(set(header)) != len(header)
        or any(
            h not in _AUXILIARY
            for i, h in enumerate(header)
            if i not in (*names, *terms)
        )
        or _verb(header[terms[0]]) != target.verb
    ):
        raise ValueError("ambiguous header")
    facts = []
    for i, line in enumerate(lines[1:]):
        row = cells(line)
        if len(row) != len(header):
            raise ValueError("unaligned table")
        if i == 0 and all(re.fullmatch(r":?-{3,}:?", cell) for cell in row):
            continue
        if _name(row[names[0]]) != target.name:
            continue
        period = _DURATION.fullmatch(row[terms[0]])
        if not period:
            raise ValueError("missing or qualified deadline")
        facts.append(_period(period))
    return facts


def _facts(body: str, target: Target) -> list[Period]:
    lines = [line for line in body.splitlines() if line.strip()]
    if not lines:
        return []
    if target.name in body and _QUALIFIER.search(body):
        raise ValueError("qualification in evidence")
    if any("|" in line or "\t" in line for line in lines):
        return _table(lines, target)
    facts = []
    for line in lines:
        if period := _read_sentence(line, target, answer=False):
            facts.append(period)
        elif re.search(
            rf"(?<![\w.-]){re.escape(target.name)}(?=의|은|는|이|가|\s|$)", line
        ) and re.search(rf"{_FIELD}|납품|반입", line):
            raise ValueError("qualified or conflicting statement")
    return facts


def _check(state: AgentState, target: Target) -> str | None:
    answer = state["answer"]
    ids = answer["cited_chunk_ids"]
    if len(ids) != 1:
        return "ambiguous_delivery"
    text = answer["answer"].strip()
    if ref := _REFERENCE.search(text):
        if ref[1] != ids[0]:
            return "invalid_citation"
        text = text[: ref.start()]
    proposed = _read_sentence(text, target, answer=True)
    if proposed is None:
        return "unparsed_delivery"
    values: set[Period] = set()
    support = []
    for result in state["results"]:
        try:
            facts = _facts(_body(result), target)
        except ValueError:
            return "ambiguous_delivery"
        values.update(facts)
        if result["chunk_id"] == ids[0]:
            support.append(facts)
    if len(support) != 1 or not support[0]:
        return "source_subject"
    if len(values) != 1:
        return "ambiguous_delivery"
    expected = values.pop()
    if expected.start != proposed.start:
        return "delivery_start"
    if expected.unit != proposed.unit:
        return "delivery_unit"
    return None if expected.days == proposed.days else "delivery_days"


class DeliveryFormRuntime(AgentRuntime):
    """Opt in on construction. Preserve the base citation and routing contracts."""

    def verify_node(self, state: AgentState) -> dict[str, Any]:
        original = super().verify_node(state)
        if state["route"] != "rag_query" or isinstance(
            self.generator, TemplateAnswerGenerator
        ):
            return original
        # Do not relax any invalid ID, contradictory fact, unit or value check.
        # A table or paraphrase may lack a parseable statement in the base grammar.
        if original["verify_issue"] not in {
            None,
            "unparsed_delivery",
            "source_subject",
        }:
            return original
        question = state["original_question"]
        if not _INTENT.search(question):
            return original
        target = _target(question)
        issue = _check(state, target) if target else "unparsed_delivery"
        return {"verify_ok": issue is None, "verify_issue": issue}
