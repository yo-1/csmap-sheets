"""「かんたん作成」試作のヘッドレス検証（Linux予備検証用）。

QT_QPA_PLATFORM=offscreen で実行する。合成DEMでウィザード生成・画面遷移・
確認画面表示・本体実行（まず見る／図郭）を通し、run.jsonの固定値を確かめる。
Windows実機の代わりにはならない。
"""

import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qgis.core import QgsApplication  # noqa: E402

app = QgsApplication([], False)
app.initQgis()
from processing.core.Processing import Processing  # noqa: E402

Processing.initialize()


def make_dem(folder):
    import numpy as np
    from osgeo import gdal, osr

    folder.mkdir(parents=True)
    path = folder / "dem.tif"
    size = 200
    y, x = np.mgrid[0:size, 0:size]
    elev = (
        200
        + 80 * np.exp(-(((x - 70) / 35.0) ** 2 + ((y - 80) / 30.0) ** 2))
        + 50 * np.exp(-(((x - 150) / 25.0) ** 2 + ((y - 140) / 40.0) ** 2))
        + x * 0.1
    ).astype("float32")
    ds = gdal.GetDriverByName("GTiff").Create(
        str(path), size, size, 1, gdal.GDT_Float32
    )
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(6677)  # 平面直角座標系 第IX系
    ds.SetProjection(srs.ExportToWkt())
    ds.SetGeoTransform((-1000, 1.0, 0, 1000, 0, -1.0))
    band = ds.GetRasterBand(1)
    band.SetNoDataValue(-9999)
    band.WriteArray(elev)
    ds = None
    return path


def main(screenshot_dir):
    import processing
    from qgis.PyQt.QtWidgets import QApplication, QWidget

    import csmap_sheets
    from csmap_sheets.easy_params import build_parameters
    from csmap_sheets.easy_wizard import EasyWizard

    screenshot_dir = Path(screenshot_dir)
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    results = {}

    iface = Mock()
    window = QWidget()
    iface.mainWindow.return_value = window
    plugin = csmap_sheets.classFactory(iface)
    plugin.initGui()
    assert plugin.easy_action is not None
    assert plugin.easy_action.text() == "かんたん作成"
    menu_labels = [
        call.args[1].text()
        for call in iface.addPluginToRasterMenu.call_args_list
    ]
    assert "かんたん作成" in menu_labels, menu_labels
    results["menu"] = menu_labels
    assert QgsApplication.processingRegistry().algorithmById(
        "csmapsheets:create"
    )

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        dem_folder = root / "dem"
        make_dem(dem_folder)
        out_folder = root / "out"
        out_folder.mkdir()

        wizard = EasyWizard(window)
        wizard.resize(720, 640)
        wizard.purpose_page.format_buttons["raster"].setChecked(True)
        wizard.show()
        QApplication.processEvents()
        assert wizard.grab().save(
            str(screenshot_dir / "01-purpose-format.png")
        )
        wizard.next()
        QApplication.processEvents()
        wizard.input_page.folder_edit.setText(str(dem_folder))
        assert wizard.grab().save(str(screenshot_dir / "02-input.png"))
        wizard.next()
        QApplication.processEvents()
        wizard.output_page.folder_edit.setText(str(out_folder))
        assert wizard.grab().save(str(screenshot_dir / "03-tone-output.png"))
        wizard.next()
        QApplication.processEvents()
        summary = wizard.confirm_page.summary.text()
        results["confirm_summary"] = summary
        assert "第IX系" in summary, summary
        assert "ファイル：1件" in summary, summary
        assert "標高の範囲" in summary, summary
        assert not wizard.confirm_page.isComplete()  # メートル確認前
        wizard.confirm_page.metres_check.setChecked(True)
        assert wizard.confirm_page.isComplete()
        assert wizard.input_page.output_resolution() == 1.0
        wizard.input_page.resolution_spin.setValue(3.0)
        assert not wizard.confirm_page.isComplete()
        wizard.input_page.resolution_spin.setValue(1.0)
        assert wizard.grab().save(str(screenshot_dir / "04-confirm.png"))

        selection = wizard.selection()
        results["selection"] = dict(selection)
        params = build_parameters(selection)
        results["view_params"] = {
            key: params[key]
            for key in ("SHEETS", "XYZ", "MERGED_GEOTIFF", "CELL", "SIGMA")
        }
        out = processing.run("csmapsheets:create", params)
        result_dir = Path(out["OUTPUT"])
        manifest = json.loads(
            (result_dir / "run.json").read_text(encoding="utf-8")
        )
        results["view_run"] = {
            "status": manifest["status"],
            "sheets_enabled": manifest["settings"]["sheets_enabled"],
            "xyz_enabled": manifest["settings"]["xyz_enabled"],
            "cell_size": manifest["settings"]["cell_size"],
            "sigma_m": manifest["settings"]["sigma_m"],
            "slope_algorithm": manifest["settings"]["slope_algorithm"],
            "curvature_limit": manifest["settings"]["curvature_limit"],
            "elevation_range": manifest["settings"]["elevation_range"],
            "merged_exists": (result_dir / "cs_relief_merged.tif").exists(),
            "sheets_dir_exists": (result_dir / "sheets").exists(),
            "sheet_index_exists": (result_dir / "sheet_index.gpkg").exists(),
            "xyz_dir_exists": (result_dir / "xyz").exists(),
        }
        assert manifest["status"] == "completed"
        assert results["view_run"]["merged_exists"]
        assert not results["view_run"]["sheets_dir_exists"]
        assert not results["view_run"]["sheet_index_exists"]
        assert not results["view_run"]["xyz_dir_exists"]

        # 図郭目的でも通ることを確かめる。
        selection["purpose"] = "sheets"
        out2 = processing.run(
            "csmapsheets:create", build_parameters(selection)
        )
        result2 = Path(out2["OUTPUT"])
        manifest2 = json.loads(
            (result2 / "run.json").read_text(encoding="utf-8")
        )
        results["sheets_run"] = {
            "status": manifest2["status"],
            "sheets_written": manifest2["sheets"]["written"],
            "sheet_index_exists": (result2 / "sheet_index.gpkg").exists(),
            "merged_exists": (result2 / "cs_relief_merged.tif").exists(),
        }
        assert manifest2["status"] == "completed"
        assert manifest2["sheets"]["written"] >= 1
        wizard.back()
        wizard.back()
        wizard.back()
        wizard.purpose_page.format_buttons["forest"].setChecked(True)
        wizard.next()
        assert wizard.input_page.zone_combo.currentData() is None
        wizard.next()
        wizard.next()
        wizard.confirm_page.metres_check.setChecked(True)
        assert wizard.confirm_page.isComplete()
        forest = build_parameters(wizard.selection())
        assert forest["CRS"] == "EPSG:6677"
        assert "INPUT_CRS" not in forest
        for example in ("csv", "lem"):
            folder = root / example
            folder.mkdir()
            if example == "csv":
                (folder / "dem.csv").write_text(
                    "X,Y,Z\n0,0,100\n1,0,101\n0,1,102\n1,1,103\n"
                )
            else:
                (folder / "09aa00.csv").write_text(
                    "東西方向の点数,2\n南北方向の点数,2\n"
                    "東西方向のデータ間隔,1\n南北方向のデータ間隔,1\n"
                    "区画左下X座標,0\n区画左下Y座標,0\n"
                    "区画右上X座標,200\n区画右上Y座標,200\n"
                    "平面直角座標系番号,9\n",
                    encoding="cp932",
                )
                (folder / "09aa00.lem").write_text(
                    "          1 1000 1020\n          2 1100 1110\n"
                )
            wizard.back()
            wizard.back()
            wizard.input_page.folder_edit.setText(str(folder))
            wizard.input_page.resolution_spin.setValue(0)
            wizard.input_page.resolution_spin.setValue(1)
            wizard.input_page.zone_combo.setCurrentIndex(0)
            wizard.next()
            wizard.next()
            wizard.confirm_page.metres_check.setChecked(True)
            assert not wizard.confirm_page.isComplete(), example
            wizard.back()
            wizard.back()
            wizard.input_page.zone_combo.setCurrentIndex(9)
            wizard.next()
            wizard.next()
            wizard.confirm_page.metres_check.setChecked(True)
            assert wizard.confirm_page.isComplete(), example
            params = build_parameters(wizard.selection())
            assert params["INPUT_CRS"] == "EPSG:6677"
            assert params["CRS"] == "EPSG:6677"
        wizard.close()

    plugin.unload()
    assert plugin.easy_action is None
    print(json.dumps(results, ensure_ascii=False, indent=2))
    print("EASY WIZARD VERIFY OK")


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "easy-wizard-screenshots"
    main(target)
    # Keep app alive until SIP wrappers are destroyed at process exit.
    _ = app
