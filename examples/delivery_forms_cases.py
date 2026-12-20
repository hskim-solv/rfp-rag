"""Construct new synthetic documents from records. No import of model or parser code."""

from dataclasses import dataclass, replace
from itertools import permutations
import random

NAMES = [
    "자개 유량계",
    "해솔 거치대",
    "밤비 조명판",
    "이슬 중계기",
    "햇결 배수관",
    "바람 환풍기",
    "뭇별 교환기",
    "다홍 망원경",
    "두레빛 냉각기",
    "쑥빛 집진기",
    "금모래 여과기",
    "백운 가열기",
]
CONTROL = [
    "금빛 유량계",
    "하솔 거치대",
    "봄비 조명판",
    "이랑 중계기",
    "햇살 배수관",
    "바다 환풍기",
    "은별 교환기",
    "분홍 망원경",
    "다래빛 냉각기",
    "풀빛 집진기",
    "은모래 여과기",
    "백야 가열기",
]
MUTATIONS = ("quantity", "source", "unit", "item")
LAYOUTS = list(permutations(range(3)))


@dataclass(frozen=True)
class Fact:
    item: str
    count: int
    unit: str
    reference: str


def mutate(valid, other, dimension):
    if dimension == "source":
        return replace(valid, reference=other.reference)
    if dimension == "item":
        return replace(valid, item=other.item)
    if dimension == "unit":
        return replace(valid, unit="영업일" if valid.unit == "일" else "일")
    if dimension == "quantity":
        return replace(valid, count=other.count)
    raise ValueError(dimension)


def table(fact, i):
    heading = (
        ("품명", "모델명", "제품 코드")[i % 3],
        ("납기", "납품 기한")[i % 2],
        "수량",
    )
    order = LAYOUTS[i % 6]
    sep = (" | ", "\t", "|")[(i // 2) % 3]

    def render(row):
        line = sep.join(row[j] for j in order)
        return "|" + line + "|" if sep == "|" else line

    # Other rows and the quantity column deliberately contain plausible distractors.
    rows = [
        (fact.item, f"{fact.count}{fact.unit}", f"{fact.count + 7}대"),
        (fact.item + "0", f"{fact.count + 7}{fact.unit}", f"{fact.count}대"),
    ]
    if i % 2:
        rows.reverse()
    lines = [render(heading)]
    if sep == "|":
        lines.append(render(("---", ":---", "---:")))
    return "\n".join(lines + [render(r) for r in rows])


def statement(fact, i):
    forms = [
        "{item}의 납기는 {days}이다.",
        "{item} 납품 기한：{days}",
        "{item}의 납품 시한은 {days}로 정한다.",
        "{item}의 납기 : {days}",
    ]
    return forms[i % 4].format(item=fact.item, days=f"{fact.count}{fact.unit}")


def claim(fact):
    return f"{fact.item}의 납기는 {fact.count}{fact.unit}입니다. [{fact.reference}]"


def build():
    rng = random.Random(81273)
    numbers = iter(rng.sample(range(6, 96), 48))
    ids = iter(rng.sample(range(100, 999), 48))
    cases = []
    for kind in ("names", "tables"):
        for i in range(12):
            unit = "영업일" if i % 3 == 0 else "일"
            if kind == "names":
                target, control = NAMES[i], CONTROL[i]
                render = statement
            else:
                target = f"MX-{i + 1:03d}"
                control = f"MX-{i + 31:03d}"
                render = table
            value, different = next(numbers), next(numbers)
            dimension = MUTATIONS[(i + (kind == "tables")) % 4]
            if dimension in ("source", "item"):
                different = value
            a = Fact(target, value, unit, f"s-{next(ids)}")
            b = Fact(control, different, unit, f"s-{next(ids)}")
            documents = [(f.reference, render(f, i)) for f in (a, b)]
            rng.shuffle(documents)
            answers = [a, mutate(a, b, dimension)]
            rng.shuffle(answers)
            cases.append(
                {
                    "id": f"{kind}-{i + 1:02d}",
                    "group": kind,
                    "mutation": dimension,
                    "question": f"{target}의 납품 기한은?"
                    if i % 2
                    else f"{target}의 납기는?",
                    "documents": dict(documents),
                    "source": a.reference,
                    "candidates": [
                        {"text": claim(v), "citation": v.reference, "supported": v == a}
                        for v in answers
                    ],
                }
            )
    cases.extend(exploration())
    return cases


def exploration():
    # Unrestricted surface variants. An altered number leaves all other words unchanged.
    examples = [
        (
            "윤슬 제어부의 납기는?",
            "품목명|납기\n윤슬 제어부|37일",
            "품목명|납기\n노을 제어부|40일",
            "37일",
            "40일",
        ),
        (
            "연둣빛 조명기의 납기는?",
            "연둣빛 조명기의 납기는 6일",
            "분홍빛 조명기의 납기는 3일",
            "엿새입니다.",
            "사흘입니다.",
        ),
        (
            "여운 수신반의 납품 기한은?",
            "품명 | 납기(영업일)\n여운 수신반 | 28",
            "품명 | 납기(영업일)\n소리 수신반 | 82",
            "28영업일",
            "82영업일",
        ),
        (
            "기기 N-32의 납기는?",
            "품명|납기|비고\nN-32|41일|확정",
            "품명|납기|비고\nN-31|14일|확정",
            "41일",
            "14일",
        ),
        (
            "물안개 분사기는 언제까지 반입해야 하나요?",
            "물안개 분사기는 발주일부터 11일 안에 반입한다.",
            "자갈 분사기는 발주일부터 44일 안에 반입한다.",
            "발주일부터 11일 이내에 반입합니다.",
            "발주일부터 44일 이내에 반입합니다.",
        ),
        (
            "고운별 지지대가 창고에 도착해야 하는 기한을 알려 주세요.",
            "고운별 지지대는 발주일을 기준으로 53일 안에 입고한다.",
            "고운별 밸브는 발주일을 기준으로 35일 안에 입고한다.",
            "발주일 기준 53일입니다.",
            "발주일 기준 35일입니다.",
        ),
        (
            "누리봄 모터는 며칠 만에 공급하나요?",
            "누리봄 모터의 공급 소요 기간은 62일이다.",
            "누리봄 인버터의 공급 소요 기간은 26일이다.",
            "62일입니다.",
            "26일입니다.",
        ),
        (
            "홍옥 덮개의 납품 시한은?",
            "홍옥 덮개 납품 시한: 54영업일",
            "황옥 덮개 납품 시한: 45영업일",
            "54영업일입니다.",
            "45영업일입니다.",
        ),
    ]
    cases = []
    for i, (q, doc, other, right, wrong) in enumerate(examples):
        refs = [f"v:{3 * i + 5}", f"v:{3 * i + 6}"]
        cases.append(
            {
                "id": f"extra-{i + 1:02d}",
                "group": "exploration",
                "mutation": "quantity",
                "question": q,
                "source": refs[0],
                "documents": dict(zip(refs, [doc, other], strict=True)),
                "candidates": [
                    {
                        "text": f"{s} [{refs[0]}]",
                        "citation": refs[0],
                        "supported": s == right,
                    }
                    for s in (right, wrong)
                ],
            }
        )
    return cases
