# Servidor de voz de Echo. Python 3.11: openWakeWord 0.6 no tiene ruedas tflite para 3.12+
# (usamos su backend onnx, pero la dependencia se resuelve igual).
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    MODELS_DIR=/models

WORKDIR /app
COPY requirements.txt constraints.txt ./
RUN pip install -r requirements.txt -c constraints.txt

# Modelos dentro de la imagen: arranque sin descargas y sin depender de la red.
COPY download_models.py .
RUN python download_models.py

COPY echo_server ./echo_server
CMD ["python", "-m", "echo_server"]
