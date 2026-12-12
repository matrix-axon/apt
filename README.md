# Axon Debian repository

The apt repository for [Axon](https://github.com/matrix-axon/matrix-axon), served at `https://apt.matrixaxon.org`.

Debian 12 and Ubuntu 22.04 or newer, for `axon-server` and `axon-tui` (amd64 and arm64) and the `axon` desktop app (amd64).

## Install

```sh
sudo install -d -m 0755 /usr/share/keyrings
curl -fsSL https://apt.matrixaxon.org/axon-archive-keyring.gpg \
  | sudo tee /usr/share/keyrings/axon-archive-keyring.gpg >/dev/null
sudo tee /etc/apt/sources.list.d/axon.sources >/dev/null <<'EOF'
Types: deb
URIs: https://apt.matrixaxon.org
Suites: stable
Components: main
Signed-By: /usr/share/keyrings/axon-archive-keyring.gpg
EOF
sudo apt update
sudo apt install axon-server
```

`sudo apt install axon` installs the desktop app. `sudo apt install axon-tui` installs the terminal client. `apt upgrade` installs later releases.

The repository carries `amd64` and `arm64` only. A machine that also has another architecture enabled, such as `i386`, prints a notice that the repository does not support it. The install still works. Add `Architectures: amd64` or `Architectures: arm64` to the source file to fetch only that architecture.

The signing key fingerprint is `3A87 5F02 7344 9357 D87B 947B 6941 AF24 F703 5145`.
The same value is in `archive-key.fingerprint`. The key expires on 2036-12-08.

Unattended upgrades ignore a third-party origin until it is allowed. A file such as `/etc/apt/apt.conf.d/52unattended-upgrades-axon` can allow this one:

```
Unattended-Upgrade::Origins-Pattern {
        "origin=Axon,suite=stable";
};
```

## How it publishes

matrix-axon's release workflows attach the `.deb` files to each GitHub Release.
The [Publish](.github/workflows/publish.yml) workflow here looks for new ones every three hours, and runs on a push to `main` or by hand.

It takes the five newest stable `vX.Y.Z` releases that have `axon-server` for both amd64 and arm64, and the desktop `.deb` and `axon-tui` from those releases when they are there.
It checks each file's name, size, checksum, and control fields against the release, builds one `stable` suite, signs it, and deploys the result to this repository's Pages site.
No `.deb` is committed.
`published.json` records what the site holds.

A run fails, and the site keeps its last archive, if a package is not the version its release says it is.
Beta and alpha tags are not published.
The versionless release aliases (`axon-server_amd64.deb` and the others) are the same bytes as the versioned files and are not added again.

Package lists are uncompressed. A `.gz` index that GitHub's front end compresses a second time fails apt's hash check, and these lists are small.

GitHub disables scheduled workflows after 60 days without repository activity, so the workflow makes an empty commit after 45 quiet days.

To publish without waiting for the schedule:

```sh
gh workflow run publish.yml --repo matrix-axon/apt
```

## The signing key

The key signs the archive index, not the packages.
It is an RSA 4096 key, used for nothing else.
Its secret half and passphrase are secrets of the `archive-signing` environment, which only the `main` branch may enter.

Whoever holds the key and can also publish this site can ship packages `apt upgrade` will install.
The publish job imports the key, checks it against `archive-key.fingerprint`, and only then signs an index built from the release assets.

Losing the key does not stop the installed packages from running.
It does mean every machine has to install a new keyring before it will take updates.
Keep a copy of the secret key, its passphrase, and its revocation certificate somewhere that is not this repository and not a GitHub runner.

### Replacing the key

Done rarely, and then every user has to install the new keyring.

1. Make a new key outside any repository:

   ```sh
   mkdir -m 700 ~/axon-apt-archive-key && cd ~/axon-apt-archive-key
   gpg --batch --yes --pinentry-mode loopback --passphrase-file passphrase \
     --quick-gen-key "Axon APT Archive <apt@matrixaxon.org>" rsa4096 sign 10y
   ```

   Back up the keyring, the exported secret key, and the passphrase.

2. Put the new fingerprint in `archive-key.fingerprint`, with no spaces, and update the fingerprint in this README.

3. Replace the two secrets in the `archive-signing` environment:

   ```sh
   set_secret() { gh secret set "$1" --repo matrix-axon/apt --env archive-signing; }
   gpg --batch --pinentry-mode loopback --passphrase-file passphrase \
     --armor --export-secret-keys | set_secret APT_SIGNING_KEY
   set_secret APT_SIGNING_PASSPHRASE < passphrase
   ```

4. Run the publish workflow. The homepage and `axon-archive-keyring.gpg` update with the new key.

## Tests

```sh
python3 -m unittest discover -s scripts -v
```

A pull request also builds the archive from the real releases with a key made for that run, checks it with apt on Debian 12 and Ubuntu 22.04, and deploys nothing.
