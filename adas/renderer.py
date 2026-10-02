"""
Vẽ lớp hiển thị lên khung hình và tạo ảnh Bird's-Eye View.

Dùng QPainter (thay cho cv2.putText) để hiển thị được tiếng Việt có dấu.
QPainter vẽ trên QImage an toàn trong luồng xử lý nền.
"""

import math
import time
from typing import Optional

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPolygonF

from .config import AppConfig, CLASS_LABELS_VI
from .ipm import GroundPlaneMapper
from .pipeline import FrameResult

COLORS = {
    "safe": QColor(46, 204, 113),
    "warning": QColor(255, 176, 32),
    "danger": QColor(235, 59, 59),
    "info": QColor(140, 160, 185),
}
LEVEL_TEXT = {
    "safe": "AN TOÀN",
    "warning": "CẢNH BÁO: GIỮ KHOẢNG CÁCH",
    "danger": "NGUY HIỂM: GIẢM TỐC NGAY!",
}
VEHICLE_SIZE_M = {  # (rộng, dài) để vẽ trên BEV
    "car": (1.8, 4.5), "truck": (2.5, 10.0), "bus": (2.5, 12.0),
    "Jeepney": (2.0, 6.0), "motorcycle": (0.8, 2.0),
}
FONT_FAMILY = "Segoe UI"


# ----------------------------------------------------------------------
# Chuyển đổi numpy <-> QImage
# ----------------------------------------------------------------------

def bgr_to_qimage(frame: np.ndarray) -> QImage:
    frame = np.ascontiguousarray(frame)
    h, w = frame.shape[:2]
    return QImage(frame.data, w, h, frame.strides[0], QImage.Format.Format_BGR888).copy()


def qimage_to_bgr(img: QImage) -> np.ndarray:
    img = img.convertToFormat(QImage.Format.Format_BGR888)
    h, w, bpl = img.height(), img.width(), img.bytesPerLine()
    arr = np.frombuffer(img.constBits(), dtype=np.uint8, count=h * bpl).reshape(h, bpl)
    return arr[:, : w * 3].reshape(h, w, 3).copy()


def _font(px: float, bold: bool = False) -> QFont:
    f = QFont(FONT_FAMILY)
    f.setPixelSize(max(9, int(px)))
    f.setBold(bold)
    return f


def vehicle_label(class_name: str) -> str:
    return CLASS_LABELS_VI.get(class_name, class_name)


# ----------------------------------------------------------------------
# Lớp phủ trên khung hình camera
# ----------------------------------------------------------------------

def render_overlay(frame: np.ndarray, result: FrameResult, mapper: GroundPlaneMapper,
                   cfg: AppConfig, fps: float) -> QImage:
    img = bgr_to_qimage(frame)
    h = img.height()
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    unit = h / 720.0  # hệ số tỷ lệ theo độ phân giải

    thr = result.thresholds
    if thr is not None:
        clip = result.lead.distance_m if result.lead is not None else None
        _draw_zones(p, mapper, cfg, thr.safe_m, thr.danger_m, unit, clip, result.lane)

    for vs in reversed(result.vehicles):  # vẽ xe xa trước, xe gần đè lên
        _draw_vehicle(p, vs, vs is result.lead, unit)

    _draw_hud(p, result, cfg, fps, unit)
    _draw_banner(p, img.width(), h, result.level, unit)
    p.end()
    return img


def lane_edges(cfg: AppConfig, lane, ys):
    """Mép trái/phải (m) của làn xe chủ tại các khoảng cách ys: theo vạch kẻ nhận diện được,
    hoặc hành lang cố định ±lane_half_width_m khi không có."""
    ys = np.asarray(ys, dtype=np.float64)
    if lane is not None:
        return lane.x_left(ys), lane.x_right(ys)
    hw = cfg.calibration.lane_half_width_m
    return np.full_like(ys, -hw), np.full_like(ys, hw)


def _draw_zones(p: QPainter, mapper: GroundPlaneMapper, cfg: AppConfig,
                safe_m: float, danger_m: float, unit: float, clip_m=None, lane=None) -> None:
    """
    Tô hành lang làn xe chủ theo vùng: đỏ (nguy hiểm) - vàng (cảnh báo) - xanh.
    Dừng ở đuôi xe phía trước (clip_m) để không phủ lên xe đó.
    """
    far = min(cfg.calibration.max_range_m, safe_m * 1.4 + 10)
    if clip_m is not None:
        far = min(far, clip_m)
    zones = [(0.5, danger_m, "danger", 70), (danger_m, safe_m, "warning", 55), (safe_m, far, "safe", 35)]
    for y0, y1, key, alpha in zones:
        y1 = min(y1, far)
        if y1 <= y0:
            continue
        ys = np.linspace(y0, y1, 12)
        xl, xr = lane_edges(cfg, lane, ys)
        left = mapper.ground_to_image(np.column_stack([xl, ys]))
        right = mapper.ground_to_image(np.column_stack([xr, ys]))
        poly = QPolygonF([QPointF(x, y) for x, y in np.vstack([left, right[::-1]])])
        c = QColor(COLORS[key])
        c.setAlpha(alpha)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawPolygon(poly)

    # Vạch mốc khoảng cách mỗi 10 m
    p.setFont(_font(14 * unit))
    last_label_y = 1e9
    for d in range(10, int(far) + 1, 10):
        el, er = lane_edges(cfg, lane, [d])
        (xl, yl), (xr, yr) = mapper.ground_to_image(np.array([[el[0], d], [er[0], d]]))
        p.setPen(QPen(QColor(255, 255, 255, 110), max(1.0, unit)))
        p.drawLine(QPointF(xl, yl), QPointF(xr, yr))
        if last_label_y - yr >= 16 * unit:  # bỏ nhãn khi các vạch quá sát nhau gần chân trời
            p.setPen(QColor(255, 255, 255, 200))
            p.drawText(QPointF(xr + 6 * unit, yr + 4 * unit), f"{d} m")
            last_label_y = yr


def _draw_vehicle(p: QPainter, vs, is_lead: bool, unit: float) -> None:
    det = vs.det
    x1, y1, x2, y2 = [float(v) for v in det.bbox]
    color = COLORS.get(vs.risk, COLORS["info"])
    width = (3.5 if is_lead else 2.2) * unit

    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(color, width))
    p.drawRect(QRectF(x1, y1, x2 - x1, y2 - y1))

    # Điểm tiếp xúc mặt đường dùng cho IPM
    gx, gy = det.ground_point
    p.setBrush(color)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(QPointF(gx, gy), 4 * unit, 4 * unit)

    # Nhãn: loại xe, ID, khoảng cách, TTC
    tid = f" #{det.track_id}" if det.track_id is not None else ""
    dist = f"{vs.distance_m:.1f} m" if vs.method == "IPM" else f"> {vs.distance_m:.0f} m"
    line1 = f"{vehicle_label(det.class_name)}{tid}  {dist}"
    extra = []
    if vs.ttc_s is not None and vs.ttc_s < 15 and vs.method == "IPM":
        extra.append(f"TTC {vs.ttc_s:.1f}s")
    line2 = " · ".join(extra)

    font = _font(15 * unit, bold=True)
    p.setFont(font)
    fm = p.fontMetrics()
    lines = [line1] + ([line2] if line2 else [])
    tw = max(fm.horizontalAdvance(s) for s in lines) + 10 * unit
    th = fm.height() * len(lines) + 4 * unit
    top = y1 - th - 2 if y1 - th - 2 > 0 else y2 + 2
    bg = QColor(color)
    bg.setAlpha(225)
    p.setBrush(bg)
    p.drawRoundedRect(QRectF(x1, top, tw, th), 4 * unit, 4 * unit)
    p.setPen(QColor(15, 15, 15) if vs.risk in ("warning", "safe") else QColor(255, 255, 255))
    for i, s in enumerate(lines):
        p.drawText(QPointF(x1 + 5 * unit, top + 2 * unit + fm.ascent() + i * fm.height()), s)


def _draw_hud(p: QPainter, result: FrameResult, cfg: AppConfig, fps: float, unit: float) -> None:
    thr = result.thresholds
    lines = [f"Tốc độ xe: {cfg.speed_kmh:.0f} km/h"]
    if thr is not None:
        lines.append(f"Ngưỡng an toàn {thr.safe_m:.0f} m · Nguy hiểm {thr.danger_m:.0f} m")
    if result.lead is not None:
        lead = result.lead
        ttc = f" · TTC {lead.ttc_s:.1f}s" if lead.ttc_s is not None and lead.ttc_s < 15 else ""
        lines.append(f"Xe phía trước: {lead.distance_m:.1f} m{ttc}")
    else:
        lines.append("Xe phía trước: không có")
    if result.lane is not None:
        lines.append(f"Làn đang đi rộng {result.lane.width_m:.1f} m (theo vạch kẻ)")
    elif cfg.alert.auto_lane:
        lines.append(f"Chưa thấy vạch làn · hành lang ±{cfg.calibration.lane_half_width_m:.1f} m")
    lines.append(f"FPS {fps:.1f} · YOLO {result.inference_ms:.0f} ms")

    p.setFont(_font(17 * unit))
    fm = p.fontMetrics()
    w = max(fm.horizontalAdvance(s) for s in lines) + 24 * unit
    hgt = fm.height() * len(lines) + 16 * unit
    m = 12 * unit
    p.setPen(QPen(COLORS.get(result.level, COLORS["safe"]), 2 * unit))
    p.setBrush(QColor(10, 14, 20, 180))
    p.drawRoundedRect(QRectF(m, m, w, hgt), 8 * unit, 8 * unit)
    p.setPen(QColor(235, 240, 245))
    for i, s in enumerate(lines):
        p.drawText(QPointF(m + 12 * unit, m + 8 * unit + fm.ascent() + i * fm.height()), s)


def _draw_banner(p: QPainter, w: int, h: int, level: str, unit: float) -> None:
    if level not in ("warning", "danger"):
        return
    color = COLORS[level]
    flash_on = level != "danger" or int(time.monotonic() * 4) % 2 == 0

    if level == "danger" and flash_on:
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(color, 14 * unit))
        p.drawRect(QRectF(0, 0, w, h))

    text = LEVEL_TEXT[level]
    p.setFont(_font(26 * unit, bold=True))
    fm = p.fontMetrics()
    tw = fm.horizontalAdvance(text) + 48 * unit
    th = fm.height() + 16 * unit
    x, y = (w - tw) / 2, 18 * unit
    bg = QColor(color)
    bg.setAlpha(235 if flash_on else 150)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(bg)
    p.drawRoundedRect(QRectF(x, y, tw, th), 10 * unit, 10 * unit)
    p.setPen(QColor(255, 255, 255) if level == "danger" else QColor(20, 20, 20))
    p.drawText(QRectF(x, y, tw, th), Qt.AlignmentFlag.AlignCenter, text)


# ----------------------------------------------------------------------
# Bird's-Eye View
# ----------------------------------------------------------------------

def bev_range(safe_m: Optional[float], max_range_m: float) -> float:
    target = (safe_m or 40.0) * 1.3
    return float(min(max(math.ceil(target / 20.0) * 20.0, 60.0), max(60.0, max_range_m)))


def render_bev(frame: np.ndarray, result: FrameResult, mapper: GroundPlaneMapper,
               cfg: AppConfig, size=(300, 620)) -> QImage:
    bw, bh = size
    x_half, y_min = 10.0, -6.0
    thr = result.thresholds
    y_max = bev_range(thr.safe_m if thr else None, cfg.calibration.max_range_m)

    warped = mapper.warp_to_bev(frame, size, x_half, y_min, y_max)
    warped = (warped * 0.55).astype(np.uint8)  # làm tối để lớp phủ nổi bật
    img = bgr_to_qimage(warped)
    M = mapper.bev_matrix(size, x_half, y_min, y_max)

    def to_px(x, y):
        v = M @ np.array([x, y, 1.0])
        return QPointF(v[0], v[1])

    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setFont(_font(11))

    # Lưới khoảng cách
    for d in range(10, int(y_max) + 1, 10):
        p.setPen(QPen(QColor(255, 255, 255, 50), 1))
        p.drawLine(to_px(-x_half, d), to_px(x_half, d))
        p.setPen(QColor(200, 210, 220, 180))
        p.drawText(to_px(-x_half, d) + QPointF(4, -3), f"{d} m")

    # Hành lang làn xe chủ
    ys = np.linspace(0, y_max, 30)
    edges = lane_edges(cfg, result.lane, ys)
    p.setPen(QPen(QColor(255, 255, 255, 140), 1.5, Qt.PenStyle.DashLine))
    p.setBrush(Qt.BrushStyle.NoBrush)
    for xs in edges:
        p.drawPolyline(QPolygonF([to_px(x, y) for x, y in zip(xs, ys)]))

    # Vạch ngưỡng theo tốc độ
    if thr is not None:
        p.setFont(_font(12, bold=True))
        for dist, key in ((thr.safe_m, "warning"), (thr.danger_m, "danger")):
            if dist <= y_max:
                (el,), (er,) = lane_edges(cfg, result.lane, [dist])
                p.setPen(QPen(COLORS[key], 2))
                p.drawLine(to_px(el - 1.5, dist), to_px(er + 1.5, dist))
                p.setPen(COLORS[key])
                p.drawText(to_px(er + 1.8, dist) + QPointF(0, 4), f"{dist:.0f} m")
        p.setFont(_font(11))

    # Xe chủ
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(0, 190, 255))
    tl, br = to_px(-0.9, 0), to_px(0.9, -4.5)
    p.drawRoundedRect(QRectF(tl, br), 3, 3)

    # Các phương tiện
    for vs in result.vehicles:
        if vs.distance_m > y_max:
            continue
        w_m, l_m = VEHICLE_SIZE_M.get(vs.det.class_name, (1.8, 4.5))
        tl = to_px(vs.lateral_m - w_m / 2, vs.distance_m + l_m)
        br = to_px(vs.lateral_m + w_m / 2, vs.distance_m)
        color = COLORS.get(vs.risk, COLORS["info"])
        fill = QColor(color)
        fill.setAlpha(170)
        p.setPen(QPen(color, 2 if vs is result.lead else 1))
        p.setBrush(fill)
        p.drawRect(QRectF(tl, br).normalized())
        p.setPen(QColor(255, 255, 255))
        p.drawText(QRectF(tl, br).normalized().bottomRight() + QPointF(3, 0), f"{vs.distance_m:.0f}m")

    p.end()
    return img
