# Hệ thống cảnh báo khoảng cách an toàn trên cao tốc (YOLOv11 + IPM)

Phần mềm ADAS giám sát khoảng cách tới xe phía trước theo thời gian thực từ video hành trình
hoặc camera trực tiếp. Hệ thống phát hiện phương tiện bằng YOLOv11, chuyển điểm tiếp xúc mặt đường
sang góc nhìn từ trên xuống (Bird's-Eye View) bằng IPM để tính khoảng cách thực (mét), rồi cảnh báo
bằng màu khung và âm thanh khi khoảng cách nhỏ hơn ngưỡng an toàn. Ngưỡng này thay đổi theo tốc độ
và được Trợ lý AI điều chỉnh theo điều kiện thực tế.

## Cài đặt & chạy

```bash
pip install -r requirements.txt
python main.py                          # mở giao diện
python main.py --source duong/video.mp4 # chạy ngay một video
python main.py --source 0               # camera USB
python main.py --source rtsp://...      # camera IP
python tools/smoke_test.py              # kiểm tra nhanh pipeline, không cần giao diện
```

Trợ lý AI mặc định chạy **offline** (luật từ khóa tiếng Việt, gõ có dấu hoặc không dấu): miễn phí,
không cần Internet. Có thể bật thêm Claude (Anthropic, trả phí theo lượt hỏi) trong
**⚙ Cài đặt → Trợ lý AI** và nhập API key (key chỉ giữ trong phiên, không ghi ra file). Khi mất mạng
hoặc key lỗi, trợ lý tự quay về chế độ offline nên phần mềm vẫn hoạt động đầy đủ.

## Cấu trúc

```
main.py                    Điểm khởi chạy
adas/                      Lõi xử lý
  detector.py              YOLOv11 + ByteTrack (phát hiện, phân loại, bám vết)
  ipm.py                   Biến đổi phối cảnh ngược: ảnh -> mặt đường (mét), ảnh BEV
  distance.py              Khoảng cách, làn xe, tốc độ tiếp cận, TTC (+ dự phòng Pinhole)
  safety.py                Ngưỡng an toàn theo tốc độ (time-gap + bảng luật + hệ số điều kiện)
  alert.py                 Chống nhiễu cảnh báo + âm thanh
  ai_assistant.py          Trợ lý AI (Claude, structured output) + tư vấn offline
  pipeline.py              Ghép các bước cho 1 khung hình
  renderer.py              Vẽ khung, nhãn tiếng Việt, vùng nguy hiểm, Bird's-Eye View
  sources.py               Nguồn: file video, camera USB/RTSP, ảnh
  database.py              CSDL SQLite: cấu hình, lịch sử cấu hình, phiên giám sát, vi phạm
  violations.py            Ghi nhật ký vi phạm theo đợt + ảnh bằng chứng
gui/                       Giao diện PySide6 (cửa sổ chính, hiệu chỉnh IPM, cài đặt, tra cứu CSDL)
models/best.pt             YOLOv11n đã huấn luyện (Jeepney, bus, car, motorcycle, truck)
data/adas.db               Cơ sở dữ liệu (tự tạo; hoặc: python tools/init_db.py)
data/snapshots/            Ảnh bằng chứng vi phạm (session_<mã phiên>/violation_<mã>.jpg)
outputs/                   Video kết quả khi bật ⏺ Ghi video
```

## Phương pháp

### 1. Phát hiện & bám vết
YOLOv11 phát hiện ô tô, xe tải, xe khách; ByteTrack gán ID ổn định qua các khung để làm mượt
khoảng cách và ước lượng tốc độ tiếp cận. Điểm tiếp xúc mặt đường = trung điểm cạnh dưới bounding box.

### 2. IPM - Biến đổi phối cảnh ngược
Chọn 4 điểm trên ảnh tạo thành hình chữ nhật W × L mét trên mặt đường, cạnh gần cách đầu xe d₀.
Ma trận đồng nhất H (3×3) ánh xạ **trực tiếp** pixel sang tọa độ mặt đường tính bằng mét:

```
[X·s, Y·s, s]ᵀ = H · [u, v, 1]ᵀ     với (u,v) góc ảnh  ->  (±W/2, d₀), (±W/2, d₀+L)
```

X là độ lệch ngang (xác định xe có cùng làn không: |X| ≤ nửa bề rộng làn), Y là khoảng cách dọc
tới đuôi xe phía trước. Điểm nằm trên đường chân trời (thành phần đồng nhất đổi dấu) bị loại và
chuyển sang phương pháp dự phòng Pinhole: `d = H_thực · f / h_pixel`, với `f = H_ảnh / (2·tan(FOV_dọc/2))`.

### 3. Tốc độ tiếp cận & TTC
Khoảng cách từng track được làm mượt EMA; tốc độ tiếp cận là hệ số góc hồi quy tuyến tính
d(t) trên cửa sổ 1 giây. `TTC = d / v_tiếp_cận` (chỉ khi v_tiếp_cận > 0,5 m/s).

### 4. Ngưỡng an toàn theo tốc độ (`adas/safety.py`)

**Mặt đường khô ráo - theo quy định của Bộ GTVT:**

| Tốc độ lưu hành | Khoảng cách an toàn tối thiểu |
|---|---|
| 60 km/h | 35 m |
| trên 60 đến 80 km/h | 55 m |
| trên 80 đến 100 km/h | 70 m |
| trên 100 đến 120 km/h | 100 m |
| dưới 60 km/h | Người lái tự chủ động theo mật độ và tình hình giao thông → hệ thống **ước tính** bằng quy tắc 2 giây (d = v·2 s) |

**Điều kiện bất lợi:** quy định chỉ yêu cầu giữ khoảng cách *lớn hơn* bảng trên, không nêu con số. Hệ thống
**ước tính** hệ số nhân dựa trên vật lý phanh (quãng phanh ∝ 1/μ, hệ số ≈ μ_khô/μ với μ_khô ≈ 0,7):

| Điều kiện | μ ước tính | Hệ số | Ví dụ ở 100 km/h |
|---|---|---|---|
| Khô ráo, tầm nhìn tốt | 0,70 | ×1,0 | 70 m |
| Mặt đường ướt, mưa nhỏ | 0,50 | ×1,4 | 98 m |
| Sương mù, tầm nhìn hạn chế | 0,60 | ×1,5 (+ khuyến nghị tốc độ theo tầm nhìn) | 105 m |
| Mưa to, đọng nước | 0,35 | ×2,0 | 140 m |
| Trơn trượt (dầu, bùn, sỏi) | 0,25 | ×2,5 | 175 m |

Yếu tố cộng thêm (nhân dồn, tối đa ×3,0): ban đêm ×1,2 · xe chủ chở nặng ×1,3 · tài xế mệt ×1,15.
Tầm nhìn hạn chế: tốc độ khuyến nghị là tốc độ để quãng đường dừng (phản xạ 1,5 s + phanh v²/2μg)
không vượt tầm nhìn (vd: sương mù, tầm nhìn 100 m → ≤ 96 km/h).

```
safe   = (bảng quy định nếu V ≥ 60, ngược lại v·2s) × hệ_số_điều_kiện   -> dưới ngưỡng: CẢNH BÁO
danger = max(d_min, safe × 0,5)                                         -> dưới ngưỡng: NGUY HIỂM
TTC < TTC_cảnh_báo -> CẢNH BÁO;  TTC < TTC_nguy_hiểm -> NGUY HIỂM
```
Cảnh báo chỉ được nâng mức khi xuất hiện liên tiếp N khung và được giữ tối thiểu một khoảng thời gian,
giúp giảm báo động giả.

### 5. Trợ lý AI
Tài xế mô tả tình huống ("mưa to, tôi chạy 90 km/h", "sương mù", "chở nặng", "buồn ngủ"...).
Claude trả về JSON theo schema cố định (lời khuyên + time-gap, hệ số điều kiện, ngưỡng TTC, tốc độ);
giá trị được kẹp trong giới hạn an toàn rồi áp dụng ngay. AI **không** nằm trong vòng lặp từng khung
hình - so sánh khoảng cách với ngưỡng luôn chạy cục bộ nên cảnh báo không phụ thuộc độ trễ mạng.

## Use case & chức năng tương ứng

| Use case | Chức năng trong ứng dụng |
|---|---|
| **UC1. Quản lý nguồn video/camera** | 📂 Mở video · 🖼 Mở ảnh · 📷 Camera (USB/RTSP) · **🗂 Nguồn**: danh sách nguồn lưu CSDL - thêm / sửa / xóa, 🔌 kiểm tra kết nối (xem trước, độ phân giải, FPS), 🔍 dò camera USB, mở nguồn · ▶ Bắt đầu / ⏸ Tạm dừng / ⏹ Dừng |
| **UC2. Cấu hình thông số IPM** | 📐 Căn chỉnh camera: 🤖 tự động căn chỉnh hoặc đặt 4 điểm + kích thước thực, xem trước Bird's-Eye View, điểm mặc định · lưu CSDL **riêng cho từng nguồn** và tự nạp lại khi mở nguồn |
| **UC3. Cấu hình ngưỡng cảnh báo** | Thanh tốc độ (ngưỡng theo quy định) · ⚙ Cài đặt → Ngưỡng an toàn (điều kiện đường, hệ số, μ, tầm nhìn, TTC) · 🤖 Trợ lý AI · ⚙ Cài đặt → Cảnh báo (bật/tắt, 🔊 nghe thử, chống nhiễu) · khôi phục mặc định / từ lịch sử |
| **UC4. Giám sát realtime & cảnh báo** | YOLOv11 + ByteTrack, khoảng cách IPM, TTC, đổi màu khung, vùng nguy hiểm trên mặt đường, banner + viền nhấp nháy, âm thanh, Bird's-Eye View, thẻ trạng thái, ⏺ ghi video |
| **UC5. Quản lý nhật ký cảnh báo** | Tự ghi vi phạm (theo đợt, kèm ảnh) · 📋 Nhật ký vi phạm (phiên hiện tại) · **🗄 CSDL**: xem theo phiên / tất cả phiên, lọc theo thời gian - mức - loại xe, xem ảnh bằng chứng, thống kê, xuất CSV, xóa vi phạm / xóa phiên |

## Cơ sở dữ liệu (`data/adas.db`, SQLite)

```bash
python tools/init_db.py          # khởi tạo lược đồ + nạp cấu hình, in cấu trúc CSDL
python tools/init_db.py --reset  # sao lưu CSDL cũ (adas_<thời gian>.db.bak) rồi tạo mới
```
Ứng dụng tự khởi tạo CSDL ở lần chạy đầu và tự nhập `config/settings.json` cũ (đổi tên thành
`settings.imported.json`). Tra cứu trong ứng dụng: **🗄 CSDL** (hoặc tab 📋 Nhật ký vi phạm → Lịch sử CSDL).
Có thể mở file bằng DB Browser for SQLite để xem/truy vấn trực tiếp.

Sơ đồ kiến trúc, sơ đồ luồng và ERD đầy đủ: [docs/THIET_KE_HE_THONG.md](docs/THIET_KE_HE_THONG.md).

```
video_sources 1 ──── n camera_calibrations                       (ma trận camera)
video_sources 1 ──── n monitoring_sessions 1 ──── n violations   (ON DELETE SET NULL / CASCADE)
system_config ──(bản chụp)──► config_history
v_session_summary = monitoring_sessions ⟕ violations (thống kê theo phiên)
```

| Bảng | Cột chính | Ý nghĩa |
|---|---|---|
| `video_sources` | `id`, `name`, `source_type`, `uri` (duy nhất, đường dẫn đã chuẩn hóa), `description`, `created_at`, `last_used_at` | Danh sách nguồn video/camera |
| `camera_calibrations` | `id`, `source_id` (FK), `method` (manual/auto/imported), `frame_width/height`, `intrinsic_matrix` (K), `homography_matrix` (H), `rotation_matrix` (R), `focal_px`, `horizon_y`, `camera_height_m`, `camera_offset_m`, `pitch_deg`, `params_json`, `note` | **Ma trận camera** của từng nguồn - mỗi lần hiệu chỉnh 1 dòng, dòng mới nhất đang dùng |
| `system_config` | `section`, `key` (khóa chính), `value` (JSON), `updated_at` | Cấu hình hiện hành - mỗi tham số một dòng (model, calibration, policy, alert, assistant, app) |
| `config_history` | `id`, `changed_at`, `reason`, `config_json` | Lịch sử thay đổi cấu hình; chỉ ghi khi cấu hình thực sự thay đổi. Khôi phục được trong ứng dụng |
| `monitoring_sessions` | `id`, `started_at`, `ended_at`, `source`, `source_type` (video/camera/stream/image), `model_weights`, `device`, `frame_width/height`, `frames_processed`, `avg_fps`, `config_json` | Mỗi lần giám sát; lưu cấu hình tại thời điểm chạy để truy vết |
| `violations` | `id`, `session_id` (FK), `started_at`, `ended_at`, `video_time_s`, `duration_s`, `level` (warning/danger), `track_id`, `vehicle_class`, `distance_m`, `min_distance_m`, `min_ttc_s`, `closing_speed_kmh`, `ego_speed_kmh`, `safe_threshold_m`, `danger_threshold_m`, `legal_min_gap_m`, `road_condition`, `weather_factor`, `snapshot_path` | Nhật ký vi phạm khoảng cách |

**Một vi phạm = một đợt**: bắt đầu khi mức cảnh báo (sau chống nhiễu) chuyển sang CẢNH BÁO/NGUY HIỂM với
xe phía trước, kết thúc khi an toàn trở lại hoặc xe phía trước đổi sang xe khác. Trong đợt cập nhật khoảng
cách/TTC nhỏ nhất và mức cao nhất; ảnh bằng chứng chụp khi mở đợt và chụp lại khi nâng lên NGUY HIỂM.
CSDL chỉ được ghi khi mở / nâng mức / đóng đợt, không ghi mỗi khung hình.

Ví dụ truy vấn:
```sql
-- Top 10 vi phạm nguy hiểm nhất
SELECT started_at, vehicle_class, min_distance_m, safe_threshold_m, ego_speed_kmh, road_condition
FROM violations WHERE level = 'danger' ORDER BY min_distance_m LIMIT 10;
-- Thống kê theo phiên
SELECT * FROM v_session_summary ORDER BY id DESC;
```

## Căn chỉnh camera - hiệu chỉnh IPM (quan trọng)

Độ chính xác khoảng cách phụ thuộc hoàn toàn vào hiệu chỉnh cho **đúng camera và vị trí gắn**.
Cấu hình mặc định chỉ là ước lượng; nếu chưa hiệu chỉnh, đường chân trời sai sẽ làm khoảng cách
sai lệch lớn (xe xa có thể hiện số nhỏ hơn xe gần).

### Tự động (khuyến nghị) - `adas/autocalib.py`
Mở video → **📐 Căn chỉnh camera → 🤖 Tự động căn chỉnh** → nhập tốc độ trung bình của xe trong video
(số km/h in trên video camera hành trình). Mô hình mặt đường phẳng `Y(v) = K/(v − v₀)`:

1. **Điểm tụ (u₀, v₀)** - giao điểm các vạch kẻ đường (Hough + RANSAC) → hàng chân trời.
2. **Chiều cao camera** - bề rộng làn xe chủ tính bằng pixel `w(v) = c·(v − v₀)`, đo từng khung
   (không bị ảnh hưởng khi xe trôi ngang trong làn) → `h_c = 3,75 m / c`.
3. **Thang chiều sâu K = f·h_c** - khi xe chạy với tốc độ `v`, hoa văn vạch đứt trên mặt đường tiến lại
   đúng `v·Δt` mét giữa 2 khung; đo độ dịch này trong hệ tọa độ `1/(v − v₀)` → `K`.
4. Kiểm tra chéo: đo lại độ dài nét và chu kỳ vạch đứt theo thang vừa tìm được - phải ra số tròn hợp lý.

Ví dụ với video thử (camera VIETMAP S720, 640×360, ~75 km/h, chạy mất ~2 giây): chân trời ở 52,8%
chiều cao ảnh, camera cao 1,18 m, tiêu cự ≈ 399 px ±5% (góc nhìn ngang ≈ 77°); kiểm tra chéo: vạch đứt
dài 2,9 m, chu kỳ 8,4 m. Trên cả 1800 khung, không có cặp xe nào bị đảo thứ tự khoảng cách.

### Thủ công
1. Mở một video/ảnh quay từ camera của bạn trên đoạn đường thẳng, bằng phẳng.
2. Nhấn **📐 Căn chỉnh camera**, nhấp 4 điểm lên 2 mép vạch làn xe chủ (gần → xa).
3. Nhập bề rộng làn (cao tốc VN: 3,75 m), chiều dài đoạn đã chọn và khoảng cách từ đầu xe tới cạnh dưới.
4. Ảnh Bird's-Eye View xem trước phải cho các vạch làn **song song, thẳng đứng**.

Giới hạn: IPM giả thiết mặt đường phẳng; ở khoảng cách > 80-100 m mỗi pixel tương ứng nhiều mét
nên sai số tăng. Dốc, cua gắt, xe bị che phần dưới cũng làm giảm độ chính xác.
