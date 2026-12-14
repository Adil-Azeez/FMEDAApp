"""Read saved group totals from approved workbooks without executing Excel or macros."""
from contextlib import closing
from datetime import datetime
from math import isfinite
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from openpyxl import load_workbook, Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from fmeda_tool.models.reference_verification import VerificationMetric, VerificationResult, VerificationExport
from fmeda_tool.services.calculation_service import CalculationService
from fmeda_tool.version import APP_VERSION


def normalized(value):
    return re.sub(r"[\s\-]", "", str(value).casefold())


HEADERS = {"λ[fit]": "lambda_total", "λnopart[fit]": "lambda_no_part",
           "λnoeffect[fit]": "lambda_no_effect", "λdiaggesamt[fit]": "lambda_diag_gesamt",
           "λdiagfail[fit]": "lambda_diag_failure", "λdiagfailundetected[fit]": "candidate_diag",
           "sff": "sff", "sffsicherheitskanal": "sff", "dc": "dc", "mtbf[jahre]": "mtbf",
           "mttfd[jahre]": "mttfd", "pfdavg": "pfd_avg", "pfhd": "pfhd", "pfhd[/h]": "pfhd",
           "achievedsil": "achieved_sil", "erreichtersil": "achieved_sil"}
OPTIONAL = {"pfhd", "pfd_avg", "achieved_sil"}


def header_key(label, legacy):
    for suffix in ("sd", "su", "dd", "du"):
        scope = "sicherheitskanal" if legacy else ""
        if label == f"λ{suffix}{scope}[fit]":
            return "lambda_" + suffix
    if legacy:
        if label.startswith("dc=") and "sicherheitskanal" in label:
            return "dc"
        for key in ("mtbf", "mttfd"):
            if label.startswith(key) and label.endswith("injahren"):
                return key
    return HEADERS.get(label)


def numeric(value):
    return isinstance(value, (float, int)) and not isinstance(value, bool) and isfinite(value)


class ReferenceFMEDAParserService:
    @staticmethod
    def worksheets(path):
        with closing(load_workbook(path, read_only=True, keep_links=False)) as book:
            return [sheet.title for sheet in book.worksheets]

    @staticmethod
    def extract(path, sheet):
        with closing(load_workbook(path, read_only=True, keep_links=False)) as formulas:
            ws = formulas[sheet]
            rows = list(ws.iter_rows(max_row=80, max_col=min(ws.max_column or 256, 256)))
            component_header = False
            for i, row in enumerate(rows):
                labels = [normalized(c.value) for c in row]
                component_header |= "bauteil" in labels
                if component_header and "λ[fit]" in labels:
                    break
            else:
                raise ValueError("This worksheet has no recognized functional-group summary.")
            legacy = "sffsicherheitskanal" in labels
            total = labels.index("λ[fit]")
            formula = ""
            for n in range(i + 1, len(rows)):
                formula = str(rows[n][total].value or "")
                if formula:
                    break
            if not re.match(r"^=SUM\(", formula, re.I):
                raise ValueError("The worksheet has no identifiable group total.")
            if n + 1 < len(rows) and re.match(r"^=SUM\(", str(rows[n+1][total].value), re.I):
                raise ValueError("This worksheet contains alternative totals. Select an individual functional-group sheet.")
            columns = {}
            for col, label in enumerate(labels):
                key = header_key(label, legacy)
                if key == "candidate_diag":
                    # This workbook calls the classification-only bucket 'undetected'.
                    # A similarly titled column weighted by detection is not equivalent.
                    detail = next((str(r[col].value) for r in rows[n+1:] if r[col].data_type == "f"), "")
                    if not re.fullmatch(r'=IF\(\$?[A-Z]+\$?\d+="Ausfall der Diagnosefunktion",\$?[A-Z]+\$?\d+\*\$?[A-Z]+\$?\d+,0\)', detail, re.I):
                        continue
                    key = "lambda_diag_failure"
                if key:
                    if key in columns:
                        raise ValueError(f"Ambiguous summary header: {row[col].value}")
                    columns[key] = col
        with closing(load_workbook(path, read_only=True, data_only=True, keep_links=False)) as cached:
            values = next(cached[sheet].iter_rows(min_row=n+1, max_row=n+1, max_col=len(row), values_only=True))
            result = {}
            for key, col in columns.items():
                value = values[col]
                if key == "achieved_sil":
                    value = sil(value)
                elif not numeric(value):
                    value = None
                elif key in ("sff", "dc"):
                    value *= 100  # Both approved templates store ratios.
                result[key] = value, f"{get_column_letter(col+1)}{n+1}"
            return result


def sil(value):
    match = re.fullmatch(r"(?:SIL\s*)?([0-4])", str(value).strip(), re.I)
    return "SIL " + match[1] if match else None


def compare(path, sheet, project, unit, tolerance):
    if not numeric(tolerance) or tolerance < 0:
        raise ValueError("Relative tolerance must be finite and nonnegative.")
    reference = ReferenceFMEDAParserService.extract(path, sheet)
    tool = CalculationService.calculate_group_result(unit, project)
    rows = []
    for key, label, _ in CalculationService.GROUP_METRICS:
        if key.startswith("proof_test_") or key == "lambda_unclassified" or (key in OPTIONAL and key not in reference):
            continue
        excel, source = reference.get(key, (None, "Missing header"))
        actual = tool[key]
        difference = None
        passed = False
        if key == "achieved_sil":
            actual = sil(actual)
            passed = excel is not None and excel == actual
        elif numeric(excel) and numeric(actual):
            difference = actual - excel
            passed = abs(difference) <= abs(excel) * tolerance / 100
        if key == "lambda_diag_failure":
            label = "λDiagFail (FIT)"
        rows.append(VerificationMetric(label, excel, actual, difference, "PASS" if passed else "FAIL", source))
    return VerificationResult(Path(path).name, sheet, unit.name, datetime.now().astimezone(),
                              APP_VERSION, tolerance, tuple(rows))


def export_verification(report: VerificationExport, destination):
    book = Workbook()
    ws = book.active
    ws.title = "Reference Verification"
    for row in report.summary():
        ws.append(row)
    ws.append([])
    ws.append(["Metric", "Excel FMEDA", "FMEDA Tool", "Difference (Tool − Excel)", "Status", "Reference cell"])
    header = ws.max_row
    for metric in report.result.metrics:
        ws.append([metric.name, metric.excel if metric.excel is not None else "N/A",
                   metric.tool if metric.tool is not None else "N/A", metric.difference, metric.status, metric.source])
    for row in ws:
        for cell in row:
            if cell.data_type == "f":
                cell.data_type = "s"  # File, sheet and group names are literal text.
    for cell in ws[header]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="264967")
    for col, width in enumerate((32, 48, 23, 28, 12, 22), 1):
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.freeze_panes = f"B{header+1}"
    with NamedTemporaryFile(dir=Path(destination).parent, suffix=".xlsx", delete=False) as tmp:
        staged = Path(tmp.name)
    try:
        book.save(staged)
        staged.replace(destination)
    finally:
        staged.unlink(missing_ok=True)
        book.close()
