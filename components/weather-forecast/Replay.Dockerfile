# Runtime for replay_noaa.py (the chart mounts the script from a ConfigMap).
FROM python:3.13-slim

RUN python -m pip install --no-cache-dir kafka-python==2.2.15 fastavro==1.14.0
COPY replay_noaa.py /app/replay_noaa.py
USER 10001:10001
ENTRYPOINT ["python", "/app/replay_noaa.py"]
