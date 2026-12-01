# Onboarding (future)

This directory is a placeholder for the deferred SSH onboarding layout. Nothing
is implemented in this phase, and no key material exists in this repository.

## Intended layout (not created)

```
onboarding/
├── hosts/<hostname>.yaml      machine identity, role, profile, owner
├── keys/                      public keys only, never private keys
├── templates/                 rendered first-boot configuration
└── README.md
```

## Security model (intended)

1. Account identities are declared in preseed, but credentials are **not**.
   Password hashes and keys are injected out of band, never served from the PXE
   HTTP root.
2. Public keys may be distributed over NFS; private keys must never leave their
   originating workstation.
3. Every host record is machine specific and auditable; a host cannot inherit
   another host's credentials by accident.
4. Enrollment happens after install, authenticated by an operator-held secret,
   not by network position.

Any implementation must keep the same property this phase already enforces: no
secret is ever written into generated preseed or menu content.
