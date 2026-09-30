"""
Trợ lý AI tư vấn ngưỡng khoảng cách an toàn.

Người dùng mô tả tình huống bằng ngôn ngữ tự nhiên (tốc độ, thời tiết, mặt đường,
tải trọng, tình trạng tài xế...). Trợ lý trả về:
  - Lời khuyên ngắn gọn bằng tiếng Việt
  - Bộ tham số SafetyPolicy mới (time gap, hệ số thời tiết, ngưỡng TTC...)
  - Tốc độ xe nếu người dùng có nhắc tới

Hai chế độ:
  - Claude (Anthropic API) với structured output -> JSON đúng schema
  - Offline (luật từ khóa) khi không có API key / mất mạng
Trợ lý KHÔNG nằm trong vòng lặp xử lý từng khung hình: nó chỉ cập nhật tham số,
còn việc so sánh khoảng cách với ngưỡng vẫn chạy cục bộ theo thời gian thực.
"""

import json
import re
import unicodedata
from dataclasses import asdict, dataclass, replace
from typing import List, Optional

from .config import AssistantConfig, SafetyPolicy
from .safety import MODIFIERS, ROAD_CONDITIONS, compute_thresholds, condition_policy

# Giới hạn hợp lệ cho từng tham số (kẹp giá trị AI trả về để đảm bảo an toàn)
LIMITS = {
    "time_gap_s": (2.0, 6.0),          # không thấp hơn quy tắc 2 giây
    "weather_factor": (1.0, 3.0),      # không bao giờ nhỏ hơn bảng quy định khô ráo
    "danger_ratio": (0.3, 0.8),
    "min_distance_m": (3.0, 20.0),
    "ttc_warning_s": (2.0, 8.0),
    "ttc_danger_s": (1.0, 4.0),
    "road_mu": (0.1, 0.9),
    "visibility_m": (0.0, 1000.0),
}

# Mô hình hỗ trợ tự chuyển sang mô hình dự phòng khi bị bộ lọc an toàn từ chối
FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1"}

_COND_TABLE = "\n".join(
    f"- {c.name}: weather_factor {c.factor}, road_mu {c.mu}, ttc {c.ttc_warning_s}/{c.ttc_danger_s} s"
    for c in ROAD_CONDITIONS.values())
_MOD_TABLE = "\n".join(f"- {label}: nhân thêm ×{mul}" for label, mul in MODIFIERS.values())

SYSTEM_PROMPT = f"""Bạn là Trợ lý An toàn trong phần mềm ADAS cảnh báo khoảng cách giữa các phương tiện trên đường cao tốc Việt Nam. Phần mềm dùng camera hành trình + YOLOv11 + IPM để đo khoảng cách (mét) tới xe phía trước và cảnh báo tài xế.

Nhiệm vụ: dựa trên mô tả của tài xế (tốc độ, thời tiết, mặt đường, ánh sáng, tải trọng xe, tình trạng tài xế...), đề xuất tham số ngưỡng cảnh báo và giải thích ngắn gọn.

QUY ĐỊNH (mặt đường khô ráo, khoảng cách an toàn tối thiểu theo tốc độ lưu hành):
- 60 km/h: 35 m; trên 60 đến 80 km/h: 55 m; trên 80 đến 100 km/h: 70 m; trên 100 đến 120 km/h: 100 m.
- Dưới 60 km/h: người lái chủ động giữ khoảng cách phù hợp với xe liền trước theo mật độ và tình hình giao thông (phần mềm ước tính bằng quy tắc time_gap_s giây, mặc định 2 s).
- Khi trời mưa, sương mù, mặt đường trơn, thiếu sáng...: phải giữ khoảng cách LỚN HƠN bảng trên (quy định không nêu con số cụ thể).

Cách phần mềm tính (v: tốc độ xe chủ):
- base = bảng quy định (V >= 60) hoặc v·time_gap_s (V < 60), tối thiểu min_distance_m.
- safe_m = base × weather_factor -> dưới ngưỡng: CẢNH BÁO. danger_m = max(min_distance_m, safe_m × danger_ratio) -> NGUY HIỂM.
- TTC < ttc_warning_s -> CẢNH BÁO; < ttc_danger_s -> NGUY HIỂM.
- Nếu visibility_m > 0: phần mềm khuyến nghị tốc độ tối đa để quãng đường dừng (phản xạ 1,5 s + phanh v²/(2·road_mu·g)) không vượt tầm nhìn.

Bảng ước tính cho điều kiện bất lợi (hệ số ≈ 0,7/μ theo vật lý phanh) - hãy bám sát bảng này:
{_COND_TABLE}
Yếu tố cộng thêm (nhân dồn, tổng weather_factor tối đa 3.0):
{_MOD_TABLE}

Phạm vi hợp lệ: time_gap_s 2-6 (giữ 2.0 trừ khi có lý do); weather_factor 1.0-3.0; danger_ratio 0.3-0.8 (mặc định 0.5); min_distance_m 3-20; ttc_warning_s 2-8; ttc_danger_s 1-4 và nhỏ hơn ttc_warning_s; road_mu 0.1-0.9; visibility_m 0 (không hạn chế) hoặc tầm nhìn tài xế nêu (m).

Quy tắc trả lời:
- reply: tiếng Việt, tối đa 4 câu, nêu khoảng cách an toàn cụ thể (mét) ở tốc độ hiện tại, và tốc độ khuyến nghị nếu tầm nhìn hạn chế.
- condition: mô tả ngắn điều kiện hiện tại (vd: "Mưa to, mặt đường đọng nước").
- speed_kmh: tốc độ nếu tài xế có nêu, nếu không thì -1.
- use_legal_table luôn là true.
- Nếu tài xế chỉ hỏi thông tin, không đổi điều kiện: giữ nguyên tham số hiện tại.
- Không bao giờ đề xuất tham số làm giảm an toàn so với quy định/điều kiện thực tế chỉ vì tài xế muốn ít bị cảnh báo."""

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {"type": "string"},
        "condition": {"type": "string"},
        "time_gap_s": {"type": "number"},
        "weather_factor": {"type": "number"},
        "danger_ratio": {"type": "number"},
        "min_distance_m": {"type": "number"},
        "ttc_warning_s": {"type": "number"},
        "ttc_danger_s": {"type": "number"},
        "use_legal_table": {"type": "boolean"},
        "road_mu": {"type": "number"},
        "visibility_m": {"type": "number"},
        "speed_kmh": {"type": "number"},
    },
    "required": ["reply", "condition", "time_gap_s", "weather_factor", "danger_ratio",
                 "min_distance_m", "ttc_warning_s", "ttc_danger_s", "use_legal_table",
                 "road_mu", "visibility_m", "speed_kmh"],
    "additionalProperties": False,
}


@dataclass
class AssistantResult:
    reply: str
    policy: SafetyPolicy
    speed_kmh: Optional[float]
    source: str                   # "Claude" | "Offline"
    note: str = ""                # Ghi chú kỹ thuật (vd: lý do chuyển sang offline)


def clamp_policy(p: SafetyPolicy) -> SafetyPolicy:
    values = {}
    for k, (lo, hi) in LIMITS.items():
        values[k] = float(min(max(getattr(p, k), lo), hi))
    if values["ttc_danger_s"] >= values["ttc_warning_s"]:
        values["ttc_danger_s"] = max(1.0, values["ttc_warning_s"] - 1.0)
    return replace(p, **values)


class SafetyAssistant:
    MAX_HISTORY_TURNS = 8

    def __init__(self, cfg: AssistantConfig, api_key: Optional[str] = None):
        self.cfg = cfg
        self.api_key = api_key
        self.history: List[dict] = []
        self._client = None

    def set_api_key(self, key: Optional[str]) -> None:
        self.api_key = key or None
        self._client = None

    def clear_history(self) -> None:
        self.history.clear()

    # ------------------------------------------------------------------

    def ask(self, message: str, policy: SafetyPolicy, speed_kmh: float,
            scene: str = "") -> AssistantResult:
        if self.cfg.use_cloud:
            try:
                return self._ask_claude(message, policy, speed_kmh, scene)
            except Exception as e:  # mạng, API key, SDK... -> dùng offline
                result = offline_advice(message, policy, speed_kmh)
                result.note = f"Không gọi được Claude ({_short_error(e)}) - dùng tư vấn offline."
                return result
        return offline_advice(message, policy, speed_kmh)

    def _get_client(self):
        if self._client is None:
            import anthropic
            self._client = (anthropic.Anthropic(api_key=self.api_key, timeout=45.0)
                            if self.api_key else anthropic.Anthropic(timeout=45.0))
        return self._client

    def _ask_claude(self, message: str, policy: SafetyPolicy, speed_kmh: float,
                    scene: str) -> AssistantResult:
        client = self._get_client()
        thr = compute_thresholds(speed_kmh, policy)
        context = (
            f"[Trạng thái hệ thống]\n"
            f"Tốc độ xe chủ: {speed_kmh:.0f} km/h\n"
            f"Tham số hiện tại: {json.dumps(asdict(policy), ensure_ascii=False)}\n"
            f"Khoảng cách tối thiểu theo quy định (khô ráo): "
            f"{f'{thr.legal_m:.0f} m' if thr.legal_m is not None else 'dưới 60 km/h - tài xế tự chủ động'}\n"
            f"Ngưỡng hiện tại: cảnh báo < {thr.safe_m:.1f} m, nguy hiểm < {thr.danger_m:.1f} m\n"
            f"{scene}\n\n[Tài xế]\n{message}"
        )
        messages = self.history + [{"role": "user", "content": context}]
        model = self.cfg.model
        output_config = {"format": {"type": "json_schema", "schema": RESPONSE_SCHEMA}}
        if not model.startswith("claude-haiku"):
            output_config["effort"] = "low"   # Haiku 4.5 không nhận tham số effort
        request = dict(
            model=model,
            max_tokens=4000,
            system=SYSTEM_PROMPT,
            messages=messages,
            output_config=output_config,
        )

        response = None
        if model in FALLBACK_MODELS:
            try:
                # Tự chuyển sang mô hình dự phòng nếu yêu cầu bị bộ lọc an toàn từ chối
                response = client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **request)
            except TypeError:
                pass  # SDK cũ chưa hỗ trợ tham số `fallbacks`
        if response is None:
            response = client.messages.create(**request)

        if response.stop_reason == "refusal":
            raise RuntimeError("Claude từ chối yêu cầu")
        text = next(b.text for b in response.content if b.type == "text")
        data = json.loads(text)

        new_policy = clamp_policy(SafetyPolicy(
            time_gap_s=data["time_gap_s"],
            weather_factor=data["weather_factor"],
            danger_ratio=data["danger_ratio"],
            min_distance_m=data["min_distance_m"],
            ttc_warning_s=data["ttc_warning_s"],
            ttc_danger_s=data["ttc_danger_s"],
            use_legal_table=True,  # luôn tuân thủ bảng quy định, AI chỉ được tăng thêm
            condition=data["condition"].strip() or policy.condition,
            road_mu=data["road_mu"],
            visibility_m=data["visibility_m"],
        ))
        speed = data["speed_kmh"]
        speed = float(speed) if speed and 0 < speed <= 200 else None

        self.history += [{"role": "user", "content": context},
                         {"role": "assistant", "content": text}]
        self.history = self.history[-2 * self.MAX_HISTORY_TURNS:]
        return AssistantResult(reply=data["reply"].strip(), policy=new_policy,
                               speed_kmh=speed, source="Claude")


def _short_error(e: Exception) -> str:
    name = type(e).__name__
    if name == "AuthenticationError" or "api_key" in str(e).lower() or "auth" in str(e).lower():
        return "chưa cấu hình API key hợp lệ"
    if name in ("APIConnectionError", "APITimeoutError"):
        return "lỗi kết nối mạng"
    if name == "ModuleNotFoundError":
        return "chưa cài thư viện anthropic"
    return name


# ----------------------------------------------------------------------
# Bộ tư vấn offline (luật từ khóa)
# ----------------------------------------------------------------------

def _fold(text: str) -> str:
    """Chữ thường, bỏ dấu tiếng Việt (đ -> d) để hiểu cả câu gõ không dấu: "troi mua to"."""
    text = text.lower().replace("đ", "d")
    return "".join(ch for ch in unicodedata.normalize("NFD", text) if unicodedata.category(ch) != "Mn")


# Mỗi mục: (khóa, cụm từ, từ đơn). Cụm từ dùng cho cả câu có dấu lẫn không dấu. Từ đơn chỉ dùng
# khi câu có dấu, vì bỏ dấu sẽ trùng từ khác: mù/mưa -> "mu", mệt/mét -> "met", tối/tôi -> "toi",
# bão/báo -> "bao".
# Thứ tự ưu tiên: điều kiện nặng nhất được nhận trước. "Hết mưa" đứng đầu vì chứa chữ "mưa".
_CONDITION_PATTERNS = [
    ("dry", r"hết mưa|tạnh mưa|mưa tạnh|đã tạnh|trời tạnh|hết sương|tan sương|trời quang|"
            r"khô ráo|đường khô|trời nắng|nắng ráo|thời tiết tốt|trời đẹp|bình thường|"
            r"đặt lại|mặc định|reset|khôi phục", r"tạnh"),
    ("slippery", r"trơn trượt|đường trơn|mặt đường trơn|trơn lắm|rất trơn|dầu loang|dầu nhớt|tràn dầu|"
                 r"lầy lội|đường bùn|bùn đất|có bùn|đá sỏi|đường sỏi|có sỏi|băng giá|đóng băng",
     r"\btrơn\b|\bbùn\b|\bsỏi\b|\bcát\b"),
    ("heavy_rain", r"mưa (to|lớn|nặng hạt|rất to|xối xả|như trút|rào|dông|giông|bão)|mưa bão|trời bão|"
                   r"có bão|gió bão|giông bão|dông bão|có giông|có dông|đọng nước|ngập nước|"
                   r"nước lênh láng|trắng xóa", r"\bbão\b|\bgiông\b|\bdông\b|\bngập\b"),
    ("fog", r"sương mù|sương dày|có sương|nhiều sương|sương xuống|sương đêm|mù mịt|mù dày|trời mù|"
            r"tầm nhìn (kém|hạn chế|thấp|xấu|ngắn)|khói bụi|khói mù|nhiều khói|bụi mù|"
            r"không nhìn rõ|nhìn không rõ|nhìn mờ|mờ mịt", r"\bsương\b|\bmù\b|\bkhói\b|\bmờ\b"),
    ("wet", r"mưa|ướt|lất phất", ""),
]
_MODIFIER_PATTERNS = [
    ("night", r"ban đêm|buổi tối|trời tối|tối rồi|lúc tối|tối nay|đêm nay|đêm khuya|nửa đêm|"
              r"chạy đêm|lái đêm|thiếu sáng|không có đèn|đèn đường tắt|chạng vạng|hoàng hôn",
     r"\bđêm\b|\btối\b"),
    ("heavy_vehicle", r"tải nặng|chở nặng|quá tải|đầy hàng|chở hàng|chở khách|lái xe tải|lái xe khách|"
                      r"lái xe buýt|lái container|kéo container|chở container|lái xe đầu kéo|"
                      r"chạy xe tải|chạy xe khách|xe tôi (là|chở)", ""),
    ("tired", r"mệt mỏi|thấy mệt|hơi mệt|rất mệt|đang mệt|mệt quá|bị mệt|buồn ngủ|mỏi mắt|lái lâu|"
              r"thiếu ngủ|ngủ gật|díp mắt|uể oải", r"\bmệt\b|\bmỏi\b"),
]


def _compile(patterns):
    """-> [(khóa, regex cho câu có dấu, regex cho câu không dấu)]. Khớp trọn từ: "trời mù" ≠ "trời mưa"."""
    return [(k, re.compile(rf"\b(?:{phrases})\b" + (f"|{short}" if short else "")),
             re.compile(rf"\b(?:{_fold(phrases)})\b"))
            for k, phrases, short in patterns]


_CONDITION_RE = _compile(_CONDITION_PATTERNS)
_MODIFIER_RE = _compile(_MODIFIER_PATTERNS)
# Các mẫu dưới đây chạy trên chữ đã bỏ dấu
_NOT_SPEED = r"(?!\s*(m\b|met|giay|s\b|phut))"
_SPEED_RE = re.compile(r"(\d{2,3})\s*(km/?h|kmh|km\b|cay so|cay\b)|"
                       r"(toc do|chay|di|dang o|vuot|dat)\s*(khoang|tam|khong qua|duoi|tren)?\s*(\d{2,3})\b"
                       + _NOT_SPEED)
_VISIBILITY_RE = re.compile(r"(tam nhin|nhin (xa|thay|duoc)|thay duoc|chi thay)[^\d]{0,20}(\d{1,4})\s*m\b")
_HELP_RE = re.compile(_fold(r"giúp|hướng dẫn|làm (sao|gì|được gì)|biết gì|hiểu gì|xin chào|chào bạn|"
                            r"\bchào\b|hello|\bhi\b"))
_LAW_RE = re.compile(_fold(r"quy định|luật|thông tư|bộ gtvt|bảng khoảng cách|bao nhiêu mét|bao xa"))

HELP_TEXT = ("Tôi là trợ lý offline, không cần Internet. Hãy mô tả tình huống, ví dụ: "
             "\"trời mưa to\", \"sương mù tầm nhìn 80 m\", \"đường trơn do dầu loang\", "
             "\"lái ban đêm, chở nặng\", \"tôi đang chạy 100 km/h\", \"đã tạnh mưa\". "
             "Có thể gõ không dấu. Tôi sẽ đổi ngưỡng cảnh báo cho phù hợp.")

LAW_TEXT = ("Quy định (đường khô ráo): 60 km/h → 35 m; trên 60–80 km/h → 55 m; trên 80–100 km/h → 70 m; "
            "trên 100–120 km/h → 100 m. Dưới 60 km/h tài xế tự chủ động giữ khoảng cách phù hợp. "
            "Khi mưa, sương mù, đường trơn phải giữ khoảng cách lớn hơn.")


def _current_condition_key(policy: SafetyPolicy) -> str:
    """Suy ra điều kiện mặt đường đang áp dụng từ hệ số bám (để giữ nguyên khi chỉ đổi yếu tố khác)."""
    return min(ROAD_CONDITIONS.values(), key=lambda c: abs(c.mu - policy.road_mu)).key


def _parse_speed(text: str) -> Optional[float]:
    for m in _SPEED_RE.finditer(text):
        v = int(m.group(1) or m.group(5))
        if 10 <= v <= 200:
            return float(v)
    return None


def offline_advice(message: str, policy: SafetyPolicy, speed_kmh: float) -> AssistantResult:
    raw = unicodedata.normalize("NFC", message.lower())
    text = _fold(message)
    has_marks = text != raw.replace("đ", "d")   # người dùng có gõ dấu không
    speed = _parse_speed(text)
    v = speed if speed is not None else speed_kmh

    def found(marked_re, plain_re):
        return marked_re.search(raw) if has_marks else plain_re.search(text)

    cond_key = next((k for k, m_re, p_re in _CONDITION_RE if found(m_re, p_re)), None)
    mods = [k for k, m_re, p_re in _MODIFIER_RE if found(m_re, p_re)]
    vis_m = _VISIBILITY_RE.search(text)
    if vis_m and cond_key in (None, "dry"):
        cond_key = "fog"  # chỉ nêu tầm nhìn -> coi là tầm nhìn hạn chế
    visibility = float(vis_m.group(3)) if vis_m else (policy.visibility_m if cond_key in (None, "fog") else 0.0)

    changed = cond_key is not None or mods or vis_m
    if changed:
        key = cond_key or _current_condition_key(policy)
        if key == "fog" and not visibility:
            visibility = 100.0  # sương mù chưa rõ tầm nhìn -> giả định 100 m
        p = condition_policy(key, mods, visibility, base=policy)
    else:
        p = replace(policy)

    p = clamp_policy(p)
    thr = compute_thresholds(v, p)
    parts = []
    if not changed and speed is None:
        # Không nhận ra tình huống nào: trả lời câu hỏi quy định / hướng dẫn cách dùng
        if _LAW_RE.search(text):
            parts.append(LAW_TEXT)
        elif _HELP_RE.search(text):
            parts.append(HELP_TEXT)
        else:
            parts.append("Tôi chưa nhận ra tình huống trong câu này nên giữ nguyên ngưỡng. " + HELP_TEXT)
    if changed:
        cond = ROAD_CONDITIONS[_current_condition_key(p)]
        parts.append(f"Điều kiện: {p.condition.lower()}.")
        if p.weather_factor > 1.0:
            parts.append(f"Quy định yêu cầu giữ khoảng cách lớn hơn khi đường khô; ước tính "
                         f"×{p.weather_factor:.2f} so với bảng. {cond.advice}")
        else:
            parts.append(cond.advice)
    if thr.legal_m is not None:
        parts.append(f"Ở {v:.0f} km/h, quy định (đường khô) tối thiểu {thr.legal_m:.0f} m → "
                     f"hãy giữ ≥ {thr.safe_m:.0f} m (dưới {thr.danger_m:.0f} m là nguy hiểm).")
    else:
        parts.append(f"Dưới 60 km/h, quy định để tài xế tự chủ động giữ khoảng cách; ước tính theo quy tắc "
                     f"{p.time_gap_s:.0f} giây: ≥ {thr.safe_m:.0f} m ở {v:.0f} km/h.")
    if thr.over_speed_limit:
        parts.append("Lưu ý: tốc độ vượt mức tối đa 120 km/h trên cao tốc.")
    if thr.recommended_speed_kmh is not None:
        parts.append(f"Với tầm nhìn khoảng {p.visibility_m:.0f} m, không nên chạy quá "
                     f"{thr.recommended_speed_kmh:.0f} km/h để kịp dừng xe.")
    return AssistantResult(reply=" ".join(parts), policy=p, speed_kmh=speed, source="Offline")
