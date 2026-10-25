package vn.adas.caotoc

import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import vn.adas.caotoc.ui.benchmark.BenchmarkScreen
import vn.adas.caotoc.ui.calibration.CalibrationScreen
import vn.adas.caotoc.ui.drive.DriveScreen
import vn.adas.caotoc.ui.drive.DriveViewModel
import vn.adas.caotoc.ui.settings.SettingsScreen
import vn.adas.caotoc.ui.theme.AdasTheme
import vn.adas.caotoc.ui.welcome.WelcomeScreen

/**
 * ADAS Cao tốc - bản Android (Kotlin + Jetpack Compose).
 * Cảnh báo khoảng cách an toàn: YOLOv11 (LiteRT) + IPM + ngưỡng theo tốc độ GPS và điều kiện đường.
 * Màn hình ngang, toàn màn hình, luôn sáng khi đang lái.
 */
class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        WindowCompat.getInsetsController(window, window.decorView).apply {
            hide(WindowInsetsCompat.Type.systemBars())
            systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        }
        val app = application as AdasApp
        setContent { AdasTheme { AdasNav(app) } }
    }
}

private enum class Screen { DRIVE, CALIBRATION, SETTINGS, BENCHMARK }

/** Màn hình chào (kèm lời nhắc an toàn) ở lần mở đầu tiên, rồi màn hình lái và các màn hình phụ. */
@Composable
private fun AdasNav(app: AdasApp) {
    val s by app.settings.settings.collectAsStateWithLifecycle()
    if (!s.disclaimerAccepted) {
        WelcomeScreen { app.settings.update { it.copy(disclaimerAccepted = true) } }
        return
    }
    val vm: DriveViewModel = viewModel()
    var screen by rememberSaveable { mutableStateOf(Screen.DRIVE) }
    BackHandler(screen != Screen.DRIVE) {
        screen = if (screen == Screen.BENCHMARK) Screen.SETTINGS else Screen.DRIVE.also { vm.applySettings() }
    }
    when (screen) {
        Screen.DRIVE -> DriveScreen(vm, onCalibrate = { screen = Screen.CALIBRATION }, onSettings = { screen = Screen.SETTINGS })
        Screen.CALIBRATION -> {
            val (w, h) = vm.imageSize.value
            CalibrationScreen(s.calibration, w.toDouble(), h.toDouble(), s.lowCamera,
                onSave = { vm.saveCalibration(it); screen = Screen.DRIVE }, onBack = { screen = Screen.DRIVE })
        }
        Screen.SETTINGS -> SettingsScreen(app.settings, vm.alerts, onBenchmark = { screen = Screen.BENCHMARK },
            onBack = { vm.applySettings(); screen = Screen.DRIVE })
        Screen.BENCHMARK -> BenchmarkScreen(app.settings) { screen = Screen.SETTINGS }
    }
}
