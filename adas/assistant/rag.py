"""
Truy xuất tri thức cho Trợ lý An toàn (RAG offline): BM25 trên cơ sở tri thức tiếng Việt.

Nguyên tắc: luật từ khóa (offline.py) vẫn là bên duy nhất đổi tham số ngưỡng; phần này chỉ tìm
đoạn tri thức liên quan để trả lời câu hỏi kiến thức, dẫn nguồn, và làm ngữ cảnh cho Claude.

Tách từ (giống hệt app Android, core/Knowledge.kt; kiểm bằng fixture rag_python.json):
  - chữ thường + NFC, tách thành các "từ" là dãy chữ/số liên tiếp;
  - mỗi từ cho token bỏ dấu (đ -> d) + bigram với từ đứng trước (từ tiếng Việt nhiều âm tiết:
    "suong_mu", "khoang_cach"), và nếu từ có dấu thì thêm token có dấu "~mưa" để phân biệt
    các từ trùng nhau khi bỏ dấu (mưa/mua, tối/tôi);
  - bỏ từ dừng: từ có dấu xét theo dạng có dấu, từ không dấu xét theo dạng đã bỏ dấu.
Chấm điểm BM25 (k1 = 1,5, b = 0,75, idf = ln(1 + (N - df + 0,5)/(df + 0,5))).
Điểm BM25 tuyệt đối phụ thuộc độ dài câu hỏi, nên quyết định "có tri thức liên quan không" dùng
thêm độ phủ = tổng idf các từ của câu hỏi có trong đoạn / tổng idf mọi từ của câu hỏi; mỗi từ được
xét ở dạng có dấu nếu người dùng gõ dấu (để "phở" không khớp "phố"), ngược lại ở dạng bỏ dấu; từ
không có trong cơ sở tri thức lấy idf của từ chỉ xuất hiện ở 1 đoạn. Bigram chỉ giúp xếp hạng.
"""

import json
import math
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from adas.assistant.base import AssistantResult
from adas.assistant.offline import _fold

K1 = 1.5
B = 0.75
TITLE_WEIGHT = 2          # tiêu đề được lặp lại ngần này lần khi lập chỉ mục
MIN_SCORE = 2.0           # điểm BM25 tối thiểu của đoạn dùng được
MIN_COVERAGE = 0.55       # độ phủ tối thiểu (chọn trên bộ phát triển bằng tools/eval_rag.py)
SECOND_RATIO = 0.8        # thêm đoạn thứ hai nếu điểm >= 0,8 lần đoạn đầu

# Câu hỏi kiến thức (chạy trên chữ đã bỏ dấu)
_QUESTION_RE = re.compile(r"\?|\b(vi sao|tai sao|la gi|nghia la|nhu the nao|the nao|ra sao|bao nhieu|bao xa|"
                          r"lam sao|lam the nao|co nen|duoc khong|o dau|cach nao|giai thich|tai sao lai)\b")


@dataclass(frozen=True)
class Chunk:
    id: str
    group: str
    title: str
    text: str
    source: str
    keywords: str = ""

    @property
    def citation(self) -> str:
        return f"{self.title} ({self.source})"


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    score: float          # BM25
    coverage: float       # 0..1

    @property
    def relevant(self) -> bool:
        return self.score >= MIN_SCORE and self.coverage >= MIN_COVERAGE


def _words(text: str) -> List[str]:
    """Các từ (dãy chữ/số liên tiếp) của chuỗi chữ thường, NFC."""
    out, cur = [], []
    for ch in unicodedata.normalize("NFC", text.lower()):
        if ch.isalnum():
            cur.append(ch)
        elif cur:
            out.append("".join(cur))
            cur = []
    if cur:
        out.append("".join(cur))
    return out


def analyze(text: str, stop_marked: frozenset, stop_plain: frozenset,
            bigrams: bool = True, marked: bool = True) -> Tuple[List[str], List[str]]:
    """-> (token để chấm BM25, khóa từ để tính độ phủ: "~từ có dấu" hoặc "từ bỏ dấu")."""
    tokens: List[str] = []
    keys: List[str] = []
    prev: Optional[str] = None
    for w in _words(text):
        plain = _fold(w)
        has_marks = plain != w.replace("đ", "d")
        if (w in stop_marked) if has_marks else (plain in stop_plain):
            prev = None   # từ dừng cắt bigram ("khoảng cách [với] xe" không thành "cach_xe")
            continue
        tokens.append(plain)
        if bigrams and prev is not None:
            tokens.append(prev + "_" + plain)
        if marked and has_marks:
            tokens.append("~" + w)
            keys.append("~" + w)
        else:
            keys.append(plain)
        prev = plain
    return tokens, keys


def tokenize(text: str, stop_marked: frozenset, stop_plain: frozenset,
             bigrams: bool = True, marked: bool = True) -> List[str]:
    return analyze(text, stop_marked, stop_plain, bigrams, marked)[0]


class KnowledgeBase:
    def __init__(self, chunks: Sequence[Chunk], stopwords: Sequence[str],
                 bigrams: bool = True, marked: bool = True):
        self.chunks = list(chunks)
        self.bigrams, self.marked = bigrams, marked
        sw = [unicodedata.normalize("NFC", s.lower()) for s in stopwords]
        self.stop_marked = frozenset(sw)
        self.stop_plain = frozenset(_fold(s) for s in sw)
        self._tf: List[Dict[str, int]] = []
        self._len: List[int] = []
        df: Dict[str, int] = {}
        for c in self.chunks:
            text = " ".join([c.title] * TITLE_WEIGHT + [c.keywords, c.text, c.source])
            tf: Dict[str, int] = {}
            toks = self._tok(text)
            for t in toks:
                tf[t] = tf.get(t, 0) + 1
            for t in tf:
                df[t] = df.get(t, 0) + 1
            self._tf.append(tf)
            self._len.append(len(toks))
        n = len(self.chunks)
        self._avg = (sum(self._len) / n) if n else 1.0
        self._idf = {t: math.log(1.0 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}
        self._idf_unknown = math.log(1.0 + (n - 0.5) / 1.5)   # = idf của từ có df = 1

    def _tok(self, text: str) -> List[str]:
        return tokenize(text, self.stop_marked, self.stop_plain, self.bigrams, self.marked)

    def analyze(self, text: str) -> Tuple[List[str], List[str]]:
        return analyze(text, self.stop_marked, self.stop_plain, self.bigrams, self.marked)

    @classmethod
    def load(cls, path, **kw) -> "KnowledgeBase":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        chunks = [Chunk(c["id"], c["nhom"], c["tieu_de"], c["noi_dung"], c["nguon"], c.get("tu_khoa", ""))
                  for c in data["chunks"]]
        return cls(chunks, data.get("stopwords", []), **kw)

    def search(self, query: str, k: int = 3) -> List[Hit]:
        toks, keys = self.analyze(query)
        terms = list(dict.fromkeys(toks))   # bỏ trùng, giữ thứ tự (cộng điểm theo thứ tự cố định)
        keys = list(dict.fromkeys(keys))
        total = 0.0
        for t in keys:
            total += self._idf.get(t, self._idf_unknown)
        scored = []
        for i, tf in enumerate(self._tf):
            s, matched = 0.0, 0.0
            norm = K1 * (1.0 - B + B * self._len[i] / self._avg)
            for t in terms:
                f = tf.get(t)
                if f:
                    s += self._idf[t] * f * (K1 + 1.0) / (f + norm)
            for t in keys:
                if t in tf:
                    matched += self._idf[t]
            if s > 0.0:
                scored.append((-s, i, matched / total if total > 0.0 else 0.0))
        scored.sort()
        return [Hit(self.chunks[i], -ns, cov) for ns, i, cov in scored[:k]]

    def by_id(self, chunk_id: str) -> Optional[Chunk]:
        return next((c for c in self.chunks if c.id == chunk_id), None)


def is_question(message: str) -> bool:
    return _QUESTION_RE.search(_fold(message)) is not None


def compose_reply(message: str, result: AssistantResult, hits: Sequence[Hit]) -> Tuple[str, List[str]]:
    """
    Ghép câu trả lời của luật với tri thức tìm được -> (câu trả lời, nguồn).
      - luật không nhận ra tình huống (none/help/law): trả lời bằng tri thức, giữ câu ngưỡng
        hiện tại khi người dùng hỏi quy định;
      - luật đã đổi điều kiện / nêu tốc độ: giữ nguyên câu của luật, thêm tri thức nếu là câu hỏi;
      - không có đoạn nào đủ điểm: giữ nguyên câu trả lời gốc.
    """
    good = [h for h in hits if h.relevant]
    if not good:
        return result.reply, []
    used = [good[0].chunk]
    if len(good) > 1 and good[1].score >= SECOND_RATIO * good[0].score:
        used.append(good[1].chunk)
    knowledge = " ".join(c.text for c in used)
    if result.matched in ("none", "help"):
        return knowledge, [c.citation for c in used]
    if result.matched == "law":
        return knowledge + " " + result.basis, [c.citation for c in used]
    if is_question(message):
        return result.reply + " " + knowledge, [c.citation for c in used]
    if result.matched == "condition":
        return result.reply, [good[0].chunk.citation]   # căn cứ cho điều kiện vừa áp dụng
    return result.reply, []
