"""
Kiểm thử chức năng theo Use Case (Bảng 4.7): chạy các lớp thật của ứng dụng (CSDL, nguồn, căn chỉnh, ngưỡng,
trợ lý, luồng xử lý, nhật ký) trên một BẢN SAO CSDL tạm, không đụng tới data/adas.db của người dùng.

Mỗi ca kiểm thử có mã TCxx-yy, đầu vào, kết quả mong đợi và kết quả thực tế. Kết quả ghi vào
outputs/kiem_thu/kiem_thu_uc_<ngày>.json + .txt kèm phiên bản mã nguồn (git commit) để tái lập.

    python tools/kiem_thu_uc.py [video]     (mặc định: Downloads/videoplayback.mp4, chạy hết video ~70 s)
"""
import copy
import csv
import dataclasses
import json
from contextlib import closing
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.stdout.reconfigure(encoding="utf-8")
VIDEO = sys.argv[1] if len(sys.argv) > 1 else str(Path.home() / "Downloads" / "videoplayback.mp4")

TMP = Path(tempfile.mkdtemp(prefix="adas_kiem_thu_"))
shutil.copy2(ROOT / "data" / "adas.db", TMP / "adas.db")
from adas.storage import database  # noqa: E402
database.Database.__init__.__defaults__ = (TMP / "adas.db",) + database.Database.__init__.__defaults__[1:]
import adas.alert.violations as V  # noqa: E402
V.SNAPSHOT_DIR = TMP / "snapshots"

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402
app = QApplication(["kiem_thu"])
from gui.rendering import ensure_fonts  # noqa: E402
ensure_fonts()

from adas.alert.thresholds import compute_thresholds, condition_policy  # noqa: E402
from adas.config import CONFIG_LOCK, AppConfig, CalibrationConfig, SafetyPolicy, _from_dict, update_inplace  # noqa: E402
from adas.distance.camera_model import calib_from_pose  # noqa: E402
from adas.storage.database import Database  # noqa: E402
from adas.stream.sources import classify_source, find_cameras, normalize_source, probe_source  # noqa: E402

RESULTS = []


def tc(code, uc, desc, inp, expected):
    """Bộ trang trí: chạy hàm kiểm thử, hàm trả về chuỗi 'kết quả thực tế' và ném AssertionError nếu sai."""
    def deco(fn):
        t0 = time.perf_counter()
        try:
            actual, ok = fn(), True
        except AssertionError as e:
            actual, ok = f"SAI: {e}", False
        except Exception as e:  # lỗi ngoài dự kiến cũng là không đạt
            actual, ok = f"LỖI: {type(e).__name__}: {e}", False
            traceback.print_exc()
        RESULTS.append(dict(code=code, uc=uc, desc=desc, input=inp, expected=expected, actual=actual,
                            passed=ok, ms=round((time.perf_counter() - t0) * 1000)))
        print(f"[{'ĐẠT' if ok else 'KHÔNG ĐẠT'}] {code} {desc}: {actual}", flush=True)
        return fn
    return deco


db = Database()
VID = normalize_source(VIDEO)

# ------------------------------------------------------------------ UC01
state = {}


@tc("TC01-01", "UC01", "Thêm nguồn file video", VIDEO, "Nguồn có trong danh sách, loại video, địa chỉ tuyệt đối")
def _():
    row = db.get_source(VID)
    if row is not None:                    # bản sao CSDL đã có nguồn này: xóa để thêm lại từ đầu
        db.delete_source(row["id"])
    sid = db.add_source("Video thử nghiệm", classify_source(VIDEO), VIDEO)
    state["sid"] = sid
    got = [r for r in db.list_sources() if r["id"] == sid]
    assert got and got[0]["source_type"] == "video" and Path(got[0]["uri"]).is_absolute(), dict(got[0]) if got else None
    return f"id {sid}, loại {got[0]['source_type']}, {got[0]['uri']}"


@tc("TC01-02", "UC01", "Kiểm tra kết nối nguồn", VIDEO, "Đọc được 1 khung, trả về độ phân giải và FPS")
def _():
    info = probe_source(VIDEO)
    assert info["width"] > 0 and info["height"] > 0 and info["fps"] > 0, info
    return f"{info['width']}×{info['height']}, {info['fps']} FPS, {info['frames']} khung"


@tc("TC01-03", "UC01", "Dò camera USB", "chỉ số 0..4", "Hàm chạy xong không lỗi, trả về danh sách chỉ số camera")
def _():
    cams = find_cameras(5)
    assert isinstance(cams, list)
    return f"tìm thấy {len(cams)} camera {cams}"


@tc("TC01-04", "UC01", "Sửa tên và mô tả nguồn", "tên mới 'Cao tốc ban ngày'", "Tên và mô tả được cập nhật")
def _():
    db.update_source(state["sid"], "Cao tốc ban ngày", "video", VIDEO, "VIETMAP, có GPS trên hình")
    r = db.get_source(VID)
    assert r["name"] == "Cao tốc ban ngày" and r["description"].startswith("VIETMAP"), dict(r)
    return f"tên '{r['name']}'"


@tc("TC01-05", "UC01", "Thêm nguồn trùng địa chỉ", VIDEO, "Bị từ chối (ràng buộc UNIQUE), không có bản ghi thứ hai")
def _():
    try:
        db.add_source("Trùng", "video", VIDEO)
    except sqlite3.IntegrityError as e:
        n = sum(1 for r in db.list_sources() if r["uri"] == VID)
        assert n == 1, n
        return f"từ chối: {e}"
    raise AssertionError("nguồn trùng vẫn được thêm")


@tc("TC01-06", "UC01", "Kiểm tra nguồn không tồn tại", "C:/khong_co/video.mp4", "Báo lỗi IOError, không lưu")
def _():
    try:
        probe_source("C:/khong_co/video.mp4")
    except IOError as e:
        return f"báo lỗi: {e}"
    raise AssertionError("không báo lỗi")


@tc("TC01-07", "UC01", "Xóa nguồn kèm căn chỉnh", "nguồn tạm + 1 căn chỉnh",
    "Nguồn và căn chỉnh của nguồn bị xóa, các nguồn khác giữ nguyên")
def _():
    tmp_uri = str(TMP / "nguon_tam.mp4")
    sid = db.add_source("Nguồn tạm", "video", tmp_uri)
    db.save_calibration(sid, dataclasses.asdict(CalibrationConfig()),
                        (640, 360), "manual", "tạm")
    n_before = len(db.list_sources())
    db.delete_source(sid)
    left = [c for c in db.list_calibrations() if c["source_id"] == sid]
    assert db.get_source(tmp_uri) is None and not left and len(db.list_sources()) == n_before - 1
    return "đã xóa nguồn và 1 căn chỉnh"


# ------------------------------------------------------------------ UC02
cfg = AppConfig.load()
cfg.alert.sound_enabled = False


@tc("TC02-01", "UC02", "Lưu căn chỉnh 3 bước (tư thế camera)", "xe con, cao 1,25 m, điểm tụ (0,5; 0,42)",
    "Một bản ghi camera_calibrations có ma trận K, H, R và tham số")
def _():
    base = CalibrationConfig()
    pose = copy.deepcopy(base.pose)
    pose.active, pose.height_m, pose.vp_x, pose.vp_y = True, 1.25, 0.5, 0.42
    c = calib_from_pose(pose, (640, 360), base)
    cid = db.save_calibration(state["sid"], dataclasses.asdict(c), (640, 360), "pose", "kiểm thử")
    row = db.latest_calibration(state["sid"])
    assert row["id"] == cid and row["intrinsic_matrix"] and row["homography_matrix"] and row["rotation_matrix"], \
        dict(row)
    state["calib"] = c
    return f"bản ghi #{cid}, f = {row['focal_px']:.0f} px, cao {row['camera_height_m']:.2f} m"


@tc("TC02-02", "UC02", "Mở lại nguồn tự nạp căn chỉnh riêng", "MainWindow._activate_source(video)",
    "Cấu hình đang dùng nhận đúng căn chỉnh mới nhất của nguồn")
def _():
    from gui.main_window import MainWindow
    w = MainWindow(cfg)
    state["win"] = w
    update_inplace(cfg.calibration, CalibrationConfig())      # trạng thái khác trước khi mở nguồn
    _, has = w._activate_source(VID)
    assert has and abs(cfg.calibration.pose.height_m - 1.25) < 1e-9 and cfg.calibration.pose.active
    return "đã nạp căn chỉnh (cao 1,25 m, tư thế)"


@tc("TC02-03", "UC02", "Ghi lịch sử cấu hình khi đổi căn chỉnh", "lưu cấu hình sau khi nạp căn chỉnh",
    "Thêm đúng 1 dòng config_history khi cấu hình khác lần trước, không thêm khi giống")
def _():
    n0 = len(db.config_history())
    cfg.policy.time_gap_s = 2.5
    cfg.save("kiểm thử: đổi quy tắc giây")
    n1 = len(db.config_history())
    cfg.save("kiểm thử: lưu lại không đổi")
    n2 = len(db.config_history())
    cfg.policy.time_gap_s = 2.0
    cfg.save("kiểm thử: trả lại")
    assert n1 == n0 + 1 and n2 == n1, (n0, n1, n2)
    return f"{n0} -> {n1} -> {n2} dòng"


# ------------------------------------------------------------------ UC03
@tc("TC03-01", "UC03", "Chọn mưa to ở 90 km/h", "điều kiện 'heavy_rain', 90 km/h",
    "Ngưỡng cảnh báo 140 m (70 m × 2), nguy hiểm 70 m")
def _():
    p = condition_policy("heavy_rain", [], base=SafetyPolicy())
    t = compute_thresholds(90, p)
    assert abs(t.safe_m - 140) < 0.01 and abs(t.danger_m - 70) < 0.01, (t.safe_m, t.danger_m)
    return f"cảnh báo {t.safe_m:.0f} m, nguy hiểm {t.danger_m:.0f} m"


@tc("TC03-02", "UC03", "Đặt ngưỡng dải 80–100 km/h", "90 m, đường khô, 90 km/h", "Ngưỡng cảnh báo 90 m")
def _():
    t = compute_thresholds(90, SafetyPolicy(band_gaps_m=[35, 55, 90, 100]))
    assert abs(t.safe_m - 90) < 0.01, t.safe_m
    return f"cảnh báo {t.safe_m:.0f} m"


@tc("TC03-03", "UC03", "Đặt ngưỡng thấp hơn luật", "dải 80–100 km/h = 60 m, 90 km/h",
    "Bị nâng lên mức luật 70 m")
def _():
    t = compute_thresholds(90, SafetyPolicy(band_gaps_m=[35, 55, 60, 100]))
    assert abs(t.safe_m - 70) < 0.01, t.safe_m
    return f"cảnh báo {t.safe_m:.0f} m"


@tc("TC03-04", "UC03", "Trợ lý đề xuất, người dùng xác nhận", "'Trời mưa to, tôi đang chạy 90 km/h'",
    "Chưa đổi ngưỡng khi chưa bấm; Bỏ qua giữ nguyên; Áp dụng đổi hệ số thành 2,0")
def _():
    w = state["win"]
    update_inplace(cfg.policy, SafetyPolicy())
    r = w.assistant.ask("Trời mưa to, tôi đang chạy 90 km/h", cfg.policy, 90, "")
    w._on_assistant(r)
    assert w.chat.has_proposal() and cfg.policy.weather_factor == 1.0, "đề xuất chưa hiện hoặc đã áp dụng"
    w.chat.reject_btn.click()
    assert cfg.policy.weather_factor == 1.0
    w._on_assistant(r)
    w.chat.apply_btn.click()
    assert abs(cfg.policy.weather_factor - 2.0) < 1e-9, cfg.policy.weather_factor
    w.reset_policy()
    with CONFIG_LOCK:                     # câu có "90 km/h" đã chuyển sang tốc độ chọn tay: trả lại tự đo
        cfg.auto_speed = True
    w.speed_panel.set_auto(True)
    return "chờ xác nhận; Bỏ qua: ×1,0; Áp dụng: ×2,0"


@tc("TC03-05", "UC03", "Giới hạn tham số từ trợ lý", "hệ số 9, TTC nguy hiểm 6 s > cảnh báo 3 s",
    "Hệ số bị giới hạn 3,0; TTC nguy hiểm không lớn hơn TTC cảnh báo")
def _():
    from adas.assistant.base import clamp_policy
    p = clamp_policy(SafetyPolicy(weather_factor=9.0, ttc_warning_s=3.0, ttc_danger_s=6.0))
    assert p.weather_factor <= 3.0 and p.ttc_danger_s <= p.ttc_warning_s, p
    return f"hệ số {p.weather_factor}, TTC {p.ttc_warning_s}/{p.ttc_danger_s} s"


# ------------------------------------------------------------------ UC04
@tc("TC04-01", "UC04", "Giám sát hết video ban ngày", VIDEO + ", phát theo thời gian thực, đường khô",
    "Tạo 1 phiên gắn với nguồn, xử lý hết video, FPS trung bình >= 25")
def _():
    from gui.worker import ProcessingWorker
    update_inplace(cfg.calibration, _from_dict(CalibrationConfig, json.loads(
        Database().latest_calibration(state["sid"])["params_json"])))
    # dùng căn chỉnh đang dùng của bản sao CSDL gốc cho video này (nếu có) để đo khoảng cách đúng
    orig = sqlite3.connect(ROOT / "data" / "adas.db")
    orig.row_factory = sqlite3.Row
    s = orig.execute("SELECT id FROM video_sources WHERE uri = ?", (VID,)).fetchone()
    if s:
        c = orig.execute("SELECT params_json FROM camera_calibrations WHERE source_id = ? ORDER BY id DESC LIMIT 1",
                         (s["id"],)).fetchone()
        if c:
            update_inplace(cfg.calibration, _from_dict(CalibrationConfig, json.loads(c["params_json"])))
    orig.close()
    cfg.realtime_playback = True
    worker = ProcessingWorker(cfg, VID, source_id=state["sid"])
    stats, viol = [], []
    worker.frame_ready.connect(lambda _o, _b, s: stats.append(s))
    worker.violation.connect(lambda e: viol.append(e))
    worker.finished.connect(app.quit)
    t0 = time.perf_counter()
    worker.start()
    app.exec()
    worker.wait()
    state.update(stats=stats, viol=viol, wall=time.perf_counter() - t0)
    db = Database()
    with closing(db._connect()) as con:      # v_session_summary không có source_id: đọc thẳng bảng phiên
        sess = con.execute("SELECT * FROM monitoring_sessions ORDER BY id DESC LIMIT 1").fetchone()
    state["session"] = sess["id"]
    assert sess["source_id"] == state["sid"] and sess["frames_processed"] > 0, dict(sess)
    assert sess["avg_fps"] >= 25, sess["avg_fps"]
    return f"phiên #{sess['id']}, {sess['frames_processed']} khung, {sess['avg_fps']:.1f} FPS"


@tc("TC04-02", "UC04", "Đo thời gian từng khâu", "thống kê mỗi khung của TC04-01",
    "Có đủ 5 khâu: đọc khung, nhận diện, IPM, cảnh báo, vẽ")
def _():
    keys = set(state["stats"][-1]["timings_ms"])
    need = {"stream", "detection", "ipm", "alert", "gui"}
    assert need <= keys, keys
    return ", ".join(sorted(keys))


@tc("TC04-03", "UC04", "Cảnh báo khi xe trước gần hơn ngưỡng", "TC04-01",
    "Có khung ở mức cảnh báo hoặc nguy hiểm, mỗi khung có ngưỡng và khoảng cách xe dẫn đầu")
def _():
    lv = [s["level"] for s in state["stats"]]
    n = sum(x in ("warning", "danger") for x in lv)
    assert n > 0, "không có khung cảnh báo"
    return f"{n}/{len(lv)} khung cảnh báo hoặc nguy hiểm"


@tc("TC04-04", "UC04", "Ghi đợt vi phạm vào CSDL", "TC04-01", "Mỗi đợt có bản ghi mở và đóng, kèm ảnh bằng chứng")
def _():
    opened = [e for e in state["viol"] if e["action"] == "open"]
    closed = [e for e in state["viol"] if e["action"] == "close"]
    assert opened and len(closed) == len(opened), (len(opened), len(closed))
    return f"{len(opened)} đợt mở, {len(closed)} đợt đóng"


# ------------------------------------------------------------------ UC05
def _vs(**kw):
    return Database().list_violations(session_id=state["session"], **kw)


@tc("TC05-01", "UC05", "Xem vi phạm của phiên", "phiên của TC04-01", "Danh sách khớp số đợt đã ghi")
def _():
    n = len(_vs())
    assert n == len([e for e in state["viol"] if e["action"] == "open"]), n
    return f"{n} vi phạm"


@tc("TC05-02", "UC05", "Lọc theo mức", "mức = danger và warning", "Tổng hai lọc bằng tổng số vi phạm")
def _():
    a, b, n = len(_vs(level="danger")), len(_vs(level="warning")), len(_vs())
    assert a + b == n, (a, b, n)
    return f"nguy hiểm {a}, cảnh báo {b}"


@tc("TC05-03", "UC05", "Lọc theo loại xe", "car,truck,bus,Jeepney", "Mọi dòng trả về đúng loại đã chọn")
def _():
    rows = _vs(vehicle_class="car,truck,bus,Jeepney")
    assert all(r["vehicle_class"] in ("car", "truck", "bus", "Jeepney") for r in rows)
    return f"{len(rows)} dòng"


@tc("TC05-04", "UC05", "Lọc theo ngày", "hôm nay / ngày 2000-01-01", "Hôm nay: đủ; ngày khác: 0 dòng")
def _():
    d = datetime.now().strftime("%Y-%m-%d")
    a, b = len(_vs(date_from=d, date_to=d)), len(_vs(date_from="2000-01-01", date_to="2000-01-01"))
    assert a == len(_vs()) and b == 0, (a, b)
    return f"hôm nay {a}, 2000-01-01 {b}"


@tc("TC05-05", "UC05", "Xem ảnh bằng chứng", "đường dẫn ảnh của từng vi phạm", "Mọi ảnh tồn tại và mở được")
def _():
    from PySide6.QtGui import QImage
    from adas.paths import APP_DIR
    rows = _vs()
    bad = []
    for r in rows:
        p = APP_DIR / (r["snapshot_path"] or "")       # cùng cách HistoryDialog._show_snapshot mở ảnh
        if not r["snapshot_path"] or not p.is_file() or QImage(str(p)).isNull():
            bad.append(r["snapshot_path"])
    assert not bad, bad[:3]
    return f"{len(rows)} ảnh mở được"


@tc("TC05-06", "UC05", "Xuất CSV", "HistoryDialog -> Xuất CSV", "File CSV có tiêu đề và đủ số dòng")
def _():
    from gui.dialogs.history import HistoryDialog
    out = TMP / "nhat_ky.csv"
    QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (str(out), "CSV (*.csv)"))
    QMessageBox.information = staticmethod(lambda *a, **k: None)
    dlg = HistoryDialog()
    dlg.sessions.selectRow(1)
    dlg._load_violations()
    dlg._export_csv()
    rows = list(csv.reader(open(out, encoding="utf-8-sig")))
    assert len(rows) - 1 == len(dlg._violations) > 0, (len(rows), len(dlg._violations))
    return f"{len(rows) - 1} dòng + tiêu đề"


@tc("TC05-07", "UC05", "Thống kê CSDL", "Database.stats()", "Tổng vi phạm >= số vi phạm của phiên")
def _():
    s = Database().stats()
    assert s["total"] >= len(_vs()) and s["sessions"] >= 1, s
    return f"{s['sessions']} phiên, {s['total']} vi phạm"


@tc("TC05-08", "UC05", "Xóa một vi phạm", "vi phạm đầu tiên của phiên", "Bản ghi bị xóa, trả về đường dẫn ảnh để xóa")
def _():
    rows = _vs()
    vid = rows[0]["id"]
    snaps = Database().delete_violations([vid])
    assert all(r["id"] != vid for r in _vs()) and len(snaps) == 1, snaps
    return f"đã xóa #{vid}"


@tc("TC05-09", "UC05", "Xóa phiên", "phiên của TC04-01", "Phiên và mọi vi phạm của phiên bị xóa (ON DELETE CASCADE)")
def _():
    Database().delete_session(state["session"])
    assert not _vs() and all(s["id"] != state["session"] for s in Database().list_sessions())
    return "đã xóa phiên và vi phạm"


# ------------------------------------------------------------------ tổng hợp
try:
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=ROOT).stdout.strip()
    dirty = bool(subprocess.run(["git", "status", "--porcelain", "adas", "gui"], capture_output=True, text=True,
                                cwd=ROOT).stdout.strip())
except OSError:
    commit, dirty = "?", False
out_dir = ROOT / "outputs" / "kiem_thu"
out_dir.mkdir(parents=True, exist_ok=True)
stamp = datetime.now().strftime("%Y%m%d_%H%M")
meta = dict(time=stamp, commit=commit + ("+sửa chưa commit" if dirty else ""), video=VIDEO,
            model=str(cfg.resolve_path(cfg.model.weights)), python=sys.version.split()[0])
json.dump(dict(meta=meta, results=RESULTS), open(out_dir / f"kiem_thu_uc_{stamp}.json", "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
with open(out_dir / f"kiem_thu_uc_{stamp}.txt", "w", encoding="utf-8") as f:
    f.write(json.dumps(meta, ensure_ascii=False) + "\n")
    for r in RESULTS:
        f.write(f"{r['code']}\t{'ĐẠT' if r['passed'] else 'KHÔNG ĐẠT'}\t{r['desc']}\t{r['actual']}\n")
n_ok = sum(r["passed"] for r in RESULTS)
print(f"\n{n_ok}/{len(RESULTS)} ca đạt · {meta['commit']} · log: {out_dir / f'kiem_thu_uc_{stamp}.txt'}")
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(0 if n_ok == len(RESULTS) else 1)
