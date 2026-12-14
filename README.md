# jarvis-echo

Asistente de voz propio, tipo Alexa o Siri, que convierte un **Amazon Echo Show 5 (1.ª generación)
liberado con LineageOS** en un satélite de voz "tonto". Toda la inteligencia vive en un servidor de la
casa: palabra de activación, reconocimiento de voz, LLM y síntesis de voz.

- El Echo solo capta audio, lo envía por WebSocket y reproduce lo que le devuelven. Además muestra el
  estado de la conversación en pantalla.
- El audio **nunca sale de la casa**: la detección de la palabra, la transcripción y la voz son locales.
  Solo el texto transcrito viaja al LLM.
- Conversación natural en español, con modo conversación (no hay que repetir la palabra de activación
  en cada turno) y respuestas habladas en streaming.

```
 "Hey Jarvis… ¿qué hora es?"        ┌──────────── servidor (Docker) ─────────────┐
 ┌──────────────┐   PCM 16 kHz      │ openWakeWord → VAD → faster-whisper        │
 │ Echo Show 5  │ ───────────────▶  │                         │                  │
 │ (app Kotlin) │                   │                   DeepSeek (texto) ───────────▶ API
 │              │ ◀───────────────  │ Piper (voz) ◀───────────┘                  │
 └──────────────┘   PCM + estados   └─────────────────────────────────────────────┘
```

---

## Índice

1. [Características](#características)
2. [Arquitectura](#arquitectura)
3. [Flujos](#flujos)
4. [Protocolo WebSocket](#protocolo-websocket)
5. [Componentes](#componentes)
6. [Requisitos](#requisitos)
7. [Instalación](#instalación)
8. [Configuración](#configuración)
   - [Panel web](#panel-web)
9. [Operación y diagnóstico](#operación-y-diagnóstico)
10. [Rendimiento medido](#rendimiento-medido)
11. [Problemas conocidos y soluciones](#problemas-conocidos-y-soluciones)
12. [Decisiones de diseño](#decisiones-de-diseño)
13. [Hoja de ruta](#hoja-de-ruta)
14. [Estructura del repositorio](#estructura-del-repositorio)
15. [Licencia](#licencia)
16. [Licencias de terceros](#licencias-de-terceros)

---

## Características

- **Palabra de activación** detectada en el servidor con [openWakeWord](https://github.com/dscripka/openWakeWord).
  Hoy usa el modelo preentrenado *"Hey Jarvis"*; el modelo es configurable.
- **Fin de frase automático** con webrtcvad: se considera terminada tras 600 ms de silencio.
- **Voz a texto local** con [faster-whisper](https://github.com/SYSTRAN/faster-whisper) `small` int8 en
  español, con vocabulario de la casa para acertar nombres propios.
- **Cerebro:** DeepSeek (API compatible con OpenAI) en streaming, con el razonamiento apagado para
  bajar la latencia. Recibe la fecha y hora local en cada turno.
- **Búsqueda web** para datos actuales (resultados, precios, noticias): DeepSeek decide cuándo usar la
  herramienta `buscar_web`, que consulta un [SearXNG](https://github.com/searxng/searxng) propio, sin
  claves ni cuotas. Mientras busca, el Echo dice "Déjame buscarlo.".
- **Texto a voz local** con [Piper](https://github.com/OHF-Voice/piper1-gpl) (`piper-tts`), voz `es_AR-daniela-high` (también
  incluida `es_ES-davefx-medium`, más rápida). Habla
  frase a frase mientras el LLM sigue generando.
- **Modo conversación:** tras cada respuesta sigue escuchando 7 s sin palabra de activación.
- **Aviso sonoro** apenas termina tu frase ("te escuché"), mientras se transcribe.
- **Pantalla** (diseño "Conversación"): estado, onda de audio animada con el nivel real, lo que dijiste
  y la respuesta. El texto aparece al ritmo de la voz, con scroll automático.
- **El Echo como dispositivo dedicado:** la app es el *launcher* (rol HOME), arranca sola al encender,
  reconecta sola y mantiene la pantalla encendida.
- **Skills** (habilidades con herramientas, cada una se enciende desde el panel):
  - **Búsqueda web** (SearXNG).
  - **Plex:** si una película o serie está, qué hay nuevo, recomendaciones de lo no visto por género
    y duración, de qué trata, en qué capítulo vas, qué se está viendo.
  - **Descargas:** pedir películas, series o episodios (Radarr/Sonarr), cómo van y cuándo sale lo
    próximo. Pregunta solo si el título es ambiguo.
  - **Luz e internet:** si hay luz, desde cuándo, cuántos cortes hubo y cuánto duraron, caídas de cada
    proveedor; a partir del historial de [wan-monitor](#luz-e-internet-wan-monitor).
- **Panel web de configuración** (puerto `8770`, solo LAN, con contraseña): estado, gráfica en vivo
  del puntaje de la palabra de activación, voz con prueba en el Echo, modelo y personalidad, escucha,
  actividad con desglose de latencia y seguridad. Los cambios se aplican sin reiniciar.
- **Robustez:** detecta si el micrófono entrega ceros exactos, descarta alucinaciones típicas de
  whisper, aplica un timeout corto al LLM y dice los errores en voz alta.

## Arquitectura

```mermaid
flowchart LR
  subgraph Echo["Echo Show 5 · LineageOS 18.1 · app com.juan.echo"]
    MIC[AudioRecord<br/>16 kHz mono PCM16] --> WS1[WebSocket<br/>OkHttp]
    WS1 --> Q[Cola de reproducción<br/>audio + marcas de texto]
    Q --> SPK[AudioTrack]
    WS1 --> UI[Pantalla<br/>MainActivity]
  end

  subgraph Server["Servidor · Docker · echo-server"]
    WS2[websockets] --> G[Ganancia +24 dB]
    G --> WW[openWakeWord<br/>hey_jarvis]
    G --> VAD[webrtcvad<br/>fin de frase]
    VAD --> STT[faster-whisper small<br/>int8, español]
    STT --> LLM[DeepSeek<br/>streaming]
    LLM <-- "buscar_web" --> SX[SearXNG<br/>echo-searxng]
    LLM --> TTS[Piper daniela<br/>22.05 → 16 kHz]
    TTS --> WS2
  end

  WS1 <-- "LAN · ws://:8765" --> WS2
  LLM <-- "HTTPS (solo texto)" --> API[(api.deepseek.com)]
  SX <-- "HTTPS" --> WEB[(buscadores web)]
```

**Principio:** el Echo es tonto. Tiene un SoC MediaTek MT8163 y alrededor de 1 GB de RAM, así que no
corre modelos. Toda la lógica está en el servidor, de modo que cambiar la palabra, el modelo o la voz
no requiere tocar el dispositivo. El mismo protocolo sirve para otros satélites: una laptop vieja con
micrófono USB, por ejemplo.

### Máquina de estados (por conexión)

```mermaid
stateDiagram-v2
  [*] --> idle
  idle --> listening: palabra detectada (puntaje ≥ umbral)
  listening --> idle: nadie habló (5 s, o 7 s en seguimiento)
  listening --> thinking: fin de frase (600 ms de silencio)
  thinking --> idle: transcripción vacía
  thinking --> speaking: primera frase sintetizada
  speaking --> listening: el Echo confirma "played"<br/>(modo conversación, 7 s)
```

En `thinking` y `speaking` el audio entrante se descarta. Tras hablar, la palabra de activación se
ignora 1 s más, para que el asistente no se active con su propia voz.

## Flujos

### Una pregunta completa

```mermaid
sequenceDiagram
  participant U as Persona
  participant E as Echo (app)
  participant S as Servidor
  participant D as DeepSeek

  E->>S: hello {sample_rate:16000, format:s16le}
  S-->>E: config {wake_word:"Hey Jarvis"}
  S-->>E: state idle
  loop cada 20 ms
    E->>S: PCM16 (640 bytes)
  end
  U->>E: "Hey Jarvis"
  S-->>E: state listening
  U->>E: "¿Qué hora es?" … (silencio 600 ms)
  S-->>E: state thinking + "blip"
  S->>S: whisper (~2 s)
  S-->>E: state thinking {user:"¿Qué hora es?"}
  S->>D: chat.completions (stream, thinking off)
  D-->>S: tokens…
  S->>S: Piper (1.ª frase)
  S-->>E: state speaking {reply}
  S-->>E: say {text:"Son las cuatro…"}
  S-->>E: PCM16 (bloques de 100 ms)
  E->>U: 🔊 respuesta
  E-->>S: played
  S-->>E: state listening (seguimiento 7 s)
```

### Pregunta que necesita internet

```mermaid
sequenceDiagram
  participant E as Echo
  participant S as Servidor
  participant D as DeepSeek
  participant X as SearXNG
  S->>D: pregunta + herramienta buscar_web
  D-->>S: tool_call buscar_web("…")
  S-->>E: "Déjame buscarlo." (voz)
  S->>X: /search?format=json
  X-->>S: títulos, resúmenes y fechas (top 5)
  S->>D: resultados (role: tool)
  D-->>S: respuesta en streaming
  S-->>E: voz frase a frase
```

Se hace una sola ronda de herramientas por turno, para mantener la latencia acotada. Las preguntas que
no necesitan internet no pasan por aquí y no se vuelven más lentas. Los resultados no se guardan en el
historial: solo queda la respuesta.

### Arranque del dispositivo

1. Android termina de arrancar y abre la actividad HOME, que es la app (rol `android.app.role.HOME`).
2. `MainActivity`, ya visible, inicia `AudioStreamService` (servicio en primer plano de tipo
   `microphone`).
3. El servicio abre `AudioRecord` y el WebSocket. Si falla, reconecta con espera exponencial
   (1 → 10 s).

> En Android 11, un servicio de micrófono iniciado desde segundo plano (por ejemplo, desde un
> `BOOT_COMPLETED`) **recibe silencio sin dar error**. Por eso la captura siempre arranca desde la
> actividad visible.

### Sincronía texto y voz

El servidor genera la respuesta mucho antes de que termine de sonar. Antes del audio de cada frase
envía `{"type":"say"}`, y la app mete esa marca en la **misma cola** que el audio. Cuando la
reproducción llega a la marca, el texto aparece en pantalla, así que el texto avanza con la voz.

### Fin de reproducción

Cuando la cola queda vacía y `AudioTrack.playbackHeadPosition` alcanza lo escrito, la app envía
`{"type":"played"}`. El servidor espera esa señal, con una estimación como respaldo, antes de volver
a escuchar. Así no transcribe el final de su propia respuesta.

## Protocolo WebSocket

Puerto `8765`, sin TLS (solo LAN). Mensajes binarios = audio PCM16 little-endian, mono, 16 kHz.

| Dirección | Mensaje | Cuándo |
|---|---|---|
| Echo → servidor | `{"type":"hello","device","sample_rate":16000,"channels":1,"format":"s16le","frame_ms":20,"source","token"}` | Al conectar. `token` (o `?token=` en la URL) solo se exige si se activa en el panel |
| Echo → servidor | binario, 640 bytes (20 ms) | Continuo |
| Echo → servidor | `{"type":"played"}` | Cuando el parlante terminó de sonar todo lo recibido |
| Servidor → Echo | `{"type":"config","wake_word":"Hey Jarvis"}` | Al conectar; la app muestra esa palabra |
| Servidor → Echo | `{"type":"state","state":"idle\|listening\|thinking\|speaking","user","reply","hint"}` | En cada cambio |
| Servidor → Echo | `{"type":"say","text":"…"}` | Antes del audio de cada frase |
| Servidor → Echo | binario (bloques de 3200 bytes = 100 ms) | Voz y aviso sonoro |

El estado "sin conexión" no lo envía el servidor: la app lo deduce cuando el socket se cae.

## Componentes

### App Android (`android/`)

Kotlin, Views sin Compose (para ahorrar RAM), OkHttp. `minSdk`/`targetSdk` 30 (Android 11).

| Archivo | Rol |
|---|---|
| `AudioStreamService.kt` | Servicio en primer plano: captura 16 kHz en bloques de 20 ms (fuente `VOICE_RECOGNITION` por defecto), envía audio crudo, reproduce la cola (audio + marcas `say`), avisa `played`, reconecta solo, mide dBFS y detecta "micrófono en ceros" (1 s de muestras exactamente 0). |
| `MainActivity.kt` | Pantalla 960×480 diseño "Conversación". Es la actividad HOME. Franja izquierda: fecha, hora (ajustada al ancho), onda, estado y conexión; derecha: la conversación. Ignora "atrás". |
| `WaveView.kt` | Nueve barras que siguen el nivel del micrófono (escuchando) o de la reproducción (respondiendo). |
| `MaxHeightScrollView.kt` | Scroll de la respuesta con alto máximo. |
| `assets/fonts/SpaceGrotesk.ttf` | Tipografía de títulos (OFL). El resto usa la fuente del sistema. |

### Servidor (`server/`)

Python 3.11 en Docker. El modelo de whisper, los de openWakeWord y la voz de Piper se descargan al
construir la imagen, así que el contenedor arranca sin depender de la red
(`HF_HUB_OFFLINE=1`).

| Contenedor | Imagen | Puertos |
|---|---|---|
| `echo-server` | construida desde `server/Dockerfile` | `8765` (WebSocket, LAN) y `8770` (panel web, LAN) |
| `echo-searxng` | `searxng/searxng` con `server/searxng/settings.yml` (JSON activado, sin limitador) | ninguno: solo lo ve `echo-server` |

| Módulo | Rol |
|---|---|
| `echo_server/__main__.py` | Servidor WebSocket y máquina de estados por conexión (`Session`), tiempos por tramo en el log. |
| `audio.py` | Ganancia con recorte, dBFS y aviso sonoro (dos tonos de ~160 ms). |
| `wake.py` | openWakeWord (backend ONNX), bloques de 80 ms. |
| `endpoint.py` | webrtcvad: fin de frase, tiempo sin habla y duración máxima (12 s). |
| `stt.py` | faster-whisper `small` int8, `temperature=0` (sin reintentos), sin timestamps, `initial_prompt` con vocabulario y filtro de alucinaciones ("Amara.org", "gracias por ver"…). |
| `brain.py` | DeepSeek por SDK `openai`, streaming, razonamiento apagado, historial corto (6 turnos, 5 min), fecha y hora en un *system* aparte (el prefijo no cambia), corte por frases (la primera también por coma) y bucle de herramientas (una ronda, *tool calls* acumulados del stream). |
| `search.py` | Herramienta `buscar_web`: consulta SearXNG (`format=json`) y devuelve respuestas directas, infobox y los 5 mejores resultados (≤ 2500 caracteres). Si falla, lo informa al modelo sin romper la respuesta. |
| `tts.py` | Piper → numpy → remuestreo con `soxr` a 16 kHz. |
| `skills/` | `base.py` (contrato: prompt, herramientas, salud, frase de espera), `web.py`, `plex.py`, `descargas.py`, `red.py` y el registro en `__init__.py`. El cerebro junta las herramientas de los skills activos y hace hasta 3 rondas por turno. |
| `settings.py` | Ajustes que cambia el panel (validados, guardados en `data/config.json`, aplicados en caliente) y secretos del panel (`data/secrets.json`, permisos 600). |
| `runtime.py` | Estado compartido: modelos cargados (cambio de voz y de whisper en caliente), satélites conectados, puntaje de la palabra en vivo y actividad (`data/activity.jsonl`, 7 días). |
| `panel.py` + `static/panel.html` | Panel web (aiohttp + HTML/JS sin dependencias): API JSON, sesión por cookie, solo IPs privadas o Tailscale. |
| `sweep.py` | Herramienta offline: pasa un WAV por openWakeWord con varias ganancias. |
| `download_models.py` | Descarga los modelos al construir la imagen. |

## Requisitos

### Dispositivo

- **Amazon Echo Show 5 de 1.ª generación (2019)**, codename `checkers`, con el bootloader desbloqueado
  (exploit *amonet*) y **LineageOS 18.1** (Android 11) no oficial instalado por TWRP. La 2.ª
  generación y otros Echo no se probaron.
- Opciones de desarrollador con **depuración USB**. Para algunos pasos hace falta **ADB como root**
  (build `userdebug`).
- Wi-Fi de 2.4 GHz. Algunas mallas necesitan el canal de 2.4 GHz en **20 MHz** (ver
  [problemas conocidos](#problemas-conocidos-y-soluciones)).

### Servidor

- Linux x86_64 con Docker y Docker Compose v2.
- CPU: probado en un **Intel i5-1135G7** (4 núcleos y 8 hilos, sin GPU). whisper `small` usa los 8
  hilos unos 2 s por frase.
- RAM: el contenedor usa alrededor de 1.3 GB.
- Disco: unos 3 GB para la imagen con modelos.
- Salida HTTPS a `api.deepseek.com` y una **clave de DeepSeek**.

### Para compilar la app

- Android SDK (platform 34) y JDK 17. Sirve el JBR que trae Android Studio.
- `adb`.

## Instalación

### 1. Servidor

```bash
git clone https://github.com/<usuario>/jarvis-echo.git
cd jarvis-echo/server
cp .env.example .env        # completar DEEPSEEK_API_KEY y, opcionalmente, la personalización
echo "SEARXNG_SECRET=$(openssl rand -hex 32)" >> .env
docker compose up -d --build
docker logs -f echo-server  # "escuchando en ws://0.0.0.0:8765 · palabra «Hey Jarvis» …"
```

Luego abre el panel en `http://IP_DEL_SERVIDOR:8770` y crea la contraseña (o ponla antes en
`PANEL_PASSWORD`).

Para actualizar, `docker compose up -d --build`. Las dependencias están fijadas: las directas en
`requirements.txt` y todas (incluidas las indirectas) en `constraints.txt`, así que reconstruir no cambia
versiones por sorpresa. Para actualizar una librería, cambia su número en `requirements.txt` y en
`constraints.txt`, reconstruye y prueba; luego regenera el archivo con
`docker exec echo-server pip freeze` (conservando el encabezado). Si cambias el `.env`, usa `docker compose up -d`:
`restart` no vuelve a leer el `.env`.

### 2. App

```bash
cd android
echo "sdk.dir=$HOME/Library/Android/sdk"     >  local.properties   # ruta de tu SDK
echo "echo.serverUrl=ws://IP_DEL_SERVIDOR:8765" >> local.properties
JAVA_HOME="/Applications/Android Studio.app/Contents/jbr/Contents/Home" ./gradlew assembleDebug
adb install -r app/build/outputs/apk/debug/app-debug.apk
adb shell pm grant com.juan.echo android.permission.RECORD_AUDIO
```

La URL también se puede cambiar en el equipo; queda guardada en las preferencias:

```bash
adb shell am start -n com.juan.echo/.MainActivity -e url ws://IP_DEL_SERVIDOR:8765 -e source VOICE_RECOGNITION
```

**Token de satélite** (recomendado): cópialo del panel (Seguridad → Token de conexión), pásalo a la app
y luego activa «Exigir token» en el panel. Sin él, cualquier equipo de la red puede usar el asistente.

```bash
adb shell am start -n com.juan.echo/.MainActivity -e token TOKEN_DEL_PANEL
```

Si el token no coincide, el servidor cierra con el código `4001` y la app reintenta cada 30 s.

### 3. Dejar el Echo dedicado (la app como launcher)

```bash
adb shell cmd role add-role-holder android.app.role.HOME com.juan.echo 0
adb shell cmd package set-home-activity com.juan.echo/.MainActivity
adb shell svc power reboot          # reiniciar así, NO con "adb reboot" (ver abajo)
```

Salida de emergencia a Ajustes: `adb shell am start -a android.settings.SETTINGS`.

### 4. Limpieza recomendada del equipo

Quitar las apps que puedan acaparar el micrófono o consumir RAM (alrededor de 240 MB libres), por
ejemplo con `adb shell pm uninstall <paquete>`: Google Assistant, la app de Home Assistant, Spotify…

## Configuración

Todas las variables van en `server/.env` (ver `server/.env.example`).

| Variable | Defecto | Descripción |
|---|---|---|
| `DEEPSEEK_API_KEY` | — | **Obligatoria.** |
| `SEARXNG_SECRET` | — | **Obligatoria.** Clave interna de SearXNG (cualquier valor aleatorio). |
| `SEARXNG_URL` | `http://searxng:8080` | Vacío desactiva la búsqueda web. |
| `SEARCH_LANGUAGE` / `SEARCH_RESULTS` / `SEARCH_TIMEOUT_S` | `es` / `5` / `5` | Idioma, cantidad de resultados y timeout de la búsqueda. |
| `DEEPSEEK_MODEL` | `deepseek-flash` | Modelo de chat. |
| `DEEPSEEK_THINKING` | `disabled` | `enabled` activa el razonamiento, con mucha más latencia. |
| `DEEPSEEK_EFFORT` | `low` | Solo con el razonamiento activado. |
| `ASSISTANT_CONTEXT` | "Eres el asistente de voz de una casa." | Inicio del *system prompt*: quién vive, dónde. |
| `UTC_OFFSET_HOURS` / `LOCATION_NAME` | `-4` / vacío | Fecha y hora que se le dicen al modelo. |
| `WHISPER_MODEL` / `WHISPER_THREADS` | `small` / `8` | Tamaño de whisper e hilos de CPU. |
| `WHISPER_PROMPT` | vocabulario genérico | Nombres propios que whisper debe escribir bien. |
| `MIC_GAIN_DB` | `24` | Ganancia del micrófono, que llega a ~-55 dBFS. |
| `WAKE_MODEL` / `WAKE_PHRASE` | `hey_jarvis` / `Hey Jarvis` | Modelo de openWakeWord (nombre preentrenado o ruta a `.onnx`) y texto que muestra la pantalla. |
| `WAKE_THRESHOLD` | `0.18` | Umbral de activación (ver [rendimiento](#rendimiento-medido)). |
| `WAKE_VERIFY` / `WAKE_PREROLL_MS` | `true` / `2000` | Confirma cada activación con whisper: transcribe también los 2 s previos y, si no aparece la palabra, la descarta en silencio. |
| `VAD_MODE` | `2` | Agresividad de webrtcvad, de 0 a 3. |
| `END_SILENCE_MS` | `600` | Silencio que cierra la frase. |
| `NO_SPEECH_TIMEOUT_MS` | `5000` | Tiempo máximo sin hablar tras la palabra. |
| `FOLLOWUP_WINDOW_MS` | `7000` | Ventana del modo conversación. |
| `MAX_UTTERANCE_MS` | `12000` | Duración máxima de una frase. |
| `HISTORY_TURNS` / `HISTORY_TTL_S` | `6` / `300` | Memoria de la conversación. |
| `PIPER_VOICE` / `VOICE_SPEED` | `es_AR-daniela-high` / `1.0` | Voz de Piper. Incluidas en la imagen: `es_AR-daniela-high`, `es_ES-davefx-medium`, `es_MX-claude-high`, `es_MX-ald-medium`, `es_ES-sharvard-medium` y `es_ES-carlfm-x_low`; para otra, agregarla a `VOICES` en `download_models.py` y reconstruir. |
| `DEBUG_RAW_DIR` | vacío | Diagnóstico: guarda el audio crudo de cada conexión. **Graba todo; borrar después.** |
| `REPLY_LENGTH` | `normal` | Largo de las respuestas: `corta`, `normal` o `detallada`. |
| `EARCON` | `true` | Sonido corto al terminar de hablar. |
| `PANEL_PORT` / `PANEL_PASSWORD` | `8770` / vacío | Panel web. Sin contraseña, el panel pide crearla la primera vez. |
| `REQUIRE_TOKEN` | `false` | Exigir el token de satélite al conectar (el token se ve en el panel). |
| `KEEP_HISTORY` | `true` | Guardar el historial de conversaciones (texto y tiempos) 7 días. |
| `SKILL_PLEX` / `PLEX_URL` / `PLEX_TOKEN` | `true` / `http://host.docker.internal:32400` / — | Skill Plex (sin token queda "sin configurar"). |
| `SKILL_DESCARGAS` / `RADARR_URL` / `RADARR_API_KEY` / `SONARR_URL` / `SONARR_API_KEY` / `QUALITY_PROFILE_ID` | `true` / `…:7878` / — / `…:8989` / — / `1` | Skill Descargas. |
| `SKILL_RED` / `WAN_MONITOR_DATA` | `true` / `../wan-monitor/data` | Skill Luz e internet: carpeta con `events.jsonl` y `state.json` (se monta en solo lectura). |
| `MAX_TOOL_ROUNDS` | `3` | Rondas de herramientas por turno (buscar y luego descargar son dos). |

### Luz e internet (wan-monitor)

El skill lee lo que escribe un monitor externo, sin consultar el router (muchos routers, como el
TP-Link ER605, admiten una sola sesión de administrador). Formato esperado en `WAN_MONITOR_DATA`:

- `events.jsonl`: una línea por cambio, `{"ts": epoch, "tipo": "luz", "con_luz": bool}` o
  `{"ts", "tipo": "wan", "nombre", "estado": "up"|"down"}`; `"inicio": true` marca el estado visto al
  arrancar el monitor (no un cambio).
- `state.json`: último chequeo, `{"ts", "con_luz", "wan": {nombre: "up"|"down"}}`.

### Panel web

`http://IP_DEL_SERVIDOR:8770`. Lo sirve el mismo `echo-server`, así que cambia en vivo lo que hace el
servidor de voz.

- **Acceso:** solo responde a IPs privadas (LAN) o de Tailscale; contraseña (hash PBKDF2 en
  `data/secrets.json`), sesión en cookie `HttpOnly` + `SameSite=Strict`, y las escrituras exigen JSON.
  No lo expongas a internet; para entrar desde fuera, usa Tailscale.
- **Prioridad:** lo guardado desde el panel (`data/config.json`) manda sobre `.env`. Para volver a los
  valores del `.env`, borra `data/config.json` y reinicia.
- **En caliente:** umbral, ganancia, silencio, ventana de conversación, contexto, largo, búsqueda,
  modelo y razonamiento valen desde el siguiente turno. Voz y modelo de whisper recargan el modelo
  (unos segundos). La grabación de diagnóstico empieza en la siguiente conexión.
- **Secretos:** la clave de DeepSeek se puede reemplazar desde el panel, pero nunca se muestra.
- **Pantallas:** Estado, Palabra de activación (puntaje en vivo, umbral con vista previa y
  "grabar 30 s" que sugiere un umbral), Voz, Inteligencia, Escucha, Actividad y Seguridad (token de
  satélites, aviso si el ADB por red del Echo está abierto, contraseña).

## Operación y diagnóstico

```bash
docker logs -f echo-server
```

Líneas útiles:

```
puntaje palabra: 0.42                         # picos ≥ 0.1, para ajustar el umbral
palabra de activación (0.48)
fin de escucha: end (voz 2740 ms, total 4680 ms)
«¿Qué hora es?» (2.9s de audio, stt 1.67s)
latencia fin de frase → primera voz: 3.30s (silencio 0.6 + stt 1.70 + 1.ª palabra 0.55 + 1.ª frase 0.10 + tts 0.15)
nivel último minuto (con ganancia): -34.2 dBFS
```

**Ajustar la palabra de activación con datos reales:**

```bash
DEBUG_RAW_DIR=/data docker compose up -d          # graba el audio crudo en ./data
# decir la palabra 5 veces, con pausas
docker exec echo-server python -m echo_server.sweep /data/raw_XXXX.wav
docker compose up -d && sudo rm -f data/raw_*.wav  # apagar y borrar
```

En el Echo, `adb logcat -s EchoSat` muestra la conexión y las alertas de "micrófono en ceros". El nivel
del micrófono se ve en el log del servidor (`nivel último minuto`).

## Rendimiento medido

Medido en un i5-1135G7 con DeepSeek `deepseek-flash`.

| Tramo | Tiempo |
|---|---|
| Silencio que cierra la frase | 0.6 s |
| faster-whisper `small` int8, 8 hilos | ~1.8–2.2 s (casi fijo: siempre procesa una ventana de 30 s) |
| DeepSeek, primera palabra (razonamiento apagado) | 0.5–1.1 s |
| Piper, primera frase | `daniela-high` 0.6–2 s · `davefx-medium` 0.1–0.3 s (ambas más rápidas que tiempo real) |
| **Total, desde que dejas de hablar hasta la primera palabra hablada** | **~3.3–4 s** |
| Con búsqueda web: "Déjame buscarlo" / respuesta completa (tras whisper) | ~1.1–1.4 s / ~2.5–3.1 s |

Alternativas medidas y descartadas:

| Opción | Resultado |
|---|---|
| whisper `tiny` | 0.4 s, inservible ("¿Qué oráis?") |
| whisper `base` | 0.7 s; confunde frases ("A ilus en la casa José fue la electricidad") |
| DeepSeek con `reasoning_effort: low` | primera palabra en 0.9–3.2 s; a veces agota `max_tokens` pensando y no responde |
| whisper con reintentos de temperatura | una frase confusa de 3.4 s tardó 16 s |

**Palabra de activación:** el modelo preentrenado `hey_jarvis` está entrenado con voces sintéticas en
inglés. Con un hablante de español puntúa entre 0.2 y 0.5 según el intento, y el ruido doméstico
quedó en ≤ 0.14. Por eso el umbral es 0.18. La ganancia no cambia el puntaje, porque openWakeWord
normaliza el volumen. La solución de fondo es entrenar un modelo propio (ver hoja de ruta).

**Micrófono del Echo:** llega muy bajo, alrededor de -55 dBFS crudo, y hablando cerca llega a -45. De
ahí los +24 dB de ganancia, que mejoran VAD y whisper.

## Problemas conocidos y soluciones

| Síntoma | Causa | Solución |
|---|---|---|
| El Echo no se conecta a una malla Wi-Fi (TP-Link Deco) | Canal de 2.4 GHz en 40 MHz o Auto | Fijar 2.4 GHz en **20 MHz** |
| `AUTH-REJECT status_code=37` en un nodo de la malla | Un nodo concreto rechaza al Echo en ambas bandas | Fijar otro BSSID: `cmd wifi connect-network <SSID> wpa2 <clave> -b <BSSID>`; tras reiniciar, Android evita solo el nodo que rechaza |
| Grabaciones con **todas las muestras en 0** o `MediaRecorder stop failed: -1007` | Se abrieron los PCM a mano con `tinycap`, lo que traba la FPGA de Amazon que lleva los micrófonos | **No usar `tinycap`**. Reiniciar el equipo. Grabar siempre por `AudioRecord`. |
| El micrófono entrega ceros desde una app en segundo plano | Restricción de Android 11 para el micrófono en segundo plano | Arrancar la captura desde una actividad visible (la app es el launcher) |
| Los cambios de rol HOME, appops o paquetes desactivados "no se guardan" | `adb reboot` reinicia sin dejar que el sistema escriba sus ajustes | Reiniciar con `adb shell svc power reboot` |
| Al arrancar aparece el launcher de LineageOS | Preferencia y rol HOME desincronizados | `cmd role add-role-holder android.app.role.HOME com.juan.echo 0` + `set-home-activity`, y reiniciar con `svc power reboot` |
| `ws://` no conecta desde la app | Android bloquea el tráfico sin cifrar | La app declara `usesCleartextTraffic` y `network_security_config` |
| Whisper escribe "Subtítulos realizados por la comunidad de Amara.org" | Alucinación sobre ruido o silencio | Filtro en `stt.py` |
| La palabra de activación no se dispara | Puntaje bajo con el modelo en inglés | Ver el log `puntaje palabra`; bajar `WAKE_THRESHOLD` o entrenar un modelo propio |
| Se activa solo con conversación o la tele | El modelo en inglés puntúa parecido cualquier voz | Dejar `WAKE_VERIFY` encendido (log `activación descartada`). En modo conversación, lo que no va dirigido al asistente se ignora sin hablar (`no era para mí`). |

Datos del hardware de audio (LineageOS en `checkers`):
- Salida: codec RT5616, pcm 23.
- Entrada: cuatro micrófonos → FPGA de Amazon por SPI → pcm 22 `TLV320AIC3101 Capture`, a 4 canales,
  S24_3LE y 16 kHz. El HAL lo entrega como mono a 16 kHz.
- El botón de silenciar el micrófono es el dispositivo de entrada `gating`
  (`/sys/devices/platform/amazon-gating/state`, `0` = activo).
- LineageOS no detecta la cámara.

## Decisiones de diseño

- **Sin Home Assistant:** se probó con los add-ons Wyoming (whisper, Piper y openWakeWord), pero resultó
  lento y pesado, y el audio de respuesta no llegaba a sonar en el Echo. Un servidor propio y pequeño
  da control total sobre la latencia.
- **Cliente propio en Kotlin** en vez de la app de HA o de wyoming-satellite: arranca con el equipo,
  reconecta solo, muestra estados y sincroniza texto y voz.
- **Palabra de activación en el servidor:** el Echo no tiene capacidad para correr modelos, y así se
  cambia la palabra sin tocar el dispositivo. El costo es un flujo continuo de ~256 kbit/s por la LAN.
- **DeepSeek en lugar de Claude:** el plan original era Claude Haiku, pero la API de Anthropic no
  estaba disponible desde la red del servidor, y el túnel alternativo (warp/Psiphon) fallaba seguido.
  DeepSeek responde directo. El cerebro está aislado en `brain.py` y se puede cambiar.
- **Streaming en todo:** el LLM se corta en frases y Piper habla la primera mientras el resto se
  genera.
- **Las acciones físicas piden confirmación por voz** (por ejemplo, abrir la reja). Así está pensado
  para cuando existan herramientas.

## Hoja de ruta

- [ ] **Palabra de activación propia en español** (candidata: "Oye Vega") entrenada con openWakeWord:
      voces sintéticas de Piper más grabaciones reales del usuario, y quizá un *verifier model* por
      hablante.
- [x] **Panel web de configuración** (puerto 8770, solo LAN).
- [x] **Token de satélite:** la app lo manda en el `hello` y el servidor lo exige si se activa en el
      panel.
- [ ] **Herramientas (tool use):** abrir la reja (con confirmación por voz), estado de la red y de la
      luz, Plex, avisos por Telegram.
- [ ] **Latencia:** transcripción especulativa durante la pausa, o más CPU.
- [x] **Búsqueda web** para preguntas de actualidad (SearXNG propio + herramienta `buscar_web`).
- [ ] **Más satélites** (laptops viejas con micrófono USB) con el mismo protocolo.
- [ ] **Modo kiosco completo** (Device Owner + Lock Task) para bloquear el equipo por completo.

## Estructura del repositorio

```
jarvis-echo/
├── README.md
├── LICENSE                        # MIT
├── android/                       # app del satélite (Kotlin)
│   ├── app/build.gradle.kts       # URL por defecto desde local.properties (echo.serverUrl)
│   └── app/src/main/
│       ├── AndroidManifest.xml    # HOME + LAUNCHER, servicio de tipo microphone, cleartext
│       ├── assets/fonts/          # Space Grotesk (OFL)
│       └── java/com/juan/echo/    # AudioStreamService, MainActivity, WaveView, MaxHeightScrollView
└── server/                        # servidor de voz (Python, Docker)
    ├── Dockerfile                 # python:3.11-slim + modelos dentro de la imagen
    ├── docker-compose.yml
    ├── .env.example
    ├── requirements.txt
    ├── download_models.py
    ├── searxng/settings.yml       # buscador interno para buscar_web
    └── echo_server/               # __main__, audio, wake, endpoint, stt, brain, search, tts, sweep, config
        ├── settings.py, runtime.py, panel.py   # panel web: ajustes en caliente, estado, API
        └── static/panel.html                   # interfaz del panel (sin dependencias)
```

## Licencia

El código de este repositorio se publica bajo la [licencia MIT](LICENSE). Los modelos y las
dependencias de terceros mantienen sus propias licencias (abajo).

## Licencias de terceros

- [openWakeWord](https://github.com/dscripka/openWakeWord): código Apache-2.0. Los modelos
  preentrenados tienen su propia licencia (CC BY-NC-SA 4.0 en el caso de los incluidos).
- [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (MIT) y los modelos Whisper de OpenAI (MIT).
- [Piper](https://github.com/OHF-Voice/piper1-gpl) (`piper-tts`, **GPL-3.0-or-later**; el repositorio
  original `rhasspy/piper`, MIT, está archivado). No se incluye en este repositorio: se instala desde
  PyPI al construir la imagen, así que el código de jarvis-echo sigue siendo MIT, pero una imagen
  Docker construida que se distribuya a terceros queda sujeta a la GPL. Las voces tienen licencias
  propias; ver la ficha de
  `es_AR-daniela-high`, `es_ES-davefx-medium`, `es_MX-claude-high`, `es_MX-ald-medium`,
  `es_ES-sharvard-medium` y `es_ES-carlfm-x_low` en [rhasspy/piper-voices](https://huggingface.co/rhasspy/piper-voices).
- [Space Grotesk](https://github.com/floriankarsten/space-grotesk): SIL Open Font License
  (`android/app/src/main/assets/fonts/SpaceGrotesk-OFL.txt`).
- [webrtcvad](https://github.com/wiseman/py-webrtcvad) (MIT), [OkHttp](https://square.github.io/okhttp/) (Apache-2.0).
- [SearXNG](https://github.com/searxng/searxng) (AGPL-3.0): se usa como servicio aparte, sin modificar.
