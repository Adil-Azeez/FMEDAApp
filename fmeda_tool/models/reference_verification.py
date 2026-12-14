"""Transient reference comparison records. These are never serialized into a project."""
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class VerificationMetric:
    name: str
    excel: float | str | None
    tool: float | str | None
    difference: float | None
    status: str
    source: str


@dataclass(frozen=True)
class VerificationResult:
    workbook: str
    worksheet: str
    group: str
    timestamp: datetime
    version: str
    tolerance: float
    metrics: tuple[VerificationMetric, ...]

    @property
    def passed(self):
        return sum(row.status == "PASS" for row in self.metrics)


@dataclass(frozen=True)
class VerificationExport:
    result: VerificationResult

    def summary(self):
        r = self.result
        return [("Reference workbook", r.workbook), ("Excel functional group", r.worksheet),
                ("Application functional group", r.group), ("Comparison timestamp", r.timestamp.isoformat(timespec="seconds")),
                ("Tool version", r.version), ("Relative tolerance (%)", r.tolerance),
                ("Metrics checked", len(r.metrics)), ("Passed", r.passed), ("Failed", len(r.metrics) - r.passed)]
