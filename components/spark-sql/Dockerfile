FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends openjdk-17-jre-headless \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY features.py build_features.py prepare_training_observations.py publish_historical_demand.py /app/
ENTRYPOINT ["python", "/app/build_features.py"]
