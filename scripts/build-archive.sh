#!/usr/bin/env bash
# Builds a signed apt archive from a pool of .deb files and checks it.
# Run from anywhere:
#
#   APT_SIGNING_KEY_FILE=secret.asc APT_SIGNING_PASSPHRASE=... \
#     scripts/build-archive.sh <pool-dir> <record.json> <fingerprint-file>
#
# <pool-dir> is what `releases.py fetch` filled. <record.json> is the record
# it wrote. <fingerprint-file> holds the signing key's fingerprint; a key with
# any other fingerprint is refused, so the published archive is the one users
# were told to trust.
#
# Writes _site/ in the repository root. Package lists are left uncompressed:
# a compressed list that a front end compresses again fails apt's hash check.
set -euo pipefail
export LC_ALL=C

if [ $# -ne 3 ]; then
	sed -n '2,14p' "$0" >&2
	exit 2
fi

pool=$1
record=$2
fingerprint_file=$3
: "${APT_SIGNING_KEY_FILE:?set APT_SIGNING_KEY_FILE to the armored secret key}"
: "${APT_SIGNING_PASSPHRASE:?set APT_SIGNING_PASSPHRASE}"

root=$(cd "$(dirname "$0")/.." && pwd)
pool=$(cd "$pool" && pwd)
record=$(cd "$(dirname "$record")" && pwd)/$(basename "$record")
fingerprint_file=$(cd "$(dirname "$fingerprint_file")" && pwd)/$(basename "$fingerprint_file")
site=$root/_site

want=$(tr -d '[:space:]' <"$fingerprint_file" | tr 'A-F' 'a-f')
if ! [[ $want =~ ^[0-9a-f]{40}$ ]]; then
	echo "::error::$fingerprint_file does not hold a key fingerprint" >&2
	exit 1
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
chmod 700 "$work"
printf '%s\n' "$APT_SIGNING_PASSPHRASE" >"$work/passphrase"
chmod 600 "$work/passphrase"
install -d -m 700 "$work/gnupg"
gpg --batch --homedir "$work/gnupg" --pinentry-mode loopback \
	--passphrase-file "$work/passphrase" --import "$APT_SIGNING_KEY_FILE"
got=$(gpg --batch --homedir "$work/gnupg" --with-colons --list-secret-keys |
	awk -F: '$1=="fpr"{print tolower($10); exit}')
if [ "$got" != "$want" ]; then
	echo "::error::signing key ${got:-missing} does not match $fingerprint_file" >&2
	exit 1
fi

rm -rf "$site"
mkdir -p "$site/pool" \
	"$site/dists/stable/main/binary-amd64" \
	"$site/dists/stable/main/binary-arm64"
cp -a "$pool/." "$site/pool/"

(
	cd "$site"
	dpkg-scanpackages -m -a amd64 pool /dev/null >dists/stable/main/binary-amd64/Packages
	dpkg-scanpackages -m -a arm64 pool /dev/null >dists/stable/main/binary-arm64/Packages
	# Not inside dists/stable: the redirect would create Release before
	# apt-ftparchive scans the tree, and the file would hash itself.
	apt-ftparchive -c "$root/archive.conf" release dists/stable >"$work/Release"
)
mv "$work/Release" "$site/dists/stable/Release"

test -s "$site/dists/stable/main/binary-amd64/Packages"
test -s "$site/dists/stable/main/binary-arm64/Packages"
if find "$site/dists" \( -name 'Packages.gz' -o -name 'Packages.xz' \) | grep -q .; then
	echo "::error::compressed package indexes are not published" >&2
	exit 1
fi
grep -qx 'Origin: Axon' "$site/dists/stable/Release"
grep -qx 'Label: Axon' "$site/dists/stable/Release"
grep -qx 'Suite: stable' "$site/dists/stable/Release"
grep -qx 'Codename: stable' "$site/dists/stable/Release"
grep -qx 'Components: main' "$site/dists/stable/Release"
grep -qx 'Architectures: amd64 arm64' "$site/dists/stable/Release"
if grep -q '^Valid-Until:' "$site/dists/stable/Release"; then
	echo "::error::Release has Valid-Until; apt would ignore the repository after that date" >&2
	exit 1
fi
if awk '{print $NF}' "$site/dists/stable/Release" | grep -qx 'Release'; then
	echo "::error::Release hashes itself" >&2
	exit 1
fi

python3 "$root/scripts/releases.py" check-archive --site "$site" --record "$record"

sign() {
	gpg --batch --homedir "$work/gnupg" --pinentry-mode loopback \
		--passphrase-file "$work/passphrase" --local-user "$want" \
		--digest-algo SHA256 --trust-model always "$@"
}
sign --detach-sign --armor --output "$site/dists/stable/Release.gpg" "$site/dists/stable/Release"
sign --clearsign --output "$site/dists/stable/InRelease" "$site/dists/stable/Release"

gpg --batch --homedir "$work/gnupg" --export --export-options export-minimal "$want" \
	>"$site/axon-archive-keyring.gpg"
gpg --batch --homedir "$work/gnupg" --armor --export --export-options export-minimal "$want" \
	>"$site/axon-archive-keyring.asc"
if gpg --batch --list-packets "$site/axon-archive-keyring.gpg" | grep -q 'secret key packet'; then
	echo "::error::refusing to publish a secret key" >&2
	exit 1
fi

grouped=$(printf '%s' "$want" | tr 'a-f' 'A-F' | sed 's/..../& /g; s/ $//')
sed "s/@FINGERPRINT@/${grouped}/g" "$root/site/index.html" >"$site/index.html"
if grep -q '@FINGERPRINT@' "$site/index.html"; then
	echo "::error::fingerprint was not written into the homepage" >&2
	exit 1
fi
grep -q "$grouped" "$site/index.html"
printf '%s\n' apt.matrixaxon.org >"$site/CNAME"
: >"$site/.nojekyll"

install -d -m 700 "$work/verify"
gpg --batch --homedir "$work/verify" --import "$site/axon-archive-keyring.gpg"
gpg --batch --homedir "$work/verify" --trust-model always --status-fd 3 \
	--verify "$site/dists/stable/InRelease" 3>"$work/status"
signed=$(awk '/^\[GNUPG:\] VALIDSIG /{print tolower($3); exit}' "$work/status")
if [ "$signed" != "$want" ]; then
	echo "::error::InRelease was signed by ${signed:-nothing}, expected $want" >&2
	exit 1
fi
gpg --batch --homedir "$work/verify" --trust-model always \
	--verify "$site/dists/stable/Release.gpg" "$site/dists/stable/Release"

# apt fetches the pool as the unprivileged _apt user, including from a file:
# repository, so the published tree has to be world-readable.
chmod -R u=rwX,go=rX "$site"
