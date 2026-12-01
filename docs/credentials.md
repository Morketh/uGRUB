# Credential handling

Credential material never lives in this repository. A preseed that automates an
install still has to carry password **hashes**, so the values are injected at
build time from a file outside the checkout.

## How a secret reaches a preseed

Fragments reference named secrets with a token:

```
d-i passwd/user-password-crypted password {{secret:admiral_password_hash}}
d-i preseed/late_command string {{accounts}}
```

The composer substitutes the token from the first file found in this order:

1. `$UGRUB_SECRETS`
2. `<repository>/.ugrpc-secrets.toml`
3. `~/.config/ugrpc/secrets.toml`

```toml
[secrets]
admiral_password_hash = "$6$..."

[users]
zaine = "$6$..."
```

`[users]` maps every additional account to its crypt(3) hash. ``{{accounts}}``
expands to `useradd -m -s /bin/bash <name>`, `usermod -aG sudo <name>` and a
`chpasswd -e` line per account; the installer's own account is only added to the
sudo group, never created twice. Adding a person is therefore a one-line edit of
that file and a menu rebuild, not a preseed edit.

`.ugrpc-secrets.toml` and `secrets.toml` are git-ignored. A build that cannot
resolve a token fails with the secret **name** and the question it belongs to;
it never serves a placeholder and never prints another secret's value.

## Rules

* Hashes, not passwords. `passwd/*-password-crypted` may carry a crypt(3) hash
  (`$1$`, `$2a$`, `$2b$`, `$2y$`, `$5$`, `$6$`, `$y$`, `$gy$`). A plaintext
  value in a `password`-type question is rejected by the validator, and so is
  any SSH or private-key material.
* The repository, its history and its tests must not contain a hash. A test
  scans `profiles/`, `config/` and `docs/` for crypt(3) strings and fails the
  suite if one appears.
* Generated preseed files carry the hashes because the installer needs them.
  They are served over the provisioning network; treat the content store as
  sensitive and keep it off untrusted segments.
* A hash that has been pushed anywhere must be treated as public: rotate the
  password and regenerate the secret instead of relying on history rewrites.
