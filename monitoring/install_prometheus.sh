#!/usr/bin/env bash
set -euo pipefail
cd "$HOME"
mkdir -p opt
case "$(uname -sm)" in
  "Linux x86_64") arch=amd64 ;;
  "Linux aarch64") arch=arm64 ;;
  *) echo "Unsupported platform" >&2; exit 1 ;;
esac
stage=$(mktemp -d "$HOME/opt/.monitor-install.XXXXXX")
trap 'rm -rf -- "$stage"' EXIT
for release in prometheus:3.5.0 alertmanager:0.28.1; do
  name=${release%:*}
  version=${release#*:}
  dir="$name-$version.linux-$arch"
  base="https://github.com/prometheus/$name/releases/download/v$version"
  cd "$stage"
  curl -fsSL --retry 2 "$base/sha256sums.txt" -o sums
  curl -fsSL --retry 2 "$base/$dir.tar.gz" -o "$dir.tar.gz"
  awk -v file="$dir.tar.gz" '$2 == file {print; found++} END {exit found != 1}' sums > selected
  sha256sum -c selected
  tar -xzf "$dir.tar.gz"
  mkdir -p "$HOME/opt/bin"
  case "$name" in prometheus) binaries=(prometheus promtool);; alertmanager) binaries=(alertmanager amtool);; esac
  for binary in "${binaries[@]}"; do
    install -m 755 "$dir/$binary" "$HOME/opt/bin/$binary"
  done
done
