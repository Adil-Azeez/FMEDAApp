"""Regression tests for the existing Excel report, including opt-in desktop Excel parity."""
import os
import subprocess
from contextlib import closing

import openpyxl
import pytest

from fmeda_tool.models import Component, FailureModeAssignment, Project, SafetyContext, Unit
from fmeda_tool.services.export_service import ExportService
from fmeda_tool.db.database import get_db_connection
from fmeda_tool.models.component_mapping import ComponentMapping


def report_project(architecture):
    def case(name, kind, **kwargs):
        return FailureModeAssignment(failure_mode_name=name, failure_rate_percentage=40,
                                     classification=kind, detection_percentage=80,
                                     proof_test_a=75, proof_test_b=25, proof_test_c=10, **kwargs)

    component = Component(id="c", name="Sensor", type="Sensor", position="A1", failure_rate=12,
                          failure_modes={"Open": 40, "Short": 35, "Drift": 25},
                          failure_mode_assignments=[
                              case("Open", "dangerous_failure", allocation_percentage=15, notes="=measured"),
                              case("Open", "safe_failure", allocation_percentage=25),
                              case("Short", "legacy_no_part_no_effect", classification_version=1,
                                   dangerous_failure_percentage=70, diagnostic_function="Yes"),
                              case("Drift", "not_evaluated", classification_version=1,
                                   dangerous_failure_percentage=35)])
    other = component.model_copy(deep=True)
    other.id = "other"
    other.failure_mode_assignments = [case("Open", "diagnostic_function_failure"),
                                     case("Short", "no_effect_failure")]
    template = component.model_copy(update={"position": "Template", "id": "template"})
    return Project(id="report", name="Report", description="Formula regression",
                   diagnostic_test_interval=16, test_interval=15000,
                   safety_context=SafetyContext(safety_architecture=architecture),
                   units=[Unit(id="a", name="ADC's {channel}", description="ADC", components=[component, template]),
                          Unit(id="b", name="Output", description="Output", components=[other])])


@pytest.mark.parametrize("per_group,summary", [(True, True), (False, True), (False, False)])
def test_formula_report_layout_and_caches(tmp_path, per_group, summary):
    path = tmp_path / "report.xlsx"
    project = report_project("1oo2")
    ExportService.export_to_excel(project, path, fmeda_per_fg=per_group, include_summary=summary)
    with path.open("rb") as stream:
        book = openpyxl.load_workbook(stream)
    sheet = book[project.units[0].name if per_group else "FMEDA Workspace"]
    cells = {header.value: cell for header, cell in zip(sheet[1], sheet[2])}
    assert book.calculation.calcMode == "auto"
    assert cells["lambda (FIT)"].value == (
        "=" + cells["Base Failure Rate (FIT)"].coordinate + "*" + cells["Failure-Mode %"].coordinate)
    for name in ("lambda_du (FIT)", "MTTFd (y)", "lambda_duPTCA (FIT)", "PTCC %"):
        assert cells[name].data_type == "f"
    assert cells["Proof Test A"].value == .75
    assert "Diagnostic Measure ID" not in cells
    assert cells["Failure Mode"].value == "='Failure Mode Sources'!$B$2"
    assert cells["Failure Mode"].hyperlink.location == "'Failure Mode Sources'!$B$2"
    assert cells["Parent Failure-Mode %"].value == "='Failure Mode Sources'!$C$2"
    assert cells["Base Failure Rate (FIT)"].value == "='Failure Mode Sources'!$D$2"
    assert cells["Case Allocation %"].value == .15
    assert book["Failure Mode Sources"]["C2"].value == .4
    assert book["Failure Mode Sources"]["D2"].value == 12
    assert cells["Comments / Justification"].data_type == "s"
    assert cells["Comments / Justification"].value == "=measured"
    if summary:
        overview = book["Overview"]
        summary_row = next(cell.row for cell in overview["A"] if cell.value == project.units[0].name)
        assert all(cell.data_type == "f" for cell in overview[summary_row][1:])
    book.close()
    values = openpyxl.load_workbook(path, data_only=True)
    assert values[sheet.title][cells["lambda (FIT)"].coordinate].value == pytest.approx(1.8)
    values.close()


def test_sources_use_effective_project_inputs_and_reuse_referenced_records(tmp_path):
    p = report_project("1oo1")
    for unit in p.units:
        for component in unit.components:
            component.snapshot = dict(library_component_id="library-1", source_type="custom", failure_rate=18,
                                      failure_modes={"Open": 50, "Library only": 50}, source_reference="Handbook 3.2", item_no="3.2a")
    p.units[1].components[0].failure_rate = 0
    path = tmp_path / "sources.xlsx"
    ExportService.export_to_excel(p, path)
    book = openpyxl.load_workbook(path, data_only=True)
    assert "Failure Rate Sources" not in book.sheetnames
    headers, *modes = list(book["Failure Mode Sources"].values)
    assert headers == ("Component Type", "Failure Mode", "Failure-Mode Distribution (%)",
                       "Base Failure Rate (FIT)", "Item Number", "Source Reference")
    assert [row[0] for row in modes if row[0]] == ["Sensor"]
    assert [row[1] for row in modes] == ["Open", "Short", "Drift"] * 2
    assert modes[0][2:] == (.4, 12, "3.2a", "Handbook 3.2")
    assert modes[3][2:] == (.4, 0, "3.2a", "Handbook 3.2")
    book.close()


def test_source_mode_order_and_instance_ids_do_not_split_a_definition(tmp_path):
    p = report_project("1oo1")
    component, template = p.units[0].components
    template.failure_modes = dict(reversed(list(component.failure_modes.items())))
    template.failure_mode_ids = {"Open": "another-instance-id"}
    # Same type and FIT, different engineering distribution.
    p.units[1].components[0].failure_modes = {"Open": 50, "Short": 25, "Drift": 25}
    path = tmp_path / "distributions.xlsx"
    ExportService.export_to_excel(p, path)
    book = openpyxl.load_workbook(path)
    sheet = book["Failure Mode Sources"]
    assert sheet.max_row == 7
    assert sheet["C2"].value == .4 and sheet["C5"].value == .5
    assert book["Output"]["G2"].hyperlink.location == "'Failure Mode Sources'!$B$5"
    original = book[p.units[0].name]
    open_cases = [row for row in list(original.rows)[1:] if row[6].hyperlink.location.endswith("$B$2")]
    assert {row[0].value for row in open_cases} == {"A1", "Template"}
    book.close()


@pytest.mark.parametrize("identity", ["failure_rate_id", "library_component_id", "snapshot", "mapping", "mapped_alias", "alias"])
def test_source_item_number_matches_selected_sqlite_record(tmp_path, identity):
    p = report_project("1oo1")
    rate_id = "FR-000007" if identity in ("alias", "mapped_alias") else "FR-000005"
    with closing(get_db_connection()) as db:
        record = db.execute("SELECT id, item_no FROM components WHERE failure_rate_id=?", (rate_id,)).fetchone()
    for unit in p.units:
        for component in unit.components:
            component.type = "CKPe"  # The explicit record must take precedence over the alias.
            if identity == "snapshot":
                component.snapshot = {"failure_rate_id": rate_id}
            elif identity in ("mapping", "mapped_alias"):
                unit.component_mappings.append(ComponentMapping(
                    bom_component_id="bom", component_db_id="CKPe" if identity == "mapped_alias" else record["id"], library_source="exida",
                    component_instance_id=component.id))
            elif identity == "failure_rate_id":
                component.failure_rate_id = rate_id
            elif identity == "library_component_id":
                component.library_component_id = record["id"]
    before = p.model_dump()
    path = tmp_path / "items.xlsx"
    ExportService.export_to_excel(p, path)
    book = openpyxl.load_workbook(path)
    sheet = book["Failure Mode Sources"]
    assert sheet.max_row == 4 and sheet["E2"].value == record["item_no"]
    assert "E2:E4" in {str(r) for r in sheet.merged_cells.ranges}
    assert p.model_dump() == before
    book.close()


def test_unresolved_or_custom_record_does_not_inherit_alias_item_number(tmp_path):
    p = report_project("1oo1")
    for unit in p.units:
        for component in unit.components:
            component.type = "CKPe"
            component.library_component_id = "missing"
    p.units[1].components[0].source_type = "custom"
    p.units[1].components[0].library_component_id = None
    path = tmp_path / "unresolved.xlsx"
    ExportService.export_to_excel(p, path)
    book = openpyxl.load_workbook(path)
    assert all(c.value is None for c in list(book["Failure Mode Sources"]["E"])[1:])
    book.close()


def test_group_with_unexported_assessment_retains_service_result(tmp_path):
    project = report_project("1oo1")
    component = project.units[0].components[0]
    component.failure_modes.pop("Open")
    path = tmp_path / "historical.xlsx"
    ExportService.export_to_excel(project, path)
    book = openpyxl.load_workbook(path)
    overview = book["Overview"]
    group = next(cell for cell in overview["A"] if cell.value == project.units[0].name)
    assert "stored assessments" in group.comment.text
    assert overview.cell(group.row, 2).value == pytest.approx(12)
    assert overview.cell(group.row + 1, 2).data_type == "f"
    book.close()


@pytest.mark.skipif(os.environ.get("FMEDA_TEST_DESKTOP_EXCEL") != "1",
                    reason="Requires installed Windows desktop Excel and explicit automation opt-in")
@pytest.mark.parametrize("architecture,per_group,summary",
                         [("1oo1", True, True), ("2oo2", False, True),
                          ("1oo2", True, True), ("1oo1", False, False)])
def test_desktop_excel_recalculation(tmp_path, architecture, per_group, summary):
    project = report_project(architecture)
    path = tmp_path / "report.xlsx"
    def export():
        ExportService.export_to_excel(project, path, fmeda_per_fg=per_group, include_summary=summary)
    export()
    original = openpyxl.load_workbook(path)
    expected = openpyxl.load_workbook(path, data_only=True)
    title = project.units[0].name if per_group else "FMEDA Workspace"
    sheet = original[title]
    base = next(cell for header, cell in zip(sheet[1], sheet[2]) if header.value == "Base Failure Rate (FIT)")
    source_address = base.hyperlink.location.split("!")[1]
    script = """
    $ErrorActionPreference = 'Stop'
    $excel = New-Object -ComObject Excel.Application
    try {
        $excel.DisplayAlerts = $false
        $book = $excel.Workbooks.Open($env:FMEDA_SAMPLE, 0, $false)
        if ($book.RepairMode) { throw 'Excel opened the report in repair mode' }
        $excel.CalculateFullRebuild()
        $book.SaveCopyAs($env:FMEDA_RECALCULATED)
        $sheet = $book.Worksheets.Item($env:FMEDA_GROUP)
        $sheet.Range($env:FMEDA_INPUT_RANGE).Value2 = 24.0
        $excel.CalculateFullRebuild()
        $book.SaveCopyAs($env:FMEDA_EDITED)
        $book.Close($false)
    } finally { $excel.Quit() }
    """
    recalculated, edited = tmp_path / "recalculated.xlsx", tmp_path / "edited.xlsx"
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                   check=True, timeout=90, env={**os.environ, "FMEDA_SAMPLE": str(path),
                   "FMEDA_RECALCULATED": str(recalculated), "FMEDA_EDITED": str(edited),
                   "FMEDA_GROUP": "Failure Mode Sources", "FMEDA_INPUT_RANGE": source_address})

    def check(file, service_values):
        actual = openpyxl.load_workbook(file, data_only=True)
        for ws in original:
            for row in ws:
                for cell in row:
                    if cell.data_type != "f":
                        continue
                    want = service_values[ws.title][cell.coordinate].value
                    value = actual[ws.title][cell.coordinate].value
                    assert value == (pytest.approx(want, rel=1e-13, abs=1e-23) if isinstance(want, (float, int))
                                     else want), (ws.title, cell.coordinate, cell.value)
        actual.close()

    check(recalculated, expected)
    expected.close()
    for unit in project.units:
        for component in unit.components:
            component.failure_rate = 24
    export()
    expected = openpyxl.load_workbook(path, data_only=True)
    check(edited, expected)
    expected.close()
    original.close()
