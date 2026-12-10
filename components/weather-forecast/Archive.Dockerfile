FROM python:3.13-slim

RUN python -m pip install --no-cache-dir kafka-python==2.2.15
COPY replay_archive.py /app/replay_archive.py
USER 10001:10001
ENTRYPOINT ["python", "/app/replay_archive.py"]
