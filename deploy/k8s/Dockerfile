# The demo image holds the pinned dependencies. This one adds the code, so a cluster needs no repository mount.
#   docker build -t ops-base monitoring/demo
#   docker build -t ops-preflight:dev -f deploy/k8s/Dockerfile .
ARG BASE=ops-base
FROM ${BASE}
COPY . /repo
WORKDIR /repo
USER 10001:10001
