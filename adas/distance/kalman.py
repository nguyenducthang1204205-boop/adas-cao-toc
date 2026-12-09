"""
Bộ lọc Kalman cho khoảng cách tới một xe phía trước (cùng thiết kế với mobile/android: core/Kalman.kt).

Trạng thái x = [d, ḋ, d̈]: khoảng cách (m), tốc độ thay đổi khoảng cách (m/s, âm = đang tiến lại gần)
và gia tốc tương đối (m/s²). Mô hình gia tốc không đổi, nhiễu quá trình là độ giật (jerk) ngẫu nhiên:
    F = [[1, Δt, Δt²/2], [0, 1, Δt], [0, 0, 1]],   Q = σj²·g·gᵀ,  g = [Δt³/6, Δt²/2, Δt]
Phép đo z = d (IPM) có σ_d = max(0,3 m; 4 %·d) - đo trên videoplayback.mp4: phần dư quanh đường cong
trơn 1 s của từng track là 3,8-4,2 % khoảng cách trong dải 25-100 m.

Chọn bằng mô phỏng (xe trước đang chạy đều ở 40 m rồi phanh 6 m/s², nhiễu đo như trên, 200 lần):
                                 nhiễu khi chạy đều   trễ phát hiện phanh   sai số tiếp cận khi phanh
  cách cũ (EMA + hồi quy 1 s)        0,75 m/s              608 ms                3,5 m/s
  CV (vận tốc không đổi) σa=2        0,41 m/s             1124 ms                6,0 m/s
  CA σj=10 (dùng ở đây)              0,77 m/s              415 ms                1,4 m/s
Mô hình vận tốc không đổi coi cú phanh là nhiễu nên phản ứng chậm; mô hình gia tốc theo kịp.
Tốc độ tiếp cận chỉ được báo khi độ lệch chuẩn của nó < RATE_STD_REPORT (~0,6 s sau khi thấy xe).

Ghép kích thước khung (estimator.py). Phép đo IPM có thêm σ = SIGMA_ROW_PX·|∂d/∂hàng|; phép đo theo cỡ khung
(update_aux) có σ theo SIGMA_BOX_PX. Hai hằng số chọn trên 3 video (pipeline thật, so với chỉ IPM):
                                  ban ngày (#25)   đêm Seoul (#27, 3 phút)   sương mù (3 phút)
  khung xe trước |tiếp cận|>8 m/s     194 -> 0          476 -> 275               211 -> 154
  TTC < 4 s khi còn xa hơn ngưỡng      0 -> 0           267 -> 153                23 -> 12
  TTC < 2 s khi còn xa hơn ngưỡng NH   0 -> 0           240 -> 65                 10 -> 5
  trung vị d / d_IPM - 1              -0,3 -> 0,0 %     0,0 -> -0,5 %            -0,2 -> -0,3 %
(1,5/1,0 px và 2/1,5 px để lọt nhiều hơn.) Cái giá: xe xa hơn ~50 m (khung ~15 px) thường không đủ tin để báo
tiếp cận/TTC - cảnh báo ở đó dựa vào khoảng cách, vốn bật trước TTC 4 s; phanh 6 m/s² từ 40 m phát hiện sau
~520 ms (chỉ IPM, nhiễu trắng: ~420 ms). smoke_test.test_kalman_pitch kiểm tra cả hai.
"""

import math

SIGMA_JERK = 10.0        # m/s³
SIGMA_D_MIN = 0.3        # m
SIGMA_D_REL = 0.04       # sai số đo IPM ≈ 4 % khoảng cách
RATE_STD_INIT = 8.0      # m/s - chưa biết tốc độ tiếp cận lúc mới thấy xe
ACC_STD_INIT = 1.0       # m/s²
RATE_STD_REPORT = 2.0    # m/s - dưới mức này mới báo tốc độ tiếp cận / TTC
GATE_SIGMA = 5.0         # phép đo lệch dự đoán > 5σ: coi là ngoại lai (nhận nhầm khung)
MAX_OUTLIERS = 3         # ngoại lai liên tiếp -> tin phép đo, khởi tạo lại
SIGMA_ROW_PX = 3.0       # px - mép dưới khung dao động (YOLO) + xe chủ nảy làm cả ảnh lệch so với chân trời
SIGMA_BOX_PX = 2.0       # px - sai số bề rộng / chiều cao khung YOLO (đo trên video: khung 15 px nhảy 1-2 px)


def measurement_sigma(d: float, far: bool = False, slope: float = 0.0) -> float:
    """
    Độ lệch chuẩn phép đo khoảng cách. far: ước lượng Pinhole ("Xa") kém tin cậy hơn nhiều.
    slope: |∂d/∂hàng ảnh| (m/px) tại mép dưới khung - ở xa 1 px lệch đã là vài mét (xem estimator.py).
    """
    return max(SIGMA_D_MIN, (0.25 if far else SIGMA_D_REL) * d, SIGMA_ROW_PX * slope)


class RangeKalman:
    __slots__ = ("x", "P", "t", "outliers", "reinit")

    def __init__(self, d: float, t: float, sigma: float):
        self.x = [d, 0.0, 0.0]
        self.P = [[sigma * sigma, 0.0, 0.0], [0.0, RATE_STD_INIT ** 2, 0.0], [0.0, 0.0, ACC_STD_INIT ** 2]]
        self.t = t
        self.outliers = 0
        self.reinit = False      # lần update() gần nhất đã khởi tạo lại bộ lọc (đổi xe)

    def predict(self, t: float) -> None:
        dt = t - self.t
        if dt <= 0:
            return
        x, P = self.x, self.P
        F = [[1.0, dt, dt * dt / 2], [0.0, 1.0, dt], [0.0, 0.0, 1.0]]
        g = [dt ** 3 / 6, dt * dt / 2, dt]
        q = SIGMA_JERK ** 2
        self.x = [sum(F[i][k] * x[k] for k in range(3)) for i in range(3)]
        FP = [[sum(F[i][k] * P[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
        self.P = [[sum(FP[i][k] * F[j][k] for k in range(3)) + q * g[i] * g[j] for j in range(3)]
                  for i in range(3)]
        self.t = t

    def update(self, z: float, sigma: float) -> bool:
        """
        Cập nhật với phép đo chính z (IPM, đã predict tới thời điểm đo). False nếu bị loại là ngoại lai.
        MAX_OUTLIERS lần bị loại liên tiếp -> tin phép đo, khởi tạo lại (reinit = True).
        """
        self.reinit = False
        if self._correct(z, sigma):
            self.outliers = 0
            return True
        self.outliers += 1
        if self.outliers < MAX_OUTLIERS:
            return False
        self.__init__(z, self.t, sigma)    # dự đoán sai liên tục (đổi xe, lần đầu đo lệch): làm lại
        self.reinit = True
        return True

    def update_aux(self, z: float, sigma: float) -> bool:
        """Phép đo phụ (theo kích thước khung): cùng cổng 5σ, nhưng bị loại thì bỏ qua, không bao giờ khởi tạo lại."""
        return self._correct(z, sigma)

    def _correct(self, z: float, sigma: float) -> bool:
        P = self.P
        s = P[0][0] + sigma * sigma
        y = z - self.x[0]
        if y * y > GATE_SIGMA ** 2 * s:
            return False
        k = [P[i][0] / s for i in range(3)]
        self.x = [self.x[i] + k[i] * y for i in range(3)]
        self.P = [[P[i][j] - k[i] * P[0][j] for j in range(3)] for i in range(3)]
        return True

    @property
    def distance(self) -> float:
        return self.x[0]

    @property
    def closing_speed(self) -> float:
        """> 0: đang tiến lại gần (m/s)."""
        return -self.x[1]

    @property
    def rate_std(self) -> float:
        return math.sqrt(max(self.P[1][1], 0.0))
