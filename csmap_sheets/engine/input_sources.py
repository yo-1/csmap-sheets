"""Input discovery and conversion shared by FME and QGIS. GPL-3.0-only."""

import csv
import errno
import glob
import json
import math
import os
from pathlib import Path
import re
import stat
import time
import zipfile
import numpy as np

try:
    from .gsi_dem import parse_dem
    from .forest_dem import (
        expand_sources,
        classify_sources,
        read_lem,
        autodetect_xyz,
    )
except ImportError:
    from gsi_dem import parse_dem
    from forest_dem import (
        expand_sources,
        classify_sources,
        read_lem,
        autodetect_xyz,
    )

NODATA = -999999.0
DEFAULTS = dict(
    input_type="raster",
    recursive=True,
    normalize_rasters=False,
    input_crs="",
    vertical_reference="",
    text_delimiter="comma",
    text_encoding="utf-8-sig",
    text_skip_rows=1,
    text_columns=[1, 2, 3],
    text_axis_order="east_north",
    text_mode="grid",
    text_grid_cell=1.0,
    point_method="idw",
    point_radius=2.0,
    point_radius_mode="manual",
    lidar_mode="classified",
    ground_classes=[2],
    pdal_path="",
    point_tile_size=512,
    forest_axis_order="north_east",
    forest_grid_cell="auto",
    forest_lem_coordinate_scale="auto",
    forest_nodata=-9999.0,
    max_points_auto=10000000,
    max_input_pixels=25000000,
    max_input_files=100000,
    smrf_cell=1.0,
    smrf_slope=0.15,
    smrf_threshold=0.5,
    smrf_scalar=1.25,
    smrf_window=18.0,
)
EXTENSIONS = {
    "raster": {".tif", ".tiff", ".img", ".asc", ".vrt"},
    "gsi": {".xml", ".zip"},
    "text": {".xyz", ".csv", ".txt"},
    "lidar": {".las", ".laz"},
    "forest": {".lem", ".csv", ".txt", ".xyz", ".tif", ".tiff", ".zip"},
}

# TIFFワールドファイル等、単独では入力になり得ない「同梱物」専用の拡張子。
# フォルダー選択時はこれらを無条件で黙ってスキップしている（EXTENSIONSに
# 含まれないため）。個別ファイル選択時のみ「Input extension does not match
# input_type」で強制停止していたが、フォルダー経由と個別選択経由とで
# ユーザーの体感結果が変わってしまう（同じ.tfwが混ざったフォルダを対象に
# しても、フォルダー全体を選ぶか個別チェックボックスで選ぶかで挙動が違う）
# のは筋が悪いため、v0.9.3でここに限り個別選択でも黙ってスキップするように
# 統一する（ユーザー報告、2026-09-30）。あくまで「そもそも主入力になり得ない
# 同梱物」という性質が既知の拡張子に限定し、それ以外の拡張子不一致は
# 従来どおり明確なエラーで停止する（黙ったフォールバックの拡大はしない）。
COMPANION_ONLY_EXTENSIONS = {".tfw", ".tifw", ".wld"}


def explicit_file_parameter(value):
    "Decode the raw QGIS multiple-file value without consulting layer state."
    if value is None:
        return []
    values = value if isinstance(value, (list, tuple)) else [value]
    result = []
    for item in values:
        if item is None:
            continue
        source = getattr(item, "source", None)
        text = str(source() if callable(source) else item).strip()
        if not text:
            continue
        # QGIS model/history serialization may use semicolon separated values.
        for part in text.split(";"):
            path = part.strip().strip('"')
            if path:
                result.append(path)
    return result


def cancelled(feedback):
    if feedback is not None and feedback.isCanceled():
        raise RuntimeError(
            "Input conversion cancelled; partial outputs are incomplete"
        )


def say(feedback, text):
    cancelled(feedback)
    if feedback is not None:
        feedback.pushInfo(text)
    else:
        print(text, flush=True)


_NETWORK_WINERRORS = {53, 64, 67, 121, 1231}
_NETWORK_ERRNOS = {
    getattr(errno, name)
    for name in ("EIO", "ENETDOWN", "ENETUNREACH", "ECONNRESET", "ETIMEDOUT")
    if hasattr(errno, name)
}


def _is_network_error(exc):
    return (
        getattr(exc, "winerror", None) in _NETWORK_WINERRORS
        or getattr(exc, "errno", None) in _NETWORK_ERRNOS
    )


def _network_call(operation, callback, feedback=None, retries=3, delay=1.0):
    'Retry transient SMB/network errors,' \
        ' then report the exact failed opera' \
        'tion.'
    for attempt in range(retries + 1):
        try:
            return callback()
        except OSError as exc:
            if not _is_network_error(exc):
                raise
            if attempt >= retries:
                raise OSError(
                    f"ネットワーク共有へアクセスできません（{operation}）。"
                    f"共有接続を確認して再実行してください。元のエラー: {exc}"
                ) from exc
            say(
                feedback,
                f"ネットワーク共有への接続エラーを検出しました。"
                f"{delay:g}秒後に再試行します（{attempt + 1}/{retries}）: {operation}",
            )
            time.sleep(delay)


def _absolute_path(value):
    "Make a lexical absolute path without resolving/statting a network share."
    return os.path.normpath(
        os.path.abspath(os.path.expanduser(os.fspath(value)))
    )


def _scan_directory(directory, recursive, extensions, feedback=None):
    'Enumerate supported files with expl' \
        'icit error handling for SMB disconn' \
        'ects.'
    pending = [Path(directory)]
    found = []
    while pending:
        current = pending.pop()
        entries = _network_call(
            f"フォルダー列挙: {current}",
            lambda current=current: list(os.scandir(str(current))),
            feedback,
        )
        subdirs = []
        for entry in entries:
            path = Path(entry.path)
            try:
                is_dir = _network_call(
                    f"入力属性確認: {path}",
                    lambda entry=entry: entry.is_dir(follow_symlinks=False),
                    feedback,
                )
            except FileNotFoundError:
                # A concurrently removed entry is not an input; SMB disconnects
                # are retried and raised separately above.
                continue
            if is_dir:
                if recursive:
                    subdirs.append(path)
                continue
            if path.suffix.lower() not in extensions:
                continue
            try:
                is_file = _network_call(
                    f"入力ファイル属性確認: {path}",
                    lambda entry=entry: entry.is_file(follow_symlinks=False),
                    feedback,
                )
            except FileNotFoundError:
                continue
            if is_file:
                found.append(path)
        # Reverse push keeps the resulting depth-first traversal stable.
        pending.extend(
            sorted(subdirs, key=lambda p: str(p).lower(), reverse=True)
        )
    return sorted(found, key=lambda p: str(p).lower())


def point_radius_record(c):
    """Keep the saved manual value separate from the actual PDAL radius.

    Missing mode is the legacy API/JSON contract (manual, default 2 m).
    Only LAS/LAZ and irregular text points use this radius.
    """
    mode = c.get("point_radius_mode", "manual")
    if mode not in ("auto", "manual"):
        raise ValueError("point_radius_mode must be auto or manual")
    applied = c["input_type"] == "lidar" or (
        c["input_type"] == "text" and c["text_mode"] == "points"
    )
    cell = c.get("cell_size")
    radius = None
    if applied:
        if (isinstance(cell, bool)
                or not isinstance(cell, (int, float))
                or not math.isfinite(cell) or cell <= 0):
            raise ValueError("cell_size must be finite and positive")
        radius = (cell * math.sqrt(2.0) if mode == "auto"
                  else c.get("point_radius", 2.0))
        if (isinstance(radius, bool)
                or not isinstance(radius, (int, float))
                or not math.isfinite(radius) or radius <= 0):
            raise ValueError(
                "Effective point radius must be finite and positive")
    return dict(mode=mode, applied=applied, cell_size_m=cell,
                effective_radius_m=radius)


def point_radius_summary(c):
    record = point_radius_record(c)
    if not record["applied"]:
        return "Point DEM radius: not applicable"
    return (f"Point DEM radius ({record['mode']}): "
            f"{record['effective_radius_m']:.12g} m "
            f"(output cell {record['cell_size_m']:.12g} m)")


def validate_input(c):
    if c.get("point_radius_mode", "manual") not in ("auto", "manual"):
        raise ValueError("point_radius_mode must be auto or manual")
    if c["input_type"] not in EXTENSIONS:
        raise ValueError("input_type: raster, gsi, text, lidar or forest")
    for key in ("recursive", "normalize_rasters"):
        if type(c[key]) is not bool:
            raise ValueError(key + " must be boolean")
    for key in (
        "text_skip_rows",
        "point_tile_size",
        "max_points_auto",
        "max_input_pixels",
        "max_input_files",
    ):
        if type(c[key]) is not int or c[key] < (
            0 if key == "text_skip_rows" else 1
        ):
            raise ValueError(key + " must be an integer in range")
    if not 64 <= c["point_tile_size"] <= 2048:
        raise ValueError("point_tile_size: 64..2048")
    for key in (
        "text_grid_cell",
        "point_radius",
        "smrf_cell",
        "smrf_slope",
        "smrf_threshold",
        "smrf_scalar",
        "smrf_window",
    ):
        if (
            isinstance(c[key], bool)
            or not isinstance(c[key], (int, float))
            or not math.isfinite(c[key])
            or c[key] <= 0
        ):
            raise ValueError(key + " must be finite and positive")
    for key, choices in [
        ("text_delimiter", ("comma", "tab", "space", "semicolon")),
        ("text_axis_order", ("east_north", "north_east")),
        ("text_mode", ("grid", "points")),
        ("point_method", ("idw", "mean", "min")),
        ("lidar_mode", ("classified", "ground_only", "auto")),
        ("forest_axis_order", ("east_north", "north_east")),
    ]:
        if c[key] not in choices:
            raise ValueError("Invalid " + key)
    cols = c["text_columns"]
    if (
        not isinstance(cols, list)
        or len(cols) != 3
        or len(set(cols)) != 3
        or any(type(i) is not int or i < 1 for i in cols)
    ):
        raise ValueError(
            "text_columns requires three distinct 1-based column numbers"
        )
    classes = c["ground_classes"]
    if (
        not isinstance(classes, list)
        or not classes
        or any(type(i) is not int or not 0 <= i <= 255 for i in classes)
    ):
        raise ValueError("ground_classes must contain integers in 0..255")
    for key in (
        "input_crs",
        "vertical_reference",
        "text_encoding",
        "pdal_path",
    ):
        if not isinstance(c[key], str):
            raise ValueError(key + " must be text")
    if c["input_type"] == "text" and not c["input_crs"].strip():
        raise ValueError("Text data requires input_crs (source CRS)")
    if c["forest_lem_coordinate_scale"] != "auto":
        try:
            scale = float(c["forest_lem_coordinate_scale"])
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "forest_lem_coordinate_scale must be auto or positive"
            ) from exc
        if not math.isfinite(scale) or scale <= 0:
            raise ValueError(
                "forest_lem_coordinate_scale must be auto or positive"
            )
    if c["forest_grid_cell"] != "auto":
        try:
            grid_cell = float(c["forest_grid_cell"])
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "forest_grid_cell must be auto or positive"
            ) from exc
        if not math.isfinite(grid_cell) or grid_cell <= 0:
            raise ValueError("forest_grid_cell must be auto or positive")
    if c["forest_nodata"] is not None and (
        isinstance(c["forest_nodata"], bool)
        or not isinstance(c["forest_nodata"], (int, float))
        or not math.isfinite(c["forest_nodata"])
    ):
        raise ValueError("forest_nodata must be null or a finite number")


# 入力形式の選び間違いの案内（ユーザー要望、2026-10-04）。選んだ形式の入力が既存の探索で
# 1件も見つからないと確定したときだけ、フォルダー内の別形式のファイルを数えて案内に添える。
# 設定は自動で切り替えない（利用者が選び直す）。拡張子だけでは形式を断定しない（.xml・.zipは
# 「国土地理院DEMの候補」とし、先頭の数件だけ内容を確かめる）。
INPUT_TYPE_NAMES = {
    "raster": "標高ラスタ（GeoTIFF・IMG・ASC）",
    "gsi": "国土地理院DEM（ZIP・XML）",
    "text": "標高テキスト（XYZ・CSV・TXT）",
    "lidar": "レーザ点群（LAS・LAZ）",
    "forest": "森林航空レーザ成果（LEM・CSV格子・TIFF・GeoTIFF・ZIP）",
}


def dems_ignored_message(input_type, dems_specified):
    """DEM欄が指定されているのに選択中の入力形式では使われない場合の案内文。

    Issue #71：標高ラスタ以外の形式では DEMS 欄は処理対象にならない。
    選択形式側の入力（ファイル／フォルダー）が空で処理を進められない
    ときに、一般的な「入力を指定してください」ではなく不整合そのものを
    案内する。該当しない場合は None（呼び出し側は従来の案内を使う）。
    設定は自動で切り替えない。
    """
    if input_type == "raster" or not dems_specified:
        return None
    return (
        "標高ラスタ（DEM）が指定されていますが、現在の入力形式"
        f"「{INPUT_TYPE_NAMES[input_type]}」では使用されません。"
        "入力形式を「標高ラスタ（GeoTIFF・IMG・ASC）」に変更するか、"
        "選択した入力形式に対応するファイルまたはフォルダーを"
        "指定してください。"
    )


# 拡張子の区分：(表示名, 選び直す候補の入力形式)。1つの拡張子が複数の形式で使われるものは候補を併記する。
GUIDANCE_GROUPS = (
    ("gsi", (".xml", ".zip"), "国土地理院DEMの候補", ("gsi", "forest")),
    (
        "raster",
        (".tif", ".tiff", ".img", ".asc", ".vrt"),
        "標高ラスタの候補",
        ("raster", "forest"),
    ),
    (
        "text",
        (".xyz", ".csv", ".txt"),
        "標高テキストの候補",
        ("text", "forest"),
    ),
    ("lidar", (".las", ".laz"), "レーザ点群", ("lidar",)),
    ("forest", (".lem",), "森林航空レーザ成果（LEM）", ("forest",)),
)
GUIDANCE_SCAN_LIMIT = 2000
GUIDANCE_CONTENT_CHECK_LIMIT = 20


def _sniff_gsi_candidate(path):
    """.xml・.zipの中身を少しだけ見て、'gsi'（国土地理院DEM）、'forest'（森林航空レーザ成果の
    可能性があるZIP）、None（どちらとも言えない・読めない）を返す。"""
    try:
        if path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as archive:
                names = [Path(n).name for n in archive.namelist()[:2000]]
            if any(re.search(r"FG-GML-.*-DEM", n, re.I) for n in names):
                return "gsi"
            # .txtは説明書きなどにも使われるため、それだけでは森林航空レーザ成果とみなさない
            if any(
                Path(n).suffix.lower()
                in {".lem", ".csv", ".xyz", ".tif", ".tiff"}
                for n in names
            ):
                return "forest"
            return None
        with open(path, "rb") as f:
            head = f.read(8192)
        return "gsi" if b"fgd.gsi.go.jp" in head and b"DEM" in head else None
    except (OSError, zipfile.BadZipFile, ValueError):
        return None


def input_type_guidance(entry, c):
    """選んだ入力形式のファイルが無いと確定した入力（フォルダーまたはファイル）について、
    見つかった別形式のファイルと、選び直す入力形式を案内する日本語の文を返す。"""
    selected = c["input_type"]
    path = Path(entry)
    counts = {key: 0 for key, *_ in GUIDANCE_GROUPS}
    gsi_checked = gsi_confirmed = gsi_forest_zip = 0
    scanned = 0
    truncated = False
    if path.is_dir():
        walker = (
            os.walk(str(path))
            if c.get("recursive", True)
            else [next(os.walk(str(path)), (str(path), [], []))]
        )
        candidates = (
            Path(root) / name
            for root, _dirs, names in walker
            for name in sorted(names)
        )
    else:
        candidates = iter([path])
    for candidate in candidates:
        if scanned >= GUIDANCE_SCAN_LIMIT:
            truncated = True
            break
        scanned += 1
        suffix = candidate.suffix.lower()
        for key, suffixes, _label, _types in GUIDANCE_GROUPS:
            if suffix in suffixes:
                counts[key] += 1
                if key == "gsi" and gsi_checked < GUIDANCE_CONTENT_CHECK_LIMIT:
                    gsi_checked += 1
                    kind = _sniff_gsi_candidate(candidate)
                    gsi_confirmed += kind == "gsi"
                    gsi_forest_zip += kind == "forest"
                break
    supported_extensions = '・'.join(sorted(EXTENSIONS[selected]))
    lines = [
        f"入力形式「{INPUT_TYPE_NAMES[selected]}」で使えるファイル（"
        f"{supported_extensions}）が、指定した入力にありません。"
    ]
    found = [
        (key, label, types)
        for key, _s, label, types in GUIDANCE_GROUPS
        if counts[key] and key != selected
    ]
    scope = (
        f"確認した範囲（先頭{GUIDANCE_SCAN_LIMIT:,}件）"
        if truncated
        else "指定した入力"
    )
    if not found:
        lines.append(
            f"{scope}では、ほかの入力形式のファイルも見つかりません。入力フォルダー・ファイルを確認してください。"
        )
        return "\n".join(lines)
    lines.append(f"{scope}で見つかった、ほかの入力形式のファイル：")
    suggestions = []
    for key, label, types in found:
        note = ""
        if key == "gsi":
            note = f"（内容を確かめた{gsi_checked}件のうち、国土地理院DEMは{gsi_confirmed}件"
            note += (
                f"、森林航空レーザ成果の可能性があるZIPは{gsi_forest_zip}件）"
                if gsi_forest_zip
                else "）"
            )
            # 内容で確かめられた形式だけを勧める（無関係なXML・ZIPなら勧めない）
            types = tuple(
                t
                for t, n in (
                    ("gsi", gsi_confirmed),
                    ("forest", gsi_forest_zip),
                )
                if n
            )
        lines.append(f"- {label}：{counts[key]:,}件{note}")
        suggestions.extend(
            t for t in types if t != selected and t not in suggestions
        )
    if suggestions:
        lines.append(
            "入力形式を次のいずれかに選び直してください（設定は自動では切り替えません）："
            + "、".join(f"「{INPUT_TYPE_NAMES[t]}」" for t in suggestions)
        )
    else:
        lines.append("入力形式と入力フォルダー・ファイルを確認してください。")
    return "\n".join(lines)


def discover(inputs, base_dir, c, feedback=None):
    if not isinstance(inputs, list) or not inputs:
        raise ValueError("Specify input files or folders")
    files = []
    seen = set()
    extensions = EXTENSIONS[c["input_type"]]
    for entry in inputs:
        p = Path(entry).expanduser()
        if not p.is_absolute():
            p = Path(base_dir) / p
        try:
            mode = _network_call(
                f"入力パス確認: {p}", lambda: os.stat(str(p)).st_mode, feedback
            )
            matches = [p]
        except OSError as exc:
            magic = glob.has_magic(str(p))
            if not isinstance(exc, FileNotFoundError) and not (
                magic and getattr(exc, "winerror", None) == 123
            ):
                raise
            mode = None
            if magic:
                matches = [
                    Path(x)
                    for x in _network_call(
                        f"入力パターン検索: {p}",
                        lambda: sorted(
                            glob.glob(str(p), recursive=c["recursive"])
                        ),
                        feedback,
                    )
                ]
            else:
                matches = []
        if not matches:
            raise ValueError("No input matched: " + str(entry))
        found = 0
        companion_only = 0
        for match in matches:
            match_mode = (
                mode
                if match == p and mode is not None
                else _network_call(
                    f"入力属性確認: {match}",
                    lambda match=match: os.stat(str(match)).st_mode,
                    feedback,
                )
            )
            is_directory = stat.S_ISDIR(match_mode)
            if is_directory:
                items = _scan_directory(
                    match, c["recursive"], extensions, feedback
                )
            else:
                items = [match] if stat.S_ISREG(match_mode) else []
            for f in items:
                if f.suffix.lower() not in extensions:
                    if not is_directory:
                        if f.suffix.lower() in COMPANION_ONLY_EXTENSIONS:
                            companion_only += 1
                            continue
                        raise ValueError(
                            "Input extension does not match input_type: "
                            + str(f)
                            + "\n"
                            + input_type_guidance(f, c)
                        )
                    continue
                found += 1
                path = _absolute_path(f)
                identity = os.path.normcase(path)
                if identity not in seen:
                    files.append(path)
                    seen.add(identity)
                if len(files) > c["max_input_files"]:
                    raise ValueError("Too many input files")
        if not found and not companion_only:
            raise ValueError(
                "No supported files in: "
                + str(entry)
                + "\n"
                + input_type_guidance(p if mode is not None else entry, c)
            )
    if not files:
        # 個々のentryは「同梱物のみ」で有効化(companion_only>0)されたため上の
        # per-entryチェックは通過したが、全entryを合算した結果、有効な入力が
        # 1件も無いケース(例: .tfwだけを個別選択した場合)。ここで検出しないと
        # 後続処理が「入力0件」のまま静かに進んでしまうため、明確なエラーで
        # 停止する。
        raise ValueError(
            "No supported files found (only comp"
            "anion-only files such as .tfw were "
            "selected)"
        )
    return files


def crs_probe_raster(path, recursive, feedback=None):
    """出力CRSの自動推定に使うラスターファイルを返す。

    入力フォルダーが指定された場合は、パイプライン本体と同じ discover() で
    列挙した先頭のラスターファイル（パスの小文字順）を返す。フォルダーを
    そのまま gdal.Open に渡すと開けず、自動推定が必ず失敗していたため。
    対象ファイルが無い場合は discover() の ValueError をそのまま送出する。"""
    if not Path(path).is_dir():
        return str(path)
    c = {**DEFAULTS, "input_type": "raster", "recursive": bool(recursive)}
    return discover([str(path)], str(Path(path).parent), c, feedback)[0]


def crs_of(value, osr):
    crs = osr.SpatialReference()
    if not value or crs.SetFromUserInput(value) != 0:
        raise ValueError("Invalid/missing input CRS: " + value)
    if crs.IsCompound() or crs.GetAxesCount() != 2:
        raise ValueError(
            "Use an explicit two-dimensional hor"
            "izontal CRS; heights are preserved "
            "without vertical conversion"
        )
    crs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return crs


def raster_write(path, array, gt, crs, gdal):
    h, w = array.shape
    ds = gdal.GetDriverByName("GTiff").Create(
        str(path),
        w,
        h,
        1,
        gdal.GDT_Float32,
        options=[
            "TILED=YES",
            "COMPRESS=DEFLATE",
            "PREDICTOR=3",
            "BIGTIFF=IF_SAFER",
        ],
    )
    if ds is None:
        raise RuntimeError("Cannot create " + str(path))
    ds.SetGeoTransform(gt)
    ds.SetProjection(crs.ExportToWkt())
    ds.GetRasterBand(1).SetNoDataValue(NODATA)
    for row in range(0, h, 512):
        if ds.GetRasterBand(1).WriteArray(array[row: row + 512], 0, row) != 0:
            raise RuntimeError("Raster write failed")
    ds.FlushCache()
    ds = None


def has_world_file(path):
    "Return True when a TIFF has a same-stem world file (case-insensitive)."
    path = Path(path)
    expected = {
        path.stem.lower() + suffix for suffix in (".tfw", ".tifw", ".wld")
    }
    return any(
        p.is_file() and p.name.lower() in expected
        for p in path.parent.iterdir()
    )


# 森林航空レーザ成果のテキスト形式（forest_dem.read_lem）で欠測扱いにしている値。
# TIFFでも同じ値が標高として紛れ込むと、CS立体図に大きな乱れが出る。
FOREST_NODATA_CODES = (-9999.0, -1111.0)


def forest_nodata_codes(band_nodata, forest_nodata):
    """TIFFのNoData設定とは別に、欠測として扱うべき値を返す。

    gdal.WarpのsrcNodataは1バンドに1値しか指定できないため、NoData設定
    （band_nodata）と異なる欠測値が画素値に混在していると、その値が標高
    として扱われる。ここで返す値は mask_forest_nodata_codes() で置き換える。"""
    codes = {float(v) for v in FOREST_NODATA_CODES}
    if forest_nodata is not None:
        codes.add(float(forest_nodata))
    if band_nodata is not None:
        codes.discard(float(band_nodata))
    return tuple(sorted(codes))


def mask_forest_nodata_codes(
    path, dest, codes, band_nodata, gdal, feedback=None
):
    """codesに該当する画素をNoDataに置き換えたGeoTIFFをdestに作る。

    該当画素が無ければ何も作らず (path, band_nodata, 0) を返す（大半の入力で
    コピーを作らないため）。該当があればFloat32のコピーを作り、
    (dest, 新しいNoData値, 置換件数) を返す。読み書きは512行ずつ行い、
    入力全体をメモリに載せない。"""
    if not codes:
        return path, band_nodata, 0
    src = gdal.Open(str(path))
    if src is None:
        raise ValueError("Cannot open forestry TIFF: " + str(path))
    band = src.GetRasterBand(1)
    w, h = src.RasterXSize, src.RasterYSize
    targets = np.asarray(codes, dtype="float64")
    count = 0
    for row in range(0, h, 512):
        cancelled(feedback)
        strip = band.ReadAsArray(0, row, w, min(512, h - row))
        count += int(
            np.count_nonzero(np.isin(strip.astype("float64"), targets))
        )
    if count == 0:
        src = None
        return path, band_nodata, 0
    fill = NODATA if band_nodata is None else float(band_nodata)
    ds = gdal.GetDriverByName("GTiff").Create(
        str(dest),
        w,
        h,
        1,
        gdal.GDT_Float32,
        options=[
            "TILED=YES",
            "COMPRESS=DEFLATE",
            "PREDICTOR=3",
            "BIGTIFF=IF_SAFER",
        ],
    )
    if ds is None:
        raise RuntimeError("Cannot create " + str(dest))
    ds.SetGeoTransform(src.GetGeoTransform())
    if src.GetProjection():
        ds.SetProjection(src.GetProjection())
    out = ds.GetRasterBand(1)
    out.SetNoDataValue(fill)
    for row in range(0, h, 512):
        cancelled(feedback)
        strip = band.ReadAsArray(0, row, w, min(512, h - row)).astype(
            "float32"
        )
        strip[np.isin(strip.astype("float64"), targets)] = fill
        if out.WriteArray(strip, 0, row) != 0:
            raise RuntimeError("Raster write failed")
    ds.FlushCache()
    ds = src = None
    return str(dest), fill, count


def normalize(path, dest, c, gdal, osr, feedback=None, override_nodata=True):
    """Create a disk-backed warped VRT on the common target grid.

    A VRT keeps province-scale inputs virtual.  The pipeline later reads only
    the map sheet being rendered, so total source pixel count is not a RAM
    limit and no full-size normalized copy is materialized here.
    """
    cancelled(feedback)
    src = gdal.Open(str(path))
    if src is None or src.RasterCount != 1:
        raise ValueError("Expected single-band elevation raster: " + str(path))
    band = src.GetRasterBand(1)
    if (
        override_nodata
        and c["source_nodata"] is None
        and band.GetNoDataValue() is None
    ):
        raise ValueError(
            "Source raster has no NoData definition; specify source_nodata: "
            + str(path)
        )
    if band.GetScale() not in (None, 1) or band.GetOffset() not in (None, 0):
        raise ValueError(
            "Apply raster scale/offset to elevation values before import: "
            + str(path)
        )
    source = crs_of(c["input_crs"] or src.GetProjection(), osr)
    kwargs = dict(
        format="VRT",
        srcSRS=source.ExportToWkt(),
        dstSRS=c["target_crs"],
        xRes=c["cell_size"],
        yRes=c["cell_size"],
        targetAlignedPixels=True,
        outputType=gdal.GDT_Float32,
        resampleAlg="bilinear",
        dstNodata=NODATA,
        errorThreshold=0,
    )
    if override_nodata and c["source_nodata"] is not None:
        kwargs["srcNodata"] = c["source_nodata"]
    dest = Path(dest).with_suffix(".vrt")
    vrt = gdal.Warp(str(dest), src, **kwargs)
    if vrt is None:
        raise RuntimeError("Input reprojection failed: " + str(path))
    vrt.FlushCache()
    vrt = src = None
    cancelled(feedback)
    return str(dest)


def text_rows(path, c, feedback=None):
    separators = {"comma": ",", "tab": "\t", "semicolon": ";"}
    with open(path, encoding=c["text_encoding"], newline="") as f:
        for _ in range(c["text_skip_rows"]):
            next(f, None)
        rows = (
            (line.split() for line in f)
            if c["text_delimiter"] == "space"
            else csv.reader(f, delimiter=separators[c["text_delimiter"]])
        )
        for line, row in enumerate(rows, c["text_skip_rows"] + 1):
            if line % 100000 == 0:
                cancelled(feedback)
            if not row or not any(x.strip() for x in row):
                continue
            try:
                a, b, z = (float(row[i - 1]) for i in c["text_columns"])
            except (IndexError, ValueError) as exc:
                raise ValueError(
                    f"{path}:{line}: check columns, delimiter and skipped rows"
                ) from exc
            if not all(math.isfinite(v) for v in (a, b, z)):
                raise ValueError(f"{path}:{line}: non-finite point")
            if c["source_nodata"] is not None and z == c["source_nodata"]:
                continue
            yield (
                (b, a, z)
                if c["text_axis_order"] == "north_east"
                else (a, b, z)
            )


def text_grid(path, dest, c, gdal, osr, feedback=None):
    crs = crs_of(c["input_crs"], osr)
    if not crs.IsProjected() or abs(crs.GetLinearUnits() - 1) > 1e-9:
        raise ValueError(
            "Regular text grid requires a projec"
            "ted metre CRS; use point interpolat"
            "ion for longitude/latitude"
        )
    xmin = ymin = math.inf
    xmax = ymax = -math.inf
    count = 0
    for x, y, z in text_rows(path, c, feedback):
        xmin = min(xmin, x)
        xmax = max(xmax, x)
        ymin = min(ymin, y)
        ymax = max(ymax, y)
        count += 1
    if not count:
        raise ValueError("No valid text elevations: " + str(path))
    step = c["text_grid_cell"]
    w = round((xmax - xmin) / step) + 1
    h = round((ymax - ymin) / step) + 1
    backing = Path(str(dest) + ".grid.bin")
    a = np.memmap(backing, dtype="float32", mode="w+", shape=(h, w))
    try:
        for row0 in range(0, h, 512):
            a[row0: row0 + 512].fill(NODATA)
        for x, y, z in text_rows(path, c, feedback):
            col = (x - xmin) / step
            row = (ymax - y) / step
            ix = round(col)
            iy = round(row)
            if (
                abs(col - ix) > 1e-5
                or abs(row - iy) > 1e-5
                or not 0 <= ix < w
                or not 0 <= iy < h
            ):
                raise ValueError(
                    "Text points are not a regular grid "
                    "at text_grid_cell; select point int"
                    "erpolation"
                )
            if a[iy, ix] != NODATA and not np.isclose(
                a[iy, ix], z, rtol=0, atol=1e-4
            ):
                raise ValueError(
                    "Conflicting elevations at duplicate text coordinates"
                )
            a[iy, ix] = z
        a.flush()
        raster_write(
            dest,
            a,
            (xmin - step / 2, step, 0, ymax + step / 2, 0, -step),
            crs,
            gdal,
        )
    finally:
        del a
        backing.unlink(missing_ok=True)
    return count


def infer_grid_cell(path, c, feedback=None):
    'Infer a square regular-grid interva' \
        'l from conventional row-major XYZ p' \
        'oints.'
    previous = None
    dx = dy = math.inf
    for x, y, z in text_rows(path, c, feedback):
        if previous is not None:
            px, py = previous
            change_x = abs(x - px)
            change_y = abs(y - py)
            if change_x > 1e-9:
                dx = min(dx, change_x)
            if change_y > 1e-9:
                dy = min(dy, change_y)
        previous = (x, y)
    candidates = [value for value in (dx, dy) if math.isfinite(value)]
    if not candidates:
        raise ValueError(
            "Cannot infer forest CSV/XYZ grid in"
            "terval from fewer than two coordina"
            "te positions"
        )
    step = min(candidates)
    if len(candidates) == 2 and not math.isclose(
        dx, dy, rel_tol=1e-5, abs_tol=1e-8
    ):
        raise ValueError(
            "Forest CSV/XYZ has different X/Y in"
            "tervals; specify forest_grid_cell a"
            "fter checking the grid"
        )
    return step


def normalize_gsi_groups(paths, work, c, gdal, osr, feedback=None):
    groups = []
    base = None
    for path in paths:
        ds = gdal.Open(path)
        srs = ds.GetSpatialRef()
        gt = ds.GetGeoTransform()
        same = False
        if base is not None:
            bs, bg = base
            same = bool(
                srs.IsSame(bs)
                and np.allclose(
                    [gt[1], gt[5]], [bg[1], bg[5]], rtol=1e-7, atol=0
                )
            )
            if same:
                shifts = [(gt[0] - bg[0]) / gt[1], (gt[3] - bg[3]) / gt[5]]
                same = all(abs(v - round(v)) < 1e-5 for v in shifts)
        if not same:
            groups.append([])
            base = (srs.Clone(), gt)
        groups[-1].append(path)
        ds = None
    results = []
    for i, files in enumerate(groups):
        cancelled(feedback)
        mosaicpath = work / f"gsi_group_{i:06d}.vrt"
        mosaic = gdal.BuildVRT(
            str(mosaicpath),
            files,
            resolution="highest",
            srcNodata=NODATA,
            VRTNodata=NODATA,
            strict=True,
        )
        if mosaic is None:
            raise RuntimeError("GSI mosaic failed")
        mosaic.FlushCache()
        mosaic = None
        results.append(
            normalize(
                mosaicpath,
                work / f"aligned_group_{i:06d}.tif",
                {**c, "input_crs": "", "max_input_pixels": c["max_pixels"]},
                gdal,
                osr,
                feedback,
                False,
            )
        )
    return results


def prepare_inputs(c, work, gdal, osr, feedback=None):
    if (
        c["input_type"] == "raster"
        and not c["normalize_rasters"]
        and not c["input_crs"]
    ):
        return c, {"mode": "raster_passthrough",
                   "point_radius": point_radius_record(c)}
    work = Path(work)
    work.mkdir(parents=True, exist_ok=False)
    report = {
        "status": "running",
        "input_type": c["input_type"],
        "sources": [],
        "vertical_reference": c["vertical_reference"],
        "vertical_conversion": False,
        "point_radius": point_radius_record(c),
    }
    reportpath = work / "input_report.json"

    def save():
        reportpath.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    save()
    outputs = []
    ordinal = 0
    try:
        if c["input_type"] == "lidar" or (
            c["input_type"] == "text" and c["text_mode"] == "points"
        ):
            try:
                from .point_inputs import points_to_rasters
            except ImportError:
                from point_inputs import points_to_rasters
            outputs, detail = points_to_rasters(c, work, gdal, osr, feedback)
            report.update(detail)
            if (not outputs and c["input_type"] == "lidar"
                    and c["lidar_mode"] == "classified"):
                codes = ", ".join(str(code) for code in c["ground_classes"])
                raise ValueError(
                    "指定した地表面分類コード（%s）で有効なDEMを"
                    "作成できませんでした。点群の分類と出力範囲を"
                    "確認してください。" % codes
                )
        elif c["input_type"] == "forest":
            expanded, archives = expand_sources(c["inputs"], work)
            records = classify_sources(expanded)
            report["archives"] = archives
            report["detected"] = []
            report["ignored"] = []
            for record in records:
                cancelled(feedback)
                ordinal += 1
                path = record["path"]
                kind = record["kind"]
                say(feedback, f"Forest DEM ({kind}): {path}")
                if kind == "lem":
                    if not c["input_crs"].strip():
                        raise ValueError(
                            "LEM requires input_crs because the "
                            "zone number does not identify the d"
                            "atum realization"
                        )
                    array, gt, detail = read_lem(
                        path,
                        record["metadata"],
                        c["max_input_pixels"],
                        c["forest_lem_coordinate_scale"],
                        feedback,
                    )
                    raw = work / f"forest_lem_{ordinal:06d}.tif"
                    raster_write(
                        raw, array, gt, crs_of(c["input_crs"], osr), gdal
                    )
                    del array
                    source = {**c, "source_nodata": None}
                    report["detected"].append(
                        {
                            "path": str(path),
                            "kind": "lem",
                            "metadata": str(record["metadata"]),
                            "zone": detail.get("zone"),
                            "coordinate_scale": detail["coordinate_scale"],
                        }
                    )
                elif kind == "grid":
                    try:
                        detected = autodetect_xyz(path, c["forest_axis_order"])
                    except ValueError as exc:
                        report["ignored"].append(
                            {"path": str(path), "reason": str(exc)}
                        )
                        ordinal -= 1
                        continue
                    if not c["input_crs"].strip():
                        raise ValueError(
                            "Forest CSV/XYZ grid requires input_crs"
                        )
                    grid_cell = (
                        infer_grid_cell(
                            path,
                            {
                                **c,
                                **detected,
                                "source_nodata": c["forest_nodata"],
                            },
                            feedback,
                        )
                        if c["forest_grid_cell"] == "auto"
                        else float(c["forest_grid_cell"])
                    )
                    source = {
                        **c,
                        **detected,
                        "source_nodata": c["forest_nodata"],
                        "text_grid_cell": grid_cell,
                    }
                    raw = work / f"forest_grid_{ordinal:06d}.tif"
                    count = text_grid(path, raw, source, gdal, osr, feedback)
                    report["detected"].append(
                        {
                            "path": str(path),
                            "kind": "xyz_grid",
                            "points": count,
                            "grid_cell": grid_cell,
                            **detected,
                        }
                    )
                else:
                    ds = gdal.Open(str(path))
                    if ds is None:
                        raise ValueError(
                            "Cannot open forestry TIFF: " + str(path)
                        )
                    embedded = bool(ds.GetProjection())
                    band_nodata = ds.GetRasterBand(1).GetNoDataValue()
                    ds = None
                    if not embedded and not has_world_file(path):
                        raise ValueError(
                            "Non-GeoTIFF forestry TIFF requires "
                            "a same-stem TFW/TIFW/WLD: " + str(path)
                        )
                    if not embedded and not c["input_crs"].strip():
                        raise ValueError(
                            "TIFF/world-file input has no embedd"
                            "ed CRS; specify input_crs: " + str(path)
                        )
                    codes = forest_nodata_codes(
                        band_nodata, c["forest_nodata"]
                    )
                    raw, band_nodata, masked = mask_forest_nodata_codes(
                        path,
                        work / f"forest_masked_{ordinal:06d}.tif",
                        codes,
                        band_nodata,
                        gdal,
                        feedback,
                    )
                    if masked:
                        nodata_codes = ', '.join(f'{v:g}' for v in codes)
                        say(
                            feedback,
                            f"NoData設定と異なる欠測値（{nodata_codes}）を"
                            f"{masked}画素検出し、NoDataとして扱いました: {path}",
                        )
                    source = {
                        **c,
                        "source_nodata": band_nodata
                        if band_nodata is not None
                        else c["forest_nodata"],
                    }
                    report["detected"].append(
                        {
                            "path": str(path),
                            "kind": "geotiff"
                            if embedded
                            else "tiff_worldfile",
                            "extra_nodata_cells": masked,
                        }
                    )
                aligned = work / f"aligned_{ordinal:06d}.tif"
                outputs.append(
                    normalize(
                        raw,
                        aligned,
                        source,
                        gdal,
                        osr,
                        feedback,
                        kind == "raster",
                    )
                )
                report["sources"].append({"path": str(path), "kind": kind})
                save()
        else:
            gsi_datums = set()
            for path in c["inputs"]:
                say(feedback, "Input: " + path)
                if c["input_type"] == "gsi":
                    members = []
                    if Path(path).suffix.lower() == ".zip":
                        with zipfile.ZipFile(path) as archive:
                            for entry in sorted(
                                archive.infolist(), key=lambda e: e.filename
                            ):
                                if (
                                    entry.is_dir()
                                    or not entry.filename.lower().endswith(
                                        ".xml"
                                    )
                                ):
                                    continue
                                if entry.file_size > 256 * 1024 * 1024:
                                    raise ValueError(
                                        "ZIP XML member exceeds 256 MiB"
                                    )
                                # Members are read directly; never extract
                                # user-controlled paths.
                                members.append(entry.filename)
                                with archive.open(entry) as f:
                                    data = f.read(256 * 1024 * 1024 + 1)
                                for a, gt, srs, meta in parse_dem(
                                    data,
                                    c["max_input_pixels"],
                                    c["input_crs"],
                                    feedback,
                                ):
                                    ordinal += 1
                                    raw = work / f"gsi_{ordinal:06d}.tif"
                                    crs = crs_of(srs, osr)
                                    if not crs.IsGeographic():
                                        raise ValueError(
                                            "GSI input_crs must be "
                                            "geographic la"
                                            "titude/longitude")
                                    raster_write(raw, a, gt, crs, gdal)
                                    del a
                                    outputs.append(str(raw))
                                    report["sources"].append(
                                        {
                                            "path": path,
                                            "member": entry.filename,
                                            **meta,
                                        }
                                    )
                                    gsi_datums.add(
                                        meta["original_srs"].lower()
                                    )
                    else:
                        if Path(path).stat().st_size > 256 * 1024 * 1024:
                            raise ValueError("XML exceeds 256 MiB")
                        for a, gt, srs, meta in parse_dem(
                            Path(path).read_bytes(),
                            c["max_input_pixels"],
                            c["input_crs"],
                            feedback,
                        ):
                            ordinal += 1
                            raw = work / f"gsi_{ordinal:06d}.tif"
                            crs = crs_of(srs, osr)
                            if not crs.IsGeographic():
                                raise ValueError(
                                    "GSI input_crs must be geographic"
                                )
                            raster_write(raw, a, gt, crs, gdal)
                            del a
                            outputs.append(str(raw))
                            report["sources"].append({"path": path, **meta})
                            gsi_datums.add(meta["original_srs"].lower())
                    if len(outputs) > c["max_input_files"]:
                        raise ValueError("Too many DEM members")
                else:
                    ordinal += 1
                    raw = path
                    if c["input_type"] == "text":
                        raw = work / f"text_{ordinal:06d}.tif"
                        count = text_grid(path, raw, c, gdal, osr, feedback)
                        report["sources"].append(
                            {"path": path, "points": count}
                        )
                    else:
                        report["sources"].append({"path": path})
                    outputs.append(
                        normalize(
                            raw,
                            work / f"aligned_{ordinal:06d}.tif",
                            c,
                            gdal,
                            osr,
                            feedback,
                            c["input_type"] == "raster",
                        )
                    )
                save()
            # A horizontal CRS override cannot make old/new vertical
            # realizations agree.
            if any("jgd2024" in d for d in gsi_datums) and any(
                "jgd2011" in d or "jgd2000" in d for d in gsi_datums
            ):
                raise ValueError(
                    "GSI old/new datum labels are mixed."
                    " Unify elevation realizations befor"
                    "e merging."
                )
            if c["input_type"] == "gsi" and outputs:
                outputs = normalize_gsi_groups(
                    outputs, work, c, gdal, osr, feedback
                )
        if not outputs:
            raise ValueError(
                "No usable DEMs found (XML may contain metadata only)"
            )
        report.update(status="completed", prepared_rasters=outputs)
        save()
        return {**c, "inputs": outputs, "source_nodata": None}, report
    except BaseException as exc:
        report.update(
            status="cancelled"
            if feedback is not None and feedback.isCanceled()
            else "failed",
            error=str(exc),
        )
        save()
        raise
