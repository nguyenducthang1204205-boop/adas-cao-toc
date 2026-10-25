package vn.adas.caotoc

import android.app.Application
import vn.adas.caotoc.data.SettingsStore
import vn.adas.caotoc.data.ViolationLog

/** Đối tượng sống suốt tiến trình: kho cài đặt và nhật ký vi phạm (dùng chung cho mọi màn hình). */
class AdasApp : Application() {
    lateinit var settings: SettingsStore
        private set
    lateinit var violations: ViolationLog
        private set

    override fun onCreate() {
        super.onCreate()
        settings = SettingsStore(this)
        violations = ViolationLog(this)
    }
}
