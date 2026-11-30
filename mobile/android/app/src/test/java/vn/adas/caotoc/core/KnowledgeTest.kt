package vn.adas.caotoc.core

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import kotlin.math.abs

/**
 * Tra cứu tri thức (RAG offline): Kotlin phải tách từ, chấm BM25, tính độ phủ và ghép câu trả lời giống hệt
 * bản desktop. Fixture: python tools/make_mobile_fixtures.py --only rag -> rag_python.json.
 */
class KnowledgeTest {
    private fun resource(name: String) = javaClass.classLoader!!.getResourceAsStream(name)!!
        .use { String(it.readBytes(), Charsets.UTF_8) }

    /** Cơ sở tri thức trong assets của app (bản sao do make_mobile_fixtures.py chép từ assets/kb của desktop). */
    private fun kbJson(): String {
        val candidates = listOf("src/main/assets/kb/tri_thuc_an_toan.json", "app/src/main/assets/kb/tri_thuc_an_toan.json")
        val f = candidates.map { File(it) }.firstOrNull { it.exists() }
            ?: error("Không thấy assets/kb/tri_thuc_an_toan.json (thư mục chạy: ${File(".").absolutePath})")
        return f.readText(Charsets.UTF_8)
    }

    private fun strings(a: JSONArray) = List(a.length()) { a.getString(it) }

    @Test
    fun wordsLikePython() {
        assertEquals(listOf("trời", "mưa", "to", "100", "km", "h"), KnowledgeBase.words("Trời MƯA to, 100 km/h!"))
        assertEquals(listOf("x²", "1"), KnowledgeBase.words("x² + 1"))
        val nfd = java.text.Normalizer.normalize("vì sao", java.text.Normalizer.Form.NFD)
        assertEquals(listOf("vì", "sao"), KnowledgeBase.words(nfd)) // dấu rời (NFD) được ghép lại
    }

    @Test
    fun retrievalAndRepliesMatchPython() {
        val kb = KnowledgeBase.fromJson(kbJson())
        val ablation = mapOf(
            "unigram" to KnowledgeBase.fromJson(kbJson(), bigrams = false, marked = false),
            "bigram" to KnowledgeBase.fromJson(kbJson(), bigrams = true, marked = false),
        )
        val cases = JSONObject(resource("fixtures/rag_python.json")).getJSONArray("cases")
        assertTrue(cases.length() > 100)
        for (i in 0 until cases.length()) {
            val c = cases.getJSONObject(i)
            val q = c.getString("q")
            val (toks, keys) = kb.analyze(q)
            assertEquals("tokens \"$q\"", strings(c.getJSONArray("tokens")), toks)
            assertEquals("keys \"$q\"", strings(c.getJSONArray("keys")), keys)

            val hits = kb.search(q)
            val want = c.getJSONArray("hits")
            assertEquals("số kết quả \"$q\"", want.length(), hits.size)
            for (k in hits.indices) {
                val w = want.getJSONObject(k)
                assertEquals("hạng ${k + 1} \"$q\"", w.getString("id"), hits[k].chunk.id)
                assertTrue("điểm \"$q\"", abs(w.getDouble("score") - hits[k].score) <= 1e-9)
                assertTrue("độ phủ \"$q\"", abs(w.getDouble("coverage") - hits[k].coverage) <= 1e-9)
            }
            val abl = c.getJSONObject("ablation")
            for ((name, base) in ablation) {
                assertEquals("$name \"$q\"", strings(abl.getJSONArray(name)), base.search(q).map { it.chunk.id })
            }

            val replies = c.getJSONArray("replies")
            for (k in 0 until replies.length()) {
                val r = replies.getJSONObject(k)
                val speed = r.getDouble("speed")
                val why = "\"$q\" / $speed km/h"
                val adv = OfflineAssistant.advise(q, SafetyPolicy(), speed)
                assertEquals(why, r.getString("matched"), adv.matched)
                assertEquals(why, r.getString("basis"), adv.basis)
                val (reply, sources) = KnowledgeBase.composeReply(q, adv, hits)
                assertEquals(why, r.getString("reply"), reply)
                assertEquals(why, strings(r.getJSONArray("sources")), sources)
            }
        }
    }
}
