"""课程图谱边：从正文引用与系列课表顺序抽边（项目演进 04）。

- references：正文围栏外的「第 N 课」；同一对 (src, dst) 合并，weight = 提及次数
- series_next：同系列课表按 (lesson_no, lesson_sub) 排序后相邻的下一课
- evidence：references 记首次出现的原文行；series_next 记课表顺序
"""

from __future__ import annotations

import re
from dataclasses import dataclass

FENCE_RE = re.compile(r"^\s*```")
NUMBER_REF_RE = re.compile(r"第\s*(\d{1,2})\s*课")
REL_REFERENCE = "references"
REL_SERIES_NEXT = "series_next"
EVIDENCE_LIMIT = 500


@dataclass(frozen=True)
class EdgeRow:
    src_slug: str
    dst_slug: str
    relation: str
    weight: int
    evidence: str


@dataclass(frozen=True)
class CourseRef:
    slug: str
    series: str
    lesson_no: int | None
    lesson_sub: int


def build_number_map(courses: list[CourseRef]) -> dict[int, str]:
    """课号 → slug：只取每个系列 lesson_sub=0 的主课（25 有 25-1..25-6 子课）。"""
    return {
        int(course.lesson_no): course.slug
        for course in courses
        if course.lesson_no is not None and course.lesson_sub == 0
    }


def extract_reference_edges(
    src_slug: str, body: str, number_to_slug: dict[int, str]
) -> list[EdgeRow]:
    """正文围栏外的「第 N 课」→ references 边（按目标去重；自引/查不到跳过）。"""
    counts: dict[str, int] = {}
    first_line: dict[str, str] = {}
    in_fence = False
    for line in body.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for match in NUMBER_REF_RE.findall(line):
            dst = number_to_slug.get(int(match))
            if dst is None or dst == src_slug:
                continue
            counts[dst] = counts.get(dst, 0) + 1
            if dst not in first_line:
                first_line[dst] = line.strip()[:EVIDENCE_LIMIT]
    return [
        EdgeRow(src_slug, dst, REL_REFERENCE, weight, first_line[dst])
        for dst, weight in counts.items()
    ]


def _lesson_label(course: CourseRef) -> str:
    if course.lesson_sub == 0:
        return str(course.lesson_no)
    return f"{course.lesson_no}-{course.lesson_sub}"


def build_series_edges(courses: list[CourseRef]) -> list[EdgeRow]:
    """同系列按 (lesson_no, lesson_sub, slug) 排序，相邻两课连 series_next 边。"""
    by_series: dict[str, list[CourseRef]] = {}
    for course in courses:
        if course.lesson_no is None:
            continue
        by_series.setdefault(course.series, []).append(course)

    edges: list[EdgeRow] = []
    for series, items in sorted(by_series.items()):
        ordered = sorted(items, key=lambda c: (c.lesson_no or 0, c.lesson_sub, c.slug))
        for src, dst in zip(ordered, ordered[1:]):
            evidence = (
                f"同系列课表相邻：{series} 第 {_lesson_label(src)} 课 → 第 {_lesson_label(dst)} 课"
            )
            edges.append(EdgeRow(src.slug, dst.slug, REL_SERIES_NEXT, 1, evidence[:EVIDENCE_LIMIT]))
    return edges
