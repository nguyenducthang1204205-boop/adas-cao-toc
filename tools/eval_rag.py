"""
Đánh giá bộ truy xuất tri thức của Trợ lý An toàn (adas/assistant/rag.py).

    python tools/eval_rag.py

Đọc tools/danh_gia_rag/bo_cau_hoi_phat_trien.json (dùng để chỉnh từ khóa) và bo_cau_hoi_kiem_tra.json
(bộ kiểm tra độc lập, không dùng để chỉnh), so 3 cấu hình tách từ (unigram / + bigram / + token có dấu),
đo Recall@1, Recall@3, MRR trên câu trong phạm vi, tỉ lệ từ chối đúng câu ngoài phạm vi,
tỉ lệ trả lời đúng (đoạn đầu đủ điểm và đúng), và thời gian mỗi truy vấn; quét ngưỡng độ phủ.
Kết quả: outputs/rag/ket_qua.json + ket_qua.md.
"""

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from adas.assistant import rag  # noqa: E402
from adas.assistant.rag import KnowledgeBase  # noqa: E402
from adas.paths import KB_PATH  # noqa: E402

OUT = ROOT / "outputs" / "rag"
QUESTIONS = ROOT / "tools" / "danh_gia_rag"
CONFIGS = [("Unigram", dict(bigrams=False, marked=False)),
           ("Unigram + bigram", dict(bigrams=True, marked=False)),
           ("Unigram + bigram + token có dấu", dict(bigrams=True, marked=True))]
COVERAGES = [0.3, 0.4, 0.5, 0.55, 0.6, 0.7]


def evaluate(kb, questions, min_cov):
    inscope = [q for q in questions if q["dung"]]
    outscope = [q for q in questions if not q["dung"]]
    r1 = r3 = mrr = correct = accepted = 0.0
    for q in inscope:
        hits = kb.search(q["q"], k=3)
        ids = [h.chunk.id for h in hits]
        rank = next((i + 1 for i, c in enumerate(ids) if c in q["dung"]), None)
        r1 += rank == 1
        r3 += rank is not None
        mrr += 1.0 / rank if rank else 0.0
        ok = bool(hits) and hits[0].score >= rag.MIN_SCORE and hits[0].coverage >= min_cov
        accepted += ok
        correct += ok and rank == 1
    rejected = 0
    for q in outscope:
        hits = kb.search(q["q"], k=1)
        rejected += not (hits and hits[0].score >= rag.MIN_SCORE and hits[0].coverage >= min_cov)
    n = len(inscope)
    return {"recall_1": r1 / n, "recall_3": r3 / n, "mrr": mrr / n, "tra_loi": accepted / n,
            "tra_loi_dung": correct / n, "tra_loi_sai": (accepted - correct) / n, "tu_choi_dung": rejected / len(outscope),
            "n_trong": n, "n_ngoai": len(outscope)}


SETS = [("phat_trien", "Bộ phát triển (dùng để chỉnh từ khóa)"), ("kiem_tra", "Bộ kiểm tra độc lập")]


def pct(v):
    return f"{v * 100:.1f}".replace(".", ",") + " %"


def num(v, fmt):
    return format(v, fmt).replace(".", ",")


def run_set(key, questions):
    results = []
    for name, kw in CONFIGS:
        kb = KnowledgeBase.load(KB_PATH, **kw)
        t0 = time.perf_counter()
        for _ in range(20):
            for q in questions:
                kb.search(q["q"])
        ms = (time.perf_counter() - t0) * 1000 / (20 * len(questions))
        sweep = {f"{c:.2f}": evaluate(kb, questions, c) for c in COVERAGES}
        results.append({"cau_hinh": name, "ms_moi_truy_van": ms, "so_doan": len(kb.chunks),
                        "theo_do_phu": sweep, "mac_dinh": evaluate(kb, questions, rag.MIN_COVERAGE)})
    kb = KnowledgeBase.load(KB_PATH)
    misses = []
    for q in questions:
        hits = kb.search(q["q"], k=3)
        top = hits[0] if hits else None
        ok_top = bool(top) and top.relevant
        if (q["dung"] and not (ok_top and top.chunk.id in q["dung"])) or (not q["dung"] and ok_top):
            misses.append({"q": q["q"], "dung": q["dung"],
                           "top": [(h.chunk.id, round(h.score, 2), round(h.coverage, 2)) for h in hits]})
    return results, misses


def main():
    report, lines = {}, ["# Đánh giá truy xuất tri thức (Trợ lý An toàn)", "",
                         f"Ngưỡng: BM25 ≥ {num(rag.MIN_SCORE, '.1f')}, độ phủ ≥ {num(rag.MIN_COVERAGE, '.2f')}."]
    for key, title in SETS:
        data = json.loads((QUESTIONS / f"bo_cau_hoi_{key}.json").read_text(encoding="utf-8"))
        results, misses = run_set(key, data["cau_hoi"])
        report[key] = {"cau_hinh": results, "cau_sai": misses}
        m0 = results[0]["mac_dinh"]
        lines += ["", f"## {title}", "",
                  f"{m0['n_trong']} câu trong phạm vi, {m0['n_ngoai']} câu ngoài phạm vi, "
                  f"{results[0]['so_doan']} đoạn tri thức.", "",
                  "| Cấu hình | Recall@1 | Recall@3 | MRR | Trả lời đúng | Từ chối đúng (ngoài phạm vi) | ms/truy vấn |",
                  "|---|---|---|---|---|---|---|"]
        for r in results:
            m = r["mac_dinh"]
            lines.append(f"| {r['cau_hinh']} | {pct(m['recall_1'])} | {pct(m['recall_3'])} | {num(m['mrr'], '.3f')} | "
                         f"{pct(m['tra_loi_dung'])} | {pct(m['tu_choi_dung'])} | {num(r['ms_moi_truy_van'], '.2f')} |")
        lines += ["", "Quét ngưỡng độ phủ (cấu hình đầy đủ):", "",
                  "| Độ phủ ≥ | Trả lời (trong phạm vi) | Trả lời đúng | Trả lời sai | Từ chối đúng |", "|---|---|---|---|---|"]
        for c, m in results[-1]["theo_do_phu"].items():
            lines.append(f"| {c.replace('.', ',')} | {pct(m['tra_loi'])} | {pct(m['tra_loi_dung'])} | "
                         f"{pct(m['tra_loi_sai'])} | {pct(m['tu_choi_dung'])} |")
        lines += ["", f"Câu sai ở cấu hình đầy đủ: {len(misses)}", ""]
        for m in misses:
            lines.append(f"- \"{m['q']}\" (đúng: {', '.join(m['dung']) or 'ngoài phạm vi'}) -> {m['top']}")

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "ket_qua.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / "ket_qua.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
