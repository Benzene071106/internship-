FROM python:3.12-slim
RUN python -m pip install --no-cache-dir aiohttp==3.13.3 prometheus-client==0.24.1 PyYAML==6.0.3 \
    opentelemetry-sdk==1.46.1 opentelemetry-exporter-otlp-proto-http==1.46.1
# The Ops Console runs the F1/F2 twin, which needs the numeric stack.
RUN python -m pip install --no-cache-dir numpy==2.2.6 scipy==1.15.3 pandas==2.3.3 pydantic==2.11.9
RUN groupadd --gid 10001 ops && useradd --uid 10001 --gid 10001 --no-create-home ops \
    && install -d -o 10001 -g 10001 /var/log/fleet/gateway /var/log/fleet/mock-backend /var/log/fleet/notifier
ENV PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
