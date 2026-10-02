# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

Desktop ADAS app (graduation thesis): real-time following-distance warning on highways. YOLOv11 detects vehicles, IPM converts each vehicle's ground-contact point to road-plane metres, and speed-dependent thresholds trigger colour and sound alerts. An AI assistant (Claude) tunes the threshold parameters from natural-language driving conditions. UI text, comments and user-facing strings are in **Vietnamese**; keep new ones Vietnamese.

## Commands

Use the system Python 3.11. It has torch+CUDA, ultralytics, PySide6 and anthropic installed. The project's own `.venv` has the same packages but is unusable: Windows Application Control blocks its `torch.dll` (WinError 4551). `../DEMO/.venv` is an unrelated, empty venv.

```bash
PY=/c/Users/Admin/AppData/Local/Programs/Python/Python311/python.exe
$PY main.py                       # GUI
$PY main.py --source video.mp4    # GUI, auto-start (also: 0 = USB cam, rtsp://…, image path)
$PY tools/smoke_test.py [img_dir] # headless checks (IPM, thresholds, DB on a temp file, YOLO); writes outputs/smoke/*.jpg
$PY tools/init_db.py [--reset]    # create/inspect data/adas.db (--reset backs up the old DB first)
$PY -m pyflakes adas gui main.py tools
```

There is no pytest suite. `tools/smoke_test.py` is the test harness. It has four functions (`test_ipm`, `test_thresholds`, `test_database`, `test_pipeline`) that you can import and call individually. Its default image dir is `../DEMO/Distance Estimation Model.v1i.yolov11/test/images`. The same dataset (Roboflow export: 5 classes `Jeepney, bus, car, motorcycle, truck`) also lives in `../Highway_Safety_ADAS/`.

Set `PYTHONIOENCODING=utf-8` when running from a shell. Otherwise Vietnamese output can crash on the Windows console.

## Architecture

`adas/` is the core and has no Qt dependency, **except `renderer.py`**. `gui/` is PySide6.

Per-frame flow (`adas/pipeline.py::ADASPipeline.process`):
`VehicleDetector.detect` (YOLO + ByteTrack via `model.track(persist=True)`)
→ `DistanceEstimator.estimate`: IPM on bbox bottom-centre, far fallback, per-track EMA, closing speed from linear regression over 1 s, TTC
→ `compute_thresholds(speed, policy)` + `classify_risk` (safety.py)
→ `AlertManager.update` (hysteresis: escalate after N consecutive frames, de-escalate after a hold time; pygame beeps).
Before distance estimation, `EgoLaneDetector.update` (`adas/lane.py`) finds the ego lane from lane markings when `cfg.alert.auto_lane` is on. The lead vehicle is the nearest one inside that lane, or with `|lateral| ≤ lane_half_width` when no lane is confirmed. When `only_ego_lane` is set, other vehicles get risk `"info"`.

Key design points that span files:
- **IPM maps pixels straight to metres.** In `ipm.py`, `GroundPlaneMapper` builds H from 4 image points (stored as 0..1 ratios in config) to the rectangle `(±W/2, d0)…(±W/2, d0+L)` in metres. Y is the distance from the ego bumper and X is the lateral offset. Points above the horizon (homogeneous sign flip) and points beyond `max_range_m` return NaN, which triggers the Pinhole fallback. The same H drives the BEV warp (`bev_matrix @ H`) and the road-zone overlay (`ground_to_image`).
- **Auto-calibration** (`autocalib.py`, "🤖 Tự động căn chỉnh" button in the "📐 Căn chỉnh camera" dialog) uses the flat-road model `Y = K/(v−v0)`. The vanishing point comes from Hough+RANSAC, camera height from the per-frame ego-lane pixel width (3.75 m lane), and `K = f·h_c` from the shift of the dashed-line pattern between frames at the user-entered ego speed. It emits a `CalibrationConfig` whose trapezoid is symmetric about the VP column, so X=0 is the heading axis. Distances are from the front bumper (`bumper_offset_m`, default 2 m).
- **Ego-lane detection** (`lane.py`, toggle `AlertConfig.auto_lane`, default on). It warps grey to a metric BEV with the calibrated H (X ±6 m, Y 4–36 m), applies a horizontal top-hat (paint narrower than 0.6 m), and masks YOLO boxes. It then runs sliding windows along the previous fit (or a column-histogram re-search) and fits `X = c0 + c1·Y + c2·Y²` per line, with curvature clamped to R ≥ 300 m.
  - Acquisition needs **both** lines with a plausible width (2.2–5.2 m) on 3 consecutive frames, and the lane must contain the ego axis (±0.4 m). Until then it returns `None` (single images, night city streets). After that, a missing side is inferred from the smoothed width. A centre jump of more than half a lane (a lane change) snaps instead of smoothing. The lane is lost after 20 frames with no lines.
  - `FrameResult.lane` drives `in_ego_lane` (`LaneEstimate.contains`), the overlay zones, the BEV corridor and a HUD line, all through `renderer.lane_edges`. `None` falls back to `±lane_half_width_m`.
  - The measured width is only as right as the calibration's lateral scale. A known 3.75 m lane reading ~4.7 m means the 4 manual points are off.
- **Far/invalid IPM points** (above the horizon or beyond `max_range_m`) get method `"Xa"`, a distance of at least `max_range_m`, and risk `"info"`. This keeps ordering consistent with IPM-measured vehicles. The Pinhole estimate uses `mapper.focal_px`, which is derived from H, not the vfov guess.
- **Threshold formula** (`safety.py`): `base = legal_table(v)` if V ≥ 60 km/h, else `v·time_gap_s` (2 s rule, an estimate because the law leaves V < 60 to the driver). Then `safe = max(base, min_distance) × weather_factor` and `danger = max(min_distance, safe × danger_ratio)`.
  - The legal table uses exact boundaries: 60 → 35 m, (60, 80] → 55 m, (80, 100] → 70 m, (100, 120] → 100 m. Boundary tests are in smoke_test.
  - Adverse weather is applied **once**, via `weather_factor`, from `ROAD_CONDITIONS` presets (factor ≈ 0.7/μ) times `MODIFIERS`, capped at 3.0. Don't also raise `time_gap_s` for weather, which would double-count.
  - `visibility_m > 0` produces `recommended_speed_kmh` (stopping distance ≤ visibility).
  - The Claude system prompt table is generated from `ROAD_CONDITIONS`, so edit the presets, not the prompt.
- **The AI assistant is outside the frame loop.** `ai_assistant.SafetyAssistant.ask` returns a new `SafetyPolicy`, which is applied to config, and the pipeline reads `cfg.policy` / `cfg.speed_kmh` on every frame.
  - Claude call: `client.beta.messages.create` with `output_config.format` json_schema (`RESPONSE_SCHEMA`) and server-side refusal fallback (`betas=["server-side-fallback-2026-07-01"], fallbacks="default"`, only for models in `FALLBACK_MODELS`), effort `low` (omitted for Haiku, which rejects it). Default model `claude-haiku-4-5` (cheapest; the Claude API has no free model). The choices are `config.ASSISTANT_MODELS`, and `AppConfig.load` resets a saved model not in that list to the default.
  - **Offline is the default** (`AssistantConfig.use_cloud = False`) so a packaged app needs no network or paid key. Claude is opt-in, and any exception falls back to `offline_advice`.
  - `offline_advice` uses Vietnamese keyword regexes and also accepts text typed without diacritics. Each pattern entry has multi-word phrases (matched whole-word on both accented and `_fold`ed text) plus single words that are matched only when the user typed diacritics, because folding makes words collide (mù/mưa, mệt/mét, tối/tôi, bão/báo). Test new phrases for these collisions.
  - `clamp_policy` enforces `LIMITS`; keep the schema, the system prompt's stated ranges and `LIMITS` in sync.
- **Database** (`adas/database.py`, SQLite `data/adas.db`, `python tools/init_db.py` to create/inspect). Each call opens a short-lived connection (WAL), so the worker thread and GUI can both use `Database()`.
  - `AppConfig.load()` / `cfg.save(reason)` read and write the `system_config` table (one row per `section.key`, JSON values). A history row is added to `config_history` only when the snapshot differs. On first run, `config/settings.json` is imported and renamed to `settings.imported.json`.
  - The worker opens a `monitoring_sessions` row per run. `adas/violations.py::ViolationRecorder` writes one `violations` row per **episode** (open when the stable level is warning/danger with a lead; update on escalation; close when safe or the lead track changes). DB writes happen only at those points. Snapshots go to `data/snapshots/session_<id>/`, stored as paths relative to the app dir.
  - `camera_calibrations` holds one row per calibration: K, H, R and the params. The latest row per source is active. The matrices come from `GroundPlaneMapper.model` (`ipm.py::_decompose`: Zhang decomposition of H⁻¹ with the principal point at the frame centre). Schema v3 migrated the old `video_sources.calibration_json` into this table and dropped the column. Design doc with the architecture and ERD: `docs/THIET_KE_HE_THONG.md`.
  - The per-stage timings (`FrameResult.timings_ms`: stream / detection / ipm / alert / gui) are shown in the status card.
  - `video_sources` holds the registered sources. `uri` is unique and normalized by `sources.normalize_source`, so file paths are absolute and use backslashes. `MainWindow.start()` → `_activate_source` registers the source and loads its latest calibration (`params_json`). Accepting the calibration dialog inserts a new calibration row, recording whether it was manual or auto. Schema migrations (v1→v2: `source_id` on sessions; v2→v3: calibration table) run in `init_schema`.
  - Tests that run the GUI or worker should point `Database.__init__.__defaults__` and `adas.violations.SNAPSHOT_DIR` at temp locations, so they don't pollute the user's DB.
- **Shared mutable config.** `AppConfig` (nested dataclasses in `config.py`, persisted in the DB) is shared by reference between the GUI thread and `gui/worker.py::ProcessingWorker` (QThread).
  - Always mutate it with `update_inplace(dst, src)`. **Never reassign** `cfg.policy`, `cfg.alert`, etc., because `AlertManager` and the estimator hold references to them.
  - After a calibration or class change, call `worker.calibration_changed()` / `classes_changed()`. The worker applies these at the next frame.
- **Rendering uses QPainter on QImage**, not `cv2.putText`, because OpenCV cannot draw Vietnamese diacritics. It runs in the worker thread. Use `bgr_to_qimage` / `qimage_to_bgr` (Format_BGR888, stride-aware) to convert; recording writes `qimage_to_bgr(overlay)`. Headless use needs a `QGuiApplication` for fonts (see smoke_test).
- **Sources** (`sources.py`):
  - `VideoFileSource` paces playback to wall-clock and drops frames when behind (`realtime_playback`); call `restart_clock()` after a pause.
  - `CameraSource` uses a grabber thread and always returns the newest frame.
  - Image files are read with `np.fromfile` + `cv2.imdecode` because the project path contains non-ASCII characters ("Đồ án") and `cv2.imread` fails on it. Use the same trick for any new image I/O.
- **Worker lifecycle** (`gui/main_window.py`): `stop()` is synchronous (it waits, then calls `_on_finished(w)`). The finished handler only clears `self.worker` if it matches, so late signals from an old thread are ignored.
- **Weights:** `models/best.pt` (custom), falling back to `models/yolo11n.pt` (COCO), falling back to an Ultralytics auto-download. Device `auto` means CUDA `"0"` if available. Don't pass `half=` to predict/track: the installed Ultralytics has deprecated it.

## Accuracy caveats (from README)

- Distances are only meaningful after IPM calibration for the actual camera: "📐 Căn chỉnh camera" dialog, 4 points on lane edges, VN expressway lane = 3.75 m. Defaults are a guess.
- IPM assumes a flat road, and error grows sharply beyond about 80–100 m.
- Ego speed is manual (slider or AI chat); there is no GPS/OBD input.
