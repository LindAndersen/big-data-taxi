ARG TAXI_REPLAY_IMAGE=emilslotsvang/taxi-replay:0.1.0
FROM ${TAXI_REPLAY_IMAGE}
USER root
RUN python -m pip install --no-cache-dir kafka-python==2.2.15
COPY continuous.py /app/continuous.py
USER 10001:10001
ENTRYPOINT ["python", "/app/continuous.py"]
