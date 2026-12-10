"""
Ước lượng khoảng cách, vị trí làn, tốc độ tiếp cận và TTC cho từng phương tiện.

Phương pháp chính: IPM - chiếu điểm tiếp xúc mặt đường sang hệ mét.
Phương pháp dự phòng: Pinhole - d = H_thực · f / h_pixel (khi điểm nằm ngoài
vùng IPM hợp lệ, ví dụ xe bị che khuất phần dưới hoặc quá xa).

Khoảng cách và tốc độ tiếp cận theo từng track ID lấy từ bộ lọc Kalman (kalman.py). Khung "coast"
(tracker mất dấu) không có phép đo: chỉ dự đoán.

Ghép IPM với kích thước khung. IPM: d = f·h/(v − v0), nên 1 px lệch ở mép dưới khung đổi d khoảng d²/(f·h):
~5 m ở 50 m (640×360). Mép dưới dao động, xe chủ nảy làm cả ảnh lệch so với chân trời -> trên videoplayback.mp4
xe ở 45-65 m nhảy 45 -> 66 -> 45 m trong 2 s, Kalman (tin sai số 4 %) báo "tiếp cận 60-70 km/h", TTC 2,3 s.
Sửa: (1) sai số IPM tính theo độ nhạy thật |∂d/∂hàng| tại điểm đo; (2) phép đo thứ hai theo kích thước khung
d ∝ 1/√(w·h) - không phụ thuộc chân trời nên camera nảy không ảnh hưởng (cách đo TTC kinh điển của camera đơn).
Hệ số đổi ra mét là trung vị 3 s của d_IPM·√(w·h) theo từng track (không cần biết cỡ xe thật, đổi nhãn
car/truck cũng không nhảy), nên về lâu dài khoảng cách vẫn theo IPM; kích thước chỉ quyết định dao động ngắn.
Hằng số SIGMA_ROW_PX / SIGMA_BOX_PX và kết quả đo: kalman.py.
"""

import math
from collections import deque
from dataclasses import dataclass
from typing import Deque, Dict, List, Optional, Tuple

import numpy as np

from adas.config import CalibrationConfig, REAL_HEIGHTS_M, REAL_WIDTHS_M
from adas.detection.detector import Detection
from adas.distance import kalman
from adas.distance.ipm import GroundPlaneMapper
from adas.distance.kalman import RATE_STD_REPORT, RangeKalman, measurement_sigma
from adas.distance.lane import LaneEstimate


@dataclass
class VehicleState:
    det: Detection
    distance_m: float
    lateral_m: float
    method: str                          # "IPM" | "Xa" (ngoài tầm đo IPM)
    in_ego_lane: bool
    closing_speed_mps: Optional[float]   # > 0: đang tiến lại gần
    ttc_s: Optional[float]
    risk: str = "safe"                   # safe | warning | danger | info (ngoài làn)


class _Track:
    def __init__(self, kf: RangeKalman, t: float):
        self.kf = kf
        self.last_seen = t
        self.ratios: Deque[Tuple[float, float]] = deque()   # (t, log(d_IPM · √(w·h))) - hệ số đổi cỡ khung -> mét


class DistanceEstimator:
    MIN_CLOSING_MPS = 0.5     # Dưới mức này coi như không tiếp cận (TTC = None)
    TRACK_TIMEOUT_S = 2.0
    REINIT_GAP_S = 0.5        # mất dấu lâu hơn: khởi tạo lại Kalman từ phép đo mới, không ngoại suy qua khoảng trống
    EDGE_PX = 3               # khung bao cách mép ảnh không quá chừng này = bị cắt
    EGO_MARGIN_M = 0.4        # = EgoLaneDetector.EGO_MARGIN_M: cho phép đè vạch khi chuyển làn
    CURVE_K = 1 / (2 * 300)   # = EgoLaneDetector.MAX_CURV: tim làn lệch tối đa K·Y² ở khoảng cách Y
    FUSE_SIZE = True          # ghép phép đo theo kích thước khung vào Kalman
    MIN_BOX_PX = 6.0          # khung nhỏ hơn: lượng tử 1 px quá thô để đo cỡ
    SIZE_WINDOW_S = 3.0       # cửa sổ trung vị hệ số đổi cỡ khung -> mét
    SIZE_MIN_SAMPLES = 10     # ít hơn: chưa đủ để tin hệ số

    def __init__(self, mapper: GroundPlaneMapper, calib: CalibrationConfig):
        self.mapper = mapper
        self.calib = calib
        h = mapper.frame_h
        self.focal_px = mapper.focal_px or h / (2 * math.tan(math.radians(calib.camera_vfov_deg) / 2))
        self.tracks: Dict[int, _Track] = {}

    def reset(self) -> None:
        self.tracks.clear()

    def estimate(self, detections: List[Detection], t: float,
                 lane: Optional[LaneEstimate] = None) -> List[VehicleState]:
        """lane: làn nhận diện từ vạch kẻ; None -> hành lang cố định ±lane_half_width_m."""
        if not detections:
            self._drop_stale(t)
            return []

        ground_px = np.array([d.ground_point for d in detections])
        ground_m = self.mapper.image_to_ground(ground_px)
        slopes = self._row_slopes(ground_px, ground_m[:, 1])
        lateral_fix = self._truncated_centres(detections)
        # Làn dò được không chứa trục xe chủ = đang bám nhầm làn bên: không dùng để xét "trong làn"
        if lane is not None and not lane.holds_ego(self.EGO_MARGIN_M):
            lane = None

        states = []
        for det, (gx, gy), slope, fix in zip(detections, ground_m, slopes, lateral_fix):
            if not np.isnan(gy):
                distance, lateral, method = float(gy), float(gx if fix is None else fix), "IPM"
            else:
                # Điểm chạm đất ở trên chân trời hoặc ngoài tầm đo -> xe ở rất xa.
                # Không để ước lượng dự phòng cho ra số nhỏ hơn tầm đo (sẽ đảo thứ tự
                # với các xe gần hơn đo bằng IPM).
                distance, lateral = self._pinhole(det)
                distance = max(distance, self.calib.max_range_m)
                method = "Xa"

            # Kích thước chỉ đo được khi khung trọn vẹn, từ YOLO (bám vết theo mẫu chỉ đổi cỡ theo bước 3 %)
            size_ok = (self.FUSE_SIZE and method == "IPM" and det.source == "yolo"
                       and min(det.width, det.height) >= self.MIN_BOX_PX and not self._touches_edge(det))
            distance, closing = self._update_track(det, distance, t, far=method == "Xa",
                                                   measured=det.source != "coast", slope=float(slope),
                                                   size_ok=size_ok)
            ttc = distance / closing if (closing is not None and closing > self.MIN_CLOSING_MPS) else None
            if lane is not None:
                # Làn dò được có thể rộng bất thường (4,6-7 m khi một vạch suy ra sai): xe cùng làn không thể lệch
                # khỏi trục xe chủ quá nửa làn + 0,5 m, cộng phần đường cong (bán kính >= 300 m) ở xa.
                cap = self.calib.lane_half_width_m + 0.5 + self.CURVE_K * distance * distance
                in_lane = lane.contains(lateral, distance) and abs(lateral) <= cap
            else:
                in_lane = abs(lateral) <= self.calib.lane_half_width_m

            states.append(VehicleState(
                det=det,
                distance_m=distance,
                lateral_m=lateral,
                method=method,
                in_ego_lane=in_lane,
                closing_speed_mps=closing,
                ttc_s=ttc,
            ))

        self._drop_stale(t)
        states.sort(key=lambda s: s.distance_m)
        return states

    # ------------------------------------------------------------------

    def _truncated_centres(self, detections: List[Detection]) -> List[Optional[float]]:
        """
        Khung bao bị mép trái/phải ảnh cắt (xe đi sát ngang): trung điểm cạnh dưới lệch vào trong, xe làn bên trông
        như ở trong làn. Lấy góc dưới phía trong (cạnh thật của xe) rồi lùi ra ngoài nửa bề rộng xe theo loại.
        Trả về độ lệch ngang tâm xe (m) hoặc None nếu khung không bị cắt.
        """
        w = self.mapper.frame_w
        out: List[Optional[float]] = []
        for det in detections:
            x1, _, x2, y2 = det.bbox
            left_cut, right_cut = x1 <= self.EDGE_PX, x2 >= w - 1 - self.EDGE_PX
            if left_cut == right_cut:          # không bị cắt, hoặc to tràn cả hai mép
                out.append(None)
                continue
            inner = x2 if left_cut else x1
            gx, gy = self.mapper.image_to_ground(np.array([[inner, y2]], dtype=np.float64))[0]
            if np.isnan(gy):
                out.append(None)
                continue
            half = REAL_WIDTHS_M.get(det.class_name, 1.8) / 2
            out.append(float(gx - half if left_cut else gx + half))
        return out

    def _pinhole(self, det: Detection):
        """Ước lượng theo kích thước thật của xe (trung bình nhân theo chiều cao và chiều rộng)."""
        f = self.focal_px
        d_h = REAL_HEIGHTS_M.get(det.class_name, 1.5) * f / max(det.height, 1.0)
        d_w = REAL_WIDTHS_M.get(det.class_name, 1.8) * f / max(det.width, 1.0)
        d = math.sqrt(d_h * d_w)
        cx = (det.bbox[0] + det.bbox[2]) / 2
        lateral = (cx - self.mapper.frame_w / 2) * d / f
        return float(d), float(lateral)

    def _row_slopes(self, ground_px: np.ndarray, dist: np.ndarray) -> np.ndarray:
        """|∂d/∂hàng ảnh| (m/px) tại từng điểm chạm đất: sai phân trung tâm ±0,5 px, một phía nếu phía xa ra NaN."""
        up = self.mapper.image_to_ground(ground_px - [0.0, 0.5])[:, 1]
        down = self.mapper.image_to_ground(ground_px + [0.0, 0.5])[:, 1]
        central = np.abs(up - down)
        one_side = 2 * np.abs(dist - down)
        out = np.where(np.isnan(central), one_side, central)
        return np.nan_to_num(out, nan=0.0)

    def _touches_edge(self, det: Detection) -> bool:
        x1, y1, x2, y2 = det.bbox
        e = self.EDGE_PX
        return (x1 <= e or y1 <= e or x2 >= self.mapper.frame_w - 1 - e
                or y2 >= self.mapper.frame_h - 1 - e)

    def _size_measurement(self, tr: _Track, det: Detection, d_ipm: float, t: float):
        """
        Lưu tỉ số d_IPM·√(w·h) của khung này rồi trả về (z, σ) phép đo theo cỡ khung, hoặc None khi chưa đủ mẫu.
        z = trung vị tỉ số / √(w·h); σ theo sai số SIGMA_BOX_PX của cả bề rộng lẫn chiều cao.
        """
        w, h = det.width, det.height
        tr.ratios.append((t, math.log(d_ipm) + 0.5 * math.log(w * h)))
        while tr.ratios and t - tr.ratios[0][0] > self.SIZE_WINDOW_S:
            tr.ratios.popleft()
        if len(tr.ratios) < self.SIZE_MIN_SAMPLES:
            return None
        logs = sorted(r for _, r in tr.ratios)
        n = len(logs)
        med = logs[n // 2] if n % 2 else 0.5 * (logs[n // 2 - 1] + logs[n // 2])
        z = math.exp(med) / math.sqrt(w * h)
        rel = kalman.SIGMA_BOX_PX * 0.5 * math.sqrt(1 / (w * w) + 1 / (h * h))
        return z, max(kalman.SIGMA_D_MIN, rel * z)

    def _update_track(self, det: Detection, d: float, t: float, far: bool = False,
                      measured: bool = True, slope: float = 0.0, size_ok: bool = False):
        """
        Kalman theo track: trả về (khoảng cách đã lọc, tốc độ tiếp cận m/s hoặc None khi chưa đủ tin).
        Mỗi khung: dự đoán -> phép đo IPM -> phép đo theo cỡ khung (size_ok).
        """
        if det.track_id is None:
            return d, None
        sigma = measurement_sigma(d, far, slope)
        tr = self.tracks.get(det.track_id)
        if tr is None:
            tr = self.tracks[det.track_id] = _Track(RangeKalman(d, t, sigma), t)
        elif measured and t - tr.last_seen > self.REINIT_GAP_S:
            # Gặp lại sau khi mất dấu: mô hình gia tốc không đổi ngoại suy 1-2 s có thể ra số âm cả trăm mét
            # (video đêm Seoul giây 197), rồi phép đo đúng bị cổng 5σ loại. Bắt đầu lại từ phép đo này.
            tr.kf = RangeKalman(d, t, sigma)
            tr.ratios.clear()
        else:
            tr.kf.predict(t)
            if measured:
                tr.kf.update(d, sigma)
                if tr.kf.reinit:               # đổi xe / đo lệch liên tục: hệ số cỡ khung cũ không còn đúng
                    tr.ratios.clear()
            if tr.kf.distance <= 0:            # chốt chặn: khoảng cách sau lọc không thể âm
                tr.kf = RangeKalman(d, t, sigma)
                tr.ratios.clear()
        if measured:
            tr.last_seen = t
            if size_ok:
                m = self._size_measurement(tr, det, d, t)
                if m is not None:
                    tr.kf.update_aux(*m)
        kf = tr.kf
        closing = kf.closing_speed if kf.rate_std < RATE_STD_REPORT else None
        return kf.distance, closing

    def _drop_stale(self, t: float) -> None:
        stale = [k for k, tr in self.tracks.items() if t - tr.last_seen > self.TRACK_TIMEOUT_S]
        for k in stale:
            del self.tracks[k]
