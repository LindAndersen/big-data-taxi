FROM apache/spark:4.1.4-scala2.13-java17-python3-ubuntu

USER root
COPY requirements.txt /opt/taxi-ml/requirements.txt
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3-venv \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/taxi-venv \
    && /opt/taxi-venv/bin/python -m pip install --no-cache-dir -r /opt/taxi-ml/requirements.txt

COPY prepare_hourly.py train_pickup_model.py predict_pickups.py score_forecast_hours.py \
     open_meteo_forecasts.py /opt/taxi-ml/
ENV PYSPARK_PYTHON=/opt/taxi-venv/bin/python

USER spark
