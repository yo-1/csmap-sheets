"""「かんたん作成」ウィザード画面。

目的・入力形式・フォルダー・解像度・色調を順に聞き、最後の確認画面で
判定した座標系・解像度・標高範囲・件数を見せてから、本体アルゴリズム
（csmapsheets:create）を標準設定で実行するための選択を返す。
Copyright (C) 2026 Yoichi Wada. GPL-3.0-only.
"""

import math

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QCursor
from qgis.PyQt.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWizard,
    QWizardPage,
)

from .easy_params import (
    FORMATS, PURPOSES, RESOLUTION_PRESETS, TONES, zone_label,
    build_parameters, epsg_for_zone,
)
from .easy_probe import probe_input
from .engine.map_sheets import dimensions


def _radio_group(title, rows, default_key):
    """(キー, 表示名, 説明...) の行からラジオボタンのグループを作る。"""
    box = QGroupBox(title)
    layout = QVBoxLayout(box)
    group = QButtonGroup(box)
    buttons = {}
    for row in rows:
        key, label = row[0], row[1]
        button = QRadioButton(label, box)
        button.setChecked(key == default_key)
        group.addButton(button)
        buttons[key] = button
        layout.addWidget(button)
        if len(row) > 2 and row[2]:
            note = QLabel(row[2], box)
            note.setWordWrap(True)
            note.setIndent(22)
            layout.addWidget(note)
    return box, buttons


def _selected(buttons):
    for key, button in buttons.items():
        if button.isChecked():
            return key
    return None


def _folder_row(page, label):
    layout = QHBoxLayout()
    edit = QLineEdit(page)
    edit.setPlaceholderText(label)
    browse = QPushButton("参照…", page)

    def choose():
        folder = QFileDialog.getExistingDirectory(page, label, edit.text())
        if folder:
            edit.setText(folder)

    browse.clicked.connect(choose)
    layout.addWidget(edit, 1)
    layout.addWidget(browse)
    return layout, edit


class _PurposePage(QWizardPage):
    def __init__(self, wizard):
        super().__init__(wizard)
        self.setTitle("何をしたいですか")
        layout = QVBoxLayout(self)
        box, self.purpose_buttons = _radio_group(
            "目的", PURPOSES, "view"
        )
        layout.addWidget(box)
        box, self.format_buttons = _radio_group(
            "入力ファイルの形式（入手元で選んでください）",
            [(key, label, "") for key, label, _enum in FORMATS],
            "gsi",
        )
        layout.addWidget(box)
        layout.addStretch(1)


class _InputPage(QWizardPage):
    def __init__(self, wizard):
        super().__init__(wizard)
        self.wizard_ref = wizard
        self.setTitle("入力データ")
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("DEMが入ったフォルダー", self))
        row, self.folder_edit = _folder_row(self, "DEMが入ったフォルダー")
        layout.addLayout(row)

        self.resolution_label = QLabel("入力DEMの解像度", self)
        layout.addWidget(self.resolution_label)
        res_row = QHBoxLayout()
        self.resolution_combo = QComboBox(self)
        for value in RESOLUTION_PRESETS:
            self.resolution_combo.addItem("%gm" % value, value)
        self.resolution_combo.setCurrentIndex(-1)
        self.resolution_spin = QDoubleSpinBox(self)
        self.resolution_spin.setRange(0, 100.0)
        self.resolution_spin.setDecimals(3)
        self.resolution_spin.setSpecialValueText("未指定")
        self.resolution_manual = False
        self.resolution_spin.setSuffix(" m")
        self.resolution_combo.currentIndexChanged.connect(
            self._resolution_preset_chosen
        )
        self.resolution_spin.valueChanged.connect(
            self._resolution_value_changed
        )
        res_row.addWidget(self.resolution_combo)
        res_row.addWidget(self.resolution_spin)
        res_row.addStretch(1)
        layout.addLayout(res_row)
        self.output_note = QLabel(
            "出力セルサイズは通常、入力DEMと同じです。", self
        )
        self.output_note.setWordWrap(True)
        layout.addWidget(self.output_note)
        self.output_override = QCheckBox("出力セルサイズを変更する", self)
        layout.addWidget(self.output_override)
        self.output_resolution_spin = QDoubleSpinBox(self)
        self.output_resolution_spin.setRange(0, 100.0)
        self.output_resolution_spin.setDecimals(3)
        self.output_resolution_spin.setSpecialValueText("未指定")
        self.output_resolution_spin.setSuffix(" m")
        self.output_resolution_spin.setValue(self.resolution_spin.value())
        self.output_resolution_spin.setEnabled(False)
        layout.addWidget(self.output_resolution_spin)
        self.output_override.toggled.connect(self._output_override_changed)
        self._last_format = None

        # テキスト・森林成果のときだけ出す欄。
        self.crs_box = QGroupBox("座標系（標高テキスト・森林航空レーザ成果）", self)
        crs_layout = QVBoxLayout(self.crs_box)
        zone_row = QHBoxLayout()
        self.zone_combo = QComboBox(self.crs_box)
        self.zone_combo.addItem("自動判定／未指定", None)
        for zone in range(1, 20):
            self.zone_combo.addItem(zone_label(zone), zone)
        self.datum_combo = QComboBox(self.crs_box)
        self.datum_combo.addItem("JGD2011", "jgd2011")
        self.datum_combo.addItem("JGD2000", "jgd2000")
        zone_row.addWidget(self.zone_combo)
        zone_row.addWidget(self.datum_combo)
        zone_row.addStretch(1)
        crs_layout.addLayout(zone_row)
        axes_box, self.axes_buttons = _radio_group(
            "座標列の順序（標高テキスト）",
            (
                ("north_east", "測量のX・Y（北方向、東方向）", ""),
                ("east_north", "GISの東・北（経度、緯度）", ""),
            ),
            "north_east",
        )
        crs_layout.addWidget(axes_box)
        layout.addWidget(self.crs_box)
        self.las_crs = QLineEdit(self)
        self.las_crs.setPlaceholderText(
            "CRSのない点群だけ入力EPSGを指定（例：32654）"
        )
        layout.addWidget(self.las_crs)
        self.las_probe_note = QLabel(
            "次へ進むと点群の座標系を確認します。Windowsの日本語パス等"
            "では一時コピーを作るため、最大1ファイル分の空き容量と"
            "時間が必要です。確認が終わるまでお待ちください。", self
        )
        self.las_probe_note.setWordWrap(True)
        self.las_probe_note.hide()
        layout.addWidget(self.las_probe_note)
        self.input_error = QLabel(self)
        self.input_error.setWordWrap(True)
        layout.addWidget(self.input_error)
        layout.addStretch(1)

    def _resolution_preset_chosen(self, index):
        if index >= 0:
            self.resolution_spin.setValue(
                self.resolution_combo.currentData()
            )

    def _resolution_value_changed(self, value):
        self.resolution_manual = value > 0
        if hasattr(self, "output_override"):
            if not self.output_override.isChecked():
                self.output_resolution_spin.setValue(value)
        for index in range(self.resolution_combo.count()):
            if abs(self.resolution_combo.itemData(index) - value) < 1e-9:
                self.resolution_combo.setCurrentIndex(index)
                return
        self.resolution_combo.setCurrentIndex(-1)

    def _output_override_changed(self, checked):
        self.output_resolution_spin.setEnabled(checked)
        if not checked:
            self.output_resolution_spin.setValue(self.resolution_spin.value())

    def output_resolution(self):
        if (self.wizard_ref.selected_format() != "lidar"
                and self.output_override.isChecked()):
            return self.output_resolution_spin.value()
        return self.resolution_spin.value()

    def initializePage(self):
        fmt = self.wizard_ref.selected_format()
        if self._last_format != fmt:
            self.output_override.setChecked(False)
            self.resolution_spin.setValue(0)
            self._last_format = fmt
        point = fmt == "lidar"
        self.resolution_label.setText(
            "出力の画素の大きさ" if point else "入力DEMの解像度"
        )
        self.output_note.setText(
            "点群には入力セルサイズがありません。"
            "作成するDEMのセルサイズを選びます。" if point else
            "出力セルサイズは通常、入力DEMと同じです。"
        )
        self.output_override.setVisible(not point)
        self.output_resolution_spin.setVisible(not point)
        self.crs_box.setVisible(fmt in ("text", "forest"))
        self.las_crs.setVisible(point)
        self.las_probe_note.setVisible(point)
        self.input_error.clear()

    def validatePage(self):
        self.input_error.clear()
        if not self.folder_edit.text().strip():
            QMessageBox.warning(
                self, "かんたん作成", "DEMが入ったフォルダーを指定してください。"
            )
            return False
        fmt = self.wizard_ref.selected_format()
        QApplication.setOverrideCursor(QCursor(Qt.CursorShape.WaitCursor))
        try:
            self.probe = probe_input(
                fmt, self.folder_edit.text().strip(),
                zone=(self.zone_combo.currentData()
                      if fmt in ("text", "forest") else None),
                datum=self.datum_combo.currentData(),
            )
        finally:
            QApplication.restoreOverrideCursor()
        if not self.probe.get("file_count"):
            QMessageBox.warning(
                self, "かんたん作成",
                "指定の入力形式に合うファイルがありません。"
                "形式とフォルダーを確認してください。",
            )
            return False
        if fmt != "lidar" and not self.resolution_manual:
            detected = self.probe.get("resolution")
            self.resolution_spin.setValue(
                detected if detected and 0.001 <= detected <= 100 else 0
            )
            self.resolution_manual = False
        if fmt == "text" and self.resolution_spin.value() < 0.01:
            self.input_error.setText(
                "標高テキストの入力格子間隔を0.01〜100mで指定してください。"
            )
            return False
        if fmt == "lidar":
            from osgeo import osr

            state = self.probe.get("las_crs_state")
            if state == "missing":
                epsg = self.las_crs.text().strip()
                srs = osr.SpatialReference()
                if (not epsg.isascii() or not epsg.isdecimal()
                        or len(epsg) > 6 or srs.ImportFromEPSG(int(epsg)) != 0
                        or not (srs.IsProjected() or srs.IsGeographic())):
                    self.input_error.setText(
                        "点群ヘッダーに座標系がありません。"
                        "有効な入力EPSGコードを指定してください。"
                    )
                    return False
                self.probe["las_input_epsg"] = int(epsg)
            elif state != "embedded":
                if state == "mixed":
                    message = (
                        "点群の入力座標系が混在しています。"
                        "同一の座標系の点群に分けてください。"
                    )
                elif state == "read_error":
                    if self.probe.get("las_crs_error") == "no_space":
                        message = (
                            "一時フォルダーの空き容量が不足しています。"
                            "TEMP/TMPの空き容量を確認してください。"
                            "日本語パス等の点群の確認には最大1ファイル分の"
                            "追加空き容量が必要です。"
                        )
                    else:
                        message = (
                            "PDALで点群を読み取れません。PDALの導入、"
                            "読み取り権限、一時フォルダーの権限と"
                            "空き容量を確認してください。"
                            "日本語パスが原因の場合は英数字のみの場所に"
                            "入力のコピーを置いて再選択してください。"
                        )
                else:
                    message = (
                        "点群の入力座標系を判定できません。"
                        "点群ヘッダーの座標系を確認してください。"
                    )
                self.input_error.setText(message)
                return False
        if self.output_resolution() <= 0:
            QMessageBox.warning(
                self, "かんたん作成",
                "出力セルサイズを確認できません。メートルで指定してください。",
            )
            return False
        return True


class _OutputPage(QWizardPage):
    def __init__(self, wizard):
        super().__init__(wizard)
        self.setTitle("色調と出力先")
        layout = QVBoxLayout(self)
        box, self.tone_buttons = _radio_group("色調", TONES, "legacy")
        layout.addWidget(box)
        layout.addWidget(QLabel("出力先フォルダー", self))
        row, self.folder_edit = _folder_row(self, "出力先フォルダー")
        layout.addLayout(row)
        note = QLabel(
            "出力先の中に、実行ごとの新しいフォルダーを作って結果を入れます。",
            self,
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)

    def validatePage(self):
        if not self.folder_edit.text().strip():
            QMessageBox.warning(
                self, "かんたん作成", "出力先フォルダーを指定してください。"
            )
            return False
        return True


class _ConfirmPage(QWizardPage):
    def __init__(self, wizard):
        super().__init__(wizard)
        self.wizard_ref = wizard
        self.probe = None
        self.setTitle("確認")
        layout = QVBoxLayout(self)
        self.summary = QLabel("", self)
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self.summary)

        layout.addWidget(
            QLabel("座標系が違う場合は、ここで選び直してください。", self)
        )
        zone_row = QHBoxLayout()
        self.zone_combo = QComboBox(self)
        self.zone_combo.addItem("判定した座標系を使う", None)
        for zone in range(1, 20):
            self.zone_combo.addItem(zone_label(zone), zone)
        self.datum_combo = QComboBox(self)
        self.datum_combo.addItem("JGD2011", "jgd2011")
        self.datum_combo.addItem("JGD2000", "jgd2000")
        zone_row.addWidget(self.zone_combo)
        zone_row.addWidget(self.datum_combo)
        zone_row.addStretch(1)
        layout.addLayout(zone_row)

        self.metres_check = QCheckBox(
            "標高はメートルで入っていて、基準もそろっています", self
        )
        layout.addWidget(self.metres_check)
        layout.addStretch(1)
        self.metres_check.toggled.connect(self.completeChanged.emit)
        self.zone_combo.currentIndexChanged.connect(self._refresh_summary)
        self.datum_combo.currentIndexChanged.connect(self._refresh_summary)

    def _refresh_summary(self):
        self.summary.setText(self._summary_text())
        self.completeChanged.emit()

    def initializePage(self):
        wizard = self.wizard_ref
        self.probe = wizard.input_page.probe
        source = (
            wizard.selected_format(), wizard.input_page.folder_edit.text()
        )
        if source != getattr(self, "_output_zone_source", None):
            self._output_zone_source = source
            self.zone_combo.setCurrentIndex(0)
        self._refresh_summary()

    def _summary_text(self):
        wizard = self.wizard_ref
        probe = self.probe or {}
        purpose = dict((row[0], row[1]) for row in PURPOSES)[
            wizard.selected_purpose()
        ]
        fmt = dict((row[0], row[1]) for row in FORMATS)[
            wizard.selected_format()
        ]
        tone = dict((row[0], row[1]) for row in TONES)[
            wizard.selected_tone()
        ]
        lines = [
            "目的：%s" % purpose,
            "入力形式：%s" % fmt,
            "ファイル：%d件" % probe.get("file_count", 0),
        ]
        if probe.get("crs_label"):
            lines.append(
                "座標系：%s。この座標系でいいですか" % probe["crs_label"]
            )
            if probe.get("crs_reason"):
                lines.append("　（%s）" % probe["crs_reason"])
        else:
            if (wizard.selected_format() == "raster"
                    and not probe.get("embedded_input_crs")):
                lines.append("入力座標系：未確認（下の注意を確認してください）")
            else:
                lines.append("出力座標系：判定できませんでした。下で選んでください。")
            if probe.get("crs_reason"):
                lines.append("　（%s）" % probe["crs_reason"])
        selected = wizard.input_page.resolution_spin.value()
        output = wizard.input_page.output_resolution()
        detected = probe.get("resolution")
        if wizard.selected_format() == "lidar":
            if probe.get("las_input_epsg"):
                lines.append("入力座標系：EPSG:%d" % probe["las_input_epsg"])
            else:
                lines.append("入力座標系：点群ヘッダーを使用")
            lines.append("出力セルサイズ：%gm" % output)
            lines.append(
                "補間半径：自動（%gm × √2 ＝ %.3fm）"
                % (output, output * math.sqrt(2))
            )
            lines.append("点の少ない場所は欠測になることがあります。")
        else:
            if detected:
                lines.append(
                    "入力解像度：検出 %gm、指定 %gm" % (detected, selected)
                )
                if abs(detected - selected) > 1e-9:
                    lines.append(
                        "選択した入力解像度が入力ファイルと違います。"
                        "戻って確認してください。"
                    )
            else:
                lines.append(
                    "入力解像度：指定 %gm（ファイルからは未確認）" % selected
                )
            lines.append("出力セルサイズ：%gm" % output)
        if probe.get("elevation_min") is not None:
            lines.append(
                "標高の範囲：%.1f〜%.1fm（%s）"
                % (
                    probe["elevation_min"],
                    probe["elevation_max"],
                    probe.get("elevation_note") or "",
                )
            )
            lines.append(
                "　標高100mの場所が100と入っていればメートルです。"
                "10000のような数字ならセンチメートルです。"
            )
        else:
            lines.append("標高の範囲：未確認（この形式では事前に読めません）")
        lines.append("色調：%s" % tone)
        lines.append(
            "出力先：%s" % wizard.output_page.folder_edit.text().strip()
        )
        for warning in probe.get("warnings", []):
            lines.append("注意：%s" % warning)
        zone, datum = self.output_zone()
        if zone is not None:
            lines.append(
                "出力座標系：%s（EPSG:%d）"
                % (zone_label(zone), epsg_for_zone(zone, datum))
            )
        if not self.input_crs_ready():
            if wizard.selected_format() == "raster":
                state = probe.get("raster_crs_state")
                if state == "missing":
                    lines.append(
                        "入力ラスタに座標系が設定されていません。"
                        "データの提供元に正しい座標系を確認してください。"
                        "QGISの処理ツールボックス「投影法の割り当て」"
                        "（Assign projection）で入力のコピーに座標系を"
                        "設定し、戻ってコピーのフォルダーを選んでください。"
                    )
                elif state == "mixed":
                    lines.append(
                        "入力ラスタの座標系が混在しています。"
                        "同じ座標系のラスタを別フォルダーにまとめ、"
                        "戻って選び直してください。"
                    )
                else:
                    lines.append(
                        "入力ラスタを確認できません。QGISで開けるか、"
                        "座標系が正しく設定されているか確認し、"
                        "戻って入力フォルダーを選び直してください。"
                    )
                lines.append("出力座標系の変更では解消しません。")
            else:
                lines.append("戻って入力データの座標系を指定してください。")
        if self._invalid_sheet_cell():
            lines.append(
                "5000図郭の幅と高さを割り切れる出力セルサイズを"
                "指定してください。画素数の上限は1億です。"
            )
        return "\n".join(lines)

    def _invalid_sheet_cell(self):
        cell = self.wizard_ref.input_page.output_resolution()
        if cell <= 0:
            return True
        cols, rows = (size / cell for size in dimensions(5000))
        return (
            abs(cols - round(cols)) > 1e-6
            or abs(rows - round(rows)) > 1e-6
            or round(cols) * round(rows) > 100000000
        )

    def output_zone(self):
        zone = self.zone_combo.currentData()
        if zone is not None:
            return zone, self.datum_combo.currentData()
        epsg = (self.probe or {}).get("crs_epsg")
        if epsg and 6669 <= epsg <= 6687:
            return epsg - 6668, "jgd2011"
        if epsg and 2443 <= epsg <= 2461:
            return epsg - 2442, "jgd2000"
        return None, None

    def input_crs_ready(self):
        wizard = self.wizard_ref
        fmt = wizard.selected_format()
        if fmt == "raster":
            return bool((self.probe or {}).get("embedded_input_crs"))
        if fmt not in ("text", "forest"):
            return True
        return (
            wizard.input_page.zone_combo.currentData() is not None
            or (fmt == "forest" and bool(
                (self.probe or {}).get("embedded_input_crs")
            ))
        )

    def isComplete(self):
        return (
            self.metres_check.isChecked()
            and bool((self.probe or {}).get("file_count"))
            and self.input_crs_ready()
            and self.output_zone()[0] is not None
            and not self._invalid_sheet_cell()
        )

    def validatePage(self):
        try:
            build_parameters(self.wizard_ref.selection())
        except ValueError as exc:
            QMessageBox.warning(self, "かんたん作成", str(exc))
            return False
        return self.isComplete()


class EasyWizard(QWizard):
    """「かんたん作成」の画面。selection() で選択辞書を返す。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("CS Map Sheets かんたん作成")
        self.setOption(QWizard.WizardOption.NoBackButtonOnStartPage, True)
        self.purpose_page = _PurposePage(self)
        self.input_page = _InputPage(self)
        self.output_page = _OutputPage(self)
        self.confirm_page = _ConfirmPage(self)
        for page in (
            self.purpose_page,
            self.input_page,
            self.output_page,
            self.confirm_page,
        ):
            self.addPage(page)
        self.setButtonText(QWizard.WizardButton.NextButton, "次へ")
        self.setButtonText(QWizard.WizardButton.BackButton, "戻って直す")
        self.setButtonText(QWizard.WizardButton.FinishButton, "この設定で作る")
        self.setButtonText(QWizard.WizardButton.CancelButton, "やめる")

    def selected_purpose(self):
        return _selected(self.purpose_page.purpose_buttons)

    def selected_format(self):
        return _selected(self.purpose_page.format_buttons)

    def selected_tone(self):
        return _selected(self.output_page.tone_buttons)

    def selection(self):
        fmt = self.selected_format()
        zone, datum = self.confirm_page.output_zone()
        embedded = fmt == "forest" and bool(
            (self.confirm_page.probe or {}).get("embedded_input_crs")
        )
        input_zone = self.input_page.zone_combo.currentData()
        input_epsg = None
        if fmt == "lidar":
            input_epsg = (self.confirm_page.probe or {}).get("las_input_epsg")
        if (fmt in ("text", "forest") and input_zone is not None
                and not embedded):
            input_epsg = epsg_for_zone(
                input_zone, self.input_page.datum_combo.currentData()
            )
        resolution = self.input_page.resolution_spin.value()
        return {
            "purpose": self.selected_purpose(),
            "format": fmt,
            "input_folder": self.input_page.folder_edit.text().strip(),
            "resolution": (
                resolution if fmt == "text"
                else resolution or self.input_page.output_resolution()
            ),
            "output_resolution": self.input_page.output_resolution(),
            "tone": self.selected_tone(),
            "output_folder": self.output_page.folder_edit.text().strip(),
            "metres_confirmed": self.confirm_page.metres_check.isChecked(),
            "zone": zone,
            "datum": datum,
            "input_epsg": input_epsg,
            "embedded_input_crs": embedded,
            "text_axes": _selected(self.input_page.axes_buttons),
        }
