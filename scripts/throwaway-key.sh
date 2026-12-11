#!/usr/bin/env bash
# Writes a passphrase-protected signing key that exists only for one run.
#
#   scripts/throwaway-key.sh <directory>
#
# The directory receives secret.asc, passphrase, and fingerprint. Nothing here
# is the archive key; the real key is checked against archive-key.fingerprint
# by the publish workflow.
set -euo pipefail

if [ $# -ne 1 ]; then
	echo "usage: scripts/throwaway-key.sh <directory>" >&2
	exit 2
fi

dir=$1
mkdir -p "$dir/gnupg"
chmod 700 "$dir" "$dir/gnupg"
openssl rand -base64 24 | tr -d '\n' >"$dir/passphrase"
chmod 600 "$dir/passphrase"
gpg --batch --yes --homedir "$dir/gnupg" --pinentry-mode loopback \
	--passphrase-file "$dir/passphrase" \
	--quick-gen-key "Axon APT rehearsal <apt@matrixaxon.org>" rsa4096 sign 2y
gpg --batch --homedir "$dir/gnupg" --pinentry-mode loopback \
	--passphrase-file "$dir/passphrase" \
	--armor --export-secret-keys >"$dir/secret.asc"
gpg --batch --homedir "$dir/gnupg" --with-colons --list-secret-keys |
	awk -F: '$1=="fpr"{print tolower($10); exit}' >"$dir/fingerprint"
chmod 600 "$dir/secret.asc" "$dir/fingerprint"
