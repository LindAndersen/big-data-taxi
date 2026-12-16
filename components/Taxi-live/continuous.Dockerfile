FROM frederiklindandersen/taxi-replay:0.1.0
USER root
RUN python -m pip install --no-cache-dir kafka-python==2.2.15 fastavro==1.14.0
COPY continuous.py /app/continuous.py
USER 10001:10001
ENTRYPOINT ["python", "/app/continuous.py"]
