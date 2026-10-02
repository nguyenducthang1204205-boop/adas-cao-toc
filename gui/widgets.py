"""Các widget dùng trong màn hình giám sát."""

import csv
import html
from typing import Optional

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter
from PySide6.QtWidgets import (
    QFileDialog, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QPushButton, QSlider, QTableWidget, QTableWidgetItem, QTextBrowser,
    QVBoxLayout, QWidget,
)

from adas.config import SafetyPolicy
from adas.pipeline import STAGE_LABELS, STAGES
from adas.safety import LEGAL_GAP_TABLE, compute_thresholds
from .styles import LEVEL_STYLE

SPEED_STEPS = [(int(v), gap) for v, gap in LEGAL_GAP_TABLE]   # các nấc tốc độ của SpeedPanel


def fit_to_screen(win: QWidget, width: int, height: int, ratio: float = 0.92) -> None:
    """
    Đặt kích thước cửa sổ không vượt quá vùng làm việc của màn hình (đã trừ taskbar,
    tính theo tỷ lệ scale của Windows) rồi căn giữa - để thanh tiêu đề và nút luôn nhìn thấy.
    """
    TITLE_BAR = 40  # resize() tính phần ruột cửa sổ; chừa chỗ cho thanh tiêu đề + viền Windows
    screen = win.screen() or QGuiApplication.primaryScreen()
    avail = screen.availableGeometry()
    w = min(width, int(avail.width() * ratio))
    h = min(height, int(avail.height() * ratio) - TITLE_BAR)
    win.resize(w, h)
    win.move(avail.x() + (avail.width() - w) // 2,
             avail.y() + max(0, (avail.height() - h - TITLE_BAR) // 2))


class ImageView(QWidget):
    """Hiển thị QImage giữ nguyên tỷ lệ, căn giữa."""

    def __init__(self, placeholder: str = "", parent=None):
        super().__init__(parent)
        self._img: Optional[QImage] = None
        self._placeholder = placeholder
        self.setMinimumSize(320, 180)

    def set_image(self, img: Optional[QImage]):
        self._img = img
        self.update()

    def image_rect(self) -> QRectF:
        if self._img is None or self._img.isNull():
            return QRectF()
        iw, ih = self._img.width(), self._img.height()
        scale = min(self.width() / iw, self.height() / ih)
        w, h = iw * scale, ih * scale
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(8, 11, 15))
        if self._img is None or self._img.isNull():
            p.setPen(QColor(110, 125, 140))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._placeholder)
            return
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawImage(self.image_rect(), self._img)
        self.paint_extra(p)

    def paint_extra(self, p: QPainter):
        pass


class StatusCard(QGroupBox):
    """Trạng thái cảnh báo + thông số xe phía trước."""

    def __init__(self, parent=None):
        super().__init__("Trạng thái an toàn", parent)
        lay = QVBoxLayout(self)
        self.banner = QLabel()
        self.banner.setObjectName("levelBanner")
        self.banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.banner)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        self.distance = QLabel("--")
        self.distance.setObjectName("bigValue")
        self.lead_info = QLabel("Không có xe phía trước")
        self.lead_info.setObjectName("muted")
        self.ttc = QLabel("TTC: --")
        self.closing = QLabel("Tốc độ tiếp cận: --")
        self.perf = QLabel("FPS: -- · Luồng xử lý: --")
        self.perf.setObjectName("muted")
        self.perf.setWordWrap(True)
        grid.addWidget(QLabel("Khoảng cách xe phía trước"), 0, 0, 1, 2)
        grid.addWidget(self.distance, 1, 0, 1, 2)
        grid.addWidget(self.lead_info, 2, 0, 1, 2)
        grid.addWidget(self.ttc, 3, 0)
        grid.addWidget(self.closing, 3, 1)
        grid.addWidget(self.perf, 4, 0, 1, 2)
        lay.addLayout(grid)
        self.set_level("idle")

    def set_level(self, level: str):
        bg, fg, text = LEVEL_STYLE.get(level, LEVEL_STYLE["idle"])
        self.banner.setText(text)
        self.banner.setStyleSheet(f"background:{bg}; color:{fg};")
        self.distance.setStyleSheet(f"color:{bg if level != 'idle' else '#dde5ee'};")

    def update_stats(self, s: dict):
        self.set_level(s["level"])
        if s["lead_distance"] is not None:
            self.distance.setText(f"{s['lead_distance']:.1f} m")
            tid = f" #{s['lead_id']}" if s["lead_id"] is not None else ""
            self.lead_info.setText(f"{s['lead_class']}{tid} · đo bằng {s['lead_method']}")
            ttc = s["lead_ttc"]
            self.ttc.setText(f"TTC: {ttc:.1f} s" if ttc is not None and ttc < 60 else "TTC: --")
            cl = s["lead_closing"]
            self.closing.setText(f"Tiếp cận: {cl * 3.6:+.0f} km/h" if cl is not None else "Tiếp cận: --")
        else:
            self.distance.setText("--")
            self.lead_info.setText(f"Không có xe cùng làn · {s['n_vehicles']} xe trong khung hình")
            self.ttc.setText("TTC: --")
            self.closing.setText("Tiếp cận: --")
        # Luồng xử lý theo kiến trúc: Video Stream -> YOLOv11 -> IPM -> Alert Engine -> GUI
        tm = s.get("timings_ms", {})
        chain = " → ".join(f"{STAGE_LABELS[k]} {tm.get(k, 0):.1f}" for k in STAGES)
        self.perf.setText(f"FPS {s['fps']:.1f} · Luồng xử lý (ms): {chain}")
        self.perf.setToolTip("Thời gian mỗi tầng của một khung hình")

    def reset(self):
        self.set_level("idle")
        self.distance.setText("--")
        self.lead_info.setText("Không có xe phía trước")


class _SpeedTicks(QWidget):
    """Nhãn dưới mỗi nấc của thanh tốc độ: tốc độ + khoảng cách tối thiểu theo quy định."""
    HANDLE_W = 16          # trùng với QSlider::handle trong styles.py

    def __init__(self, parent=None):
        super().__init__(parent)
        self.active = 0
        self.setMinimumHeight(34)

    def paintEvent(self, _):
        p = QPainter(self)
        n = len(SPEED_STEPS)
        span = self.width() - self.HANDLE_W
        fm = p.fontMetrics()
        line_h = fm.height()
        for i, (v, gap) in enumerate(SPEED_STEPS):
            x = self.HANDLE_W / 2 + span * i / (n - 1)
            if i == 0:
                align, left = Qt.AlignmentFlag.AlignLeft, 0.0
            elif i == n - 1:
                align, left = Qt.AlignmentFlag.AlignRight, float(self.width() - 80)
            else:
                align, left = Qt.AlignmentFlag.AlignHCenter, x - 40
            speed_txt = f"{v} km/h" if i == 0 else f"≤{v} km/h"
            p.setPen(QColor("#ffffff" if i == self.active else "#8a9bb0"))
            p.drawText(QRectF(left, 0, 80, line_h), align, speed_txt)
            p.setPen(QColor("#ffb020" if i == self.active else "#5d6d80"))
            p.drawText(QRectF(left, line_h, 80, line_h), align, f"{gap:.0f} m")
        p.end()


class SpeedPanel(QGroupBox):
    """Tốc độ xe chủ + ngưỡng an toàn tương ứng. Thanh trượt chỉ dừng ở các nấc của bảng quy định."""
    speed_changed = Signal(float)

    def __init__(self, speed: float, parent=None):
        super().__init__("Tốc độ xe && ngưỡng an toàn", parent)
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(2)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, len(SPEED_STEPS) - 1)
        self.slider.setSingleStep(1)
        self.slider.setPageStep(1)
        self.slider.setTickPosition(QSlider.TickPosition.NoTicks)
        self.ticks = _SpeedTicks()
        col.addWidget(self.slider)
        col.addWidget(self.ticks)
        self.value_label = QLabel()
        self.value_label.setMinimumWidth(90)
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.value_label.setStyleSheet("font-size: 16px; font-weight: bold;")
        row.addLayout(col, 1)
        row.addWidget(self.value_label)
        lay.addLayout(row)
        self.thr_label = QLabel()
        self.thr_label.setWordWrap(True)
        self.cond_label = QLabel()
        self.cond_label.setObjectName("muted")
        self.cond_label.setWordWrap(True)
        lay.addWidget(self.thr_label)
        lay.addWidget(self.cond_label)

        self.slider.valueChanged.connect(self._on_index)
        self._policy = SafetyPolicy()
        self.set_speed(speed)

    @staticmethod
    def snap(v: float) -> int:
        """Chỉ số nấc chứa tốc độ v: (60, 80] → nấc 80 ... Dưới 60 về nấc 60, trên 120 về nấc 120."""
        for i, (vmax, _) in enumerate(SPEED_STEPS):
            if v <= vmax:
                return i
        return len(SPEED_STEPS) - 1

    def speed(self) -> float:
        return float(SPEED_STEPS[self.slider.value()][0])

    def _on_index(self, _i: int):
        self.refresh()
        self.speed_changed.emit(self.speed())

    def set_speed(self, v: float) -> float:
        """Đưa thanh trượt về nấc chứa v (không phát tín hiệu). Trả về tốc độ của nấc đó."""
        self.slider.blockSignals(True)
        self.slider.setValue(self.snap(v))
        self.slider.blockSignals(False)
        self.refresh()
        return self.speed()

    def set_policy(self, policy: SafetyPolicy):
        self._policy = policy
        self.refresh()

    def refresh(self):
        p = self._policy
        self.value_label.setText(f"{self.speed():.0f} km/h")
        self.ticks.active = self.slider.value()
        self.ticks.update()
        thr = compute_thresholds(self.speed(), p)
        if thr.legal_m is not None:
            basis = f"Quy định (đường khô): tối thiểu {thr.legal_m:.0f} m"
        else:
            basis = (f"Dưới 60 km/h: tài xế tự chủ động - ước tính quy tắc "
                     f"{p.time_gap_s:.0f} giây = {thr.gap_m:.0f} m")
        factor = f" · điều kiện ×{p.weather_factor:.2f}" if p.weather_factor > 1.0 else ""
        warn = []
        if thr.over_speed_limit:
            warn.append("Vượt tốc độ tối đa 120 km/h trên cao tốc!")
        if thr.recommended_speed_kmh is not None:
            too_fast = thr.speed_kmh > thr.recommended_speed_kmh
            warn.append(f"Tầm nhìn {p.visibility_m:.0f} m → nên ≤ {thr.recommended_speed_kmh:.0f} km/h"
                        + (" (đang quá nhanh)" if too_fast else ""))
        warn_html = "".join(f"<br><span style='color:#eb3b3b'>⚠ {w}</span>" for w in warn)
        self.thr_label.setText(
            f"<span style='color:#ffb020'>● Cảnh báo &lt; <b>{thr.safe_m:.0f} m</b></span>"
            f"&nbsp;&nbsp;<span style='color:#eb3b3b'>● Nguy hiểm &lt; <b>{thr.danger_m:.0f} m</b></span><br>"
            f"<span style='color:#8a9bb0'>{basis}{factor}</span>{warn_html}")
        self.cond_label.setText(f"Điều kiện: {p.condition}")


class ChatPanel(QWidget):
    """Khung hội thoại với Trợ lý AI."""
    send_requested = Signal(str)
    reset_requested = Signal()

    QUICK = [
        ("☀ Khô ráo", "Đường khô ráo, trời nắng, tầm nhìn tốt"),
        ("🌦 Mưa nhỏ", "Trời mưa nhỏ, mặt đường ướt"),
        ("🌧 Mưa to", "Trời đang mưa to, mặt đường đọng nước"),
        ("🌫 Sương mù", "Có sương mù dày, tầm nhìn khoảng 100 m"),
        ("🛢 Trơn trượt", "Mặt đường trơn trượt do dầu loang"),
        ("🌙 Ban đêm", "Đang lái xe ban đêm trên cao tốc"),
        ("🚚 Chở nặng", "Tôi lái xe tải đang chở nặng"),
        ("😴 Mệt mỏi", "Tôi đã lái lâu và cảm thấy buồn ngủ"),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        self.source_label = QLabel()
        self.source_label.setObjectName("muted")
        lay.addWidget(self.source_label)

        self.view = QTextBrowser()
        self.view.setOpenExternalLinks(False)
        lay.addWidget(self.view, 1)

        chips = QGridLayout()
        for i, (label, text) in enumerate(self.QUICK):
            b = QPushButton(label)
            b.setObjectName("chip")
            b.clicked.connect(lambda _=False, t=text: self._send(t))
            chips.addWidget(b, i // 4, i % 4)
        lay.addLayout(chips)

        row = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setPlaceholderText("Mô tả tình huống, vd: đang mưa, tôi chạy 90 km/h…")
        self.input.returnPressed.connect(lambda: self._send(self.input.text()))
        self.send_btn = QPushButton("Gửi")
        self.send_btn.setObjectName("primary")
        self.send_btn.clicked.connect(lambda: self._send(self.input.text()))
        reset = QPushButton("Mặc định")
        reset.setToolTip("Khôi phục tham số an toàn mặc định")
        reset.clicked.connect(self.reset_requested.emit)
        row.addWidget(self.input, 1)
        row.addWidget(self.send_btn)
        row.addWidget(reset)
        lay.addLayout(row)

        self.add_message("assistant",
                         "Xin chào! Tôi là Trợ lý An toàn. Hãy cho tôi biết tốc độ, thời tiết, mặt đường "
                         "hoặc tình trạng của bạn - tôi sẽ điều chỉnh ngưỡng cảnh báo khoảng cách cho phù hợp.")

    def _send(self, text: str):
        text = text.strip()
        if not text or not self.send_btn.isEnabled():
            return
        self.input.clear()
        self.add_message("user", text)
        self.send_requested.emit(text)

    def set_busy(self, busy: bool):
        self.send_btn.setEnabled(not busy)
        self.send_btn.setText("…" if busy else "Gửi")

    def set_source(self, text: str):
        self.source_label.setText(text)

    def add_message(self, role: str, text: str, meta: str = ""):
        text = html.escape(text).replace("\n", "<br>")
        if role == "user":
            block = (f"<div style='margin:6px 0 6px 40px; padding:8px; background:#1d4f7a; "
                     f"border-radius:8px'>{text}</div>")
        elif role == "system":
            block = f"<div style='margin:4px 0; color:#8a9bb0; font-size:9pt'>{text}</div>"
        else:
            meta_html = f"<span style='color:#7fb3e6; font-size:8pt'>{html.escape(meta)}</span><br>" if meta else ""
            block = (f"<div style='margin:6px 40px 6px 0; padding:8px; background:#1b2530; "
                     f"border-radius:8px'>{meta_html}{text}</div>")
        self.view.append(block)
        self.view.verticalScrollBar().setValue(self.view.verticalScrollBar().maximum())


LEVEL_TEXT_VI = {"warning": "CẢNH BÁO", "danger": "NGUY HIỂM"}
LEVEL_COLOR = {"warning": "#ffb020", "danger": "#eb3b3b"}


class EventLog(QWidget):
    """Nhật ký vi phạm của phiên hiện tại (mỗi dòng = 1 đợt vi phạm đã ghi vào CSDL)."""
    HEADERS = ["Mã", "Thời gian", "Mức", "Xe", "K/c nhỏ nhất", "TTC nhỏ nhất", "Thời lượng", "Ngưỡng", "Tốc độ"]
    history_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        self.session_label = QLabel("Chưa có phiên giám sát")
        self.session_label.setObjectName("muted")
        lay.addWidget(self.session_label)
        self.table = QTableWidget(0, len(self.HEADERS))
        self.table.setHorizontalHeaderLabels(self.HEADERS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.count = QLabel("0 vi phạm")
        self.count.setObjectName("muted")
        history = QPushButton("🗄 Lịch sử CSDL")
        history.setObjectName("primary")
        history.clicked.connect(self.history_requested.emit)
        export = QPushButton("Xuất CSV")
        export.clicked.connect(self.export_csv)
        row.addWidget(self.count, 1)
        row.addWidget(history)
        row.addWidget(export)
        lay.addLayout(row)
        self._rows = {}  # mã vi phạm -> QTableWidgetItem ở cột "Mã" (để tìm dòng)

    def start_session(self, session_id: int):
        self.table.setRowCount(0)
        self._rows.clear()
        self.session_label.setText(f"Phiên giám sát #{session_id} · đang ghi vào data/adas.db")
        self._update_count()

    def on_violation(self, e: dict):
        vid = e["id"]
        if e["action"] == "open":
            tid = f" #{e['track_id']}" if e.get("track_id") is not None else ""
            self.table.insertRow(0)
            values = [str(vid), e["time"], "", f"{e['class']}{tid}", "", "", "đang diễn ra",
                      f"{e['safe_m']:.0f} m", f"{e['speed_kmh']:.0f} km/h"]
            for c, v in enumerate(values):
                self.table.setItem(0, c, QTableWidgetItem(v))
            self._rows[vid] = self.table.item(0, 0)
        item = self._rows.get(vid)
        if item is None:
            return
        r = item.row()
        level = QTableWidgetItem(LEVEL_TEXT_VI.get(e["level"], e["level"]))
        level.setForeground(QColor(LEVEL_COLOR.get(e["level"], "#dde5ee")))
        self.table.setItem(r, 2, level)
        self.table.item(r, 4).setText(f"{e['min_distance']:.1f} m")
        ttc = e.get("min_ttc")
        self.table.item(r, 5).setText(f"{ttc:.1f} s" if ttc is not None and ttc < 60 else "--")
        if e["action"] == "close":
            self.table.item(r, 6).setText(f"{e['duration']:.1f} s")
        self._update_count()

    def _update_count(self):
        self.count.setText(f"{self.table.rowCount()} vi phạm")

    def export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Xuất nhật ký", "nhat_ky_canh_bao.csv", "CSV (*.csv)")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(self.HEADERS)
            for r in range(self.table.rowCount() - 1, -1, -1):
                w.writerow([self.table.item(r, c).text() for c in range(self.table.columnCount())])
