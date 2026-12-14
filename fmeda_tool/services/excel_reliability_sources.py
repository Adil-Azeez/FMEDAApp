"""Compact workbook reference table for the reliability inputs in a project."""
from dataclasses import dataclass
from functools import lru_cache

from openpyxl.styles import Alignment, Border, Side
from openpyxl.utils import get_column_letter, quote_sheetname
from openpyxl.worksheet.hyperlink import Hyperlink
from fmeda_tool.services.component_library_service import ComponentLibraryService


@dataclass(frozen=True)
class SourceDefinition:
    component_type: str
    fit: float | None
    item: str | None
    reference: str | None
    modes: frozenset

    @classmethod
    def from_component(cls, component, mapping, lookup_item_number):
        snapshot = component.snapshot or {}
        reference = (snapshot.get("source_reference") or snapshot.get("source_name")
                     or snapshot.get("source_type") or (mapping.library_source if mapping else None))
        if not reference and (component.library_component_id or component.failure_rate_id):
            reference = component.source_type
        item = component.item_no or snapshot.get("item_no")
        source = (snapshot.get("source_type") or (mapping.library_source if mapping else None)
                  or component.source_type or "exida")
        if not item and source.casefold() == "exida":
            record_id = (component.library_component_id or snapshot.get("library_component_id")
                         or (mapping.component_db_id if mapping else None))
            rate_id = component.failure_rate_id or snapshot.get("failure_rate_id")
            item = lookup_item_number(record_id, rate_id, "" if record_id or rate_id else component.type.strip())
        return cls(component.type, component.failure_rate, item,
                   reference, frozenset(component.failure_modes.items()))


class ReliabilitySources:
    def __init__(self, workbook, project, header_font, header_fill):
        self.sheet = workbook.create_sheet("Failure Mode Sources")
        self.sheet.append(("Component Type", "Failure Mode", "Failure-Mode Distribution (%)",
                           "Base Failure Rate (FIT)", "Item Number", "Source Reference"))
        for cell in self.sheet[1]:
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(wrap_text=True, vertical="center")
        self.sheet.row_dimensions[1].height = 28
        self.sheet.freeze_panes = "B2"

        # Group by the engineering inputs. Instance IDs and mode insertion order
        # do not distinguish definitions, but a different FIT or distribution does.
        self.components = {}
        self.rows = {}
        by_type = {}
        lookup_item_number = lru_cache(maxsize=None)(ComponentLibraryService.lookup_item_number)
        for unit in project.units:
            mappings = {m.component_instance_id: m for m in unit.component_mappings}
            for component in unit.components:
                if component.failure_modes:
                    definition = SourceDefinition.from_component(component, mappings.get(component.id), lookup_item_number)
                    self.components[id(component)] = definition
                    by_type.setdefault(component.type, {}).setdefault(definition, component.failure_modes)

        row = 2
        rule = Border(top=Side(style="thin", color="D9D9D9"))
        for component_type in sorted(by_type, key=str.casefold):
            type_start = row
            for definition, modes in by_type[component_type].items():
                start = row
                mode_rows = {}
                for name, percent in modes.items():
                    self.sheet.cell(row, 2, name)
                    self.sheet.cell(row, 3, percent / 100).number_format = "0.0%"
                    mode_rows[name] = row
                    row += 1
                self.rows[definition] = start, mode_rows
                for col, value in enumerate((definition.fit, definition.item, definition.reference), 4):
                    self._group_value(col, start, row - 1, value)
                self.sheet.cell(start, 4).number_format = "0.0000"
                for col in range(2, 7):
                    self.sheet.cell(start, col).border = rule
            self._group_value(1, type_start, row - 1, component_type)

        for index, column in enumerate(self.sheet.columns, 1):
            width = max(len(str(cell.value or "")) for cell in column)
            self.sheet.column_dimensions[get_column_letter(index)].width = min(60, max(16, width + 3))

    def _group_value(self, column, start, end, value):
        if start != end:
            self.sheet.merge_cells(start_row=start, end_row=end, start_column=column, end_column=column)
        cell = self.sheet.cell(start, column, value)
        cell.alignment = Alignment(vertical="top", wrap_text=True)

    def link_assessment(self, formulas, detail, row, component, mode):
        first, modes = self.rows[self.components[id(component)]]
        for field, column, source_row in (("mode", "B", modes[mode]), ("parent", "C", modes[mode]),
                                          ("base", "D", first)):
            cell = detail.sheet[f"{detail.columns[field]}{row}"]
            address = f"{quote_sheetname(self.sheet.title)}!${column}${source_row}"
            formulas.put(cell, address)
            cell.hyperlink = Hyperlink(ref=cell.coordinate, location=address, tooltip=f"View {self.sheet.title}")
