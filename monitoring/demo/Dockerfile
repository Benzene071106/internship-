FROM python:3.12-slim
RUN python -m pip install --no-cache-dir aiohttp==3.13.3 prometheus-client==0.24.1 PyYAML==6.0.3 \
    opentelemetry-sdk==1.46.1 opentelemetry-exporter-otlp-proto-http==1.46.1
# The Ops Console runs the F1/F2 twin, which needs the numeric stack.
RUN python -m pip install --no-cache-dir numpy==2.2.6 scipy==1.15.3 pandas==2.3.3 pydantic==2.11.9
