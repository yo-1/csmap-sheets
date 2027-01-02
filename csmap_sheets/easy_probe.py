"""「かんたん作成」確認画面用に、入力フォルダーの中身を軽く読む。

座標系は本体の自動推定（engine/zone_inference.py、ラスタは
engine/pipeline.py の infer_target_crs_from_raster）の結果を見せる。
標高範囲と解像度は形式ごとに取れる範囲で読み、取れないものは
None（画面では「未確認」）として正直に返す。重い全件走査はしない。
Copyright (C) 2026 Yoichi Wada. GPL-3.0-only.
"""

import errno
import math
import os
import re
import struct
import zipfile
from pathlib import Path

from .easy_params import zone_label

EXTENSIONS = {
    "raster": (".tif", ".tiff", ".img", ".asc", ".vrt"),
    "gsi": (".xml", ".zip"),
    "text": (".xyz", ".csv", ".txt"),
    "lidar": (".las", ".laz"),
    "forest": (".lem", ".csv", ".txt", ".xyz", ".tif", ".tiff", ".zip"),
}

# 統計・標本読みの上限。確認画面で主スレッドを長く止めないため。
STATS_FILE_LIMIT = 10
TEXT_ROW_LIMIT = 20000
GSI_VALUE_LIMIT = 200000


def list_input_files(folder, fmt, recursive=True):
    """形式に合うファイルを名前順に返す（件数表示と標本読み用）。"""
    extensions = EXTENSIONS[fmt]
    root = Path(folder)
    found = []
    if root.is_file():
        return [root] if root.suffix.lower() in extensions else []
    if not root.is_dir():
        return []
    walker = (
        os.walk(root) if recursive else [(str(root), [], os.listdir(root))]
    )
    for current, dirs, names in walker:
        dirs.sort()
        for name in sorted(names):
            if Path(name).suffix.lower() in extensions:
                found.append(Path(current) / name)
    return found


def _result(files):
    return {
        "file_count": len(files),
        "crs_epsg": None,
        "crs_label": None,
        "crs_reason": None,
        "resolution": None,
        "elevation_min": None,
        "elevation_max": None,
        "elevation_note": None,
        "warnings": [],
    }


def _epsg_of_wkt(wkt, osr):
    srs = osr.SpatialReference()
    if srs.SetFromUserInput(wkt) != 0:
        return None, None
    code = srs.GetAuthorityCode(None)
    epsg = int(code) if code and code.isdigit() else None
    return epsg, srs


def _label_for_epsg(epsg):
    if epsg is None:
        return None
    if 6669 <= epsg <= 6687:
        return "%s（JGD2011、EPSG:%d）" % (zone_label(epsg - 6668), epsg)
    if 2443 <= epsg <= 2461:
        return "%s（JGD2000、EPSG:%d）" % (zone_label(epsg - 2442), epsg)
    return "EPSG:%d" % epsg


def _probe_raster_files(files, result):
    """GDALで読めるラスタ（標高ラスタ／森林成果のTIFF）の確認。"""
    from osgeo import gdal, osr

    from .engine.pipeline import _jpr_zone_of, infer_target_crs_from_raster

    resolutions = set()
    source_crs = None
    missing_crs = False
    mixed_crs = False
    unreadable = False
    for index, path in enumerate(files):
        try:
            ds = gdal.Open(str(path))
        except RuntimeError:
            ds = None
        if ds is None or ds.RasterCount < 1:
            unreadable = True
            resolutions.add(None)
            result["warnings"].append("開けないファイルがあります: %s" % path.name)
            continue
        gt = ds.GetGeoTransform(can_return_null=True)
        srs = ds.GetSpatialRef()
        if srs is None:
            missing_crs = True
        elif source_crs is None:
            source_crs = srs.Clone()
        elif not source_crs.IsSame(srs):
            mixed_crs = True
        if gt and srs and srs.IsProjected():
            factor = srs.GetLinearUnits()
            resolutions.update(
                round(size * factor, 6)
                for size in (math.hypot(gt[1], gt[4]),
                             math.hypot(gt[2], gt[5]))
            )
        else:
            resolutions.add(None)
        if result["crs_epsg"] is None and ds.GetProjection():
            wkt, reason = infer_target_crs_from_raster(str(path), gdal)
            if wkt:
                epsg, _srs = _epsg_of_wkt(wkt, osr)
                result["crs_epsg"] = epsg
                result["crs_label"] = _label_for_epsg(epsg)
                result["crs_reason"] = "入力ファイルの座標系から判定しました。"
            else:
                result["crs_reason"] = reason
        if index >= STATS_FILE_LIMIT:
            continue
        band = ds.GetRasterBand(1)
        try:
            stats = band.ComputeRasterMinMax(True)
        except RuntimeError:
            stats = None
        if stats:
            lo, hi = stats[0], stats[1]
            if math.isfinite(lo) and math.isfinite(hi):
                if (result["elevation_min"] is None
                        or lo < result["elevation_min"]):
                    result["elevation_min"] = lo
                if (result["elevation_max"] is None
                        or hi > result["elevation_max"]):
                    result["elevation_max"] = hi
        ds = None
    result["raster_crs_state"] = (
        "unreadable" if unreadable else "mixed" if mixed_crs else
        "missing" if missing_crs or source_crs is None else "embedded"
    )
    result["embedded_input_crs"] = result["raster_crs_state"] == "embedded"
    if not result["embedded_input_crs"]:
        result.update(crs_epsg=None, crs_label=None, crs_reason=None)
        if unreadable:
            result["warnings"].append("開けないラスタがあります。")
        if missing_crs:
            result["warnings"].append("入力座標系が未定義のラスタがあります。")
        if mixed_crs:
            result["warnings"].append("入力ラスタの座標系が混在しています。")
    if None in resolutions:
        result["warnings"].append(
            "メートル単位の入力解像度を確認できません。"
            "出力セルサイズをメートルで指定してください。"
        )
    elif len(resolutions) == 1:
        result["resolution"] = next(iter(resolutions))
    elif len(resolutions) > 1:
        listed = "、".join("%gm" % value for value in sorted(resolutions))
        result["warnings"].append(
            "解像度が混在しています（%s）。出力セルサイズを"
            "指定してください。" % listed
        )
    if result["elevation_min"] is not None:
        result["elevation_note"] = "先頭%d件の統計（近似）" % min(
            len(files), STATS_FILE_LIMIT
        )
    _ = _jpr_zone_of  # 推定は infer_target_crs_from_raster 側で行う


def _probe_with_zone_inference(fmt, folder, result, input_crs_wkt=""):
    from osgeo import osr

    from .engine.pipeline import _jpr_zone_of
    from .engine.zone_inference import infer_target_crs

    wkt, reason = infer_target_crs(
        fmt, input_crs_wkt, [str(folder)], True, osr, _jpr_zone_of
    )
    if wkt:
        epsg, _srs = _epsg_of_wkt(wkt, osr)
        result["crs_epsg"] = epsg
        result["crs_label"] = _label_for_epsg(epsg)
        result["crs_reason"] = reason
    else:
        result["crs_reason"] = reason


_GSI_TUPLE = re.compile(rb"([^,\s<>]+),(-?\d+(?:\.\d+)?)")


def _gsi_elevation_sample(files, result):
    values = []
    for path in files[:3]:
        chunks = []
        try:
            if path.suffix.lower() == ".zip":
                with zipfile.ZipFile(path) as archive:
                    names = [
                        n for n in archive.namelist()
                        if n.lower().endswith(".xml")
                    ]
                    for name in names[:3]:
                        with archive.open(name) as handle:
                            chunks.append(handle.read(8 * 1024 * 1024))
            else:
                chunks.append(path.read_bytes()[: 8 * 1024 * 1024])
        except (OSError, zipfile.BadZipFile):
            continue
        for chunk in chunks:
            start = chunk.find(b"tupleList")
            if start < 0:
                continue
            for kind, raw in _GSI_TUPLE.findall(chunk[start:]):
                if kind in ("データなし".encode(), "海水面".encode()):
                    continue
                value = float(raw)
                if value != -9999 and math.isfinite(value):
                    values.append(value)
                if len(values) >= GSI_VALUE_LIMIT:
                    break
            if len(values) >= GSI_VALUE_LIMIT:
                break
        if values:
            break
    if values:
        result["elevation_min"] = min(values)
        result["elevation_max"] = max(values)
        result["elevation_note"] = "先頭ファイルの標本（%d点）" % len(values)


def _text_elevation_sample(files, result):
    values = []
    for path in files[:3]:
        try:
            with open(path, encoding="utf-8-sig", errors="replace") as handle:
                for line in handle:
                    parts = re.split(r"[,\t; ]+", line.strip())
                    if len(parts) < 3:
                        continue
                    try:
                        value = float(parts[2])
                    except ValueError:
                        continue  # 見出し行など
                    if math.isfinite(value) and value != -9999:
                        values.append(value)
                    if len(values) >= TEXT_ROW_LIMIT:
                        break
        except OSError:
            continue
        if values:
            break
    if values:
        result["elevation_min"] = min(values)
        result["elevation_max"] = max(values)
        result["elevation_note"] = "先頭ファイルの標本（%d行）" % len(values)


def _las_elevation_range(files, result):
    """LASヘッダーのZ範囲（全点。樹木・建物を含む）を読む。"""
    lows, highs = [], []
    for path in files[:STATS_FILE_LIMIT]:
        try:
            with open(path, "rb") as handle:
                head = handle.read(375)
        except OSError:
            continue
        if len(head) < 227 or head[:4] != b"LASF":
            continue
        # LAS仕様: Max/Min X,Y,Z は179バイト目から double×6。
        max_x, min_x, max_y, min_y, max_z, min_z = struct.unpack_from(
            "<6d", head, 179
        )
        _ = (max_x, min_x, max_y, min_y)
        if math.isfinite(min_z) and math.isfinite(max_z) and min_z <= max_z:
            lows.append(min_z)
            highs.append(max_z)
    if lows:
        result["elevation_min"] = min(lows)
        result["elevation_max"] = max(highs)
        result["elevation_note"] = "LASヘッダーの全点範囲（樹木・建物を含む）"


def _is_disk_full_error(exc):
    return isinstance(exc, OSError) and (
        exc.errno == errno.ENOSPC
        or getattr(exc, "winerror", None) in (39, 112)
    )


def _las_probe_workspace(path):
    """Use an ASCII staging path when the source needs a PDAL alias.

    The default TEMP can contain a Japanese Windows user name. Try existing
    temporary roots only; do not change the environment or write beside
    source data. TemporaryDirectory owns creation and cleanup.
    """
    from tempfile import TemporaryDirectory, gettempdir

    if str(Path(path).resolve()).isascii():
        return TemporaryDirectory(prefix="csmap_las_")
    candidates = [gettempdir(), os.environ.get("TEMP"), os.environ.get("TMP")]
    for name in ("LOCALAPPDATA", "SystemRoot"):
        root = os.environ.get(name)
        if root:
            candidates.append(Path(root) / "Temp")
    seen = set()
    disk_full = None
    for candidate in candidates:
        if not candidate:
            continue
        try:
            root = Path(candidate).resolve()
            if root in seen or not str(root).isascii() or not root.is_dir():
                continue
            seen.add(root)
            return TemporaryDirectory(prefix="csmap_las_", dir=str(root))
        except OSError as exc:
            if _is_disk_full_error(exc):
                disk_full = exc
            continue
    if disk_full is not None:
        raise OSError(
            errno.ENOSPC, "一時フォルダー（TEMP/TMP）の空き容量不足"
        ) from disk_full
    raise ValueError(
        "点群の日本語パスを回避する英数字のみの一時フォルダーを"
        "確保できません。点群のコピーを英数字のみのパスに置くか、"
        "書き込み可能な英数字のみの一時フォルダー（TEMP/TMP）を"
        "設定してからQGISを起動し直してください。"
    )


def _probe_las_crs(files, result):
    from osgeo import osr
    from .engine.point_inputs import (
        executable, las_summary_crs, run_process, stage_unicode_source,
    )

    result["las_crs_state"] = "unknown"
    result.pop("las_crs_error", None)
    known = []
    missing = 0
    try:
        exe = executable({"pdal_path": ""})
        for number, path in enumerate(files):
            # Release each temporary input immediately, including on failure.
            with _las_probe_workspace(path) as directory:
                read_path, _, _ = stage_unicode_source(
                    path, Path(directory), number
                )
                data = run_process(
                    exe, ["info", "--summary", read_path],
                    Path(directory) / "summary.json", json_output=True
                )
                value = las_summary_crs(data["summary"])
            if not value:
                missing += 1
                continue
            srs = osr.SpatialReference()
            if srs.SetFromUserInput(value) != 0 or srs.Validate() != 0:
                return
            if not known or not known[0].IsSame(srs):
                known.append(srs)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        result["las_crs_state"] = "read_error"
        if _is_disk_full_error(exc):
            result["las_crs_error"] = "no_space"
        result.setdefault("warnings", []).append(
            "PDALによる点群の読み取りに失敗しました: %s" % exc
        )
        return
    if not known:
        result["las_crs_state"] = "missing"
    elif missing or len(known) > 1:
        result["las_crs_state"] = "mixed"
    else:
        result["las_crs_state"] = "embedded"


def probe_input(fmt, folder, zone=None, datum="jgd2011"):
    """確認画面に表示する判定結果を返す。

    zone が指定されている場合は、その系を入力座標系として推定に渡す
    （テキスト・森林成果）。戻り値のキーは _result() を参照。
    """
    files = list_input_files(folder, fmt)
    result = _result(files)
    if not files:
        result["warnings"].append(
            "この形式のファイルがフォルダーに見つかりません。"
            "形式とフォルダーを確かめてください。"
        )
        return result

    input_crs_wkt = ""
    if zone is not None:
        from osgeo import osr

        from .easy_params import epsg_for_zone

        srs = osr.SpatialReference()
        if srs.ImportFromEPSG(epsg_for_zone(zone, datum)) == 0:
            input_crs_wkt = srs.ExportToWkt()

    try:
        if fmt == "raster":
            _probe_raster_files(files, result)
        elif fmt == "gsi":
            _probe_with_zone_inference(fmt, folder, result)
            _gsi_elevation_sample(files, result)
        elif fmt == "lidar":
            _probe_las_crs(files, result)
            _probe_with_zone_inference(fmt, folder, result, input_crs_wkt)
            _las_elevation_range(files, result)
            result["warnings"].append(
                "分類されていない点群では、地表面の取り出し精度が落ちます。"
                "実行にはPDALが必要です。"
            )
        elif fmt == "forest":
            tiffs = [
                p for p in files if p.suffix.lower() in (".tif", ".tiff")
            ]
            if tiffs:
                _probe_raster_files(tiffs, result)
                if len(tiffs) != len(files):
                    result["embedded_input_crs"] = False
            if result["crs_epsg"] is None:
                _probe_with_zone_inference(
                    fmt, folder, result, input_crs_wkt
                )
        elif fmt == "text":
            _probe_with_zone_inference(fmt, folder, result, input_crs_wkt)
            _text_elevation_sample(files, result)
    except Exception as exc:  # 確認画面では落とさず、理由を表示する
        result["warnings"].append("中身の確認で問題がありました: %s" % exc)
    return result
