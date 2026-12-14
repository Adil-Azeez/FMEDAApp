"""Native formulas for the existing FMEDA report. CalculationService supplies all cached results."""
from collections import defaultdict
import re
from tempfile import TemporaryFile
from xml.sax.saxutils import escape
from zipfile import ZipFile

from openpyxl.utils import get_column_letter, quote_sheetname

# Match only openpyxl's standard formula-cell serialization. Preserve the rest
# of the worksheet verbatim, including namespace declarations used by Excel.
_FORMULA_CELL = re.compile(rb'(<c r="([A-Z]+[0-9]+)"[^>]*)(><f>[^<]*</f>)<v(?:\s*/>|></v>)</c>')


def _cache_results(xml, cache):
    remaining = dict(cache)

    def replace(match):
        address = match[2].decode("ascii")
        if address not in remaining:
            return match[0]
        value = remaining.pop(address)
        cell_type = b' t="str"' if isinstance(value, str) else b' t="n"'
        return match[1] + cell_type + match[3] + b"<v>" + escape(str(value)).encode("utf-8") + b"</v></c>"

    xml = _FORMULA_CELL.sub(replace, xml)
    if remaining:
        raise ValueError("Could not cache exported formula at " + next(iter(remaining)))
    return xml


class ReportFormulas:
    def __init__(self):
        self.cached = defaultdict(dict)

    def put(self, cell, expression):
        self.cached[cell.parent][cell.coordinate] = cell.value
        cell.value = "=" + expression

    def save(self, workbook, path):
        # openpyxl writes formulas but has no public setter for their OOXML cached values.
        # Keep the application result available to previews and data-only readers.
        workbook.calculation.calcMode = "auto"
        workbook.calculation.fullCalcOnLoad = True
        # openpyxl otherwise treats user-entered notes starting with '=' as formulas.
        for sheet in workbook:
            calculated = self.cached.get(sheet, {})
            for row in sheet.iter_rows():
                for cell in row:
                    if cell.data_type == "f" and cell.coordinate not in calculated:
                        cell.data_type = "s"
        with TemporaryFile() as staging:
            workbook.save(staging)
            caches = {ws.path.lstrip("/"): values for ws, values in self.cached.items()}
            with ZipFile(staging) as source, ZipFile(path, "w") as target:
                for entry in source.infolist():
                    data = source.read(entry)
                    if entry.filename in caches:
                        data = _cache_results(data, caches[entry.filename])
                    target.writestr(entry, data)


FIELDS = dict(mode="Failure Mode", allocation="Failure-Mode %", base="Base Failure Rate (FIT)",
              diagnostic="Diagnostic Function", classification="Failure Classification",
              dangerous="Dangerous %", safe="Safe %", detection="Detection % (DC)",
              fit="lambda (FIT)", safe_fit="lambda_safe (FIT)", dangerous_fit="lambda_dangerous (FIT)",
              sd="lambda_sd (FIT)", su="lambda_su (FIT)", dd="lambda_dd (FIT)", du="lambda_du (FIT)",
              no_part="lambda_no_part (FIT)", no_effect="lambda_no_effect (FIT)",
              sff="SFF %", dc="DC %", mtbf="MTBF (h)", mttfd="MTTFd (y)",
              parent="Parent Failure-Mode %", case="Case Allocation %")
for suffix in "abc":
    FIELDS["test_" + suffix] = "Proof Test " + suffix.upper()
    FIELDS["contribution_" + suffix] = f"lambda_duPTC{suffix.upper()} (FIT)"
    FIELDS["coverage_" + suffix] = f"PTC{suffix.upper()} %"


class DetailFormulas:
    def __init__(self, formulas, sheet):
        self.formulas = formulas
        self.sheet = sheet
        headers = {cell.value: cell.column_letter for cell in sheet[1]}
        self.columns = {key: headers[label] for key, label in FIELDS.items()}
        scope = get_column_letter(sheet.max_column + 1)
        self.columns["scope"] = scope
        sheet[scope + "1"] = "Calculation scope (0 excluded, 1 general, 2 legacy review, 3 safety)"
        sheet.column_dimensions[scope].hidden = True

    def row(self, number, assignment, included, scope):
        refs = {key: f"{col}{number}" for key, col in self.columns.items()}

        def write(key, expression):
            self.formulas.put(self.sheet[refs[key]], expression.format_map(refs))

        if assignment.allocation_percentage is None:
            write("allocation", "{parent}")
            write("case", "{allocation}")
        else:
            write("allocation", "{case}")
        version_one = assignment.classification_version == 1
        if version_one or assignment.classification == "legacy_no_part_no_effect":
            write("safe", "1-{dangerous}")
        else:
            write("dangerous", '--({classification}="Dangerous Failure")')
            write("safe", '--({classification}="Safe Failure")')
        write("fit", "{base}*{allocation}")
        for key in ("safe", "dangerous"):
            expression = "{fit}*" + "{" + key + "}"
            if version_one:
                expression = ('IF(OR({classification}="Not Evaluated",{classification}="Safe Failure",'
                              '{classification}="Dangerous Failure",LEFT({classification},6)="Legacy"),'
                              + expression + ',0)')
            write(key + "_fit", expression)
        for key, expression in dict(
            sd="{safe_fit}*{detection}", su="{safe_fit}*(1-{detection})",
            dd="{dangerous_fit}*{detection}", du="{dangerous_fit}*(1-{detection})",
            no_part='IF({classification}="No Part Failure",{fit},0)',
            no_effect='IF({classification}="No Effect Failure",{fit},0)',
            sff='IF({fit}>0,({safe_fit}+{dd})/{fit},0)', dc="{detection}",
            mtbf='IF({fit}>0,1E9/{fit},"N/A")', mttfd='IF({du}>0,1E9/({du}*8760),"N/A")',
        ).items():
            write(key, expression)
        for suffix in "abc":
            write("contribution_" + suffix, "{du}*{test_" + suffix + "}")
        scope_cell = self.sheet[refs["scope"]]
        scope_cell.value = scope
        if included:
            legacy = ',{classification}="Not Evaluated"' if version_one else ''
            write("scope", 'IF(OR({classification}="Safe Failure",{classification}="Dangerous Failure"'
                  + legacy + '),3,IF(LEFT({classification},6)="Legacy",2,1))')

    def group(self, start, end, overview, summary_row, metrics):
        sheet = quote_sheetname(self.sheet.title) + "!"
        def span(key):
            col = self.columns[key]
            return f"{sheet}{col}${start}:{col}${end}"

        def total(key, criterion, extra=""):
            return f'SUMIFS({span(key)},{span("scope")},"{criterion}"{extra})'

        proof_du = total("du", ">=2")
        summary = {}
        if overview is not None:
            summary = {key: overview.cell(summary_row, i) for i, (key, _, _) in enumerate(metrics, 2)}
            ref = {key: cell.coordinate for key, cell in summary.items()}
            def write(key, expression):
                self.formulas.put(summary[key], expression.format_map(ref))

            self.formulas.put(summary["lambda_total"], total("fit", ">0"))
            for key in ("sd", "su", "dd", "du"):
                self.formulas.put(summary["lambda_" + key], total(key, "3"))
            for key in ("no_part", "no_effect"):
                self.formulas.put(summary["lambda_" + key], total(key, ">0"))
            for key, field, criterion, scope in (
                ("lambda_diag_gesamt", "diagnostic", "Yes", ">0"),
                ("lambda_diag_failure", "classification", "Diagnostic Function Failure", ">0"),
                ("lambda_unclassified", "classification", "Not Evaluated", "1"),
            ):
                self.formulas.put(summary[key], total("fit", scope, f',{span(field)},"{criterion}"'))
            dangerous = "({lambda_dd}+{lambda_du})"
            safety = "({lambda_sd}+{lambda_su}+{lambda_dd}+{lambda_du})"
            write("sff", f'IF({safety}>0,({{lambda_sd}}+{{lambda_su}}+{{lambda_dd}})/{safety},"N/A")')
            write("dc", f'IF({dangerous}>0,{{lambda_dd}}/{dangerous},"N/A")')
            write("mttfd", f'IF({dangerous}>0,1E9/({dangerous}*8760),"N/A")')
            write("mtbf", 'IF({lambda_total}>0,1E9/({lambda_total}*8760),"N/A")')
            ref["safety_rows"] = f'COUNTIF({span("scope")},3)>0'
            has_safety = "{safety_rows}"
            proof = 'IF(ISNUMBER($B$20),$B$20,8760)'
            diag = 'IF(ISNUMBER($B$18),$B$18,8)'
            du_t = f'({{lambda_du}}*1E-9*{proof})'
            write("pfhd", f'IF({has_safety},{{lambda_du}}*1E-9*IF($E$8="2oo2",2,1),"N/A")')
            write("pfd_avg", f'IF({has_safety},IF($E$8="1oo2",{du_t}^2/3,IF($E$8="2oo2",'
                  f'{du_t},{du_t}/2+{{lambda_dd}}*1E-9*{diag})),"N/A")')
            write("achieved_sil", f'IF({has_safety},IF(ISNUMBER({{sff}}),IF({{sff}}<60%,"SIL 0",'
                  'IF({sff}<90%,"SIL 1",IF({sff}<99%,"SIL 2","SIL 3"))),"SIL 0"),"N/A")')
        for suffix in "abc":
            contribution = total("contribution_" + suffix, ">=2")
            if summary:
                key = f"proof_test_{suffix}_contribution"
                self.formulas.put(summary[key], contribution)
                contribution = summary[key].coordinate
            coverage = f'IF({proof_du}>0,{contribution}/{proof_du},"N/A")'
            col = self.columns["coverage_" + suffix]
            if summary:
                cell = summary[f"proof_test_{suffix}_coverage"]
                self.formulas.put(cell, coverage)
                coverage = quote_sheetname(overview.title) + "!" + cell.coordinate
            for number in range(start, end + 1):
                self.formulas.put(self.sheet[f"{col}{number}"], coverage if number == start else f"{col}${start}")
