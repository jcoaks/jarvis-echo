package com.juan.echo

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.util.Log
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString
import org.json.JSONObject
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import kotlin.math.log10
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sqrt

/**
 * Servicio en primer plano: captura el micrófono (16 kHz, mono, PCM16 LE, bloques de 20 ms),
 * lo envía crudo por WebSocket y reproduce el audio binario que mande el servidor.
 * El Echo es "tonto": no aplica ganancia ni procesa nada.
 */
class AudioStreamService : Service() {

    /**
     * Estado visible. `state` lo manda el servidor:
     *   {"type":"state","state":"idle|listening|thinking|speaking","user":"…","reply":"…","hint":"…"}
     * "Sin conexión" no viene del servidor: se deduce de `connected`.
     */
    data class Status(
        val connected: Boolean = false,
        val connection: String = "desconectado",
        val state: String = "idle",
        val user: String = "",
        val reply: String = "",
        val hint: String = "",
        /** La palabra activa la anuncia el servidor: {"type":"config","wake_word":"…"} */
        val wakeWord: String = "",
        /** Frases de la respuesta que ya empezaron a sonar (marcas "say" en la cola de audio). */
        val spoken: String = "",
        val dbfs: Double = -90.0,
        val playDbfs: Double = -90.0,
        val zeroWatchdog: Boolean = false,
        val sentKb: Long = 0,
        val source: String = "",
        val url: String = "",
    )

    companion object {
        private const val TAG = "EchoSat"
        const val EXTRA_URL = "url"
        const val EXTRA_SOURCE = "source"
        /** Token de satélite (panel → Seguridad). Vacío = no se manda. */
        const val EXTRA_TOKEN = "token"
        /** Código con que el servidor cierra si el token falta o no coincide. */
        private const val CLOSE_BAD_TOKEN = 4001
        const val SAMPLE_RATE = 16000
        private const val FRAME_SAMPLES = 320          // 20 ms
        private const val ZERO_FRAMES_ALERT = 50       // 1 s de ceros exactos
        private const val MAX_WS_QUEUE = 64 * 1024L    // si la red se atasca, descartamos audio viejo

        @Volatile var status = Status()
            private set
        var listener: ((Status) -> Unit)? = null
        private val main = Handler(Looper.getMainLooper())

        private fun update(f: (Status) -> Status) {
            status = f(status)
            val s = status
            main.post { listener?.invoke(s) }
        }

        fun sourceFromName(name: String): Int = when (name.uppercase()) {
            "MIC" -> MediaRecorder.AudioSource.MIC
            "UNPROCESSED" -> MediaRecorder.AudioSource.UNPROCESSED
            "VOICE_COMMUNICATION" -> MediaRecorder.AudioSource.VOICE_COMMUNICATION
            else -> MediaRecorder.AudioSource.VOICE_RECOGNITION
        }
    }

    private val http = OkHttpClient.Builder()
        .pingInterval(10, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()

    @Volatile private var running = false
    // Cada (re)inicio del servicio invalida los callbacks de sockets anteriores.
    @Volatile private var generation = 0
    @Volatile private var ws: WebSocket? = null
    private var captureThread: Thread? = null
    private var playbackThread: Thread? = null
    /** Marca de texto: se muestra cuando la reproducción llega a ella (en orden con el audio). */
    private class Say(val text: String)
    /** Audio (ByteArray) o marcas de texto (Say), en el orden en que llegaron. */
    private val playQueue = LinkedBlockingQueue<Any>()
    private var reconnectDelayMs = 1000L
    private var url = ""
    private var sourceName = ""
    private var token = ""
    private var wakeLock: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val newUrl = intent?.getStringExtra(EXTRA_URL) ?: url
        val newSource = intent?.getStringExtra(EXTRA_SOURCE) ?: sourceName
        val newToken = intent?.getStringExtra(EXTRA_TOKEN) ?: token
        startForeground(1, buildNotification(), ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)

        if (running && newUrl == url && newSource == sourceName && newToken == token) return START_STICKY
        stopAll()
        url = newUrl
        sourceName = newSource
        token = newToken
        update { it.copy(url = url, source = sourceName) }

        running = true
        wakeLock = (getSystemService(Context.POWER_SERVICE) as PowerManager)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "echo:stream").apply { acquire() }
        connect()
        startCapture()
        startPlayback()
        return START_STICKY
    }

    override fun onDestroy() {
        stopAll()
        super.onDestroy()
    }

    private fun stopAll() {
        running = false
        generation++
        ws?.close(1000, "stop")
        ws = null
        captureThread?.join(500)
        playbackThread?.interrupt()
        playbackThread?.join(500)
        playQueue.clear()
        wakeLock?.let { if (it.isHeld) it.release() }
        wakeLock = null
    }

    // ---------- WebSocket ----------

    private fun connect() {
        if (!running) return
        val gen = generation
        update { it.copy(connection = "conectando…") }
        val req = Request.Builder().url(url).build()
        http.newWebSocket(req, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (gen != generation) { webSocket.close(1000, "obsoleto"); return }
                ws = webSocket
                reconnectDelayMs = 1000L
                val hello = JSONObject()
                    .put("type", "hello")
                    .put("device", "echo-show-5")
                    .put("sample_rate", SAMPLE_RATE)
                    .put("channels", 1)
                    .put("format", "s16le")
                    .put("frame_ms", 20)
                    .put("source", sourceName)
                if (token.isNotEmpty()) hello.put("token", token)
                webSocket.send(hello.toString())
                update { it.copy(connected = true, connection = "conectado", state = "idle", user = "", reply = "", hint = "") }
                Log.i(TAG, "conectado a $url")
            }

            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                playQueue.offer(bytes.toByteArray())
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                val msg = runCatching { JSONObject(text) }.getOrNull() ?: return
                when (msg.optString("type")) {
                    "config" -> update { it.copy(wakeWord = msg.optString("wake_word", it.wakeWord)) }
                    "say" -> playQueue.offer(Say(msg.optString("text")))
                    "state" -> update {
                        val st = msg.optString("state", it.state)
                        it.copy(
                            state = st,
                            user = msg.optString("user", ""),
                            reply = msg.optString("reply", ""),
                            hint = msg.optString("hint", ""),
                            // Nueva respuesta: lo hablado empieza vacío.
                            spoken = if (st == "speaking") it.spoken else "",
                        )
                    }
                }
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                // Responder el cierre del servidor para que llegue onClosed con su código (p. ej. 4001).
                // OkHttp rechaza códigos reservados (1005, 1006…): responder con 1000 en ese caso.
                webSocket.close(if (code in 1000..1003 || code in 3000..4999) code else 1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (gen != generation) return
                if (code == CLOSE_BAD_TOKEN) {
                    // Reintentar rápido no sirve: el token no va a cambiar solo. Se reintenta cada 30 s
                    // por si lo corrigen en el servidor o por adb.
                    reconnectDelayMs = 30_000L
                    scheduleReconnect(webSocket, "token rechazado")
                    reconnectDelayMs = 30_000L
                } else {
                    scheduleReconnect(webSocket, "cerrado ($code)")
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (gen == generation) scheduleReconnect(webSocket, "error: ${t.javaClass.simpleName}: ${t.message}")
            }
        })
    }

    private fun scheduleReconnect(socket: WebSocket, why: String) {
        if (ws === socket) ws = null
        Log.w(TAG, "WebSocket $why; reintento en ${reconnectDelayMs} ms")
        update { it.copy(connected = false, connection = "reconectando ($why)") }
        if (!running) return
        main.postDelayed({ connect() }, reconnectDelayMs)
        reconnectDelayMs = min(reconnectDelayMs * 2, 10_000L)
    }

    // ---------- Captura ----------

    private fun startCapture() {
        captureThread = Thread({ captureLoop() }, "echo-capture").apply { start() }
    }

    private fun captureLoop() {
        android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_URGENT_AUDIO)
        val minBuf = AudioRecord.getMinBufferSize(
            SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT
        )
        val rec = try {
            AudioRecord(
                sourceFromName(sourceName), SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT, max(minBuf, FRAME_SAMPLES * 2 * 10)
            )
        } catch (e: Exception) {
            Log.e(TAG, "AudioRecord falló", e)
            update { it.copy(connection = "error de micrófono: ${e.message}") }
            return
        }
        if (rec.state != AudioRecord.STATE_INITIALIZED) {
            update { it.copy(connection = "AudioRecord no inicializado") }
            rec.release()
            return
        }
        rec.startRecording()
        Log.i(TAG, "captura iniciada: source=$sourceName minBuf=$minBuf")

        val frame = ShortArray(FRAME_SAMPLES)
        val bytes = ByteArray(FRAME_SAMPLES * 2)
        var zeroFrames = 0
        var sentBytes = 0L
        var sumSq = 0.0
        var count = 0
        var lastUi = 0L

        while (running) {
            val n = rec.read(frame, 0, FRAME_SAMPLES)
            if (n <= 0) {
                Log.w(TAG, "read() = $n")
                continue
            }
            var allZero = true
            for (i in 0 until n) {
                val s = frame[i].toInt()
                if (s != 0) allZero = false
                sumSq += (s * s).toDouble()
                bytes[2 * i] = (s and 0xff).toByte()
                bytes[2 * i + 1] = ((s shr 8) and 0xff).toByte()
            }
            count += n
            zeroFrames = if (allZero) zeroFrames + 1 else 0

            val socket = ws
            if (socket != null && socket.queueSize() < MAX_WS_QUEUE) {
                socket.send(bytes.toByteString(0, n * 2))
                sentBytes += n * 2
            }

            val now = System.currentTimeMillis()
            if (now - lastUi >= 100) {
                val rms = sqrt(sumSq / max(count, 1))
                val db = 20 * log10(max(rms, 1.0) / 32768.0)
                val watchdog = zeroFrames >= ZERO_FRAMES_ALERT
                if (watchdog && !status.zeroWatchdog) {
                    Log.e(TAG, "micrófono entrega CEROS exactos (permiso en segundo plano o FPGA trabada)")
                }
                update { it.copy(dbfs = db, zeroWatchdog = watchdog, sentKb = sentBytes / 1024) }
                sumSq = 0.0; count = 0; lastUi = now
            }
        }
        rec.stop()
        rec.release()
        Log.i(TAG, "captura detenida")
    }

    // ---------- Reproducción ----------

    private fun startPlayback() {
        playbackThread = Thread({ playbackLoop() }, "echo-playback").apply { start() }
    }

    private fun playbackLoop() {
        val minBuf = AudioTrack.getMinBufferSize(
            SAMPLE_RATE, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT
        )
        val track = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_ASSISTANT)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build()
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setSampleRate(SAMPLE_RATE)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .build()
            )
            .setBufferSizeInBytes(max(minBuf, SAMPLE_RATE)) // ~0.5 s
            .setTransferMode(AudioTrack.MODE_STREAM)
            .build()
        track.play()
        var framesWritten = 0L
        var awaitingAck = false
        try {
            while (running) {
                val chunk = playQueue.poll(100, TimeUnit.MILLISECONDS)
                if (chunk == null) {
                    // Cola vacía y el parlante ya sonó todo lo escrito → avisar al servidor.
                    val head = track.playbackHeadPosition.toLong() and 0xffffffffL
                    if (awaitingAck && head >= framesWritten) {
                        ws?.send("""{"type":"played"}""")
                        awaitingAck = false
                    }
                    if (status.playDbfs > -90.0) update { it.copy(playDbfs = -90.0) }
                    continue
                }
                if (chunk is Say) {
                    update { it.copy(spoken = "${it.spoken} ${chunk.text}".trim()) }
                    continue
                }
                chunk as ByteArray
                awaitingAck = true
                framesWritten += chunk.size / 2
                var sumSq = 0.0
                val n = chunk.size / 2
                for (i in 0 until n) {
                    val s = (chunk[2 * i].toInt() and 0xff) or (chunk[2 * i + 1].toInt() shl 8)
                    sumSq += (s * s).toDouble()
                }
                val db = 20 * log10(max(sqrt(sumSq / max(n, 1)), 1.0) / 32768.0)
                update { it.copy(playDbfs = db) }
                track.write(chunk, 0, chunk.size)
            }
        } catch (_: InterruptedException) {
        } finally {
            track.stop()
            track.release()
        }
    }

    // ---------- Notificación ----------

    private fun buildNotification(): Notification {
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(
            NotificationChannel("stream", "Audio", NotificationManager.IMPORTANCE_LOW)
        )
        return Notification.Builder(this, "stream")
            .setContentTitle("Echo escuchando")
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setOngoing(true)
            .build()
    }
}
