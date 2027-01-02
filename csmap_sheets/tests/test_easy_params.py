"""「かんたん作成」のパラメータ組み立てと入力確認のテスト。"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from csmap_sheets.easy_params import build_parameters, epsg_for_zone


def selection(**overrides):
    base = {
        "purpose": "view",
        "format": "raster",
        "input_folder": "/data/dem",
        "resolution": 0.5,
        "tone": "legacy",
        "output_folder": "/data/out",
        "metres_confirmed": True,
        "zone": None,
        "datum": "jgd2011",
        "text_axes": "north_east",
    }
    base.update(overrides)
    return base


class EasyParamsTests(unittest.TestCase):
    def test_view_is_merged_only_without_xyz(self):
        params = build_parameters(selection())
        self.assertFalse(params["SHEETS"])
        self.assertTrue(params["MERGED_GEOTIFF"])
        self.assertFalse(params["XYZ"])
        self.assertEqual(params["LEVEL"], 0)
        self.assertEqual(params["CELL"], 0.5)

    def test_output_resolution_defaults_to_input(self):
        for cell in (0.5, 1.0, 2.0):
            params = build_parameters(selection(resolution=cell))
            self.assertEqual(params["CELL"], cell)
            self.assertEqual(params["POINT_RADIUS_MODE"], 0)

    def test_output_resolution_override_preserves_input_grid(self):
        params = build_parameters(
            selection(format="text", zone=9, resolution=0.5,
                      output_resolution=1.0)
        )
        self.assertEqual(params["TEXT_CELL"], 0.5)
        self.assertEqual(params["CELL"], 1.0)
        with self.assertRaises(ValueError):
            build_parameters(selection(output_resolution=0))

    def test_point_radius_mode_and_cell(self):
        for cell in (0.5, 1.0, 2.0):
            params = build_parameters(
                selection(format="lidar", resolution=cell)
            )
            self.assertEqual(params["CELL"], cell)
            self.assertEqual(params["POINT_RADIUS_MODE"], 0)

    def test_sheets_and_web_purposes(self):
        sheets = build_parameters(selection(purpose="sheets"))
        self.assertTrue(sheets["SHEETS"])
        self.assertFalse(sheets["XYZ"])
        web = build_parameters(selection(purpose="web"))
        self.assertTrue(web["SHEETS"])
        self.assertTrue(web["XYZ"])

    def test_fixed_settings(self):
        params = build_parameters(selection())
        self.assertEqual(params["SIGMA_UNIT"], 0)
        self.assertEqual(params["SIGMA"], 3.0)
        self.assertEqual(params["SLOPE_ALGORITHM"], 0)  # Horn法
        self.assertEqual(params["NODATA_EDGE_MODE"], 0)
        self.assertTrue(params["LOAD"])
        self.assertTrue(params["METRES"])
        self.assertEqual(params["GROUND_CLASSES"], "2")

    def test_tones(self):
        legacy = build_parameters(selection(tone="legacy"))
        self.assertEqual(legacy["RENDER_MODE"], 0)
        self.assertEqual(legacy["LEGACY_PRESET"], 0)
        self.assertEqual(legacy["CURVE_LIMIT"], 0.05)
        self.assertEqual(
            (legacy["ELEV_MIN"], legacy["ELEV_MAX"]), (0.0, 3000.0)
        )
        fme = build_parameters(selection(tone="fme"))
        self.assertEqual(fme["RENDER_MODE"], 1)
        self.assertEqual(fme["FME_STRETCH"], 1)  # 長野県実績値
        self.assertEqual(fme["CURVE_LIMIT"], 0.1)
        self.assertEqual((fme["ELEV_MIN"], fme["ELEV_MAX"]), (200.0, 2000.0))

    def test_format_enum_mapping(self):
        expected = {
            "raster": 0,
            "gsi": 1,
            "text": 2,
            "lidar": 3,
            "forest": 4,
        }
        for fmt, enum in expected.items():
            extra = {"zone": 9} if fmt in ("text", "forest") else {}
            params = build_parameters(selection(format=fmt, **extra))
            self.assertEqual(params["INPUT_TYPE"], enum, fmt)

    def test_text_requires_zone_and_passes_axes_and_cell(self):
        with self.assertRaises(ValueError):
            build_parameters(selection(format="text"))
        params = build_parameters(
            selection(format="text", zone=9, resolution=1.0)
        )
        self.assertEqual(params["CRS"], "EPSG:6677")
        self.assertEqual(params["INPUT_CRS"], "EPSG:6677")
        self.assertEqual(params["TEXT_AXES"], 1)  # 測量X・Y
        self.assertEqual(params["TEXT_CELL"], 1.0)
        east = build_parameters(
            selection(format="text", zone=9, text_axes="east_north")
        )
        self.assertEqual(east["TEXT_AXES"], 0)

    def test_zone_override_for_raster_sets_output_crs_only(self):
        params = build_parameters(selection(zone=4, datum="jgd2000"))
        self.assertEqual(params["CRS"], "EPSG:2446")
        self.assertNotIn("INPUT_CRS", params)

    def test_output_zone_does_not_override_las_input_coordinates(self):
        params = build_parameters(selection(format="lidar", zone=4))
        self.assertEqual(params["CRS"], "EPSG:6672")
        self.assertNotIn("INPUT_CRS", params)
        params = build_parameters(selection(
            format="lidar", zone=4, input_epsg=32654
        ))
        self.assertEqual(params["INPUT_CRS"], "EPSG:32654")

    def test_regular_text_requires_input_grid_even_with_output_cell(self):
        with self.assertRaises(ValueError):
            build_parameters(selection(
                format="text", zone=9, resolution=0, output_resolution=2
            ))
        params = build_parameters(selection(
            format="text", zone=9, resolution=1, output_resolution=2
        ))
        self.assertEqual((params["TEXT_CELL"], params["CELL"]), (1, 2))

    def test_forest_embedded_and_explicit_input_crs(self):
        params = build_parameters(selection(
            format="forest", zone=9, input_epsg=None, embedded_input_crs=True
        ))
        self.assertEqual(params["CRS"], "EPSG:6677")
        self.assertNotIn("INPUT_CRS", params)
        params = build_parameters(selection(
            format="forest", zone=9, input_epsg=2451
        ))
        self.assertEqual(params["INPUT_CRS"], "EPSG:2451")
        self.assertEqual(params["CRS"], "EPSG:6677")

    def test_metres_confirmation_is_required(self):
        with self.assertRaises(ValueError):
            build_parameters(selection(metres_confirmed=False))

    def test_invalid_choices(self):
        for overrides in (
            {"purpose": "unknown"},
            {"format": "unknown"},
            {"tone": "unknown"},
            {"resolution": 0},
            {"input_folder": ""},
            {"output_folder": ""},
        ):
            with self.assertRaises(ValueError, msg=str(overrides)):
                build_parameters(selection(**overrides))

    def test_epsg_for_zone(self):
        self.assertEqual(epsg_for_zone(1), 6669)
        self.assertEqual(epsg_for_zone(19), 6687)
        self.assertEqual(epsg_for_zone(9, "jgd2000"), 2451)
        with self.assertRaises(ValueError):
            epsg_for_zone(20)


class EasyProbeTests(unittest.TestCase):
    def test_las_probe_distinguishes_missing_and_mixed_crs(self):
        try:
            from osgeo import osr
        except ImportError:
            self.skipTest("GDAL is not installed")
        from csmap_sheets.easy_probe import _probe_las_crs

        wkt = []
        for epsg in (32654, 6677):
            srs = osr.SpatialReference()
            srs.ImportFromEPSG(epsg)
            wkt.append(srs.ExportToWkt())
        module = "csmap_sheets.engine.point_inputs"
        for values, expected in (
            ([wkt[0], wkt[0]], "embedded"),
            ([wkt[1], wkt[1]], "embedded"),
            (["", ""], "missing"),
            ([wkt[0], ""], "mixed"),
            (wkt, "mixed"),
        ):
            with self.subTest(expected=expected):
                result = {}
                summaries = [
                    {"summary": {"srs": {"wkt": value}}} for value in values
                ]
                with patch(module + ".executable", return_value="pdal"):
                    with patch(module + ".run_process", side_effect=summaries):
                        _probe_las_crs(["a.las", "b.laz"], result)
                self.assertEqual(result["las_crs_state"], expected)

    def test_las_probe_stages_unicode_paths_and_cleans_up(self):
        try:
            from osgeo import osr
        except ImportError:
            self.skipTest("GDAL is not installed")
        from csmap_sheets.easy_probe import _probe_las_crs

        module = "csmap_sheets.engine.point_inputs"
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(32654)
        with tempfile.TemporaryDirectory(prefix="csmap_ascii_") as tmp:
            folder = Path(tmp) / "山林"
            folder.mkdir()
            names = [Path(tmp) / "normal.las", folder / "点群.laz"]
            for path in names:
                path.write_bytes(b"test points")
            staged = []

            def pdal(_exe, args, _log, **_kwargs):
                read_path = Path(args[-1])
                self.assertTrue(str(read_path).isascii())
                self.assertEqual(read_path.read_bytes(), b"test points")
                if read_path not in names:
                    staged.append(read_path)
                return {"summary": {"srs": {"wkt": srs.ExportToWkt()}}}

            with patch(module + ".executable", return_value="pdal"):
                with patch(module + ".run_process", side_effect=pdal):
                    for path in names:
                        result = {}
                        _probe_las_crs([path], result)
                        self.assertEqual(result["las_crs_state"], "embedded")
                with patch(module + ".run_process",
                           side_effect=RuntimeError("PDAL unavailable")):
                    result = {}
                    _probe_las_crs([names[1]], result)
                    self.assertEqual(result["las_crs_state"], "read_error")
                    self.assertIn("PDAL", result["warnings"][0])
            self.assertEqual(len(staged), 1)
            self.assertFalse(staged[0].exists())
            self.assertFalse(staged[0].parent.parent.exists())
            for path in names:
                self.assertEqual(path.read_bytes(), b"test points")

    def test_las_probe_unicode_temp_and_input(self):
        try:
            from osgeo import osr
        except ImportError:
            self.skipTest("GDAL is not installed")
        from csmap_sheets.easy_probe import _probe_las_crs

        module = "csmap_sheets.engine.point_inputs"
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(32654)
        with tempfile.TemporaryDirectory(prefix="csmap_probe_") as tmp:
            root = Path(tmp)
            unicode_temp = root / "一時"
            ascii_temp = root / "fallback"
            unicode_temp.mkdir()
            ascii_temp.mkdir()
            paths = [root / "normal.las", root / "点群.laz"]
            for path in paths:
                path.write_bytes(b"test points")

            def pdal(_exe, args, _log, **_kwargs):
                path = Path(args[-1])
                self.assertTrue(str(path).isascii())
                self.assertEqual(path.read_bytes(), b"test points")
                return {"summary": {"srs": {"wkt": srs.ExportToWkt()}}}

            for primary in (ascii_temp, unicode_temp):
                env = {"TEMP": str(primary), "TMP": str(ascii_temp)}
                with patch.dict(os.environ, env, clear=True):
                    with patch("tempfile.tempdir", str(primary)):
                        with patch(module + ".executable",
                                   return_value="pdal"):
                            with patch(module + ".run_process",
                                       side_effect=pdal):
                                for path in paths:
                                    result = {}
                                    _probe_las_crs([path], result)
                                    self.assertEqual(
                                        result["las_crs_state"], "embedded"
                                    )
                self.assertEqual(list(primary.iterdir()), [])
                self.assertEqual(list(ascii_temp.iterdir()), [])
            # Exercise the Windows copy path even on Linux CI. A PDAL
            # failure must remove the copy without changing the original.
            os.utime(paths[1], ns=(1600000000000000000,) * 2)
            before = paths[1].stat()

            def failed_pdal(_exe, args, _log, **_kwargs):
                read_path = Path(args[-1])
                self.assertTrue(str(read_path).isascii())
                self.assertFalse(os.path.samefile(paths[1], read_path))
                self.assertEqual(read_path.read_bytes(), b"test points")
                raise RuntimeError("PDAL error")

            env = {"TEMP": str(unicode_temp), "TMP": str(ascii_temp)}
            with patch.dict(os.environ, env, clear=True):
                with patch("tempfile.tempdir", str(unicode_temp)):
                    with patch(module + ".executable", return_value="pdal"):
                        with patch(module + ".os", wraps=os) as windows_os:
                            windows_os.name = "nt"
                            with patch(module + ".run_process",
                                       side_effect=failed_pdal) as run:
                                result = {}
                                _probe_las_crs([paths[1]], result)
                                self.assertEqual(
                                    result["las_crs_state"], "read_error"
                                )
                                run.assert_called_once()
                            windows_os.link.assert_not_called()
            after = paths[1].stat()
            self.assertEqual(after.st_mtime_ns, before.st_mtime_ns)
            self.assertEqual(after.st_mode, before.st_mode)
            self.assertEqual(after.st_nlink, before.st_nlink)
            self.assertEqual(list(ascii_temp.iterdir()), [])
            self.assertEqual(list(unicode_temp.iterdir()), [])
            for path in paths:
                self.assertEqual(path.read_bytes(), b"test points")

            with patch.dict(os.environ, {"TEMP": str(unicode_temp)},
                            clear=True):
                with patch("tempfile.tempdir", str(unicode_temp)):
                    with patch(module + ".executable", return_value="pdal"):
                        result = {}
                        _probe_las_crs([paths[1]], result)
            self.assertEqual(result["las_crs_state"], "read_error")
            self.assertIn("TEMP/TMP", result["warnings"][0])

    def test_las_probe_distinguishes_disk_full_from_other_errors(self):
        import errno
        try:
            from osgeo import osr  # noqa: F401
        except ImportError:
            self.skipTest("GDAL is not installed")
        from csmap_sheets.easy_probe import _probe_las_crs

        module = "csmap_sheets.engine.point_inputs"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "normal.las"
            path.write_bytes(b"test")
            for error, expected in (
                (OSError(errno.ENOSPC, "no space"), "no_space"),
                (OSError(errno.EACCES, "denied"), None),
            ):
                with self.subTest(error=error):
                    result = {}
                    with patch(module + ".executable", return_value="pdal"):
                        with patch(module + ".stage_unicode_source",
                                   side_effect=error):
                            _probe_las_crs([path], result)
                    self.assertEqual(result["las_crs_state"], "read_error")
                    self.assertEqual(result.get("las_crs_error"), expected)

    def test_text_probe_samples_elevation(self):
        try:
            from osgeo import osr  # noqa: F401
        except ImportError:
            self.skipTest("GDAL is not installed")
        from csmap_sheets.easy_probe import probe_input

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dem.csv"
            path.write_text(
                "x,y,z\n-1000,1000,120.5\n-999,1000,840.0\n",
                encoding="utf-8",
            )
            result = probe_input("text", tmp, zone=9)
            self.assertEqual(result["file_count"], 1)
            self.assertEqual(result["elevation_min"], 120.5)
            self.assertEqual(result["elevation_max"], 840.0)
            self.assertEqual(result["crs_epsg"], 6677)

    def test_empty_folder_warns(self):
        from csmap_sheets.easy_probe import probe_input

        with tempfile.TemporaryDirectory() as tmp:
            result = probe_input("raster", tmp)
            self.assertEqual(result["file_count"], 0)
            self.assertTrue(result["warnings"])

    def test_raster_probe_reads_crs_resolution_and_range(self):
        try:
            from osgeo import gdal, osr
        except ImportError:
            self.skipTest("GDAL is not installed")
        from csmap_sheets.easy_probe import probe_input

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dem.tif"
            ds = gdal.GetDriverByName("GTiff").Create(
                str(path), 4, 4, 1, gdal.GDT_Float32
            )
            srs = osr.SpatialReference()
            srs.ImportFromEPSG(6677)
            ds.SetProjection(srs.ExportToWkt())
            ds.SetGeoTransform((-1000, 0.5, 0, 1000, 0, -0.5))
            band = ds.GetRasterBand(1)
            band.SetNoDataValue(-9999)
            band.Fill(100)
            band.WriteArray(
                __import__("numpy").array(
                    [[100, 200, 300, 400]] * 4, dtype="float32"
                )
            )
            band = ds = None
            result = probe_input("raster", tmp)
            self.assertEqual(result["file_count"], 1)
            self.assertEqual(result["crs_epsg"], 6677)
            self.assertEqual(result["resolution"], 0.5)
            self.assertEqual(result["elevation_min"], 100.0)
            self.assertEqual(result["elevation_max"], 400.0)
            self.assertEqual(list(Path(tmp).iterdir()), [path])

            ds = gdal.Open(str(path), gdal.GA_Update)
            srs.ImportFromEPSG(4326)
            ds.SetProjection(srs.ExportToWkt())
            ds.SetGeoTransform((139, 0.0001, 0, 36, 0, -0.0001))
            ds = None
            result = probe_input("raster", tmp)
            self.assertIsNone(result["resolution"])
            self.assertTrue(result["warnings"])
            self.assertEqual(list(Path(tmp).iterdir()), [path])

            other = Path(tmp) / "projected.tif"
            ds = gdal.GetDriverByName("GTiff").Create(
                str(other), 4, 4, 1, gdal.GDT_Float32
            )
            srs.ImportFromEPSG(6677)
            ds.SetProjection(srs.ExportToWkt())
            ds.SetGeoTransform((0, 1, 0, 0, 0, -1))
            ds.GetRasterBand(1).Fill(100)
            ds = None
            result = probe_input("raster", tmp)
            self.assertFalse(result["embedded_input_crs"])
            self.assertEqual(result["raster_crs_state"], "mixed")
            self.assertIsNone(result["crs_epsg"])
            self.assertEqual(set(Path(tmp).iterdir()), {path, other})

            # One missing CRS is not a mixed pair of known CRSs.
            ds = gdal.Open(str(path), gdal.GA_Update)
            ds.SetProjection("")
            ds = None
            result = probe_input("raster", tmp)
            self.assertFalse(result["embedded_input_crs"])
            self.assertEqual(result["raster_crs_state"], "missing")
            self.assertIsNone(result["crs_epsg"])
            self.assertTrue(any("未定義" in w for w in result["warnings"]))
            self.assertEqual(set(Path(tmp).iterdir()), {path, other})


if __name__ == "__main__":
    unittest.main()
