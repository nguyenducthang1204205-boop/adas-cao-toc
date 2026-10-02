"""Cửa sổ chính của hệ thống giám sát khoảng cách an toàn."""

import json
import os
from dataclasses import asdict
from typing import Optional

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QGroupBox, QInputDialog, QLabel, QMainWindow, QMessageBox, QProgressBar,
    QScrollArea, QSplitter, QTabWidget, QToolBar, QVBoxLayout, QWidget,
)

from adas.ai_assistant import AssistantResult, SafetyAssistant
from adas.config import AppConfig, CalibrationConfig, SafetyPolicy, _from_dict, update_inplace
from adas.database import Database
from adas.safety import compute_thresholds
from adas.sources import classify_source, read_first_frame
from .calibration_dialog import CalibrationDialog
from .history_dialog import HistoryDialog
from .settings_dialog import SettingsDialog
from .source_dialog import SourceDialog
from .widgets import ChatPanel, EventLog, ImageView, SpeedPanel, StatusCard, fit_to_screen
from .worker import ProcessingWorker


class _AssistantSignals(QObject):
    done = Signal(object)


class _AssistantTask(QRunnable):
    """Gọi trợ lý AI ở luồng riêng để giao diện không bị treo khi chờ mạng."""

    def __init__(self, assistant: SafetyAssistant, message: str, policy: SafetyPolicy,
                 speed: float, scene: str):
        super().__init__()
        self.signals = _AssistantSignals()
        self.args = (assistant, message, policy, speed, scene)

    def run(self):
        assistant, message, policy, speed, scene = self.args
        try:
            result = assistant.ask(message, policy, speed, scene)
        except Exception as e:
            result = e
        self.signals.done.emit(result)


class MainWindow(QMainWindow):
    def __init__(self, cfg: AppConfig, initial_source: Optional[str] = None):
        super().__init__()
        self.cfg = cfg
        self.source_spec: Optional[str] = initial_source
        self.source_id: Optional[int] = None
        self.worker: Optional[ProcessingWorker] = None
        self.last_stats: Optional[dict] = None
        self.api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        self.assistant = SafetyAssistant(cfg.assistant, self.api_key or None)
        self._assistant_tasks = []
        self._old_workers = []

        self.setWindowTitle("Hệ thống cảnh báo khoảng cách an toàn trên cao tốc - YOLOv11 + IPM")
        self._build_toolbar()
        self._build_body()
        self._build_statusbar()
        fit_to_screen(self, 1600, 900, ratio=0.96)
        self._update_actions()
        self._update_chat_source()
        if initial_source:
            self._set_source_label()

    # ------------------------------------------------------------------
    # Dựng giao diện
    # ------------------------------------------------------------------

    def _action(self, text, slot, shortcut=None, checkable=False, tip=""):
        act = QAction(text, self)
        act.triggered.connect(slot)
        act.setCheckable(checkable)
        if shortcut:
            act.setShortcut(QKeySequence(shortcut))
        act.setToolTip(tip or text)
        self.toolbar.addAction(act)
        return act

    def _build_toolbar(self):
        self.toolbar = QToolBar("Công cụ")
        self.toolbar.setMovable(False)
        self.toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.addToolBar(self.toolbar)
        self.act_video = self._action("📂 Mở video", self.open_video, "Ctrl+O", tip="Mở file video hành trình")
        self.act_image = self._action("🖼 Mở ảnh", self.open_image, tip="Kiểm tra trên một ảnh tĩnh")
        self.act_camera = self._action("📷 Camera", self.open_camera, tip="Camera USB hoặc luồng RTSP/HTTP")
        self.act_sources = self._action("🗂 Nguồn", self.open_sources,
                                        tip="Quản lý danh sách nguồn video/camera, kiểm tra kết nối, dò camera")
        self.toolbar.addSeparator()
        self.act_start = self._action("▶ Bắt đầu", self.start, "F5")
        self.act_pause = self._action("⏸ Tạm dừng", self.toggle_pause, "Space", checkable=True)
        self.act_stop = self._action("⏹ Dừng", self.stop, "Esc")
        self.toolbar.addSeparator()
        self.act_calib = self._action("📐 Căn chỉnh camera", self.calibrate,
                                      tip="Căn chỉnh camera để đo khoảng cách chính xác (IPM)")
        self.act_settings = self._action("⚙ Cài đặt", self.open_settings)
        self.act_history = self._action("🗄 CSDL", self.open_history,
                                        tip="Tra cứu nhật ký vi phạm và lịch sử cấu hình (data/adas.db)")
        self.toolbar.addSeparator()
        self.act_record = self._action("⏺ Ghi video", lambda: None, checkable=True,
                                       tip="Lưu video kết quả vào thư mục outputs/ (bật trước khi Bắt đầu)")
        self.act_sound = self._action("🔊 Âm thanh", self.toggle_sound, checkable=True)
        self.act_sound.setChecked(self.cfg.alert.sound_enabled)

    def _build_body(self):
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Cột 1: video
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(6, 6, 6, 6)
        self.video = ImageView("Chọn nguồn video (📂 Mở video / 📷 Camera) rồi nhấn ▶ Bắt đầu")
        ll.addWidget(self.video, 1)
        self.progress = QProgressBar()
        self.progress.setMaximumHeight(10)
        self.progress.setTextVisible(False)
        self.progress.hide()
        ll.addWidget(self.progress)
        splitter.addWidget(left)

        # Cột 2: Bird's-Eye View
        bev_box = QGroupBox("Nhìn từ trên xuống")
        bl = QVBoxLayout(bev_box)
        self.bev = ImageView("Góc nhìn từ trên xuống")
        self.bev.setMinimumSize(160, 260)
        bl.addWidget(self.bev, 1)
        legend = QLabel("<span style='color:#00beff'>■</span> Xe chủ &nbsp; "
                        "<span style='color:#ffb020'>━</span> Ngưỡng an toàn &nbsp; "
                        "<span style='color:#eb3b3b'>━</span> Ngưỡng nguy hiểm")
        legend.setObjectName("muted")
        legend.setWordWrap(True)
        bl.addWidget(legend)
        splitter.addWidget(bev_box)

        # Cột 3: trạng thái, tốc độ, trợ lý AI, nhật ký
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(6, 6, 6, 6)
        self.status_card = StatusCard()
        rl.addWidget(self.status_card)
        self.speed_panel = SpeedPanel(self.cfg.speed_kmh)
        self.cfg.speed_kmh = self.speed_panel.speed()
        self.speed_panel.set_policy(self.cfg.policy)
        self.speed_panel.speed_changed.connect(self._on_speed)
        rl.addWidget(self.speed_panel)
        tabs = QTabWidget()
        self.chat = ChatPanel()
        self.chat.send_requested.connect(self.ask_assistant)
        self.chat.reset_requested.connect(self.reset_policy)
        self.events = EventLog()
        self.events.history_requested.connect(self.open_history)
        tabs.addTab(self.chat, "🤖 Trợ lý AI")
        tabs.addTab(self.events, "📋 Nhật ký vi phạm")
        tabs.setMinimumHeight(300)
        self.tabs = tabs
        rl.addWidget(tabs, 1)
        # Cột phải cuộn được khi màn hình thấp, để cửa sổ không cao quá màn hình
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        right_scroll.setWidget(right)
        right_scroll.setMinimumWidth(380)
        splitter.addWidget(right_scroll)

        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 2)
        splitter.setSizes([950, 250, 440])
        self.setCentralWidget(splitter)

    def _build_statusbar(self):
        self.source_label = QLabel("Nguồn: chưa chọn")
        self.source_label.setObjectName("muted")
        self.statusBar().addPermanentWidget(self.source_label)
        self.statusBar().showMessage("Sẵn sàng")

    # ------------------------------------------------------------------
    # Chọn nguồn
    # ------------------------------------------------------------------

    def open_video(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn video hành trình", "", "Video (*.mp4 *.avi *.mov *.mkv *.wmv);;Tất cả (*.*)")
        if path:
            self._select_source(path)

    def open_image(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn ảnh", "", "Ảnh (*.jpg *.jpeg *.png *.bmp *.webp)")
        if path:
            self._select_source(path)

    def open_camera(self):
        text, ok = QInputDialog.getText(
            self, "Camera trực tiếp",
            "Nhập chỉ số camera (0, 1, …) hoặc URL luồng (rtsp://…, http://…):", text="0")
        if ok and text.strip():
            self._select_source(text.strip())

    def open_sources(self):
        dlg = SourceDialog(self, current_uri=self.source_spec)
        if dlg.exec() and dlg.selected_uri:
            self._select_source(dlg.selected_uri)

    def _select_source(self, spec: str):
        self.stop()
        self.source_spec = spec
        self._set_source_label()
        self.start()

    def _set_source_label(self):
        self.source_label.setText(f"Nguồn: {os.path.basename(self.source_spec) or self.source_spec}")

    def _activate_source(self, spec: str) -> int:
        """Đăng ký nguồn vào CSDL và nạp hiệu chỉnh IPM riêng của nguồn (nếu có)."""
        db = Database()
        source_id = db.register_source(spec, classify_source(spec), os.path.basename(spec) or spec)
        cal = db.latest_calibration(source_id)
        if cal is not None:
            calib = _from_dict(CalibrationConfig, json.loads(cal["params_json"]))
            if asdict(calib) != asdict(self.cfg.calibration):
                name = db.get_source(spec)["name"]
                update_inplace(self.cfg.calibration, calib)
                self.cfg.save(f"Nạp hiệu chỉnh IPM của nguồn: {name}")
                self.statusBar().showMessage(f"Đã nạp ma trận camera #{cal['id']} của nguồn '{name}'")
        return source_id

    # ------------------------------------------------------------------
    # Điều khiển xử lý
    # ------------------------------------------------------------------

    def start(self):
        if self.worker is not None:
            return
        if not self.source_spec:
            self.open_video()
            return
        self.source_id = self._activate_source(self.source_spec)
        w = ProcessingWorker(self.cfg, self.source_spec, record=self.act_record.isChecked(),
                             source_id=self.source_id)
        w.frame_ready.connect(self._on_frame)
        w.session_started.connect(self.events.start_session)
        w.violation.connect(self.events.on_violation)
        w.status.connect(self.statusBar().showMessage)
        w.failed.connect(self._on_failed)
        w.progress.connect(self._on_progress)
        w.finished.connect(lambda w=w: self._on_finished(w))
        self.worker = w
        self.act_pause.setChecked(False)
        w.start()
        self._update_actions()

    def toggle_pause(self):
        if self.worker:
            self.worker.set_paused(self.act_pause.isChecked())
            self.statusBar().showMessage("Tạm dừng" if self.act_pause.isChecked() else "Tiếp tục giám sát")

    def stop(self):
        if self.worker is None:
            return
        w = self.worker
        w.stop()
        w.set_paused(False)
        if not w.wait(5000):
            # Luồng còn bận (vd: đang tải mô hình) - giữ tham chiếu để không bị hủy khi đang chạy
            self._old_workers.append(w)
        self._on_finished(w)

    def _on_finished(self, w: ProcessingWorker):
        if self.worker is not w:  # tín hiệu muộn của luồng cũ đã được xử lý
            return
        self.worker = None
        self.act_pause.setChecked(False)
        self.progress.hide()
        self._update_actions()

    def _on_failed(self, msg: str):
        QMessageBox.critical(self, "Lỗi xử lý", msg)
        self.status_card.reset()

    def _update_actions(self):
        running = self.worker is not None
        self.act_start.setEnabled(not running)
        self.act_pause.setEnabled(running)
        self.act_stop.setEnabled(running)
        self.act_record.setEnabled(not running)

    # ------------------------------------------------------------------
    # Nhận kết quả từ luồng xử lý
    # ------------------------------------------------------------------

    def _on_frame(self, overlay, bev, stats: dict):
        self.video.set_image(overlay)
        self.bev.set_image(bev)
        self.status_card.update_stats(stats)
        self.last_stats = stats

    def _on_progress(self, idx: int, total: int):
        self.progress.show()
        self.progress.setMaximum(max(total, 1))
        self.progress.setValue(idx)

    # ------------------------------------------------------------------
    # Tốc độ & chính sách an toàn
    # ------------------------------------------------------------------

    def _on_speed(self, v: float):
        self.cfg.speed_kmh = v

    def toggle_sound(self):
        self.cfg.alert.sound_enabled = self.act_sound.isChecked()

    def reset_policy(self):
        update_inplace(self.cfg.policy, SafetyPolicy())
        self.speed_panel.set_policy(self.cfg.policy)
        self.assistant.clear_history()
        self.chat.add_message("system", "Đã khôi phục tham số an toàn mặc định (đường khô ráo, tầm nhìn tốt).")
        self.cfg.save("Khôi phục ngưỡng an toàn mặc định")

    # ------------------------------------------------------------------
    # Trợ lý AI
    # ------------------------------------------------------------------

    def _update_chat_source(self):
        a = self.cfg.assistant
        if a.use_cloud:
            key = "API key đã cấu hình" if self.api_key else "dùng thông tin xác thực mặc định"
            self.chat.set_source(f"Chế độ: Claude ({a.model}) · {key} · tự chuyển offline khi lỗi")
        else:
            self.chat.set_source("Chế độ: trợ lý offline · miễn phí, không cần Internet")

    def _scene_text(self) -> str:
        s = self.last_stats
        if not s or self.worker is None:
            return "[Cảnh quan] Chưa chạy giám sát."
        if s["lead_distance"] is None:
            return f"[Cảnh quan] {s['n_vehicles']} xe trong khung hình, không có xe cùng làn phía trước."
        ttc = f", TTC {s['lead_ttc']:.1f} s" if s["lead_ttc"] is not None else ""
        return (f"[Cảnh quan] Xe cùng làn gần nhất: {s['lead_class']} cách {s['lead_distance']:.1f} m{ttc}; "
                f"mức cảnh báo hiện tại: {s['level']}; tổng {s['n_vehicles']} xe.")

    def ask_assistant(self, text: str):
        self.chat.set_busy(True)
        task = _AssistantTask(self.assistant, text, self.cfg.policy, self.cfg.speed_kmh, self._scene_text())
        task.signals.done.connect(self._on_assistant)
        self._assistant_tasks.append(task)  # giữ tham chiếu tới khi xong
        QThreadPool.globalInstance().start(task)

    def _on_assistant(self, result):
        self.chat.set_busy(False)
        self._assistant_tasks = [t for t in self._assistant_tasks if t.signals is not self.sender()]
        if isinstance(result, Exception):
            self.chat.add_message("system", f"Lỗi trợ lý: {result}")
            return
        r: AssistantResult = result
        meta = f"Claude · {self.cfg.assistant.model}" if r.source == "Claude" else "Tư vấn offline"
        self.chat.add_message("assistant", r.reply, meta)
        if r.note:
            self.chat.add_message("system", r.note)

        update_inplace(self.cfg.policy, r.policy)
        self.speed_panel.set_policy(self.cfg.policy)
        if r.speed_kmh is not None:
            self.cfg.speed_kmh = self.speed_panel.set_speed(r.speed_kmh)
        thr = compute_thresholds(self.cfg.speed_kmh, self.cfg.policy)
        basis = (f"quy định {thr.legal_m:.0f} m" if thr.legal_m is not None
                 else f"ước tính {self.cfg.policy.time_gap_s:.0f} giây")
        self.chat.add_message(
            "system",
            f"✔ Đã áp dụng: {self.cfg.policy.condition} · {basis} × {self.cfg.policy.weather_factor:.2f} "
            f"→ ở {self.cfg.speed_kmh:.0f} km/h: cảnh báo < {thr.safe_m:.0f} m, nguy hiểm < {thr.danger_m:.0f} m.")
        self.cfg.save(f"Trợ lý AI ({r.source}): {self.cfg.policy.condition}")

    # ------------------------------------------------------------------
    # Hiệu chỉnh & cài đặt
    # ------------------------------------------------------------------

    def calibrate(self):
        frame = self.worker.last_frame if self.worker is not None else None
        video_path = self.source_spec
        if frame is None and self.source_spec:
            frame = read_first_frame(self.source_spec)
        if frame is None:
            path, _ = QFileDialog.getOpenFileName(
                self, "Chọn ảnh/video để căn chỉnh camera", "",
                "Ảnh/Video (*.jpg *.jpeg *.png *.bmp *.mp4 *.avi *.mov *.mkv)")
            if not path:
                return
            frame = read_first_frame(path)
            video_path = path
            if frame is None:
                QMessageBox.warning(self, "Căn chỉnh camera", "Không đọc được khung hình.")
                return
        was_paused = self.act_pause.isChecked()
        if self.worker and not was_paused:
            self.worker.set_paused(True)
        dlg = CalibrationDialog(frame.copy(), self.cfg.calibration, self,
                                video_path=video_path, speed_kmh=self.cfg.speed_kmh)
        if dlg.exec():
            update_inplace(self.cfg.calibration, dlg.result_calib)
            self.cfg.save("Căn chỉnh camera (IPM)")
            msg = "Đã áp dụng căn chỉnh camera mới."
            if video_path:
                # Lưu riêng cho nguồn để lần sau mở lại nguồn này không phải hiệu chỉnh lại
                db = Database()
                sid = db.register_source(video_path, classify_source(video_path),
                                         os.path.basename(video_path) or video_path)
                cid = db.save_calibration(sid, asdict(self.cfg.calibration), (frame.shape[1], frame.shape[0]),
                                          dlg.method, dlg.note)
                msg += (f" Đã lưu ma trận camera #{cid} cho nguồn "
                        f"'{os.path.basename(video_path) or video_path}'.")
            if self.worker:
                self.worker.calibration_changed()
            self.statusBar().showMessage(msg)
        if self.worker and not was_paused:
            self.worker.set_paused(False)

    def open_settings(self):
        dlg = SettingsDialog(self.cfg, self.api_key, self)
        if not dlg.exec():
            return
        update_inplace(self.cfg, dlg.cfg)
        self.cfg.save("Cài đặt hệ thống")
        self.api_key = dlg.api_key_value
        self.assistant.set_api_key(self.api_key or None)
        self._refresh_after_config_change()
        self.statusBar().showMessage("Đã lưu cài đặt.")

    def _refresh_after_config_change(self):
        self.act_sound.setChecked(self.cfg.alert.sound_enabled)
        self.cfg.speed_kmh = self.speed_panel.set_speed(self.cfg.speed_kmh)
        self.speed_panel.set_policy(self.cfg.policy)
        self._update_chat_source()
        if self.worker:
            self.worker.classes_changed()
            self.worker.calibration_changed()

    # ------------------------------------------------------------------
    # Cơ sở dữ liệu
    # ------------------------------------------------------------------

    def open_history(self):
        dlg = HistoryDialog(self)
        dlg.restore_config.connect(self._restore_config)
        dlg.exec()

    def _restore_config(self, data: dict):
        update_inplace(self.cfg, _from_dict(AppConfig, data))
        self.cfg.save("Khôi phục từ lịch sử cấu hình")
        self._refresh_after_config_change()
        self.statusBar().showMessage("Đã khôi phục cấu hình từ CSDL.")

    def closeEvent(self, e):
        self.stop()
        self.cfg.save("Đóng ứng dụng")
        super().closeEvent(e)
