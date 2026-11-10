"""结果表格 → 图片（企业微信 markdown 不支持表格，用图片承载明细）。

借用户既有方案（wkhtmltoimage 渲染 HTML）的思路，但内置实现改走 Pillow：
不依赖外部 exe、跨平台可跑，只在磁盘找不到中文字体时退化为文字通知。

- 只渲染纯内容（表头 + 数据行），不带任务名/时间/结果集标题等前置标语
- 列宽按内容测量（中文按全角宽度），**不截断文字**，列随内容拉长
- 行数 / 像素高度有上限，超出写「其余 N 行见通知文本」
- JPEG 输出，超过企微 2MB 限制时自动降质量，仍超限则放弃图片改发文字
"""

import base64
import functools
import hashlib
import logging
import os
import platform
import threading
from typing import Any, Dict, List, Optional

_logger = logging.getLogger(__name__)

SCALE = 2                  # 2 倍绘制再缩回，文字更锐利
FONT_SIZE = 14             # 1x 字号
PADDING_X = 10
PADDING_Y = 6
ROW_HEIGHT = 28
MARGIN = 10
MAX_ROWS_PER_SET = 200     # 单结果集最多渲染行数
MAX_IMAGE_HEIGHT = 9000    # 1x 像素上限，防超大图
MIN_COL_WIDTH = 60         # 1x 像素
MAX_IMAGE_BYTES = 1_800_000  # 企微群机器人图片上限 2MB，留余量
MAX_CANVAS_PIXELS = 40_000_000  # 画布像素总量上限（约 120MB RGB），超出直接用文字承载
_RENDER_SLOTS = threading.BoundedSemaphore(2)  # 同时最多渲染 2 张，限制常驻进程的瞬时内存峰值

HEADER_BG = "#D6E4F0"
HEADER_FG = "#1F4E79"
ZEBRA_BG = "#F7F9FB"
BORDER = "#BFC9D4"

_FONT_CANDIDATES = [
    # Windows
    ("C:/Windows/Fonts/msyh.ttc", 0),
    ("C:/Windows/Fonts/simhei.ttf", 0),
    ("C:/Windows/Fonts/simsun.ttc", 0),
    # macOS
    ("/System/Library/Fonts/PingFang.ttc", 0),
    # Linux
    ("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc", 0),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", 0),
]


@functools.lru_cache(maxsize=8)
def _load_font(size: int):
    """加载中文字体；Pillow 缺失或没有中文字体时返回 None（调用方改发文字）。"""
    try:
        from PIL import ImageFont
    except ImportError:
        return None
    for path, index in _FONT_CANDIDATES:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size, index=index)
            except Exception:  # noqa: BLE001 - 字体损坏时换下一个
                continue
    _logger.info(
        "未找到可用中文字体（平台 %s），结果图片已退化为文字通知",
        platform.system(),
    )
    return None


def _flatten(value: Any) -> str:
    """单元格取值：只压缩空白，不截断（列宽随内容拉长，保证信息完整）。"""
    text = "NULL" if value is None else str(value)
    return " ".join(text.split())


def _has_rows(result_sets: List[Dict[str, Any]]) -> bool:
    return any(item.get("rows") for item in result_sets or [])


def _headers_and_cells(columns: List[str], rows: List[List[Any]]) -> tuple:
    headers = [(_flatten(col) or f"列{i + 1}") for i, col in enumerate(columns)]
    if not headers:
        headers = [f"列{i + 1}" for i in range(len(rows[0]) if rows else 0)]
    return headers, [[_flatten(v) for v in row] for row in rows]


def _column_widths(font, headers: List[str], cells: List[List[str]], scale: int) -> List[int]:
    """列宽（绘制像素）= 表头与数据中最宽文本，只设下限，不设上限（不截断文字）。"""
    widths: List[int] = []
    pad = PADDING_X * scale
    for index, name in enumerate(headers):
        max_w = int(font.getlength(name))
        for row in cells:
            if index < len(row):
                max_w = max(max_w, int(font.getlength(row[index])))
        widths.append(max(MIN_COL_WIDTH * scale, max_w + 2 * pad))
    return widths


def _draw_table(
    draw, font, x0: int, y0: int, headers: List[str], cells: List[List[str]], scale: int
) -> int:
    """绘制单个表格，返回表格底部 y 坐标（坐标均为绘制像素）。"""
    widths = _column_widths(font, headers, cells, scale)
    row_h = ROW_HEIGHT * scale
    pad_x, pad_y = PADDING_X * scale, PADDING_Y * scale
    table_w = sum(widths)

    # 表头
    draw.rectangle([x0, y0, x0 + table_w, y0 + row_h], fill=HEADER_BG, outline=BORDER)
    x = x0
    for index, name in enumerate(headers):
        draw.text((x + pad_x, y0 + pad_y), name, font=font, fill=HEADER_FG)
        draw.line([x, y0, x, y0 + row_h], fill=BORDER)
        x += widths[index]

    # 数据行（斑马纹）
    y = y0 + row_h
    for row_index, row in enumerate(cells):
        bg = ZEBRA_BG if row_index % 2 else "#FFFFFF"
        draw.rectangle([x0, y, x0 + table_w, y + row_h], fill=bg, outline=BORDER)
        x = x0
        for col_index, width in enumerate(widths):
            text = row[col_index] if col_index < len(row) else ""
            if text:
                draw.text((x + pad_x, y + pad_y), text, font=font, fill="#000000")
            draw.line([x, y, x, y + row_h], fill=BORDER)
            x += width
        y += row_h
    return y


def render_table_image(result_sets: List[Dict[str, Any]]) -> Optional[bytes]:
    """把结果集渲染成 JPEG 字节；并发渲染数受限，避免多任务同时完成时内存峰值叠加。"""
    if not _has_rows(result_sets):
        return None
    with _RENDER_SLOTS:
        return _render_table_image(result_sets)


def _render_table_image(result_sets: List[Dict[str, Any]]) -> Optional[bytes]:
    """实际渲染逻辑（只有表头 + 数据行）；不可用 / 无数据 / 超限时返回 None。"""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None

    base_font = _load_font(FONT_SIZE)
    if base_font is None:
        return None

    # 先算行预算：总高受 MAX_IMAGE_HEIGHT（1x 像素）限制
    total_rows = sum(len(item.get("rows") or []) for item in result_sets)
    row_budget = max(20, min(total_rows, (MAX_IMAGE_HEIGHT // ROW_HEIGHT) - 40))

    blocks: List[Dict[str, Any]] = []
    remaining = row_budget
    for item in result_sets:
        rows = item.get("rows") or []
        if not rows:
            continue
        limit = min(len(rows), remaining, MAX_ROWS_PER_SET)
        if limit <= 0:
            blocks.append({"columns": [], "cells": [], "omitted": len(rows)})
            continue
        headers, cells = _headers_and_cells(item.get("columns") or [], rows[:limit])
        blocks.append(
            {"columns": headers, "cells": cells, "omitted": len(rows) - limit}
        )
        remaining -= limit

    # 先按 1x 量出画布尺寸：宽高都随内容拉伸，但总量超过像素上限就放弃图片（改发文字），
    # 避免长文本结果在常驻进程里瞬时占用几百 MB 内存
    widths_1x = [
        sum(_column_widths(base_font, block["columns"], block["cells"], 1))
        for block in blocks
        if block["cells"]
    ]
    canvas_w_1x = max(widths_1x + [0]) + 2 * MARGIN
    canvas_h_1x = MARGIN
    for block in blocks:
        canvas_h_1x += ROW_HEIGHT * (len(block["cells"]) + 1)
        if block["omitted"] or not block["cells"]:
            canvas_h_1x += ROW_HEIGHT
    canvas_h_1x += MARGIN

    pixels_1x = canvas_w_1x * canvas_h_1x
    if pixels_1x > MAX_CANVAS_PIXELS:
        _logger.warning(
            "结果表格 %dx%d 像素超过上限，已放弃发送图片（改发文字明细）",
            canvas_w_1x,
            canvas_h_1x,
        )
        return None
    # 2 倍绘制更清晰，但像素量翻 4 倍；大表自动降为 1 倍绘制
    scale = SCALE if pixels_1x * SCALE * SCALE <= MAX_CANVAS_PIXELS else 1
    font = base_font if scale == 1 else _load_font(FONT_SIZE * scale)
    if font is None:
        return None

    image = Image.new(
        "RGB", (max(canvas_w_1x * scale, 200), canvas_h_1x * scale), "#FFFFFF"
    )
    draw = ImageDraw.Draw(image)

    x0 = MARGIN * scale
    y = MARGIN * scale
    for block in blocks:
        if not block["cells"]:
            draw.text(
                (x0, y),
                f"（省略 {block['omitted']} 行）",
                font=font,
                fill="#666666",
            )
            y += ROW_HEIGHT * scale
            continue
        y = _draw_table(draw, font, x0, y, block["columns"], block["cells"], scale)
        if block["omitted"]:
            draw.text(
                (x0, y),
                f"……其余 {block['omitted']} 行见通知文本",
                font=font,
                fill="#666666",
            )
            y += ROW_HEIGHT * scale

    if scale != 1:
        image = image.resize(
            (image.width // scale, image.height // scale), Image.LANCZOS
        )

    for quality in (85, 70, 55):
        buffer = _encode(image, quality)
        if len(buffer) <= MAX_IMAGE_BYTES:
            return buffer
    _logger.warning("结果图片超过企微 2MB 限制，已放弃发送图片")
    return None


def _encode(image, quality: int) -> bytes:
    from io import BytesIO

    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=quality, optimize=True)
    return buffer.getvalue()


def build_image_payload(image_bytes: bytes) -> Optional[Dict[str, Any]]:
    """企微群机器人图片消息体（base64 + md5，格式 jpg）。"""
    if not image_bytes:
        return None
    return {
        "msgtype": "image",
        "image": {
            "base64": base64.b64encode(image_bytes).decode("ascii"),
            "md5": hashlib.md5(image_bytes).hexdigest(),
        },
    }


def is_available() -> bool:
    """当前环境能否生成结果图片（Pillow 已装且有中文字体）。"""
    try:
        from PIL import Image  # noqa: F401
    except ImportError:
        return False
    return _load_font(FONT_SIZE) is not None
