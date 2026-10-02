"""
Pipeline xử lý 1 khung hình theo kiến trúc:

    Video Stream ─► [1] YOLOv11 Detection ─► [2] IPM Distance Calculation ─► [3] Alert Engine ─► GUI
    (sources.py)      (detector.py)            (ipm.py + distance.py)          (safety.py + alert.py)   (renderer.py, gui/)

Tầng Video Stream (đọc khung) và GUI (vẽ + hiển thị) do luồng xử lý gui/worker.py điều phối;
lớp này thực hiện 3 tầng ở giữa và đo thời gian từng tầng (FrameResult.timings_ms).
"""

import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from .alert import AlertManager
from .config import AppConfig
from .detector import VehicleDetector
from .distance import DistanceEstimator, VehicleState
from .ipm import GroundPlaneMapper
from .lane import EgoLaneDetector, LaneEstimate
from .safety import RISK_ORDER, Thresholds, classify_risk, compute_thresholds

STAGES = ("stream", "detection", "ipm", "alert", "gui")
STAGE_LABELS = {"stream": "Video Stream", "detection": "YOLOv11", "ipm": "IPM",
                "alert": "Alert Engine", "gui": "GUI"}


@dataclass
class FrameResult:
    vehicles: List[VehicleState] = field(default_factory=list)
    lead: Optional[VehicleState] = None       # Xe gần nhất cùng làn phía trước
    lane: Optional[LaneEstimate] = None       # Làn xe chủ nhận diện từ vạch kẻ (None: dùng hành lang cố định)
    thresholds: Optional[Thresholds] = None
    raw_level: str = "safe"
    level: str = "safe"                       # Mức cảnh báo sau chống nhiễu
    timings_ms: Dict[str, float] = field(default_factory=dict)   # thời gian từng tầng

    @property
    def inference_ms(self) -> float:
        return self.timings_ms.get("detection", 0.0)


class ADASPipeline:
    def __init__(self, cfg: AppConfig, detector: VehicleDetector, frame_size: Tuple[int, int]):
        self.cfg = cfg
        self.detector = detector
        self.frame_size = frame_size
        self.mapper = GroundPlaneMapper(cfg.calibration, frame_size)
        self.estimator = DistanceEstimator(self.mapper, cfg.calibration)
        self.lane_detector = EgoLaneDetector(self.mapper)
        self.alert = AlertManager(cfg.alert)

    def update_calibration(self) -> None:
        """Gọi sau khi người dùng hiệu chỉnh lại IPM."""
        self.mapper = GroundPlaneMapper(self.cfg.calibration, self.frame_size)
        self.estimator = DistanceEstimator(self.mapper, self.cfg.calibration)
        self.lane_detector = EgoLaneDetector(self.mapper)

    def process(self, frame: np.ndarray, t: float, track: bool = True) -> FrameResult:
        timings = {}

        # [1] YOLOv11 Detection: phát hiện, phân loại, bám vết phương tiện
        t0 = time.perf_counter()
        detections = self.detector.detect(frame, track=track)
        t1 = time.perf_counter()
        timings["detection"] = (t1 - t0) * 1000

        # [2] IPM Distance Calculation: làn xe chủ từ vạch kẻ, điểm chạm đất -> mặt đường (m), TTC
        lane = None
        if self.cfg.alert.auto_lane:
            lane = self.lane_detector.update(frame, [d.bbox for d in detections])
        else:
            self.lane_detector.reset()
        vehicles = self.estimator.estimate(detections, t, lane)
        t2 = time.perf_counter()
        timings["ipm"] = (t2 - t1) * 1000

        # [3] Alert Engine: ngưỡng theo tốc độ/điều kiện -> mức rủi ro -> chống nhiễu + âm thanh
        thr = compute_thresholds(self.cfg.speed_kmh, self.cfg.policy)
        only_lane = self.cfg.alert.only_ego_lane
        raw_level = "safe"
        lead = None
        for vs in vehicles:
            if (only_lane and not vs.in_ego_lane) or vs.method == "Xa":
                vs.risk = "info"  # ngoài làn, hoặc ngoài tầm đo tin cậy -> không cảnh báo
                continue
            vs.risk = classify_risk(vs.distance_m, vs.ttc_s, thr, self.cfg.policy)
            if RISK_ORDER[vs.risk] > RISK_ORDER[raw_level]:
                raw_level = vs.risk
            if vs.in_ego_lane and lead is None:
                lead = vs  # vehicles đã sắp xếp gần -> xa
        level = self.alert.update(raw_level)
        timings["alert"] = (time.perf_counter() - t2) * 1000

        return FrameResult(vehicles=vehicles, lead=lead, lane=lane, thresholds=thr,
                           raw_level=raw_level, level=level, timings_ms=timings)
