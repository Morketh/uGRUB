# Automation API

`provisioning.api` is the importable interface used by the CLI and the TUI. It
wraps the provisioning control plane; it does not shell out to `ugrpc`.

## Entry point

```python
from pathlib import Path
from provisioning.api import ProvisioningApplication, MediaService, MenuService, ProfileService, PxeService, UsbService

app = ProvisioningApplication(Path("/home/me/src/uGRUB"), Path("/srv/ugrub-state"))
```

`ProvisioningApplication(repository, root)` resolves configuration, the manifest,
the profile registry and the operation history once and shares them.

## Media

```python
media = MediaService(app)

for view in media.views():                 # every registered record
    print(view.media_id, view.family, view.target("usb").status, view.target("pxe").status)

report = media.inspect(Path("debian-13.3.0-amd64-netinst.iso"))
print(report.metadata.family, report.payloads)   # -> debian, {'kernel': 'install.amd/vmlinuz', ...}

result = media.add(Path("debian.iso"), ("usb", "pxe"))   # stages, checksums, updates the manifest
media.remove(result.media_id, ("usb",))                  # PXE staging untouched
```

## Profiles and preseed

```python
profiles = ProfileService(app)
view = profiles.get("collective-server")
preview = profiles.preview("collective-server")
print(preview.preseed)          # composed, validated preseed
print(preview.packages)         # merged package list
```

## Menus and deployment plans

```python
from provisioning.api import MenuService
from provisioning.api.menus import grub_options

menus = MenuService(app)
options = grub_options(app)                     # from config/pxe.toml
print(menus.preview("pxe", "uefi", options))    # rendered GRUB text, nothing written
menus.write(("usb", "pxe"), options)            # writes generated/ and preseed/

usb_plan = menus.plan("usb", options)           # DeploymentPlan for pre-mounted media
pxe_plan = menus.plan("pxe", options)
```

USB and PXE plans are independent objects; generating one never implies the
other.

## USB devices

```python
usb = UsbService(app)
devices, error = usb.discover()                 # read-only; error is a string, not an exception
plan = usb.plan("/dev/sdb")                     # DeploymentPlanView with token and steps
print(plan.token, plan.destructive_steps[0].argv)

usb.authorize("/dev/sdb", plan.token)           # validates without executing
usb.execute("/dev/sdb", plan.token)             # same gated workflow as the CLI
```

`execute` is the only destructive call. It revalidates identity and safety
before every step, records history, and raises `WorkflowFailure` with a recovery
report. Automation must not bypass it by calling `mount` or `mkfs` directly.

## PXE

```python
pxe = PxeService(app)
config = pxe.config()                  # endpoints, artifact state, validation
entries = pxe.bootloaders()            # presence, size, sha256 per loader
pxe.apply()                            # writes artifacts; never activates a service
for check in pxe.diagnostics():        # pass/warn/fail/skip with evidence
    print(check.check_id, check.status)
services = pxe.services(observe=False) # state stays "unknown" unless observed
clients, note = pxe.clients()          # honest empty state + reason
```

## History

```python
record = app.history.start("pxe.plan", target="pxe", summary="generate artifacts")
app.history.finish(record, status="ok", steps=("write menus",))
for item in app.history.list(limit=20):
    print(item.operation_id, item.kind, item.status)
```

History refuses records whose text contains password, hash, key or token
markers, so credentials cannot be persisted by accident.

## Errors

All services raise subclasses of `provisioning.errors.ProvisioningError`:

| Exception | Meaning |
|---|---|
| `ValidationError` | manifest, profile, preseed or plan is invalid (carries `.problems`) |
| `DuplicateMediaError` | media already staged and `overwrite` was not requested |
| `UnsafeDeviceError` | a USB safety gate refused the device (carries `.report`) |
| `AuthorizationError` | missing or wrong confirmation token, or not root |
| `IdentityChangedError` | the device disappeared or changed identity |
| `WorkflowFailure` | a destructive step failed (carries `.report`) |
