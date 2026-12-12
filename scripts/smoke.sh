#!/usr/bin/env bash
# Installs the archive with apt and checks that axon-server and the desktop
# app are candidates. axon-tui is checked when the archive lists it.
#
#   scripts/smoke.sh file <site-dir>
#   scripts/smoke.sh https <url> <keyring>
#
# file: uses the directory as a file: repository, with no network.
# https: uses the URL, with the keyring file mounted into the container.
# Both run on Debian 12 and Ubuntu 22.04, the oldest systems the packages support.
set -euo pipefail

if [ $# -lt 2 ]; then
	sed -n '2,8p' "$0" >&2
	exit 2
fi

mode=$1
images=(debian:bookworm-slim ubuntu:22.04)

run_one() {
	local image=$1
	shift
	docker run --rm -i \
		-e DEBIAN_FRONTEND=noninteractive \
		-e MODE="$mode" \
		-e REPO_URL="${REPO_URL:-}" \
		"$@" "$image" sh -eu <<'EOF'
# bookworm-slim does not trust public HTTPS until ca-certificates is installed,
# and that install has to use the image's own sources.
if [ "$MODE" != file ]; then
	apt-get update
	apt-get install -y ca-certificates
fi
rm -f /etc/apt/sources.list
mkdir -p /etc/apt/sources.list.d /usr/share/keyrings
find /etc/apt/sources.list.d -mindepth 1 -delete
if [ "$MODE" = file ]; then
	cp /repo/axon-archive-keyring.gpg /usr/share/keyrings/axon-archive-keyring.gpg
	uri=file:/repo
else
	cp /axon-archive-keyring.gpg /usr/share/keyrings/axon-archive-keyring.gpg
	uri=$REPO_URL
fi
printf '%s\n' "deb [signed-by=/usr/share/keyrings/axon-archive-keyring.gpg] ${uri} stable main" \
	>/etc/apt/sources.list.d/axon.list
apt-get update
check() {
	candidate=$(apt-cache policy "$1" | sed -n 's/^ *Candidate: //p')
	if [ -z "$candidate" ] || [ "$candidate" = "(none)" ]; then
		echo "$1 has no installable candidate" >&2
		apt-cache policy "$1" >&2
		exit 1
	fi
	echo "$1 candidate $candidate"
}
check axon-server
check axon
if apt-cache show axon-tui >/dev/null 2>&1; then
	check axon-tui
fi
EOF
}

case $mode in
file)
	site=$(cd "$2" && pwd)
	for image in "${images[@]}"; do
		echo "smoke $image file:$site"
		run_one "$image" --network none -v "$site:/repo:ro"
	done
	;;
https)
	if [ $# -ne 3 ]; then
		sed -n '2,8p' "$0" >&2
		exit 2
	fi
	url=$2
	keyring=$3
	if [[ ! $url =~ ^https://[A-Za-z0-9.-]+$ ]]; then
		echo "refusing repository URL: $url" >&2
		exit 2
	fi
	keyring=$(cd "$(dirname "$keyring")" && pwd)/$(basename "$keyring")
	export REPO_URL=$url
	for image in "${images[@]}"; do
		echo "smoke $image $url"
		run_one "$image" -v "$keyring:/axon-archive-keyring.gpg:ro"
	done
	;;
*)
	echo "unknown mode: $mode" >&2
	exit 2
	;;
esac
