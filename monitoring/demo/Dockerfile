FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14
COPY requirements.txt /tmp/requirements.txt
# Nothing installs packages at run time, so pip goes too.
RUN python -m pip install --no-cache-dir --require-hashes --only-binary :all: -r /tmp/requirements.txt \
    && python -m pip uninstall --yes pip && rm /tmp/requirements.txt
RUN groupadd --gid 10001 ops && useradd --uid 10001 --gid 10001 --no-create-home ops \
    && install -d -o 10001 -g 10001 /var/log/fleet/gateway /var/log/fleet/mock-backend /var/log/fleet/notifier \
        /var/lib/gateway /var/lib/console
ENV PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
