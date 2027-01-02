"""JSON destination widget with confirmation for the final filename."""
import json
from processing.gui.AlgorithmDialog import AlgorithmDialog
from pathlib import Path

from processing.gui.wrappers import (
    WidgetWrapper, InvalidParameterValue, EnumWidgetWrapper,
    DIALOG_STANDARD,
)
from qgis.PyQt.QtWidgets import (
    QFileDialog, QHBoxLayout, QLineEdit, QMessageBox, QToolButton, QWidget,
)
from qgis.core import QgsVariantUtils

from .profile_paths import json_path


class ProfileDestinationWidgetWrapper(WidgetWrapper):
    def createWidget(self, **kwargs):
        panel = QWidget()
        layout = QHBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        self.edit = QLineEdit(panel)
        self.button = QToolButton(panel)
        self.button.setText("…")
        self.button.setToolTip("設定JSONの保存先を選択")
        layout.addWidget(self.edit)
        layout.addWidget(self.button)
        self._confirmed = None
        self.edit.textChanged.connect(self._changed)
        self.button.clicked.connect(self._browse)
        return panel

    def _changed(self):
        self._confirmed = None
        self.widgetValueHasChanged.emit(self)

    def _confirm(self, filename):
        if Path(filename).exists() and self._confirmed != filename:
            answer = QMessageBox.question(
                self.widget, "設定JSONの上書き確認",
                "次のファイルを上書きしますか？\n" + filename,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return False
        self._confirmed = filename
        return True

    def _browse(self):
        # Confirm only after appending the suffix, even on platforms whose
        # native save dialog does not supply an extension.
        filename, _ = QFileDialog.getSaveFileName(
            self.widget, "設定JSONの保存先", self.edit.text(), "JSON (*.json)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if filename:
            filename = json_path(filename)
            if self._confirm(filename):
                self.edit.setText(filename)
                self._confirmed = filename

    def setValue(self, value):
        self.edit.setText("" if QgsVariantUtils.isNull(value) else str(value))

    def value(self):
        filename = json_path(self.edit.text())
        if not filename:
            return None
        if not self._confirm(filename):
            raise InvalidParameterValue()
        return filename


class PointRadiusModeWidgetWrapper(EnumWidgetWrapper):
    ("New GUI settings select auto; omitted legacy API arguments "
     "stay manual.")

    def __init__(self, *args, **kwargs):
        self._dependencies = {}
        super().__init__(*args, **kwargs)
        if self.dialogType == DIALOG_STANDARD:
            self.widget.setCurrentIndex(0)
            self.widget.currentIndexChanged.connect(self._selection_changed)

    def _selection_changed(self, *_):
        self._refresh_radius()
        self.widgetValueHasChanged.emit(self)

    def postInitialize(self, wrappers):
        if self.dialogType != DIALOG_STANDARD:
            return
        for wrapper in wrappers:
            name = wrapper.parameterDefinition().name()
            if name in ("CELL", "PROFILE", "PROFILE_FILE", "POINT_RADIUS",
                        "INPUT_TYPE", "TEXT_MODE"):
                self._dependencies[name] = wrapper
                wrapper.widgetValueHasChanged.connect(self._refresh_radius)
        self._refresh_radius()

    def _refresh_radius(self, *_):
        if self.dialogType != DIALOG_STANDARD or self.label is None:
            return
        from .engine.input_sources import point_radius_record
        from .engine.pipeline import merge_settings_profile
        title = self.parameterDefinition().description()
        try:
            values = {name: wrapper.parameterValue()
                      for name, wrapper in self._dependencies.items()}
            config = dict(
                cell_size=float(values["CELL"]),
                point_radius_mode=("auto", "manual")[self.value()],
                point_radius=float(values["POINT_RADIUS"]),
                input_type=("raster", "gsi", "text", "lidar", "forest")[
                    int(values["INPUT_TYPE"])],
                text_mode=("grid", "points")[int(values["TEXT_MODE"])],
            )
            profile = int(values["PROFILE"])
            if profile in (1, 2, 3):
                config["cell_size"] = 2.0 if profile == 2 else 1.0
            elif profile == 4:
                data = json.loads(Path(values["PROFILE_FILE"]).read_text(
                    encoding="utf-8-sig"))
                config, _ = merge_settings_profile(data, config)
            record = point_radius_record(config)
            if record["applied"]:
                mode = "自動" if record["mode"] == "auto" else "手動"
                title += f"（実効：{mode} {record['effective_radius_m']:.6g} m）"
            else:
                title += "（現在の入力には適用しません）"
        except (KeyError, IndexError, TypeError, ValueError, OSError):
            title += "（実効値は実行時に確認）"
        self.label.setText(title)


class RadiusAlgorithmDialog(AlgorithmDialog):
    def setParameters(self, parameters):
        # Processing history / saved parameters predate the mode key.
        if parameters and "POINT_RADIUS_MODE" not in parameters:
            parameters = dict(parameters, POINT_RADIUS_MODE=1)
            parameters.setdefault("POINT_RADIUS", 2.0)
        super().setParameters(parameters)
