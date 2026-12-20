"""Check explicit, single-product delivery durations against retrieved text."""

from __future__ import annotations

import re
from typing import Any

from ..chunking import Chunk
from ..vector_index import embedding_text

# This is a narrow contract for product codes and durations stated in days.
# Keep the existing citation policy for other questions (dates, amounts, etc.).
_NOUN = r"(?:제품|품목|모델)"
_PRODUCT = rf"(?:{_NOUN}[ \t]*)?(?P<sku>[A-Za-z0-9][A-Za-z0-9_-]*)(?:[ \t]+{_NOUN})?"
_TERM = r"(?:납품\s*기한|납기)"
_FIELD = rf"(?:의)?\s*{_TERM}(?:은|는|이|가|을|를)?"
_SEPARATOR = r"(?:[ \t]*[:：])?[ \t]*"
_DAYS = r"(?P<days>[0-9]{1,6})[ \t]*(?P<unit>영업일|일)"
_START = r"(?P<start>발주|계약|주문|승인|검수|착수)\s*후"
_SUBJECT = _PRODUCT + r"(?:은|는|이|가)?\s*"
_WITHIN = _START + r"\s*" + _DAYS + r"\s*이?내(?:에)?\s*납품(?:합니다|한다)?\.?"
_REF = r"(?:\s*\[(?P<ref>[^\[\]]+)\]\.?)?"
_MENTION = re.compile(
    rf"(?<![\w./-]){_PRODUCT}(?:{_FIELD}|(?:은|는|이|가)?\s*{_START}(?=[^\n]*납품))"
)
_JOINT = re.compile(rf"[A-Za-z0-9_-](?:\s+{_NOUN})?\s*(?:과|와|및|[,/·])\s*$")
_FACT = re.compile(_PRODUCT + _FIELD + _SEPARATOR + _DAYS + r"(?:입니다|이다)?\.?")
_ANSWER = re.compile(
    rf"(?:{_PRODUCT}(?:{_FIELD}|은|는|이|가){_SEPARATOR})?"
    rf"{_DAYS}(?:입니다|이다)?\.?{_REF}"
)
_RELATIVE_FACT = re.compile(_SUBJECT + _WITHIN)
_RELATIVE_ANSWER = re.compile(rf"(?:{_SUBJECT})?{_WITHIN}{_REF}")


def _body(result: dict[str, Any]) -> str:
    # SearchResult.text includes the header used for embeddings. An arbitrary
    # project title or issuer must not be treated as a contractual statement.
    header = embedding_text(Chunk("", "", "", "", result.get("metadata") or {}))
    text = result["text"]
    return "" if text == header else text.removeprefix(header + "\n")


def delivery_issue(
    question: str,
    text: str,
    cited: set[str],
    results: list[dict[str, Any]],
    *,
    template: bool,
) -> str | None:
    """Return a non-sensitive reason or None. ID validation runs separately."""
    mentions = list(_MENTION.finditer(question))
    if not mentions:
        if re.search(_NOUN, question) and (
            re.search(_TERM, question) or ("납품" in question and "며칠" in question)
        ):
            return "unparsed_delivery"
        return None
    if len(mentions) != 1 or _JOINT.search(question[: mentions[0].start()]):
        return "ambiguous_delivery"
    sku = mentions[0]["sku"]
    start = mentions[0]["start"]
    selected = [r for r in results if r["chunk_id"] in cited]
    if len(cited) != 1 or len(selected) != 1:
        return "ambiguous_delivery"
    source = selected[0]
    if template:
        # Only the complete quote from our own deterministic renderer can
        # supply the answer in place of a model-generated sentence.
        if not text.endswith("관련 본문: " + " ".join(source["text"].split())):
            return "unparsed_delivery"
        text = _body(source).strip()
    response = (_RELATIVE_ANSWER if start else _ANSWER).fullmatch(text)
    if not response:
        return "unparsed_delivery"
    if response["sku"] and response["sku"] != sku:
        return "answer_subject"
    if response["ref"] and response["ref"].strip() != source["chunk_id"]:
        return "source_subject"
    if start and response["start"] != start:
        return "delivery_start"

    # Inspect the requested product across the retrieved set for conflicts,
    # but require positive support in the specific cited chunk.
    supported = False
    values: set[tuple[int, str]] = set()
    for result in results:
        for line in _body(result).splitlines():
            line = line.strip()
            if not any(m["sku"] == sku for m in _MENTION.finditer(line)):
                continue
            fact = (_RELATIVE_FACT if start else _FACT).fullmatch(line)
            if not fact:
                return "ambiguous_delivery"
            if start and fact["start"] != start:
                return "delivery_start"
            values.add((int(fact["days"]), fact["unit"]))
            if result["chunk_id"] == source["chunk_id"]:
                supported = True
    if not supported:
        return "source_subject"
    if len(values) != 1:
        return "ambiguous_delivery"
    days, unit = values.pop()
    if response["unit"] != unit:
        return "delivery_unit"
    if int(response["days"]) != days:
        return "delivery_days"
    return None
