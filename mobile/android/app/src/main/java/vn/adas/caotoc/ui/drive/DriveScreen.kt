package vn.adas.caotoc.ui.drive

import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import vn.adas.caotoc.core.GroundPlaneMapper
import vn.adas.caotoc.service.GpsState

/**
 * Màn hình lái xe - phần nối: quyền camera / vị trí, camera, ViewModel -> HUD, bảng điều kiện và trợ lý.
 * Logic nằm ở [DriveViewModel], phần trình bày ở [DriveHud].
 */
@Composable
fun DriveScreen(vm: DriveViewModel, onCalibrate: () -> Unit, onSettings: () -> Unit) {
    val context = LocalContext.current
    fun granted(p: String) = ContextCompat.checkSelfPermission(context, p) == PackageManager.PERMISSION_GRANTED
    var cameraGranted by remember { mutableStateOf(granted(Manifest.permission.CAMERA)) }
    var cameraError by remember { mutableStateOf<String?>(null) }
    val permissions = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { res ->
        cameraGranted = res[Manifest.permission.CAMERA] ?: granted(Manifest.permission.CAMERA)
        if (res[Manifest.permission.ACCESS_FINE_LOCATION] == true) vm.applySettings()
    }
    LaunchedEffect(Unit) {
        val missing = listOf(Manifest.permission.CAMERA, Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION)
            .filterNot(::granted)
        if (missing.isNotEmpty()) permissions.launch(missing.toTypedArray())
    }

    val s by vm.store.settings.collectAsStateWithLifecycle()
    val hud by vm.hud.collectAsStateWithLifecycle()
    val stats by vm.stats.collectAsStateWithLifecycle()
    val backend by vm.backend.collectAsStateWithLifecycle()
    val engineError by vm.error.collectAsStateWithLifecycle()
    val size by vm.imageSize.collectAsStateWithLifecycle()
    val notice by vm.perfNotice.collectAsStateWithLifecycle()
    val chat by vm.chat.collectAsStateWithLifecycle()
    val log by vm.log.snapshot.collectAsStateWithLifecycle()
    val gpsState by vm.gps.state.collectAsStateWithLifecycle()
    var sheet by rememberSaveable { mutableStateOf<String?>(null) }

    val iw = size.first.toDouble(); val ih = size.second.toDouble()
    val mapper = remember(s.calibration, iw, ih) { GroundPlaneMapper.orDefault(s.calibration, iw, ih) }
    val speedSource = when {
        !s.useGps -> SpeedSource.MANUAL
        vm.speedFromGps -> SpeedSource.GPS
        gpsState == GpsState.NO_PERMISSION -> SpeedSource.NO_PERMISSION
        gpsState == GpsState.OFF -> SpeedSource.GPS_OFF
        else -> SpeedSource.WAITING
    }
    val error = when {
        !cameraGranted -> "Ứng dụng cần quyền camera. Hãy cấp quyền trong Cài đặt của điện thoại."
        cameraError != null -> "Lỗi camera: $cameraError"
        else -> engineError
    }
    val state = HudState(
        result = hud, mapper = mapper, imageW = iw, imageH = ih,
        speedKmh = vm.speedKmh(s), speedSource = speedSource, policy = s.policy,
        conditionKey = s.conditionKey, modifiers = s.modifierKeys, calibrated = s.calibrated,
        soundOn = s.alert.soundEnabled, cameraReady = backend != null && cameraGranted,
        techText = if (s.showTech) vm.techText(stats, s) else null,
        perfNotice = notice, error = error, violations = log.sessionCount,
    )
    DriveHud(
        state,
        HudActions(
            onCalibrate = onCalibrate, onSettings = onSettings, onToggleSound = vm::toggleSound,
            onConditions = { sheet = "conditions" }, onSpeedStep = vm::stepSpeed, onAssistant = { sheet = "assistant" },
            onRetry = {
                cameraError = null
                if (!cameraGranted) permissions.launch(arrayOf(Manifest.permission.CAMERA)) else vm.startEngine()
            },
        ),
        live = vm.live,
        camera = if (cameraGranted) {
            { CameraPreview(Modifier.fillMaxSize(), lowRes = s.lowCamera, onError = { cameraError = it }, analyzer = vm::onImage) }
        } else null,
    )
    when (sheet) {
        "conditions" -> ConditionSheet(s.conditionKey, s.modifierKeys, vm::setCondition, vm::toggleModifier) { sheet = null }
        "assistant" -> AssistantSheet(chat, log, vm::ask, vm.log::clear) { sheet = null }
    }
}
