package vn.adas.caotoc.core

import kotlin.math.abs
import kotlin.math.exp
import kotlin.math.ln
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sqrt
import kotlin.math.tan

/** Cách đo khoảng cách: IPM tại điểm chạm đất, hoặc "Xa" (Pinhole, ngoài tầm IPM - không cảnh báo). */
enum class RangeMethod(val label: String) { IPM("IPM"), FAR("Xa") }

class VehicleState(
    val det: Detection,
    val distanceM: Double,
    val lateralM: Double,
    val method: RangeMethod,
    val inEgoLane: Boolean,
    /** > 0: đang tiến lại gần (m/s); null khi bộ lọc chưa đủ tin. */
    val closingSpeedMps: Double?,
    val ttcS: Double?,
) {
    var risk: Risk = Risk.SAFE
}

/**
 * Khoảng cách, vị trí ngang, tốc độ tiếp cận và TTC từng xe (port của adas/distance/estimator.py).
 *
 * Chính: IPM tại điểm chạm đất. Dự phòng ("Xa"): Pinhole theo kích thước thật, không nhỏ hơn tầm đo.
 * Khoảng cách và tốc độ tiếp cận theo track lấy từ bộ lọc Kalman; khung "coast" chỉ dự đoán.
 *
 * Ghép IPM với kích thước khung (xem docstring estimator.py): sai số IPM theo |∂d/∂hàng| tại điểm đo, và phép đo
 * phụ d ∝ 1/√(w·h) với hệ số = trung vị 3 s của d_IPM·√(w·h) theo track - camera nảy không làm lệch kích thước,
 * nên xe ở xa không còn bị báo "tiếp cận" ảo.
 */
class DistanceEstimator(private val mapper: GroundPlaneMapper, private val calib: CalibrationConfig) {
    private class Track(var kf: RangeKalman, var lastSeen: Double) {
        /** (t, ln(d_IPM·√(w·h))) - hệ số đổi cỡ khung -> mét. */
        val ratios = ArrayDeque<Pair<Double, Double>>()
    }

    private val focalPx: Double =
        mapper.focalPx ?: (mapper.frameH / (2 * tan(radians(calib.cameraVfovDeg) / 2)))
    private val tracks = HashMap<Int, Track>()

    fun reset() = tracks.clear()

    fun estimate(dets: List<Detection>, t: Double): List<VehicleState> {
        val states = ArrayList<VehicleState>(dets.size)
        for (det in dets) {
            val gp = det.groundPoint
            val g = mapper.imageToGround(gp.x, gp.y)
            val distance: Double
            val lateral: Double
            val method: RangeMethod
            if (g != null) {
                distance = g.y; lateral = g.x; method = RangeMethod.IPM
            } else {
                val (d, lat) = pinhole(det)
                distance = max(d, calib.maxRangeM); lateral = lat; method = RangeMethod.FAR
            }
            val slope = if (g != null) rowSlope(gp.x, gp.y, g.y) else 0.0
            // Kích thước chỉ đo được khi khung trọn vẹn, từ YOLO (bám vết theo mẫu chỉ đổi cỡ theo bước 3 %)
            val sizeOk = FUSE_SIZE && method == RangeMethod.IPM && det.source == BoxSource.YOLO &&
                min(det.width, det.height) >= MIN_BOX_PX && !touchesEdge(det)
            val (smoothed, closing) = updateTrack(
                det, distance, t, far = method == RangeMethod.FAR, measured = det.source != BoxSource.COAST,
                slope = slope, sizeOk = sizeOk,
            )
            val ttc = if (closing != null && closing > MIN_CLOSING_MPS) smoothed / closing else null
            val inLane = abs(lateral) <= calib.laneHalfWidthM
            states += VehicleState(det, smoothed, lateral, method, inLane, closing, ttc)
        }
        tracks.entries.removeAll { t - it.value.lastSeen > TRACK_TIMEOUT_S }
        states.sortBy { it.distanceM }
        return states
    }

    private fun pinhole(det: Detection): Pair<Double, Double> {
        val f = focalPx
        val dH = (REAL_HEIGHTS_M[det.className] ?: 1.5) * f / max(det.height, 1.0)
        val dW = (REAL_WIDTHS_M[det.className] ?: 1.8) * f / max(det.width, 1.0)
        val d = sqrt(dH * dW)
        val cx = (det.x1 + det.x2) / 2
        return d to (cx - mapper.frameW / 2) * d / f
    }

    /** |∂d/∂hàng ảnh| (m/px): sai phân trung tâm ±0,5 px, một phía nếu điểm phía xa ra ngoài tầm. */
    private fun rowSlope(u: Double, v: Double, d: Double): Double {
        val down = mapper.imageToGround(u, v + 0.5) ?: return 0.0
        val up = mapper.imageToGround(u, v - 0.5)
        return if (up != null) abs(up.y - down.y) else 2 * abs(d - down.y)
    }

    private fun touchesEdge(det: Detection): Boolean =
        det.x1 <= EDGE_PX || det.y1 <= EDGE_PX || det.x2 >= mapper.frameW - 1 - EDGE_PX ||
            det.y2 >= mapper.frameH - 1 - EDGE_PX

    /** Lưu tỉ số của khung này rồi trả về (z, σ) phép đo theo cỡ khung, hoặc null khi chưa đủ mẫu. */
    private fun sizeMeasurement(tr: Track, det: Detection, dIpm: Double, t: Double): Pair<Double, Double>? {
        val w = det.width
        val h = det.height
        tr.ratios.addLast(t to (ln(dIpm) + 0.5 * ln(w * h)))
        while (tr.ratios.isNotEmpty() && t - tr.ratios.first().first > SIZE_WINDOW_S) tr.ratios.removeFirst()
        if (tr.ratios.size < SIZE_MIN_SAMPLES) return null
        val logs = tr.ratios.map { it.second }.sorted()
        val n = logs.size
        val med = if (n % 2 == 1) logs[n / 2] else 0.5 * (logs[n / 2 - 1] + logs[n / 2])
        val z = exp(med) / sqrt(w * h)
        val rel = KalmanParams.SIGMA_BOX_PX * 0.5 * sqrt(1 / (w * w) + 1 / (h * h))
        return z to max(KalmanParams.SIGMA_D_MIN, rel * z)
    }

    /**
     * Kalman theo track: (khoảng cách đã lọc, tốc độ tiếp cận m/s hoặc null khi chưa đủ tin).
     * Mỗi khung: dự đoán -> phép đo IPM -> phép đo theo cỡ khung ([sizeOk]).
     */
    private fun updateTrack(
        det: Detection, d: Double, t: Double, far: Boolean, measured: Boolean, slope: Double, sizeOk: Boolean,
    ): Pair<Double, Double?> {
        val id = det.trackId ?: return d to null
        val sigma = measurementSigma(d, far, slope)
        var tr = tracks[id]
        if (tr == null) {
            tr = Track(RangeKalman(d, t, sigma), t)
            tracks[id] = tr
        } else if (measured && t - tr.lastSeen > REINIT_GAP_S) {
            // Gặp lại sau khi mất dấu: không ngoại suy qua khoảng trống (có thể ra số âm), bắt đầu lại từ phép đo này
            tr.kf = RangeKalman(d, t, sigma)
            tr.ratios.clear()
        } else {
            tr.kf.predict(t)
            if (measured) {
                tr.kf.update(d, sigma)
                if (tr.kf.reinit) tr.ratios.clear() // đổi xe / đo lệch liên tục: hệ số cỡ khung cũ không còn đúng
            }
            if (tr.kf.distance <= 0) { // chốt chặn: khoảng cách sau lọc không thể âm
                tr.kf = RangeKalman(d, t, sigma)
                tr.ratios.clear()
            }
        }
        if (measured) {
            tr.lastSeen = t
            if (sizeOk) sizeMeasurement(tr, det, d, t)?.let { (z, s) -> tr.kf.updateAux(z, s) }
        }
        val kf = tr.kf
        return kf.distance to (if (kf.rateStd < KalmanParams.RATE_STD_REPORT) kf.closingSpeed else null)
    }

    companion object {
        const val MIN_CLOSING_MPS = 0.5
        const val TRACK_TIMEOUT_S = 2.0
        const val REINIT_GAP_S = 0.5     // mất dấu lâu hơn: khởi tạo lại Kalman từ phép đo mới
        const val EDGE_PX = 3.0          // khung bao cách mép ảnh không quá chừng này = bị cắt
        const val MIN_BOX_PX = 6.0       // khung nhỏ hơn: lượng tử 1 px quá thô để đo cỡ
        const val SIZE_WINDOW_S = 3.0    // cửa sổ trung vị hệ số đổi cỡ khung -> mét
        const val SIZE_MIN_SAMPLES = 10  // ít hơn: chưa đủ để tin hệ số

        /** Ghép phép đo theo kích thước khung vào Kalman (tắt chỉ để so sánh trong kiểm thử). */
        var FUSE_SIZE = true
    }
}
