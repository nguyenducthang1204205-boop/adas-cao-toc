package vn.adas.caotoc.core

import org.json.JSONObject
import java.util.regex.Pattern
import kotlin.math.ln

/**
 * Tra cứu tri thức cho Trợ lý An toàn (RAG offline): port 1:1 của adas/assistant/rag.py.
 *
 * Luật từ khóa ([OfflineAssistant]) vẫn là bên duy nhất đổi tham số ngưỡng; phần này chỉ tìm đoạn tri thức
 * liên quan (BM25) để trả lời câu hỏi kiến thức và dẫn nguồn. Cơ sở tri thức là assets/kb/tri_thuc_an_toan.json,
 * bản sao của file gốc trên desktop (tools/make_mobile_fixtures.py chép sang). Kết quả giống bản desktop
 * (kiểm bằng fixture rag_python.json).
 */

data class KnowledgeChunk(
    val id: String,
    val group: String,
    val title: String,
    val text: String,
    val source: String,
    val keywords: String = "",
) {
    val citation: String get() = "$title ($source)"
}

data class KnowledgeHit(val chunk: KnowledgeChunk, val score: Double, val coverage: Double) {
    val relevant: Boolean get() = score >= KnowledgeBase.MIN_SCORE && coverage >= KnowledgeBase.MIN_COVERAGE
}

class KnowledgeBase(
    val chunks: List<KnowledgeChunk>,
    stopwords: List<String>,
    private val bigrams: Boolean = true,
    private val marked: Boolean = true,
) {
    private val stopMarked: Set<String>
    private val stopPlain: Set<String>
    private val tfs = ArrayList<Map<String, Int>>()
    private val lens = ArrayList<Int>()
    private val idf = HashMap<String, Double>()
    private val avg: Double
    private val idfUnknown: Double

    init {
        val sw = stopwords.map { nfcVi(it.lowercase()) }
        stopMarked = sw.toHashSet()
        stopPlain = sw.map { foldVi(it) }.toHashSet()
        val df = HashMap<String, Int>()
        for (c in chunks) {
            val text = (List(TITLE_WEIGHT) { c.title } + listOf(c.keywords, c.text, c.source)).joinToString(" ")
            val toks = analyze(text).first
            val tf = LinkedHashMap<String, Int>()
            for (t in toks) tf[t] = (tf[t] ?: 0) + 1
            for (t in tf.keys) df[t] = (df[t] ?: 0) + 1
            tfs += tf
            lens += toks.size
        }
        val n = chunks.size
        avg = if (n > 0) lens.sum().toDouble() / n else 1.0
        for ((t, d) in df) idf[t] = ln(1.0 + (n - d + 0.5) / (d + 0.5))
        idfUnknown = ln(1.0 + (n - 0.5) / 1.5)
    }

    /** (token để chấm BM25, khóa từ để tính độ phủ: "~từ có dấu" hoặc "từ bỏ dấu"). */
    fun analyze(text: String): Pair<List<String>, List<String>> {
        val tokens = ArrayList<String>()
        val keys = ArrayList<String>()
        var prev: String? = null
        for (w in words(text)) {
            val plain = foldVi(w)
            val hasMarks = plain != w.replace('đ', 'd')
            if (if (hasMarks) w in stopMarked else plain in stopPlain) {
                prev = null // từ dừng cắt bigram
                continue
            }
            tokens += plain
            if (bigrams && prev != null) tokens += prev + "_" + plain
            if (marked && hasMarks) {
                tokens += "~$w"
                keys += "~$w"
            } else {
                keys += plain
            }
            prev = plain
        }
        return tokens to keys
    }

    fun search(query: String, k: Int = 3): List<KnowledgeHit> {
        val (toks, keyList) = analyze(query)
        val terms = LinkedHashSet(toks).toList() // bỏ trùng, giữ thứ tự (cộng điểm theo thứ tự cố định)
        val keys = LinkedHashSet(keyList).toList()
        var total = 0.0
        for (t in keys) total += idf[t] ?: idfUnknown
        data class Scored(val s: Double, val i: Int, val cov: Double)
        val scored = ArrayList<Scored>()
        for (i in tfs.indices) {
            val tf = tfs[i]
            var s = 0.0
            var matched = 0.0
            val norm = K1 * (1.0 - B + B * lens[i] / avg)
            for (t in terms) {
                val f = tf[t] ?: continue
                s += idf.getValue(t) * f * (K1 + 1.0) / (f + norm)
            }
            for (t in keys) if (tf.containsKey(t)) matched += idf.getValue(t)
            if (s > 0.0) scored += Scored(s, i, if (total > 0.0) matched / total else 0.0)
        }
        return scored.sortedWith(compareBy<Scored>({ -it.s }, { it.i })).take(k)
            .map { KnowledgeHit(chunks[it.i], it.s, it.cov) }
    }

    fun byId(id: String): KnowledgeChunk? = chunks.firstOrNull { it.id == id }

    companion object {
        const val K1 = 1.5
        const val B = 0.75
        const val TITLE_WEIGHT = 2
        const val MIN_SCORE = 2.0
        const val MIN_COVERAGE = 0.55
        const val SECOND_RATIO = 0.8

        /** \b hiểu chữ Unicode như Python; Android ném lỗi với cờ này nên chỉ dùng khi biên dịch được (JVM). */
        private val REGEX_FLAGS = try {
            Pattern.compile("a", Pattern.UNICODE_CHARACTER_CLASS)
            Pattern.UNICODE_CHARACTER_CLASS
        } catch (_: IllegalArgumentException) {
            0
        }

        // Câu hỏi kiến thức (chạy trên chữ đã bỏ dấu)
        private val QUESTION_RE = Pattern.compile(
            "\\?|\\b(vi sao|tai sao|la gi|nghia la|nhu the nao|the nao|ra sao|bao nhieu|bao xa|" +
                "lam sao|lam the nao|co nen|duoc khong|o dau|cach nao|giai thich|tai sao lai)\\b", REGEX_FLAGS)

        fun fromJson(json: String, bigrams: Boolean = true, marked: Boolean = true): KnowledgeBase {
            val j = JSONObject(json)
            val arr = j.getJSONArray("chunks")
            val chunks = List(arr.length()) {
                val c = arr.getJSONObject(it)
                KnowledgeChunk(c.getString("id"), c.getString("nhom"), c.getString("tieu_de"), c.getString("noi_dung"),
                    c.getString("nguon"), c.optString("tu_khoa", ""))
            }
            val sw = j.optJSONArray("stopwords")
            val stop = if (sw == null) emptyList() else List(sw.length()) { sw.getString(it) }
            return KnowledgeBase(chunks, stop, bigrams, marked)
        }

        /** Các từ (dãy chữ/số liên tiếp) của chuỗi chữ thường, NFC; "chữ/số" như str.isalnum() của Python. */
        fun words(text: String): List<String> {
            val out = ArrayList<String>()
            val cur = StringBuilder()
            for (ch in nfcVi(text.lowercase())) {
                if (isAlnum(ch)) {
                    cur.append(ch)
                } else if (cur.isNotEmpty()) {
                    out += cur.toString()
                    cur.setLength(0)
                }
            }
            if (cur.isNotEmpty()) out += cur.toString()
            return out
        }

        private fun isAlnum(ch: Char): Boolean = Character.isLetter(ch) || when (Character.getType(ch).toByte()) {
            Character.DECIMAL_DIGIT_NUMBER, Character.LETTER_NUMBER, Character.OTHER_NUMBER -> true
            else -> false
        }

        fun isQuestion(message: String): Boolean = QUESTION_RE.matcher(foldVi(message)).find()

        /**
         * Ghép câu trả lời của luật với tri thức tìm được -> (câu trả lời, nguồn), giống compose_reply:
         * luật không nhận ra tình huống -> trả lời bằng tri thức (giữ câu ngưỡng khi hỏi quy định); luật đã đổi
         * điều kiện / nêu tốc độ -> giữ câu của luật, thêm tri thức nếu là câu hỏi; không đủ điểm -> giữ nguyên.
         */
        fun composeReply(message: String, result: AssistantResult, hits: List<KnowledgeHit>): Pair<String, List<String>> {
            val good = hits.filter { it.relevant }
            if (good.isEmpty()) return result.reply to emptyList()
            val used = arrayListOf(good[0].chunk)
            if (good.size > 1 && good[1].score >= SECOND_RATIO * good[0].score) used += good[1].chunk
            val knowledge = used.joinToString(" ") { it.text }
            val cites = used.map { it.citation }
            return when {
                result.matched == "none" || result.matched == "help" -> knowledge to cites
                result.matched == "law" -> "$knowledge ${result.basis}" to cites
                isQuestion(message) -> "${result.reply} $knowledge" to cites
                result.matched == "condition" -> result.reply to listOf(good[0].chunk.citation)
                else -> result.reply to emptyList()
            }
        }
    }
}
