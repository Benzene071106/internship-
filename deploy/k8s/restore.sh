#!/bin/sh
# Replace the database with the newest backup: deploy/k8s/restore.sh [kubectl options, such as --context NAME]
# The Gateways go on with their share of the limits meanwhile. The old data stays on the volume under a new name.
# If the volume itself is gone, delete the claim data-postgres-0 first; this script then makes a new one.
set -eu
k() { kubectl "$@" --namespace ops-preflight; }
state() { kubectl $options --namespace ops-preflight get statefulset postgres -o "jsonpath=$1"; }
options="$*"
run_in() { kubectl $options --namespace ops-preflight exec "$@"; }
data=/var/lib/postgresql/data

# A restored copy and a streaming copy may have different timelines.
if [ "$(k $options get service postgres -o 'jsonpath={.spec.selector.app}')" != postgres ] ||
   [ "$(k $options get statefulset postgres-standby -o 'jsonpath={.spec.replicas}')" != 0 ]; then
  echo "restore: follow the standby disaster recovery procedure first" >&2
  exit 1
fi

run="$(run_in deployment/backup -- sh -c 'ls -d /backup/run-*Z/complete | sort | tail -n 1')"
run="$(basename "$(dirname "$run")")"
echo "restoring $run"
k $options scale statefulset postgres --replicas=0
k $options wait --for=delete pod/postgres-0 --timeout=120s
k $options apply -f - <<EOF
apiVersion: v1
kind: PersistentVolumeClaim
metadata: {name: data-postgres-0, labels: {app: postgres}}
spec: {accessModes: [ReadWriteOnce], resources: {requests: {storage: 5Gi}}}
---
apiVersion: v1
kind: Pod
metadata: {name: restore}
spec:
  automountServiceAccountToken: false
  restartPolicy: Never
  securityContext: {runAsNonRoot: true, runAsUser: 999, runAsGroup: 999, fsGroup: 999, seccompProfile: {type: RuntimeDefault}}
  containers:
    - name: restore
      image: $(state '{.spec.template.spec.containers[0].image}')
      command: [sleep, "3600"]
      resources: {limits: {memory: 256Mi}}
      securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
      volumeMounts:
        - {name: data, mountPath: $data}
        - {name: scripts, mountPath: /scripts, readOnly: true}
  volumes:
    - name: data
      persistentVolumeClaim: {claimName: data-postgres-0}
    - name: scripts
      configMap: {name: $(state '{.spec.template.spec.volumes[?(@.name=="scripts")].configMap.name}'), defaultMode: 0555}
EOF
k $options wait --for=condition=Ready pod/restore --timeout=180s
run_in restore -- mkdir -p $data/restore
run_in deployment/backup -- tar -C /backup -cf - "$run" | run_in -i restore -- tar -C $data/restore -xf -
run_in restore -- sh -ec '
  cd "$1"
  [ ! -e pgdata ] || mv pgdata "pgdata.lost-$(date -u +%Y%m%dT%H%M%SZ)"
  BACKUP_DIR="$1/restore" /scripts/restore.sh "$1/pgdata" "$1/restore/$2"' - $data "$run"
k $options delete pod restore --grace-period=1
k $options scale statefulset postgres --replicas=1
k $options rollout status statefulset/postgres --timeout=300s
