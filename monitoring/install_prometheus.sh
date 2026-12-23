#!/usr/bin/env bash
set -euo pipefail
cd "$HOME"
mkdir -p opt
case "$(uname -sm)" in
  "Linux x86_64") arch=amd64 ;;
  "Linux aarch64") arch=arm64 ;;
  *) echo "Unsupported platform" >&2; exit 1 ;;
esac
# Same versions as the images in demo/compose.yml. The hashes are kept here, because a hash downloaded
# next to the file would change together with it.
releases() {
  cat <<'EOF'
prometheus 3.17.0 amd64 9a73a05033c76ccec9dba2285eabdd897d347186908fa79417356f915fdb9427 prometheus promtool
prometheus 3.17.0 arm64 149efa3659ecb9b656f49ed1c3f6527e5d069730a0f7f54e072afa8f2377ae04 prometheus promtool
alertmanager 0.35.1 amd64 626bb9ae4486e14044705a6d6a0394f2ad8e3bf40df918f18f15b3d3775aa069 alertmanager amtool
alertmanager 0.35.1 arm64 780c75de6941bcb31f2663679d190c9b62a714f5de5fb1e449213b4240e1279c alertmanager amtool
node_exporter 1.13.1 amd64 5c00c5234f1ee45900b25539a5a0ab82146a098c15c16a4ec3bc855b597a6477 node_exporter
node_exporter 1.13.1 arm64 96d82b3b261803f89815b325601cbbc58f49cd8265617bfde1527211934bdd48 node_exporter
EOF
}
stage=$(mktemp -d "$HOME/opt/.monitor-install.XXXXXX")
trap 'rm -rf -- "$stage"' EXIT
cd "$stage"
mkdir -p "$HOME/opt/bin"
while read -r name version built sha256 binaries; do
  [[ "$built" == "$arch" ]] || continue
  dir="$name-$version.linux-$arch"
  curl -fsSL --retry 2 "https://github.com/prometheus/$name/releases/download/v$version/$dir.tar.gz" -o "$dir.tar.gz"
  echo "$sha256  $dir.tar.gz" | sha256sum -c -
  tar -xzf "$dir.tar.gz"
  for binary in $binaries; do
    install -m 755 "$dir/$binary" "$HOME/opt/bin/$binary"
  done
done < <(releases)
