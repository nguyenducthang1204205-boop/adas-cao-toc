"""
Lõi xử lý của hệ thống ADAS cảnh báo khoảng cách an toàn trên cao tốc.

Luồng xử lý mỗi khung hình:
    FrameSource -> VehicleDetector (YOLOv11 + ByteTrack)
                -> GroundPlaneMapper (IPM: ảnh -> mặt đường, đơn vị mét)
                -> DistanceEstimator (khoảng cách, làn, tốc độ tiếp cận, TTC)
                -> compute_thresholds / classify_risk (ngưỡng theo tốc độ)
                -> AlertManager (chống nhiễu + âm thanh)
                -> renderer (vẽ khung, nhãn, Bird's-Eye View)
"""

__version__ = "1.0.0"
