"""
Đánh giá độ đúng tham số của trợ lý offline trên bộ câu có đáp án (tools/danh_gia_rag/bo_cau_dieu_kien.json):
điều kiện đường, các yếu tố cộng thêm, tốc độ đọc được trong câu, tầm nhìn và hệ số cuối cùng.
Bộ câu soạn trước và không dùng để chỉnh luật. Kết quả -> outputs/rag/tro_ly_dieu_kien.md (+ .json).

    python tools/eval_assistant.py
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from adas.alert.thresholds import MAX_FACTOR, MODIFIERS, ROAD_CONDITIONS, condition_policy  # noqa: E402
from adas.assistant.offline import _current_condition_key, offline_advice  # noqa: E402
from adas.config import SafetyPolicy  # noqa: E402


def pct(a, n):
    return f"{100 * a / n:.1f}".replace(".", ",")

SET = ROOT / "tools" / "danh_gia_rag" / "bo_cau_dieu_kien.json"
OUT = ROOT / "outputs" / "rag"
MOD_NAMES = {name: k for k, (name, _) in MODIFIERS.items()}


def expected_factor(c):
    f = ROAD_CONDITIONS[c["cond"]].factor
    for m in c["mods"]:
        f *= MODIFIERS[m][1]
    return round(min(f, MAX_FACTOR), 2)


def got_mods(policy):
    """Các yếu tố cộng thêm suy ra từ tên điều kiện mà condition_policy ghép (vd 'Mưa to · Ban đêm...')."""
    return sorted(k for name, k in MOD_NAMES.items() if name.lower() in policy.condition.lower())


def main():
    data = json.loads(SET.read_text(encoding="utf-8"))["cau"]
    rows, fields = [], ("cond", "mods", "speed", "visibility", "factor")
    for c in data:
        base = condition_policy(c["base"], []) if c.get("base") else SafetyPolicy()
        r = offline_advice(c["text"], base, 80.0)
        p = r.policy
        vis_exp = c["visibility"] if c["visibility"] is not None else (100.0 if c["cond"] == "fog" else 0.0)
        ok = {
            "cond": _current_condition_key(p) == c["cond"],
            "mods": got_mods(p) == sorted(c["mods"]),
            "speed": (r.speed_kmh is None and c["speed"] is None) or
                     (r.speed_kmh is not None and c["speed"] is not None and abs(r.speed_kmh - c["speed"]) < 0.5),
            "visibility": abs(p.visibility_m - vis_exp) < 0.5,
            "factor": abs(p.weather_factor - expected_factor(c)) < 1e-6,
        }
        rows.append(dict(id=c["id"], text=c["text"], nhom=c["nhom"], ok=ok, all=all(ok.values()),
                         got=dict(cond=_current_condition_key(p), mods=got_mods(p), speed=r.speed_kmh,
                                  visibility=p.visibility_m, factor=round(p.weather_factor, 4)),
                         exp=dict(cond=c["cond"], mods=c["mods"], speed=c["speed"], visibility=vis_exp,
                                  factor=round(expected_factor(c), 4))))
    groups = {"tu_khoa": "Cách nói có trong danh sách từ khóa", "dien_dat_khac": "Cách diễn đạt khác"}
    stats = {}
    for g in groups:
        rs = [r for r in rows if r["nhom"] == g]
        stats[g] = dict(n=len(rs), all=sum(r["all"] for r in rs), **{f: sum(r["ok"][f] for r in rs) for f in fields})

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "tro_ly_dieu_kien.json").write_text(json.dumps(dict(stats=stats, rows=rows), ensure_ascii=False,
                                                          indent=1), encoding="utf-8")
    names = dict(cond="Điều kiện đường", mods="Yếu tố cộng thêm", speed="Tốc độ trong câu",
                 visibility="Tầm nhìn", factor="Hệ số cuối cùng", all="Đúng mọi tham số")
    lines = ["# Độ đúng tham số của trợ lý offline", "",
             "| Tiêu chí | " + " | ".join(f"{groups[g]} ({stats[g]['n']} câu)" for g in groups) + " |",
             "|---|" + "---|" * len(groups)]
    for f in fields + ("all",):
        lines.append(f"| {names[f]} | " + " | ".join(
            f"{stats[g][f]}/{stats[g]['n']} ({pct(stats[g][f], stats[g]['n'])} %)" for g in groups) + " |")
    lines += ["", "## Câu sai", ""]
    for r in rows:
        if not r["all"]:
            bad = [f for f in fields if not r["ok"][f]]
            lines.append(f"- {r['id']} \"{r['text']}\": sai {', '.join(bad)}; "
                         f"ra {json.dumps({f: r['got'][f] for f in bad}, ensure_ascii=False)}, "
                         f"đúng {json.dumps({f: r['exp'][f] for f in bad}, ensure_ascii=False)}")
    (OUT / "tro_ly_dieu_kien.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
