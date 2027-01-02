"""Run in QGIS Python for a real API smoke test; skipped without QGIS."""

import unittest

try:
    from qgis.core import QgsProcessingContext, QgsProcessingFeedback

    AVAILABLE = True
except ImportError:
    AVAILABLE = False


@unittest.skipUnless(AVAILABLE, "QGIS is not installed")
class QgisTests(unittest.TestCase):
    def test_easy_wizard_output_cell_and_point_radius(self):
        from csmap_sheets.easy_wizard import EasyWizard
        from csmap_sheets.easy_params import build_parameters

        wizard = EasyWizard()
        page = wizard.input_page
        page.initializePage()
        page.resolution_spin.setValue(1.0)
        self.assertEqual(page.output_resolution(), 1.0)
        page.output_override.setChecked(True)
        page.output_resolution_spin.setValue(2.0)
        self.assertEqual(page.output_resolution(), 2.0)
        page.resolution_spin.setValue(0.5)
        self.assertEqual(page.output_resolution(), 2.0)
        page.output_override.setChecked(False)
        self.assertEqual(page.output_resolution(), 0.5)
        wizard.purpose_page.format_buttons["lidar"].setChecked(True)
        page.initializePage()
        self.assertEqual(page.resolution_label.text(), "出力の画素の大きさ")
        self.assertTrue(page.output_override.isHidden())
        page.resolution_spin.setValue(1.0)
        summary = wizard.confirm_page._summary_text()
        self.assertIn("1.414m", summary)
        self.assertNotIn("入力解像度", summary)
        selected = wizard.selection()
        selected.update(input_folder="/data/points", output_folder="/out",
                        metres_confirmed=True)
        self.assertEqual(build_parameters(selected)["CELL"], 1.0)
        self.assertEqual(build_parameters(selected)["POINT_RADIUS_MODE"], 0)
        wizard.close()

    def test_easy_wizard_raster_crs_guidance_and_safe_stop(self):
        from csmap_sheets.easy_wizard import EasyWizard

        wizard = EasyWizard()
        wizard.purpose_page.format_buttons["raster"].setChecked(True)
        wizard.input_page.initializePage()
        wizard.input_page.resolution_spin.setValue(1.0)
        page = wizard.confirm_page
        page.zone_combo.setCurrentIndex(9)
        page.metres_check.setChecked(True)
        for state, expected in (
            ("missing", "Assign projection"),
            ("mixed", "同じ座標系のラスタを別フォルダー"),
            ("unreadable", "QGISで開けるか"),
        ):
            with self.subTest(state=state):
                page.probe = {
                    "file_count": 1, "embedded_input_crs": False,
                    "raster_crs_state": state,
                }
                self.assertFalse(page.isComplete())
                summary = page._summary_text()
                self.assertIn(expected, summary)
                self.assertIn("出力座標系の変更では解消しません", summary)
                self.assertNotIn("戻って入力データの座標系を指定", summary)
        page.probe = {"file_count": 1, "embedded_input_crs": True}
        self.assertTrue(page.isComplete())
        wizard.close()

    def test_easy_completion_distinguishes_cancel_from_failure(self):
        from unittest.mock import Mock
        from csmap_sheets.plugin import CSMapSheetsPlugin

        iface = Mock()
        plugin = CSMapSheetsPlugin(iface)
        bar = iface.messageBar.return_value
        for success, cancelled, notices, method, phrase in (
            (False, True, [], "pushInfo", "中止"),
            (False, False, [], "pushWarning", "失敗"),
            (True, False, [], "pushSuccess", "終わりました"),
            (True, False, ["warning"], "pushWarning", "完了"),
        ):
            with self.subTest(success=success, cancelled=cancelled,
                              notices=notices):
                bar.reset_mock()
                feedback = QgsProcessingFeedback()
                if cancelled:
                    feedback.cancel()
                feedback.notices = notices
                plugin._report_easy_outcome(
                    success, {"OUTPUT": "test"}, feedback
                )
                self.assertEqual(len(bar.method_calls), 1)
                self.assertEqual(bar.method_calls[0][0], method)
                self.assertIn(phrase, bar.method_calls[0][1][1])

    def test_las_probe_wait_cursor_and_capacity_guidance(self):
        from unittest.mock import patch
        from qgis.PyQt.QtCore import Qt
        from qgis.PyQt.QtWidgets import QApplication
        from csmap_sheets.easy_wizard import EasyWizard

        wizard = EasyWizard()
        self.addCleanup(wizard.close)
        wizard.purpose_page.format_buttons["lidar"].setChecked(True)
        page = wizard.input_page
        page.initializePage()
        page.folder_edit.setText("test")
        page.resolution_spin.setValue(1.0)
        self.assertIn("空き容量", page.las_probe_note.text())
        previous = QApplication.overrideCursor()
        previous_shape = previous.shape() if previous else None

        def probe(*args, **kwargs):
            self.assertEqual(QApplication.overrideCursor().shape(),
                             Qt.CursorShape.WaitCursor)
            return {"file_count": 1, "las_crs_state": "read_error",
                    "las_crs_error": "no_space"}

        module = "csmap_sheets.easy_wizard.probe_input"
        with patch(module, side_effect=probe):
            self.assertFalse(page.validatePage())
        self.assertIn("空き容量が不足", page.input_error.text())
        after = QApplication.overrideCursor()
        self.assertEqual(after.shape() if after else None, previous_shape)
        with patch(module, side_effect=RuntimeError("probe failed")):
            with self.assertRaisesRegex(RuntimeError, "probe failed"):
                page.validatePage()
        after = QApplication.overrideCursor()
        self.assertEqual(after.shape() if after else None, previous_shape)

    def test_profile_widget_confirms_normalized_path_and_cancellation(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from qgis.PyQt.QtWidgets import QWidget, QMessageBox
        from processing.gui.wrappers import (
            WidgetWrapperFactory, InvalidParameterValue,
        )
        from csmap_sheets.algorithm import CSMapAlgorithm

        alg = CSMapAlgorithm()
        alg.initAlgorithm()
        dialog = QWidget()
        wrapper = WidgetWrapperFactory.create_wrapper(
            alg.parameterDefinition("SAVE_PROFILE"), dialog,
        )
        with tempfile.TemporaryDirectory() as tmp:
            base = str(Path(tmp) / "設定")
            target = Path(base + ".json")
            target.write_text("original")
            wrapper.setValue(base)
            with patch(
                "csmap_sheets.profile_widget.QMessageBox.question",
                return_value=QMessageBox.StandardButton.No,
            ) as question:
                with self.assertRaises(InvalidParameterValue):
                    wrapper.value()
                self.assertIn(str(target), question.call_args.args[2])
            self.assertEqual(target.read_text(), "original")
            with patch(
                "csmap_sheets.profile_widget.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Yes,
            ) as question:
                self.assertEqual(wrapper.value(), str(target))
                self.assertEqual(wrapper.value(), str(target))
                self.assertEqual(question.call_count, 1)
            with patch(
                "csmap_sheets.profile_widget.QFileDialog.getSaveFileName",
                return_value=(base, "JSON (*.json)"),
            ), patch(
                "csmap_sheets.profile_widget.QMessageBox.question",
                return_value=QMessageBox.StandardButton.No,
            ):
                wrapper.setValue("prior.JSON")
                wrapper._browse()
                self.assertEqual(wrapper.edit.text(), "prior.JSON")
            wrapper.setValue("")
            self.assertIsNone(wrapper.value())

    def test_point_radius_new_dialog_vs_legacy_api(self):
        from csmap_sheets.algorithm import CSMapAlgorithm

        alg = CSMapAlgorithm()
        alg.initAlgorithm()
        context = QgsProcessingContext()
        self.assertEqual(
            alg.parameterAsEnum({}, "POINT_RADIUS_MODE", context), 1)
        dialog = alg.createCustomParametersWidget()
        wrappers = dialog.mainWidget().wrappers
        mode = wrappers["POINT_RADIUS_MODE"]
        self.assertEqual(mode.value(), 0)
        dialog.setParameters(
            {"INPUT_TYPE": 3, "CELL": 5.0, "POINT_RADIUS_MODE": 0})
        mode._refresh_radius()
        self.assertIn("7.07107", mode.label.text())
        wrappers["PROFILE"].setParameterValue(2, context)
        mode._refresh_radius()
        self.assertIn("2.82843", mode.label.text())
        # Legacy history must not inherit the fresh dialog's auto mode.
        dialog.setParameters({"POINT_RADIUS": 3.5})
        mode._refresh_radius()
        self.assertIn("手動 3.5 m", mode.label.text())
        self.assertEqual(mode.value(), 1)
        import tempfile
        from pathlib import Path
        import json
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profile.json"
            path.write_text(json.dumps(
                {"cell_size": 5.0, "point_radius_mode": "auto"}))
            dialog.setParameters({"PROFILE": 4, "PROFILE_FILE": str(path),
                                  "POINT_RADIUS_MODE": 1})
            mode._refresh_radius()
            self.assertIn("自動 7.07107 m", mode.label.text())
            path.write_text(json.dumps({"point_radius": 4.0}))
            mode._refresh_radius()
            self.assertIn("手動 4 m", mode.label.text())
        dialog.close()

    def test_sheet_index_style_on_first_and_repeated_load(self):
        import tempfile
        from pathlib import Path
        from qgis.core import QgsVectorLayer, QgsVectorFileWriter, QgsProject
        from qgis.PyQt.QtCore import Qt
        from csmap_sheets.engine.output_style import write_sheet_index_style

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sheet_index.gpkg"
            layer = QgsVectorLayer("Polygon?crs=EPSG:6677", "sheets", "memory")
            options = QgsVectorFileWriter.SaveVectorOptions()
            options.driverName = "GPKG"
            QgsVectorFileWriter.writeAsVectorFormatV3(
                layer, str(path),
                QgsProject.instance().transformContext(), options,
            )
            write_sheet_index_style(path)
            for _ in range(2):
                loaded = QgsVectorLayer(str(path), "sheets", "ogr")
                self.assertTrue(loaded.isValid())
                symbol_layer = loaded.renderer().symbol().symbolLayer(0)
                self.assertEqual(
                    symbol_layer.brushStyle(), Qt.BrushStyle.NoBrush
                )
                self.assertEqual(
                    symbol_layer.strokeStyle(), Qt.PenStyle.SolidLine
                )
                loaded = None

    def test_processing_output_layer_type_hints(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from qgis.core import QgsProject, QgsProcessingUtils
        from csmap_sheets.algorithm import CSMapAlgorithm

        with TemporaryDirectory() as tmp:
            alg = CSMapAlgorithm()
            alg.initAlgorithm()
            alg.result_dir = Path(tmp)
            alg.load_outputs = True
            alg.settings = dict(
                xyz_enabled=False, merged_geotiff_enabled=False,
                merged_dem_enabled=False,
            )
            project = QgsProject()
            context = QgsProcessingContext()
            context.setProject(project)
            with patch("csmap_sheets.engine.pipeline.run"):
                outputs = alg.processAlgorithm(
                    {}, context, QgsProcessingFeedback()
                )
            for name, hint in (
                ("CS_IMAGE", QgsProcessingUtils.LayerHint.Raster),
                ("SHEET_INDEX", QgsProcessingUtils.LayerHint.Vector),
            ):
                with self.subTest(name=name):
                    details = context.layerToLoadOnCompletionDetails(
                        outputs[name]
                    )
                    self.assertEqual(details.layerTypeHint, hint)

    def test_processing_index_style_overrides_configured_polygon_fill(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from qgis.core import (
            QgsVectorLayer, QgsVectorFileWriter, QgsProject, QgsFillSymbol,
        )
        from qgis.PyQt.QtCore import Qt
        from processing.core.ProcessingConfig import ProcessingConfig
        from processing.gui.Postprocessing import handleAlgorithmResults
        from csmap_sheets.algorithm import CSMapAlgorithm
        from csmap_sheets.engine.output_style import write_sheet_index_style

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "sheet_index.gpkg"
            from osgeo import gdal
            raster = gdal.GetDriverByName("GTiff").Create(
                str(root / "tiny.tif"), 1, 1, 1, gdal.GDT_Byte,
            )
            raster.SetGeoTransform((0, 1, 0, 1, 0, -1))
            gdal.Translate(str(root / "cs_relief.vrt"), raster, format="VRT")
            raster = None
            project = QgsProject()
            layer = QgsVectorLayer("Polygon?crs=EPSG:6677", "sheets", "memory")
            options = QgsVectorFileWriter.SaveVectorOptions()
            options.driverName = "GPKG"
            QgsVectorFileWriter.writeAsVectorFormatV3(
                layer, str(path), project.transformContext(), options,
            )
            write_sheet_index_style(path)
            layer.renderer().setSymbol(QgsFillSymbol.createSimple({
                "style": "solid", "color": "200,160,100,255",
            }))
            solid_style = root / "global-polygon.qml"
            layer.saveNamedStyle(str(solid_style))
            setting = ProcessingConfig.VECTOR_POLYGON_STYLE
            previous = ProcessingConfig.getSetting(setting)
            try:
                ProcessingConfig.setSettingValue(setting, str(solid_style))
                alg = CSMapAlgorithm()
                alg.initAlgorithm()
                alg.result_dir = root
                alg.load_outputs = True
                alg.settings = dict(
                    xyz_enabled=False, merged_geotiff_enabled=False,
                    merged_dem_enabled=False,
                )
                context = QgsProcessingContext()
                context.setProject(project)
                feedback = QgsProcessingFeedback()
                with patch("csmap_sheets.engine.pipeline.run"):
                    alg.processAlgorithm({}, context, feedback)
                # Real Processing destroys its execution clone before loading.
                del alg
                import gc
                gc.collect()
                alg = CSMapAlgorithm()
                alg.initAlgorithm()
                self.assertTrue(handleAlgorithmResults(alg, context, feedback))
                loaded = [layer for layer in project.mapLayers().values()
                          if isinstance(layer, QgsVectorLayer)]
                self.assertEqual(len(loaded), 1)
                symbol = loaded[0].renderer().symbol().symbolLayer(0)
                self.assertEqual(symbol.brushStyle(), Qt.BrushStyle.NoBrush)
                self.assertEqual(symbol.strokeStyle(), Qt.PenStyle.SolidLine)
            finally:
                ProcessingConfig.setSettingValue(setting, previous)
                project.removeAllMapLayers()

    def test_settings_profile_round_trip(self):
        import json
        import tempfile
        from pathlib import Path
        from qgis.core import QgsProcessingException
        from csmap_sheets.algorithm import CSMapAlgorithm

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dem = root / "dem.tif"
            dem.touch()
            profile = root / "settings.json"
            parameters = {
                "FILES": [str(dem)],
                "CRS": "EPSG:6677",
                "METRES": True,
                "OUTPUT": str(root),
                "SAVE_PROFILE": str(profile.with_suffix("")),
                "SIGMA_UNIT": 1,
                "SIGMA_PX": 4.5,
                "SLOPE_ALGORITHM": 1,
                "XYZ_FORMAT": 1,
                "XYZ_WEBP_QUALITY": 83,
                "MERGED_DEM": True,
            }
            context = QgsProcessingContext()
            feedback = QgsProcessingFeedback()
            original = CSMapAlgorithm()
            original.initAlgorithm()
            self.assertTrue(
                original.prepareAlgorithm(parameters, context, feedback)
            )
            saved = json.loads(profile.read_text())["settings"]
            self.assertIn("max_input_pixels", saved)
            self.assertIs(saved["merged_dem_enabled"], True)
            # A profile cannot replace the current input/output/CRS or
            # confirmation.
            payload = json.loads(profile.read_text())
            payload["settings"].update(
                inputs=["missing.tif"],
                output_dir="wrong",
                target_crs="invalid",
                input_type="lidar",
                confirm_elevation_metres=False,
            )
            profile.write_text(json.dumps(payload), encoding="utf-8-sig")
            loaded = CSMapAlgorithm()
            loaded.initAlgorithm()
            self.assertTrue(
                loaded.prepareAlgorithm(
                    {
                        "FILES": [str(dem)],
                        "CRS": "EPSG:6677",
                        "METRES": True,
                        "OUTPUT": str(root),
                        "PROFILE": 4,
                        "PROFILE_FILE": str(profile),
                    },
                    context,
                    feedback,
                )
            )
            for key, value in saved.items():
                self.assertEqual(loaded.settings[key], value, key)
            self.assertEqual(loaded.settings["inputs"], [str(dem)])
            self.assertEqual(loaded.settings["input_type"], "raster")
            self.assertTrue(loaded.settings["confirm_elevation_metres"])
            self.assertEqual(Path(loaded.settings["output_dir"]).parent, root)
            payload["settings"]["unknown_setting"] = 1
            profile.write_text(json.dumps(payload))
            # Unknown keys are rejected by merge_settings_profile() before
            # validate_config(); both paths reject, only the wording differs.
            with self.assertRaisesRegex(
                QgsProcessingException, "設定プロファイルに不明な項目があります"
            ):
                loaded.prepareAlgorithm(
                    {
                        "FILES": [str(dem)],
                        "CRS": "EPSG:6677",
                        "METRES": True,
                        "OUTPUT": str(root),
                        "PROFILE": 4,
                        "PROFILE_FILE": str(profile),
                    },
                    context,
                    feedback,
                )

    def test_geotiff_ignores_text_grid_spacing(self):
        import tempfile
        from pathlib import Path
        import numpy as np
        from osgeo import gdal, osr
        from csmap_sheets.algorithm import CSMapAlgorithm

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dem = root / "dem.tif"
            srs = osr.SpatialReference()
            srs.ImportFromEPSG(6677)
            source = gdal.GetDriverByName("GTiff").Create(
                str(dem), 64, 64, 1, gdal.GDT_Float32,
            )
            source.SetProjection(srs.ExportToWkt())
            source.SetGeoTransform((-100, 1, 0, 0, 0, -1))
            yy, xx = np.mgrid[:64, :64]
            source.GetRasterBand(1).WriteArray(100 + xx * .2 + yy * .1)
            source.GetRasterBand(1).SetNoDataValue(-9999)
            source = None
            images = []
            for spacing in (1, 7):
                alg = CSMapAlgorithm()
                alg.initAlgorithm()
                parameters = {
                    "FILES": [str(dem)], "CRS": "EPSG:6677",
                    "METRES": True, "OUTPUT": str(root),
                    "TEXT_CELL": spacing, "CELL": 1, "LEVEL": 3,
                    "LOAD": False, "XYZ": False, "MERGED_GEOTIFF": False,
                }
                context = QgsProcessingContext()
                feedback = QgsProcessingFeedback()
                self.assertTrue(alg.prepareAlgorithm(
                    parameters, context, feedback,
                ))
                outputs = alg.processAlgorithm(parameters, context, feedback)
                image = gdal.Open(outputs["CS_IMAGE"])
                self.assertEqual(abs(image.GetGeoTransform()[1]), 1)
                images.append(image.ReadAsArray())
                image = None
            np.testing.assert_array_equal(*images)

    def test_invalid_settings_profile_structure(self):
        import json
        import tempfile
        from pathlib import Path
        from qgis.core import QgsProcessingException
        from csmap_sheets.algorithm import CSMapAlgorithm

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dem = root / "dem.tif"
            dem.touch()
            profile = root / "settings.json"
            for data in ([], None, {"settings": []}, {"settings": None}):
                with self.subTest(data=data):
                    profile.write_text(json.dumps(data))
                    alg = CSMapAlgorithm()
                    alg.initAlgorithm()
                    with self.assertRaisesRegex(
                        QgsProcessingException, "JSONオブジェクト"
                    ):
                        alg.prepareAlgorithm(
                            {
                                "FILES": [str(dem)],
                                "CRS": "EPSG:6677",
                                "METRES": True,
                                "OUTPUT": str(root),
                                "PROFILE": 4,
                                "PROFILE_FILE": str(profile),
                            },
                            QgsProcessingContext(),
                            QgsProcessingFeedback(),
                        )

    def test_file_selection_limit_checked_before_qgis_validation(self):
        # v0.11.0: 個別選択の件数・存在は、QGIS標準の検査（各ファイルを開く）より前に検査する
        import tempfile
        from pathlib import Path
        from csmap_sheets.algorithm import (
            CSMapAlgorithm,
            INDIVIDUAL_FILE_SELECTION_LIMIT,
        )

        alg = CSMapAlgorithm()
        alg.initAlgorithm()
        context = QgsProcessingContext()
        with tempfile.TemporaryDirectory() as tmp:
            files = []
            for i in range(INDIVIDUAL_FILE_SELECTION_LIMIT + 1):
                path = Path(tmp) / f"{i:03d}.xml"
                path.write_text("<x/>")
                files.append(str(path))
            ok, message = alg.checkParameterValues({"FILES": files}, context)
            self.assertFalse(ok)
            self.assertIn("入力フォルダー", message)
            ok, message = alg.checkParameterValues(
                {"FILES": [str(Path(tmp) / "missing.xml")]}, context
            )
            self.assertFalse(ok)
            self.assertIn("見つかりません", message)

    def test_documentation_and_parameter_defaults(self):
        from csmap_sheets.algorithm import CSMapAlgorithm

        alg = CSMapAlgorithm()
        alg.initAlgorithm()
        self.assertEqual(
            alg.helpUrl(),
            "https://github.com/yo-1/csmap-sheets/blob/main/docs/"
            "user-guide.md",
        )
        self.assertIn('">利用手順書</a>', alg.shortHelpString())
        self.assertIn(
            'recommended-settings.md">推奨設定</a>', alg.shortHelpString(),
        )
        for key, expected in {
            "PROFILE": 0, "RENDER_MODE": 0, "LEGACY_PRESET": 0,
            "CELL": 1.0, "LEVEL": 0, "SIGMA_UNIT": 0, "SIGMA": 3.0,
            "SLOPE_ALGORITHM": 0, "CURVE_LIMIT": 0.1,
            "ELEV_MIN": 200.0, "ELEV_MAX": 2000.0,
            "ELEV_AUTO": False, "XYZ": True,
        }.items():
            with self.subTest(key=key):
                self.assertEqual(
                    alg.parameterDefinition(key).defaultValue(), expected,
                )

    def test_algorithm_parameters(self):
        from csmap_sheets.algorithm import CSMapAlgorithm

        alg = CSMapAlgorithm()
        alg.initAlgorithm()
        self.assertEqual(alg.name(), "create")
        self.assertIsNotNone(alg.parameterDefinition("DEMS"))
        self.assertEqual(
            alg.parameterDefinition("LEGACY_VALLEY_RGB").type(), "color"
        )
        self.assertEqual(
            alg.parameterDefinition("FME_CURVATURE_B_MID").type(), "color"
        )
        self.assertIsNotNone(alg.outputDefinition("DEM_MERGED_GEOTIFF"))
        self.assertIs(
            alg.parameterDefinition("MERGED_DEM").defaultValue(), False
        )
        self.assertIsNotNone(alg.outputDefinition("SHEET_INDEX"))
        self.assertIsNotNone(alg.outputDefinition("XYZ_FOLDER"))
        self.assertIsNone(alg.parameterDefinition("ZONE"))
        for key in (
            "PROFILE",
            "PROFILE_FILE",
            "SAVE_PROFILE",
            "RENDER_MODE",
            "FME_STRETCH",
            "XYZ",
            "XYZ_FORMAT",
            "XYZ_WEBP_LOSSLESS",
            "XYZ_WEBP_QUALITY",
            "XYZ_MIN",
            "XYZ_MAX",
            "XYZ_LIMIT",
            "INPUT_TYPE",
            "FILES",
            "INPUT_FOLDER",
            "PDAL",
            "LIDAR_MODE",
            "TEXT_COLUMNS",
        ):
            self.assertIsNotNone(alg.parameterDefinition(key))
        # XYZ_FORMAT defaults to PNG; WebP is opt-in (handover doc 2026-09-27,
        # section 3). MBTiles was added as a third option in v0.14.0
        # (Issue #63); the default stays PNG.
        self.assertEqual(
            alg.parameterDefinition("XYZ_FORMAT").defaultValue(), 0
        )
        self.assertEqual(
            len(alg.parameterDefinition("XYZ_FORMAT").options()), 3
        )
        # WebPは既定で非可逆(lossy)（v0.12.0、ユーザー決定2026-10-04。v0.11.0までは可逆が既定）。
        self.assertEqual(
            alg.parameterDefinition("XYZ_WEBP_LOSSLESS").defaultValue(), False
        )
        self.assertEqual(
            alg.parameterDefinition("XYZ_WEBP_QUALITY").defaultValue(), 75
        )
        # PROFILE must keep the FME-manual and provisional ±0.03 curvature
        # figures as separate,
        # clearly-labelled choices (2026-09-20/24 decisions), not merged into
        # one default.
        options = alg.parameterDefinition("PROFILE").options()
        self.assertEqual(len(options), 5)
        self.assertIn("0.1", options[1])
        self.assertIn("0.1", options[2])
        self.assertIn("0.03", options[3])
        # FME_STRETCH's default selection should reproduce the manual's own
        # documented output
        # (色の鮮明化) out of the box, not silently skip it.
        self.assertEqual(
            alg.parameterDefinition("FME_STRETCH").defaultValue(), 1
        )
        # v0.12.0: σの指定方式。既定は地上距離（m）3m、画素数の初期値は3px。
        self.assertEqual(
            alg.parameterDefinition("SIGMA_UNIT").defaultValue(), 0
        )
        self.assertEqual(
            len(alg.parameterDefinition("SIGMA_UNIT").options()), 2
        )
        self.assertEqual(alg.parameterDefinition("SIGMA").defaultValue(), 3.0)
        self.assertEqual(
            alg.parameterDefinition("SIGMA_PX").defaultValue(), 3.0
        )
        self.assertEqual(
            alg.parameterDefinition("NODATA_EDGE_MODE").defaultValue(), 0
        )
        self.assertEqual(
            len(alg.parameterDefinition("NODATA_EDGE_MODE").options()), 2
        )
        # v0.12.0: すべての項目の表示名の先頭に【区分】が付き、σの3欄は続けて並ぶ
        names = [d.name() for d in alg.parameterDefinitions()]
        for definition in alg.parameterDefinitions():
            self.assertTrue(
                definition.description().startswith("【"), definition.name()
            )
        self.assertEqual(
            names[names.index("SIGMA_UNIT"): names.index("SIGMA_UNIT") + 5],
            [
                "SIGMA_UNIT",
                "SIGMA",
                "SIGMA_PX",
                "SLOPE_ALGORITHM",
                "NODATA_EDGE_MODE",
            ],
        )
        # Issue #45 案A: 形式別の区分名に対象形式を併記する
        self.assertTrue(
            alg.parameterDefinition("LIDAR_MODE")
            .description()
            .startswith("【点群（LAS・LAZ）】")
        )
        self.assertTrue(
            alg.parameterDefinition("TEXT_MODE")
            .description()
            .startswith("【テキスト（XYZ・CSV）】")
        )
        self.assertTrue(
            alg.parameterDefinition("FOREST_AXES")
            .description()
            .startswith("【森林レーザ（LEM・CSV格子・TIFF）】")
        )
        self.assertIn(
            "標高ラスタ形式のみ", alg.parameterDefinition("DEMS").description()
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
