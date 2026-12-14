from pathlib import Path
from PyQt6.QtWidgets import (QDialog, QFileDialog, QComboBox, QDoubleSpinBox, QFormLayout,
    QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTableWidget, QTableWidgetItem,
    QHeaderView, QAbstractItemView, QMessageBox)
from fmeda_tool.models.reference_verification import VerificationExport
from fmeda_tool.services.reference_verification import ReferenceFMEDAParserService, compare, export_verification


class ReferenceVerificationDialog(QDialog):
    def __init__(self, project, path, sheets, parent=None):
        super().__init__(parent)
        self.project = project
        self.path = Path(path)
        self.result = None
        self.setWindowTitle("Reference FMEDA Verification")
        self.resize(920, 650)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        form.addRow("Reference workbook", QLabel(self.path.name))
        self.sheet = QComboBox()
        self.sheet.addItem("Select worksheet…", None)
        for sheet in sheets:
            self.sheet.addItem(sheet, sheet)
        self.group = QComboBox()
        self.group.addItem("Select functional group…", None)
        for unit in project.units:
            self.group.addItem(unit.name, unit.id)
        form.addRow("Excel functional group", self.sheet)
        form.addRow("Application functional group", self.group)
        self.tolerance = QDoubleSpinBox()
        self.tolerance.setRange(0, 100)
        self.tolerance.setDecimals(6)
        self.tolerance.setValue(0.01)
        self.tolerance.setSuffix(" %")
        form.addRow("Tolerance relative to Excel", self.tolerance)
        layout.addWidget(QLabel("Zero references and SIL require an exact match. Missing required values fail verification."))
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Metric", "Excel FMEDA", "FMEDA Tool", "Difference (Tool − Excel)", "Status"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table)
        self.summary = QLabel()
        layout.addWidget(self.summary)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.run = QPushButton("Compare")
        self.save = QPushButton("Export Verification (.xlsx)")
        close = QPushButton("Close")
        for button in (self.run, self.save, close):
            actions.addWidget(button)
        close.clicked.connect(self.reject)
        self.run.clicked.connect(self.compare)
        self.save.clicked.connect(self.export)
        self.sheet.currentIndexChanged.connect(self.reset)
        self.group.currentIndexChanged.connect(self.reset)
        self.tolerance.valueChanged.connect(self.reset)
        self.reset()

    def reset(self):
        self.result = None
        self.table.setRowCount(0)
        self.summary.clear()
        self.run.setEnabled(self.sheet.currentIndex() > 0 and self.group.currentIndex() > 0)
        self.save.setEnabled(False)

    def compare(self):
        self.reset()
        unit = next(u for u in self.project.units if u.id == self.group.currentData())
        try:
            result = compare(self.path, self.sheet.currentData(), self.project, unit, self.tolerance.value())
        except Exception as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))
            return
        self.result = result
        self.table.setRowCount(len(result.metrics))
        for row, metric in enumerate(result.metrics):
            for col, value in enumerate((metric.name, metric.excel, metric.tool, metric.difference, metric.status)):
                text = "N/A" if value is None else format(value, ".12g") if isinstance(value, float) else str(value)
                item = QTableWidgetItem(text)
                item.setToolTip(f"Reference: {metric.source}")
                self.table.setItem(row, col, item)
        self.summary.setText(f"{len(result.metrics)} metrics checked   •   {result.passed} passed   •   "
                             f"{len(result.metrics)-result.passed} failed   •   {result.timestamp.isoformat(timespec='seconds')}")
        self.save.setEnabled(True)

    def export(self):
        name, _ = QFileDialog.getSaveFileName(self, "Export Verification", "Reference Verification.xlsx", "Excel (*.xlsx)")
        if not name:
            return
        dest = Path(name)
        if dest.suffix.lower() != ".xlsx":
            QMessageBox.warning(self, self.windowTitle(), "Choose a filename ending in .xlsx.")
            return
        if dest.resolve() == self.path.resolve() or (dest.exists() and dest.samefile(self.path)):
            QMessageBox.warning(self, self.windowTitle(), "Choose a different file from the approved reference.")
            return
        try:
            export_verification(VerificationExport(self.result), dest)
        except OSError as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))

    @classmethod
    def select_workbook(cls, project, parent):
        if not project or not project.units:
            QMessageBox.information(parent, "Reference Verification", "Open a project with a functional group first.")
            return
        path, _ = QFileDialog.getOpenFileName(parent, "Select reference FMEDA workbook", "", "Excel workbooks (*.xlsx *.xlsm)")
        if path:
            try:
                sheets = ReferenceFMEDAParserService.worksheets(path)
            except Exception as exc:
                QMessageBox.warning(parent, "Reference Verification", f"Could not open workbook: {exc}")
                return
            cls(project, path, sheets, parent).exec()
