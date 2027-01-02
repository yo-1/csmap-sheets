"""「かんたん作成」ウィザードの選択を本体パラメータへ変換する純関数。

GUI（easy_wizard.py）から分離し、QGISなしで単体テストできるようにする。
Copyright (C) 2026 Yoichi Wada. GPL-3.0-only.
"""

# 目的: (キー, 表示名, 説明)
PURPOSES = (
    ("view", "まずCS立体図を見たい", "結合GeoTIFFを作ります。XYZタイルは作りません。"),
    (
        "sheets",
        "図郭ごとに切りたい",
        "国土基本図5000図郭ごとのGeoTIFFと、結合GeoTIFFを作ります。",
    ),
    (
        "web",
        "Web地図で使いたい",
        "図郭・結合GeoTIFFに加えて、XYZタイルを作ります。",
    ),
)

# 入力形式: (キー, 表示名, 本体INPUT_TYPEのenum番号)
# 表示名は形式名だけでなく、入手元で選べる言い方にする。
FORMATS = (
    ("gsi", "国土地理院DEM（ZIP・XML）", 1),
    ("raster", "県やG空間情報センターのDEM（GeoTIFFなど標高ラスタ）", 0),
    ("lidar", "LAS・LAZ点群", 3),
    ("forest", "森林航空レーザ成果（LEM・CSV格子・TIFF・ZIP）", 4),
    ("text", "標高テキスト（XYZ・CSV・TXT）", 2),
)

# 色調: (キー, 表示名, 説明)
TONES = (
    ("legacy", "従来標準", "まず地形を見るための標準の色調です。"),
    (
        "fme",
        "FME方式",
        "FMEマニュアル方式に寄せた色調です（長野基準のRGBストレッチ）。",
    ),
)

RESOLUTION_PRESETS = (0.5, 1.0, 2.0, 5.0, 10.0)

ROMAN = (
    "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X",
    "XI", "XII", "XIII", "XIV", "XV", "XVI", "XVII", "XVIII", "XIX",
)


def zone_label(zone):
    return "平面直角座標系 第%s系" % ROMAN[zone - 1]


def epsg_for_zone(zone, datum="jgd2011"):
    """平面直角座標系の系番号と測地系からEPSGコードを返す。"""
    if type(zone) is not int or not 1 <= zone <= 19:
        raise ValueError("平面直角座標系の系番号は1〜19で指定してください。")
    if datum == "jgd2011":
        return 6668 + zone
    if datum == "jgd2000":
        return 2442 + zone
    raise ValueError("測地系は jgd2011 か jgd2000 で指定してください。")


def _choice(key, table, what):
    for row in table:
        if row[0] == key:
            return row
    raise ValueError("%sの選択が不正です: %r" % (what, key))


def build_parameters(selection):
    """ウィザードの選択辞書から csmapsheets:create のパラメータ辞書を作る。

    selection のキー:
        purpose: 'view' / 'sheets' / 'web'
        format: 'gsi' / 'raster' / 'lidar' / 'forest' / 'text'
        input_folder: 入力フォルダー
        resolution: 入力DEMの解像度（m）。点群の場合は出力セルサイズ。
        output_resolution: 任意の出力セルサイズ（未指定なら resolution）
        tone: 'legacy' / 'fme'
        output_folder: 出力先の親フォルダー
        metres_confirmed: 標高がメートルで基準もそろっていることの確認
        zone: 平面直角座標系の系番号（1-19）または None（自動判定）
        datum: 'jgd2011' / 'jgd2000'（zone指定時）
        text_axes: 'north_east'（測量X・Y）/ 'east_north'（GIS東・北）
    """
    purpose = _choice(selection.get("purpose"), PURPOSES, "目的")[0]
    fmt = _choice(selection.get("format"), FORMATS, "入力形式")
    tone = _choice(selection.get("tone", "legacy"), TONES, "色調")[0]

    input_folder = str(selection.get("input_folder") or "").strip()
    if not input_folder:
        raise ValueError("入力フォルダーを指定してください。")
    output_folder = str(selection.get("output_folder") or "").strip()
    if not output_folder:
        raise ValueError("出力先フォルダーを指定してください。")
    label = "出力セルサイズ" if fmt[0] == "lidar" else "入力DEMの解像度"
    try:
        resolution = float(selection.get("resolution"))
    except (TypeError, ValueError):
        raise ValueError("%sを数値で指定してください。" % label)
    if not 0.01 <= resolution <= 100.0:
        raise ValueError("%sは0.01〜100mの範囲で指定してください。" % label)
    output_resolution = selection.get("output_resolution")
    if output_resolution is None:
        output_resolution = resolution
    try:
        output_resolution = float(output_resolution)
    except (TypeError, ValueError):
        raise ValueError("出力セルサイズを数値で指定してください。")
    if not 0.01 <= output_resolution <= 100.0:
        raise ValueError("出力セルサイズは0.01〜100mの範囲で指定してください。")
    if not selection.get("metres_confirmed"):
        raise ValueError(
            "標高はメートルで入っていて、基準もそろっていることを"
            "確認してください。"
        )

    zone = selection.get("zone")
    datum = selection.get("datum", "jgd2011")
    epsg = epsg_for_zone(zone, datum) if zone is not None else None
    input_epsg = selection.get(
        "input_epsg", None if fmt[0] == "lidar" else epsg
    )
    if fmt[0] in ("text", "forest") and input_epsg is None and not (
        fmt[0] == "forest" and selection.get("embedded_input_crs")
    ):
        raise ValueError(
            "標高テキストと森林航空レーザ成果では、座標系（平面直角座標系の系）"
            "を選んでください。"
        )
    text_axes = selection.get("text_axes", "north_east")
    if text_axes not in ("north_east", "east_north"):
        raise ValueError("座標列の順序の選択が不正です: %r" % (text_axes,))

    params = {
        "PROFILE": 0,  # 画面の設定を使用（下の固定値をそのまま使う）
        "INPUT_TYPE": fmt[2],
        "INPUT_FOLDER": input_folder,
        "RECURSIVE": True,
        "NORMALIZE": True,
        "METRES": True,
        # LASは地表面分類コード2を既定とする。
        "LIDAR_MODE": 0,
        "GROUND_CLASSES": "2",
        "POINT_RADIUS_MODE": 0,  # 新規ウィザードは自動
        "POINT_RADIUS": 2.0,  # 手動時のみ有効
        # テキストは規則格子として読み、格子間隔は聞いた解像度を使う。
        "TEXT_MODE": 0,
        "TEXT_AXES": 1 if text_axes == "north_east" else 0,
        "TEXT_CELL": resolution,
        "FOREST_AXES": 0,
        "FOREST_CELL": "auto",
        # 出力セルは既定で入力セルと同じ、任意の変更も許可する。
        "LEVEL": 0,  # 5000図郭
        "CELL": output_resolution,
        "SHEETS": purpose != "view",
        # 固定設定: σ=3m、Horn法、欠測は本体標準。
        "SIGMA_UNIT": 0,
        "SIGMA": 3.0,
        "SLOPE_ALGORITHM": 0,
        "NODATA_EDGE_MODE": 0,
        "XYZ": purpose == "web",
        "XYZ_FORMAT": 0,
        "MERGED_GEOTIFF": True,
        "MERGED_COG": False,
        "MERGED_DEM": False,
        "LOAD": True,
        "OUTPUT": output_folder,
    }
    if tone == "legacy":
        params.update(
            RENDER_MODE=0,
            LEGACY_PRESET=0,
            CURVE_LIMIT=0.05,
            ELEV_MIN=0.0,
            ELEV_MAX=3000.0,
            ELEV_AUTO=False,
        )
    else:
        params.update(
            RENDER_MODE=1,
            FME_STRETCH=1,  # 長野県実績値
            CURVE_LIMIT=0.1,
            ELEV_MIN=200.0,
            ELEV_MAX=2000.0,
            ELEV_AUTO=False,
        )
    if epsg is not None:
        params["CRS"] = "EPSG:%d" % epsg
    if input_epsg is not None and fmt[0] in ("text", "forest", "lidar"):
        params["INPUT_CRS"] = "EPSG:%d" % input_epsg
    return params
