package com.juan.echo

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.widget.LinearLayout
import android.widget.TextView
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * Pantalla del satélite: diseño "C · Conversación" (riel de estado a la izquierda, conversación a la derecha).
 * Medidas en px: la pantalla del Echo Show 5 es 960×480 y el diseño se hizo a ese tamaño.
 *
 * Debe estar visible al arrancar la captura: en Android 11 un servicio de micrófono iniciado desde
 * segundo plano recibe ceros sin dar error.
 *
 * Configuración por adb:
 *   adb shell am start -n com.juan.echo/.MainActivity -e url ws://IP_DEL_SERVIDOR:8765 -e source MIC
 *   adb shell am start -n com.juan.echo/.MainActivity -e token TOKEN_DEL_PANEL   (panel → Seguridad)
 */
class MainActivity : Activity() {

    companion object {
        /** Palabra que se muestra hasta que el servidor anuncie la activa (la detecta el servidor). */
        const val WAKE_WORD = "Oye Vega"

        private val BG = Color.rgb(0x12, 0x16, 0x1B)
        private val RAIL = Color.rgb(0x17, 0x1C, 0x22)
        private val TEXT = Color.rgb(0xE6, 0xEA, 0xEE)
        private val MUTED = Color.rgb(0x8D, 0x97, 0xA3)
        private val USER = Color.rgb(0xC3, 0xCB, 0xD4)
        private val REPLY = Color.rgb(0xF2, 0xF5, 0xF7)
        private val TEAL = Color.rgb(0x3C, 0xCB, 0xB0)
        private val DIM = Color.rgb(0x3A, 0x44, 0x4F)
        private val RED = Color.rgb(0xE5, 0x48, 0x4D)
        private val RED_DIM = Color.rgb(0x4A, 0x2A, 0x2C)

        private val PATTERN = floatArrayOf(0.30f, 0.60f, 0.90f, 0.50f, 1.00f, 0.68f, 0.42f, 0.80f, 0.34f)
    }

    private val prefs by lazy { getSharedPreferences("echo", MODE_PRIVATE) }
    private val main = Handler(Looper.getMainLooper())
    private val timeFmt = SimpleDateFormat("h:mm", Locale("es", "VE"))
    private val ampmFmt = SimpleDateFormat("a", Locale("es", "VE"))
    private val dateFmt = SimpleDateFormat("EEEE, d 'de' MMMM", Locale("es", "VE"))
    private val grotesk by lazy {
        Typeface.Builder(assets, "fonts/SpaceGrotesk.ttf").setFontVariationSettings("'wght' 500").build()
    }

    private lateinit var clock: TextView
    private lateinit var ampm: TextView
    private lateinit var date: TextView
    private lateinit var wave: WaveView
    private lateinit var label: TextView
    private lateinit var sub: TextView
    private lateinit var connDot: View
    private lateinit var connText: TextView
    private lateinit var emptyText: TextView
    private lateinit var userBlock: LinearLayout
    private lateinit var userText: TextView
    private lateinit var replyBlock: LinearLayout
    private lateinit var replyText: TextView
    private lateinit var replyScroll: MaxHeightScrollView

    private val tick = object : Runnable {
        override fun run() {
            val now = Date()
            clock.text = timeFmt.format(now)
            ampm.text = ampmFmt.format(now)
            fitClock()
            date.text = dateFmt.format(now).replaceFirstChar { it.uppercase() }
            main.postDelayed(this, 10_000)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        buildUi()
        applyIntent(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        applyIntent(intent)
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) window.insetsController?.let {
            it.hide(WindowInsets.Type.systemBars())
            it.systemBarsBehavior = WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        }
    }

    private fun applyIntent(i: Intent?) {
        i?.getStringExtra(AudioStreamService.EXTRA_URL)?.let { prefs.edit().putString("url", it).apply() }
        i?.getStringExtra(AudioStreamService.EXTRA_SOURCE)?.let { prefs.edit().putString("source", it).apply() }
        i?.getStringExtra(AudioStreamService.EXTRA_TOKEN)?.let { prefs.edit().putString("token", it.trim()).apply() }
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), 1)
        } else {
            startStreaming()
        }
    }

    /** Como launcher, "atrás" no debe sacar a nadie de la app. */
    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {}

    override fun onRequestPermissionsResult(code: Int, perms: Array<out String>, results: IntArray) {
        if (results.firstOrNull() == PackageManager.PERMISSION_GRANTED) startStreaming()
        else sub.text = "Sin permiso de micrófono"
    }

    private fun startStreaming() {
        val svc = Intent(this, AudioStreamService::class.java)
            .putExtra(AudioStreamService.EXTRA_URL, prefs.getString("url", BuildConfig.SERVER_URL))
            .putExtra(AudioStreamService.EXTRA_SOURCE, prefs.getString("source", "VOICE_RECOGNITION"))
            .putExtra(AudioStreamService.EXTRA_TOKEN, prefs.getString("token", ""))
        startForegroundService(svc)
    }

    override fun onResume() {
        super.onResume()
        AudioStreamService.listener = ::render
        render(AudioStreamService.status)
        main.post(tick)
    }

    override fun onPause() {
        AudioStreamService.listener = null
        main.removeCallbacks(tick)
        super.onPause()
    }

    // ---------- Render ----------

    private fun render(s: AudioStreamService.Status) {
        val state = if (!s.connected) "offline" else s.state

        // Riel izquierdo
        when (state) {
            "offline" -> {
                setLabel("Sin conexión", RED); sub.text = "Reintentando…"
                wave.color = RED_DIM; wave.setTargets(flat())
            }
            "listening" -> {
                setLabel("Escuchando", TEAL); sub.text = "Termina la frase y espera"
                wave.color = TEAL; wave.setTargets(levelBars(s.dbfs))
            }
            "thinking" -> {
                setLabel("Pensando", TEXT); sub.text = "Consultando"
                wave.color = TEAL; wave.setTargets(FloatArray(9) { 20f })
            }
            "speaking" -> {
                setLabel("Respondiendo", TEAL); sub.text = s.hint
                wave.color = REPLY; wave.setTargets(levelBars(s.playDbfs))
            }
            else -> {
                setLabel("En espera", TEXT); sub.text = "Di «${s.wakeWord.ifEmpty { WAKE_WORD }}»"
                wave.color = DIM; wave.setTargets(flat())
            }
        }
        if (s.zeroWatchdog) {
            sub.text = "El micrófono no entrega señal"
            sub.setTextColor(RED)
        } else {
            sub.setTextColor(MUTED)
        }
        sub.visibility = if (sub.text.isNullOrEmpty()) View.GONE else View.VISIBLE

        (connDot.background as GradientDrawable).setColor(if (s.connected) TEAL else RED)
        connText.text = if (s.connected) "Conectado" else "Sin conexión"

        // Conversación
        val empty = state == "offline" || state == "idle" || (s.user.isEmpty() && s.reply.isEmpty())
        emptyText.visibility = if (empty) View.VISIBLE else View.GONE
        if (state == "offline") {
            emptyText.maxLines = 3
            emptyText.setTextSize(TypedValue.COMPLEX_UNIT_PX, 32f)
            emptyText.text = "No llego al servidor. Revisa que esté encendido."
        } else {
            // En una sola línea: se achica si la palabra de activación es larga.
            emptyText.maxLines = 1
            emptyText.text = "Di «${s.wakeWord.ifEmpty { WAKE_WORD }}» cuando me necesites."
            fitOneLine(emptyText, maxPx = 32f, availablePx = 960f - 260f - 112f)
        }
        userBlock.visibility = if (!empty && s.user.isNotEmpty()) View.VISIBLE else View.GONE
        userText.text = s.user
        // Mientras habla, solo lo que ya sonó (el servidor manda el texto antes que la voz).
        val shown = if (state == "speaking") s.spoken else s.reply
        val showReply = !empty && (shown.isNotEmpty() || state == "thinking" || state == "speaking")
        replyBlock.visibility = if (showReply) View.VISIBLE else View.GONE
        setReply(shown.ifEmpty { "…" })
        replyText.setTextColor(if (state == "thinking") MUTED else REPLY)
    }

    /** Tamaño más grande (hasta maxPx) con el que el texto cabe en una línea. */
    private fun fitOneLine(view: TextView, maxPx: Float, availablePx: Float) {
        var size = maxPx
        while (size > 18f) {
            view.paint.textSize = size
            if (view.paint.measureText(view.text.toString()) <= availablePx) break
            size -= 1f
        }
        view.setTextSize(TypedValue.COMPLEX_UNIT_PX, size)
    }

    /** La hora más grande que quepa en la franja (200 px útiles) junto a "p. m.". */
    private fun fitClock() {
        val available = 200f - ampm.paint.measureText(ampm.text.toString()) - 6f
        var size = 112f
        while (size > 40f) {
            clock.paint.textSize = size
            if (clock.paint.measureText(clock.text.toString()) <= available) break
            size -= 2f
        }
        clock.setTextSize(TypedValue.COMPLEX_UNIT_PX, size)
    }

    /** Letra más chica si la respuesta es larga, y scroll para dejar visible lo último que se dijo. */
    private fun setReply(text: String) {
        if (replyText.text.toString() == text) return
        val size = when {
            text.length > 220 -> 26f
            text.length > 120 -> 30f
            else -> 36f
        }
        replyText.setTextSize(TypedValue.COMPLEX_UNIT_PX, size)
        replyText.text = text
        replyScroll.post { replyScroll.smoothScrollTo(0, replyText.height) }
    }

    private fun setLabel(text: String, color: Int) {
        label.text = text
        label.setTextColor(color)
    }

    private fun flat() = FloatArray(9) { 8f }

    /** -70 dBFS (silencio) → barras mínimas; -35 dBFS o más → barras completas (96 px). */
    private fun levelBars(db: Double): FloatArray {
        val lvl = ((db + 70) / 35).toFloat().coerceIn(0f, 1f)
        return FloatArray(9) { i -> 8f + PATTERN[i] * lvl * 88f }
    }

    // ---------- UI ----------

    private fun px(v: Int) = v
    private fun tv(sizePx: Float, color: Int, font: Typeface? = null, bold: Boolean = false) = TextView(this).apply {
        setTextSize(TypedValue.COMPLEX_UNIT_PX, sizePx)
        setTextColor(color)
        includeFontPadding = false
        typeface = font ?: if (bold) Typeface.DEFAULT_BOLD else Typeface.DEFAULT
    }

    private fun vSpace(h: Int) = View(this).apply { layoutParams = LinearLayout.LayoutParams(1, h) }
    private fun weightSpace() = View(this).apply { layoutParams = LinearLayout.LayoutParams(1, 0, 1f) }

    private fun buildUi() {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setBackgroundColor(BG)
        }

        // Riel izquierdo (260 px)
        val rail = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(RAIL)
            setPadding(px(30), px(28), px(30), px(28))
        }
        // Reloj: fecha pequeña arriba; la hora ocupa el ancho de la franja (autoajuste), "p. m." al lado.
        date = tv(15f, MUTED)
        clock = tv(72f, TEXT, grotesk).apply { maxLines = 1 }
        ampm = tv(20f, MUTED, grotesk).apply {
            setPadding(px(6), 0, 0, px(12))
        }
        val clockRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.BOTTOM
            addView(clock)
            addView(ampm)
        }
        wave = WaveView(this).apply { layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, px(96)) }
        label = tv(28f, TEXT, grotesk)
        sub = tv(15f, MUTED).apply { setLineSpacing(0f, 1.3f) }
        connDot = View(this).apply {
            background = GradientDrawable().apply { shape = GradientDrawable.OVAL; setColor(TEAL) }
            layoutParams = LinearLayout.LayoutParams(px(8), px(8)).apply { marginEnd = px(8) }
        }
        connText = tv(13f, MUTED)
        val connRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            addView(connDot); addView(connText)
        }
        rail.addView(date)
        rail.addView(clockRow)
        rail.addView(weightSpace())
        rail.addView(wave)
        rail.addView(vSpace(px(18)))
        rail.addView(label)
        rail.addView(vSpace(px(6)))
        rail.addView(sub)
        rail.addView(weightSpace())
        rail.addView(connRow)
        root.addView(rail, LinearLayout.LayoutParams(px(260), LinearLayout.LayoutParams.MATCH_PARENT))

        // Conversación (resto)
        val convo = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(px(56), px(48), px(56), px(48))
        }
        emptyText = tv(32f, MUTED, grotesk).apply { setLineSpacing(0f, 1.25f) }
        userBlock = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        userBlock.addView(tv(14f, MUTED, bold = true).apply { text = "Tú" })
        userBlock.addView(vSpace(px(8)))
        userText = tv(24f, USER).apply { setLineSpacing(0f, 1.35f) }
        userBlock.addView(userText)
        replyBlock = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, px(36), 0, 0)
        }
        replyBlock.addView(tv(14f, TEAL, bold = true).apply { text = "Echo" })
        replyBlock.addView(vSpace(px(8)))
        replyText = tv(36f, REPLY, grotesk).apply { setLineSpacing(0f, 1.22f) }
        // Alto máximo: lo que cabe bajo "Tú" y la etiqueta "Echo" en los 480 px de pantalla.
        replyScroll = MaxHeightScrollView(this, maxHeightPx = 250).apply {
            isVerticalScrollBarEnabled = false
            isVerticalFadingEdgeEnabled = true
            setFadingEdgeLength(40)
            addView(replyText)
        }
        replyBlock.addView(replyScroll)

        convo.addView(emptyText)
        convo.addView(userBlock)
        convo.addView(replyBlock)
        root.addView(convo, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.MATCH_PARENT, 1f))

        setContentView(root)
    }
}
