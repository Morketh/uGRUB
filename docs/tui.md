# uGRUB Provisioning Console (TUI)

`ugrpc tui` opens a Textual console for the same provisioning control plane the
CLI uses. It is a presentation layer only: every action calls
`provisioning.api`, so USB safety, manifest handling and menu generation behave
identically whichever interface you use.

## Installation

Textual is an optional dependency so headless CLI and automation installs stay
small.

```sh
pdm install -G tui          # development checkout
pip install 'ugrub-provisioning[tui]'   # installed package
```

Without it, `ugrpc tui` exits 1 with an actionable message and every other
command keeps working.

## Launching

```sh
ugrpc tui
ugrpc tui --workspace usb
ugrpc tui --workspace pxe
ugrpc --repo /path/to/uGRUB tui
```

`--workspace` accepts dashboard, media, profiles, usb, pxe, history, settings.

## Layout

```
+--------------------------------------------------------------+
| uGRUB Provisioning Console                         12:00:00  |
+----------------+---------------------------------------------+
| Dashboard      |                                             |
| Media Library  |           active workspace                  |
| Profiles       |                                             |
| USB Provisioning                                             |
| PXE Provisioning                                             |
| Operation History                                            |
| Settings       |                                             |
+----------------+---------------------------------------------+
| repo | workspace | media N | selected device                  |
+--------------------------------------------------------------+
```

The sidebar is always visible; the status bar always shows the repository, the
active workspace, the media count and the selected device. Navigation works with
the mouse and with keys.

## Keyboard

| Key | Action |
|---|---|
| d | Dashboard |
| m | Media Library |
| p | Profiles |
| u | USB Provisioning |
| x | PXE Provisioning |
| h | Operation History |
| s | Settings |
| ctrl+r | Refresh the active workspace |
| ? | Keyboard reference |
| q | Quit |
| esc | Close a modal |

## Workspaces

**Dashboard** — media count by category, profile count, eligible USB devices,
PXE media staged, recent operations and every warning the backends report. A
value is never shown as "active" because a config file exists: PXE state comes
from generated artifacts, USB state from live discovery.

**Media Library** — registered media with per-target availability, firmware
support, checksums and staged paths. Actions: inspect an ISO, add to USB, add to
PXE, remove, validate. Classification, payload selection and staging all come
from the shared media service.

**Profiles** — the profile registry with package counts and validation state,
preseed preview and package list preview.

**USB Provisioning** — read-only device discovery (device node, size, transport,
removable flag, eligibility, identity), full inspection (sysfs path, major/minor,
serial, WWN, partitions with filesystem/label/UUID/mountpoints), destructive plan
preview, and an authorization modal that requires the identity-derived token.
Execution calls the same gated workflow as `ugrpc provision deploy --device`;
the TUI has no alternate path and cannot skip revalidation.

**PXE Provisioning** — tabs for Overview, Network, Bootloaders, Menus, Preseed,
Services, Clients and Diagnostics. Services are observational only: the console
never starts, stops or reconfigures a container. The Clients tab states honestly
that no client inventory source is configured.

**Operation History** — the shared JSONL history with steps and problems per
operation.

**Settings** — the loaded configuration (`config/pxe.toml`, paths, themes) and
its validation result. Nothing is editable from here yet.

## Long-running work

ISO inspection, staging, device discovery, menu rendering and diagnostics run in
Textual workers, so the interface stays responsive. Cancellation is not offered
for destructive steps: once the workflow starts, the safety rule is to let it
finish or abort at the workflow level, never to abandon a half-formatted device.
CPython threads are not interrupted by the UI; the workflow's own step
boundaries are the only safe places to stop.

## What the TUI deliberately cannot do

* Format or partition a device without the same token and revalidation the CLI
  requires.
* Start, stop, reload or reconfigure dnsmasq, TFTP or HTTP.
* Edit configuration files.
* Fabricate PXE clients or claim a service is running.

## Testing

`tests/test_tui.py` drives the app with Textual's Pilot: navigation, workspace
tables, dashboard metrics, USB safety rendering, plan preview, diagnostics,
history, settings and the authorization modal. No test touches hardware or a
network service.
