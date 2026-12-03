FROM registry.k8s.io/kubectl:v1.37.0 AS kubectl
FROM python:3.13-slim

COPY --from=kubectl /bin/kubectl /usr/local/bin/kubectl
RUN python -m pip install --no-cache-dir duckdb==1.5.6
WORKDIR /app
COPY producer.py .
USER 10001:10001
ENV HOME=/tmp
ENTRYPOINT ["python", "/app/producer.py"]
