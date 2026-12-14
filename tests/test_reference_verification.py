from pathlib import Path

import openpyxl
import pytest

from fmeda_tool.models import Project, Unit
from fmeda_tool.models.reference_verification import VerificationExport
from fmeda_tool.services.reference_verification import ReferenceFMEDAParserService as Parser, compare, export_verification
from fmeda_tool.services.calculation_service import CalculationService
from fmeda_tool.ui.dialogs.reference_verification_dialog import ReferenceVerificationDialog


def project():
    return Project(id="p", name="Example", description="Test", units=[
        Unit(id="u", name="Independent", description="Test")])


def test_reference_comparison_export_and_invalidation(tmp_path, qtbot, monkeypatch):
    path = tmp_path / "approved.xlsx"
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "SFTY-AO"
    sheet.append(["BAUTEIL"])
    sheet.append(["λ [FIT]", "λsd [FIT]", "λsd Sicherheits-kanal [FIT]", "SFF Sicherheits-kanal"])
    sheet.append(["=SUM(A4:A5)", 99, 5, .95])
    book.create_sheet("Notes")
    book.save(path)
    original = path.read_bytes()
    p = project()
    before = p.model_dump()
    dialog = ReferenceVerificationDialog(p, path, Parser.worksheets(path))
    qtbot.addWidget(dialog)
    assert not dialog.run.isEnabled()
    dialog.sheet.setCurrentIndex(1)
    assert not dialog.run.isEnabled()
    dialog.group.setCurrentIndex(1)
    actual = CalculationService.calculate_group_result(p.units[0], p)
    actual.update(lambda_sd=5.01, sff=95)
    monkeypatch.setattr(CalculationService, "calculate_group_result", lambda unit, project: actual)
    dialog.tolerance.setValue(1)
    dialog.compare()
    r = dialog.result
    by_name = {m.name:m for m in r.metrics}
    assert by_name["λsd (FIT)"].excel == 5 and by_name["λsd (FIT)"].status == "PASS"
    assert by_name["SFF (%)"].excel == 95
    assert by_name["λtotal (FIT)"].status == "FAIL"  # absent formula cache
    assert by_name["λtotal (FIT)"].excel is None
    assert "PFHd (/h)" not in by_name
    output = tmp_path / "comparison.xlsx"
    export_verification(VerificationExport(r), output)
    saved = openpyxl.load_workbook(output)
    assert saved.active["B1"].value == path.name
    assert saved.active["B8"].value == r.passed == 2
    saved.close()
    dialog.tolerance.setValue(0)
    assert not dialog.save.isEnabled()
    dialog.compare()
    assert dialog.result.passed == 1
    assert p.model_dump() == before and path.read_bytes() == original
    with pytest.raises(ValueError, match="no recognized"):
        Parser.extract(path, "Notes")
