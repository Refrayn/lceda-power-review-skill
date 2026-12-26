from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any, Callable, Iterable


class Status(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"
    NOT_APPLICABLE = "NOT_APPLICABLE"


@dataclass
class RuleResult:
    rule_id: str
    title: str
    category: str
    stage: str
    severity: str
    status: Status
    summary: str
    evidence: list[dict[str, Any]] = field(default_factory=list)
    calculations: list[dict[str, Any]] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    remediations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["status"] = self.status.value
        return payload


@dataclass(frozen=True)
class RuleSpec:
    rule_id: str
    title: str
    category: str
    stage: str
    severity: str
    evaluator: Callable[[dict[str, Any]], RuleResult]


@dataclass
class AuditReport:
    project_name: str
    results: list[RuleResult]

    def counts(self) -> dict[str, int]:
        counts = {status.value: 0 for status in Status}
        for result in self.results:
            counts[result.status.value] += 1
        return counts

    @property
    def exit_code(self) -> int:
        if any(result.status is Status.FAIL for result in self.results):
            return 1
        if any(result.status is Status.UNKNOWN for result in self.results):
            return 2
        return 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "project": self.project_name,
            "counts": self.counts(),
            "exit_code": self.exit_code,
            "results": [result.to_dict() for result in self.results],
        }


def project_name(project: dict[str, Any]) -> str:
    project_info = project.get("project")
    if isinstance(project_info, dict):
        return str(project_info.get("name", "unnamed-project"))
    return "unnamed-project"


def cards_by_kind(project: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [
        component
        for component in project.get("components", [])
        if component.get("kind") == kind
    ]


def net_by_name(project: dict[str, Any], name: str | None) -> dict[str, Any] | None:
    if not name:
        return None
    for net in project.get("nets", []):
        if net.get("name") == name:
            return net
    return None


def placement_map(project: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        placement["ref"]: placement
        for placement in project.get("pcb", {}).get("placements", [])
        if "ref" in placement
    }


def as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def base_result(
    spec: RuleSpec,
    status: Status,
    summary: str,
    *,
    evidence: Iterable[dict[str, Any]] = (),
    calculations: Iterable[dict[str, Any]] = (),
    missing: Iterable[str] = (),
    remediations: Iterable[str] = (),
) -> RuleResult:
    return RuleResult(
        rule_id=spec.rule_id,
        title=spec.title,
        category=spec.category,
        stage=spec.stage,
        severity=spec.severity,
        status=status,
        summary=summary,
        evidence=list(evidence),
        calculations=list(calculations),
        missing=list(missing),
        remediations=list(remediations),
    )


def combine_results(
    spec: RuleSpec,
    outcomes: list[RuleResult],
    *,
    not_applicable_summary: str,
) -> RuleResult:
    if not outcomes:
        return base_result(spec, Status.NOT_APPLICABLE, not_applicable_summary)
    failures = [item for item in outcomes if item.status is Status.FAIL]
    unknowns = [item for item in outcomes if item.status is Status.UNKNOWN]
    if failures:
        chosen = failures + unknowns
        status = Status.FAIL
        summary = f"{len(failures)} 个对象未通过" + (
            f"，另有 {len(unknowns)} 个对象证据不足" if unknowns else ""
        )
    elif unknowns:
        chosen = unknowns + [item for item in outcomes if item.status is Status.PASS]
        status = Status.UNKNOWN
        summary = f"{len(unknowns)} 个对象证据不足，其他适用对象通过"
    else:
        chosen = outcomes
        status = Status.PASS
        summary = f"{len(outcomes)} 个对象通过"
    return RuleResult(
        rule_id=spec.rule_id,
        title=spec.title,
        category=spec.category,
        stage=spec.stage,
        severity=spec.severity,
        status=status,
        summary=summary,
        evidence=[entry for item in chosen for entry in item.evidence],
        calculations=[entry for item in chosen for entry in item.calculations],
        missing=[entry for item in chosen for entry in item.missing],
        remediations=[entry for item in outcomes for entry in item.remediations],
    )

