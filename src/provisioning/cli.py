"""Command line interface for the provisioning console.

Every command is a thin wrapper over :mod:`provisioning.api`, so the CLI, the
Textual TUI and external automation share one implementation. Commands never
activate services and never touch a block device without explicit authorization.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from provisioning import __version__
from provisioning.api.application import ProvisioningApplication
from provisioning.api.media import MediaService
from provisioning.api.menus import MenuService, grub_options
from provisioning.api.models import DeploymentPlanView
from provisioning.api.profiles import ProfileService
from provisioning.api.usb import UsbService
from provisioning.deployment.base import DeploymentPlan
from provisioning.deployment.pxe import PxeBackend
from provisioning.deployment.usb import UsbBackend
from provisioning.deployment.usb_device import SubprocessRunner, SystemProbe
from provisioning.deployment.usb_device.discover import DeviceNotFoundError
from provisioning.deployment.usb_device.workflow import (
    AuthorizationError,
    IdentityChangedError,
    UnsafeDeviceError,
    WorkflowFailure,
)
from provisioning.errors import ProvisioningError, ValidationError
from provisioning.log import configure, get_logger
from provisioning.media import proxmox
from provisioning.profiles.load import ProfileRegistry
from provisioning.profiles.validate import validate_registry

LOG = get_logger("cli")
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_INVALID = 2


class Context:
    """Resolved application service for one command invocation."""

    def __init__(self, application: ProvisioningApplication) -> None:
        """Store the application service.

        Args:
            application: Shared application service.
        """
        self.app = application

    @classmethod
    def load(cls, args: argparse.Namespace) -> Context:
        """Build a context from parsed arguments."""
        repo = Path(getattr(args, "repo", None) or Path(__file__).resolve().parents[2]).resolve()
        root = Path(getattr(args, "root", None) or repo / "state")
        return cls(ProvisioningApplication(repo, root))

    @property
    def repo(self) -> Path:
        """Return the repository root."""
        return self.app.repository

    @property
    def workspace(self):  # noqa: ANN201
        """Return the content store workspace."""
        return self.app.workspace

    @property
    def rules(self):  # noqa: ANN201
        """Return classification rules."""
        return self.app.rules

    @property
    def registry(self):  # noqa: ANN201
        """Return the profile registry."""
        return self.app.registry


def _usb_service(context: Context, args: argparse.Namespace) -> UsbService:
    """Build the USB service, honouring the mount root and fixed-disk opt-in."""
    return UsbService(
        context.app,
        runner=SubprocessRunner(),
        probe=SystemProbe(),
        mount_root=getattr(args, "mount_root", None) or None,
        allow_non_removable=bool(getattr(args, "allow_non_removable", False)),
    )


# --------------------------------------------------------------------------- #
# media commands
# --------------------------------------------------------------------------- #
def cmd_inspect(args: argparse.Namespace) -> int:
    """Inspect an ISO without staging it."""
    context = Context.load(args)
    inspection = MediaService(context.app).inspect(
        args.iso,
        distro=args.distro,
        family=args.family,
        category=args.category,
        with_live_root=args.with_live_root,
    )
    metadata = inspection.metadata
    report = {
        "iso": str(inspection.iso_path),
        "volume_id": inspection.volume_id,
        "size": inspection.size_bytes,
        "classification": {
            "category": metadata.category,
            "family": metadata.family,
            "distro": metadata.distro,
            "label": metadata.label,
            "version": metadata.version,
            "arch": metadata.arch,
            "edition": metadata.edition,
            "handler": metadata.handler,
            "bios": metadata.bios,
            "uefi": metadata.uefi,
            "usb": metadata.usb,
            "pxe": metadata.pxe,
            "unattended": metadata.unattended,
        },
        "payloads": inspection.payloads,
        "notes": list(metadata.notes),
        "eltorito": list(inspection.eltorito),
    }
    if args.json:
        print(json.dumps(report, indent=2))
        return EXIT_OK
    print(metadata.describe())
    for role, path in sorted(inspection.payloads.items()):
        print(f"  payload {role:8s} {path}")
    for note in metadata.notes:
        print(f"  note    {note}")
    return EXIT_OK


def cmd_add_media(args: argparse.Namespace) -> int:
    """Inspect, classify, stage and register media, then refresh menus."""
    context = Context.load(args)
    service = MediaService(context.app)
    targets = _resolve_targets(args.target)
    result = service.add(
        args.iso,
        tuple(targets),
        name=args.name,
        distro=args.distro,
        family=args.family,
        category=args.category,
        with_live_root=args.with_live_root,
        dry_run=args.dry_run,
        overwrite=args.overwrite,
    )
    verb = "would stage" if result.dry_run else "staged"
    for target in result.targets:
        print(f"{verb} {Path(args.iso).name} -> {target} at {result.staged_paths.get(target, '')}")
    if result.dry_run:
        print("dry run: manifest and menus were not modified")
        return EXIT_OK
    print(f"registered media {result.media_id}")
    for path in MenuService(context.app).write(tuple(targets), _grub_options(args, context.app)):
        print(f"wrote {path}")
    return EXIT_OK


def _parse_filters(values: list[str]) -> tuple[tuple[str, str], ...]:
    """Parse repeatable ``KEY=VALUE`` UDEV matches.

    Args:
        values: Raw option values.

    Returns:
        Pairs with UDEV-style upper-case keys.

    Raises:
        ValidationError: If an entry is not ``KEY=VALUE``.
    """
    parsed: list[tuple[str, str]] = []
    for item in values:
        key, separator, value = item.partition("=")
        if not separator or not key.strip() or not value.strip():
            raise ValidationError(f"filter must be KEY=VALUE, got {item!r}")
        parsed.append((key.strip().upper(), value.strip()))
    return tuple(parsed)


def _answer_config(args: argparse.Namespace, settings) -> proxmox.AnswerConfig:  # noqa: ANN001
    """Build the answer configuration from the options and the configuration defaults.

    Args:
        args: Parsed arguments.
        settings: PXE settings supplying the reusable timezone and filesystem defaults.

    Returns:
        Configuration to render.

    Raises:
        ValidationError: If the credential is missing or two sources are given.
    """
    if args.root_password_hash and args.root_password_hash_file:
        raise ValidationError("pass either --root-password-hash or --root-password-hash-file, not both")
    if args.root_password_hash_file:
        hash_value = Path(args.root_password_hash_file).read_text(encoding="utf-8").strip()
    elif args.root_password_hash:
        hash_value = args.root_password_hash
    else:
        raise ValidationError(
            "answer generation needs the root password hash: --root-password-hash-file PATH is preferred "
            "('openssl passwd -6' prints one); --root-password-hash HASH is visible in the process list"
        )
    ssh_keys = tuple(Path(item).read_text(encoding="utf-8").strip() for item in args.ssh_key_file)
    fqdn = args.fqdn or proxmox.DEFAULT_FQDN
    filesystem = args.filesystem or settings.proxmox_filesystem
    zfs_raid = args.zfs_raid or ("RAID0" if filesystem == "zfs" else "")
    return proxmox.AnswerConfig(
        root_password_hash=hash_value,
        timezone=args.timezone or settings.proxmox_timezone,
        keyboard=args.keyboard or proxmox.DEFAULT_KEYBOARD,
        country=args.country or proxmox.DEFAULT_COUNTRY,
        fqdn=fqdn,
        mailto=args.mailto or f"root@{fqdn}",
        ssh_keys=ssh_keys,
        network_source="from-answer" if args.network == "static" else "from-dhcp",
        cidr=args.cidr or "",
        gateway=args.gateway or "",
        dns=args.dns or "",
        nic_filter=_parse_filters(args.nic_filter),
        filesystem=filesystem,
        disk_list=tuple(args.disk),
        disk_filter=_parse_filters(args.disk_filter),
        filter_match=args.filter_match,
        zfs_raid=zfs_raid,
    )


def cmd_proxmox_auto(args: argparse.Namespace) -> int:
    """Generate a Proxmox answer file, then prepare and optionally stage the ISO."""
    context = Context.load(args)
    iso = Path(args.iso)
    inspection = MediaService(context.app).inspect(iso)
    if inspection.metadata.handler != "proxmox_installer":
        raise ValidationError(f"{iso.name} is not a Proxmox installer image (handler: {inspection.metadata.handler})")
    settings = context.app.settings
    save_dir = Path(args.save_dir) if args.save_dir else Path.home() / ".config" / "ugrub" / "proxmox"
    url = args.url or proxmox.answer_url(settings.http_base, settings.preseed_prefix, args.name)

    if args.answer:
        answer_path = Path(args.answer)
        if not answer_path.is_file():
            raise ValidationError(f"answer file not found: {answer_path}")
        proxmox.validate_answer(answer_path)
        print(f"answer file valid: {answer_path}")
    else:
        config = _answer_config(args, settings)
        text = proxmox.render_answer(config)
        answer_path = save_dir / f"{args.name}.toml"
        # A rejected answer is never kept: dry runs validate in a directory that is removed.
        if args.dry_run:
            proxmox.check_answer(text, None)
            print(f"answer file validated but not saved: {answer_path}")
        else:
            proxmox.check_answer(text, save_dir)
            proxmox.save_answer(answer_path, text)
            print(f"answer file {answer_path} (mode 0600, contents not printed)")
        for line in proxmox.describe(config):
            print(f"  {line}")
        if not args.fqdn:
            print("note: fqdn defaulted to pve.local — pass --fqdn to name this node")

    out = Path(args.out) if args.out else context.workspace.root / "incoming" / f"{iso.stem}-auto.iso"
    if args.generate_only:
        print("generate-only: nothing published and no ISO prepared")
        return EXIT_OK
    if args.dry_run:
        print(f"would publish {answer_path} -> {url}")
        print(f"would pin {url} into {out}")
        if args.stage:
            print(f"would stage {out.name} for pxe and rebuild the menus")
        return EXIT_OK

    published = proxmox.publish_answer(
        context.workspace,
        answer_path,
        name=args.name,
        http_base=settings.http_base,
        preseed_prefix=settings.preseed_prefix,
    )
    print(f"published {published.path}")
    if url != published.url:
        print(f"pinned url {url}; that address must also reach {published.path}")
    proxmox.prepare_iso(iso, out, url=url)
    print(f"prepared {out} ({out.stat().st_size} bytes)")
    print(proxmox.inspect_prepared(out, url=url).strip())
    if args.stage:
        result = MediaService(context.app).add(out, ("pxe",), overwrite=True)
        print(f"staged {out.name} for pxe at {result.staged_paths.get('pxe', '')}")
        for path in MenuService(context.app).write(("pxe",), _grub_options(args, context.app)):
            print(f"wrote {path}")
    else:
        print(f"next: ugrpc provision add-media --iso {out} --target pxe --overwrite")
    return EXIT_OK


def cmd_remove_media(args: argparse.Namespace) -> int:
    """Remove staged media for one or both targets."""
    context = Context.load(args)
    targets = _resolve_targets(args.target)
    if not args.yes and not args.dry_run:
        raise ProvisioningError("remove-media requires --yes; re-run with --yes to confirm")
    removed = MediaService(context.app).remove(args.media_id, tuple(targets), dry_run=args.dry_run)
    if removed:
        for item in removed:
            print(f"{'would remove' if args.dry_run else 'removed'} {item}")
    else:
        print(f"nothing staged for {args.media_id}")
    if args.dry_run:
        return EXIT_OK
    MenuService(context.app).write(tuple(targets), _grub_options(args, context.app))
    return EXIT_OK


def cmd_list_media(args: argparse.Namespace) -> int:
    """List registered media."""
    context = Context.load(args)
    views = MediaService(context.app).views(None if args.target == "both" else args.target)
    if args.json:
        payload = [
            {
                "media_id": view.media_id,
                "name": view.name,
                "category": view.category,
                "family": view.family,
                "version": view.version,
                "arch": view.arch,
                "targets": {status.target: status.status for status in view.targets},
                "bios": view.bios,
                "uefi": view.uefi,
            }
            for view in views
        ]
        print(json.dumps(payload, indent=2))
        return EXIT_OK
    if not views:
        print("no media registered")
        return EXIT_OK
    print(f"{'media_id':40s} {'category':12s} {'family':9s} {'targets':10s} name")
    for view in views:
        staged = ",".join(status.target for status in view.targets if status.staged)
        print(f"{view.media_id:40s} {view.category:12s} {view.family:9s} {staged:10s} {view.name}")
    return EXIT_OK


def cmd_list_profiles(args: argparse.Namespace) -> int:
    """List registered provisioning profiles."""
    context = Context.load(args)
    views = ProfileService(context.app).views()
    if args.json:
        payload = [{"id": view.profile_id, "family": view.family, "label": view.label, "description": view.description, "valid": view.valid} for view in views]
        print(json.dumps(payload, indent=2))
        return EXIT_OK
    print(f"{'id':24s} {'family':9s} {'label':14s} description")
    for view in views:
        print(f"{view.profile_id:24s} {view.family:9s} {view.label:14s} {view.description}")
    return EXIT_OK


def cmd_add_profile(args: argparse.Namespace) -> int:
    """Register a profile and rebuild the menus that deploy it.

    The intended workflow is one command: point it at a preseed (with
    ``--copy-from`` when the file lives outside the checkout), and the registry,
    the preseed artifacts and the PXE menus are all brought up to date.
    """
    context = Context.load(args)
    registry_path = context.repo / "config" / "profiles.toml"
    if args.id in context.registry.profiles:
        raise ValidationError(f"profile {args.id} already registered")

    preseed_entries = list(args.preseed)
    copy_source: Path | None = None
    copy_destination: Path | None = None
    if args.copy_from:
        copy_source = Path(args.copy_from).expanduser().resolve()
        if not copy_source.is_file():
            raise ValidationError(f"preseed not found: {copy_source}")
        copy_destination = context.repo / "profiles" / _toml(args.family) / f"{_toml(args.id)}.cfg"
        if copy_destination.exists() and not args.force:
            raise ValidationError(f"{copy_destination} already exists; pass --force to replace it")
        preseed_entries.insert(0, copy_destination.relative_to(context.repo).as_posix())
    copied: Path | None = None

    pending = copy_destination.relative_to(context.repo).as_posix() if copy_destination is not None else ""
    for relative in [*preseed_entries, *args.packages]:
        if relative == pending:
            continue
        if not (context.repo / relative).is_file():
            raise ValidationError(f"fragment not found: {relative}")

    block = [
        "",
        "[[profile]]",
        f'id = "{_toml(args.id)}"',
        f'family = "{_toml(args.family)}"',
        f'label = "{_toml(args.label or args.id)}"',
        f'description = "{_toml(args.description or "")}"',
        "preseed = [",
        *[f'    "{_toml(item)}",' for item in preseed_entries],
        "]",
        *(["packages = []"] if not args.packages else ["packages = [", *[f'    "{_toml(item)}",' for item in args.packages], "]"]),
        "",
    ]
    original = registry_path.read_text(encoding="utf-8")
    candidate = original.rstrip() + "\n" + "\n".join(block)
    if args.dry_run:
        if copy_source is not None and copy_destination is not None:
            print(f"dry run: would copy {copy_source} to {copy_destination.relative_to(context.repo).as_posix()}")
        print("dry run: would append profile block:")
        print("\n".join(block))
        if args.build:
            print("dry run: would rebuild the pxe menus")
        return EXIT_OK

    if copy_source is not None and copy_destination is not None:
        copy_destination.parent.mkdir(parents=True, exist_ok=True)
        if copy_source != copy_destination.resolve():
            shutil.copyfile(copy_source, copy_destination)
        copied = copy_destination

    registry_path.write_text(candidate, encoding="utf-8")
    try:
        reloaded = ProfileRegistry.load(context.repo)
        problems = validate_registry(reloaded, set(context.rules.families))
    except ProvisioningError as exc:
        registry_path.write_text(original, encoding="utf-8")
        raise ValidationError(f"profile rejected and registry restored: {exc}") from exc
    if problems:
        registry_path.write_text(original, encoding="utf-8")
        raise ValidationError("profile rejected and registry restored", problems)
    if copied is not None:
        print(f"copied preseed to {copied.relative_to(context.repo).as_posix()}")
    print(f"registered profile {args.id}")
    if args.build:
        # The registry was read before this command appended to it; reload so the
        # menus and preseed artifacts include the profile that was just added.
        context = Context.load(args)
        written = MenuService(context.app).write(("pxe",), _grub_options(args, context.app))
        for path in written:
            print(f"wrote {path}")
    return EXIT_OK


# --------------------------------------------------------------------------- #
# validation and menus
# --------------------------------------------------------------------------- #
def cmd_validate(args: argparse.Namespace) -> int:
    """Validate manifests, profiles, preseed composition and GRUB references."""
    context = Context.load(args)
    problems = list(MediaService(context.app).validate())
    problems.extend(ProfileService(context.app).validate())
    problems.extend(MenuService(context.app).validate(tuple(_resolve_targets(args.target)), _grub_options(args, context.app)))
    if args.json:
        print(json.dumps({"problems": problems}, indent=2))
    elif problems:
        for problem in problems:
            print(f"problem: {problem}")
    else:
        print("validation passed")
    return EXIT_INVALID if problems else EXIT_OK


def cmd_build_menu(args: argparse.Namespace) -> int:
    """Generate GRUB menus and preseed files for a target."""
    context = Context.load(args)
    written = MenuService(context.app).write(tuple(_resolve_targets(args.target)), _grub_options(args, context.app), dry_run=args.dry_run)
    for path in written:
        print(f"{'would write' if args.dry_run else 'wrote'} {path}")
    return EXIT_OK


# --------------------------------------------------------------------------- #
# deployment
# --------------------------------------------------------------------------- #
def cmd_deploy(args: argparse.Namespace) -> int:
    """Apply artifacts, or plan/execute the physical USB workflow."""
    context = Context.load(args)
    targets = _resolve_targets(args.target)
    device = getattr(args, "device", "") or ""
    if "usb" in targets and device:
        return _deploy_usb_device(context, args)

    problems: list[str] = []
    plans: list[tuple[str, DeploymentPlan]] = []
    for target in targets:
        plan = MenuService(context.app).plan(target, _grub_options(args, context.app))
        problems.extend(plan.validate())
        plans.append((target, plan))
    if problems:
        raise ValidationError("deployment plan is invalid", problems)

    for target, plan in plans:
        root = Path(args.destination) if args.destination else context.workspace.root
        if target == "usb" and not args.destination:
            raise ValidationError("deploy --target usb requires --destination pointing at a mounted USB root, or --device for the physical workflow")
        backend = UsbBackend() if target == "usb" else PxeBackend()
        written = backend.apply(plan, root, dry_run=args.dry_run)
        for path in written:
            print(f"{'would write' if args.dry_run else 'wrote'} {path}")
        for action in plan.host_actions:
            print(f"host action (not executed): {action}")
        for warning in plan.warnings:
            print(f"warning: {warning}")
    return EXIT_OK


def _deploy_usb_device(context: Context, args: argparse.Namespace) -> int:
    """Plan, authorize and optionally execute the physical USB workflow."""
    service = _usb_service(context, args)
    plan = service.plan(args.device, _grub_options(args, context.app))
    print(json.dumps(_plan_payload(plan), indent=2) if args.json else _render_plan(plan))

    if not getattr(args, "execute", False):
        print("\ndry run: no device was modified. Re-run with --execute --confirm <token> after reviewing the plan.")
        return EXIT_OK

    token = getattr(args, "confirm", None)
    if not token:
        token = _interactive_confirm(plan)
    outcome = service.execute(args.device, token, _grub_options(args, context.app))
    steps = list(outcome.get("steps", ()))
    if args.json:
        print(json.dumps({"steps": steps, "device": outcome.get("device"), "operation": outcome.get("operation")}, indent=2))
    else:
        for description in steps:
            print(f"ok  {description}")
        print(f"\nUSB media prepared on {outcome.get('device')}. Remove the device safely.")
    return EXIT_OK


def _plan_payload(plan: DeploymentPlanView) -> dict[str, object]:
    """Return a JSON payload for a USB plan view."""
    return {
        "device": plan.device,
        "token": plan.token,
        "mount_root": plan.mount_root,
        "eligible": not plan.problems,
        "steps": [
            {"index": step.index, "description": step.description, "argv": list(step.argv), "target": step.target, "destructive": step.destructive}
            for step in plan.steps
        ],
        "warnings": list(plan.warnings),
        "problems": list(plan.problems),
    }


def _render_plan(plan: DeploymentPlanView) -> str:
    """Render a USB plan for humans."""
    lines = [
        f"device      {plan.device}",
        f"mount root  {plan.mount_root}",
        f"token       {plan.token}",
        f"safety      {'PASS' if not plan.problems else 'REFUSED'}",
    ]
    lines.extend(f"  blocked: {problem}" for problem in plan.problems)
    lines.append("")
    for step in plan.steps:
        marker = "DESTRUCTIVE" if step.destructive else "step       "
        lines.append(f"{step.index:2d}. {marker} {step.description}")
        if step.argv:
            lines.append(f"    argv: {' '.join(step.argv)}")
        lines.append(f"    target: {step.target}")
        lines.append(f"    verify: {step.verify}")
    lines.extend(f"warning: {warning}" for warning in plan.warnings)
    return "\n".join(lines)


def _interactive_confirm(plan: DeploymentPlanView) -> str:
    """Ask the operator for the device node and the identity token."""
    if not sys.stdin.isatty():
        raise AuthorizationError("--execute without --confirm requires an interactive terminal")
    typed = input(f"Type the device node {plan.device} to confirm destruction: ").strip()
    if typed != plan.device:
        raise AuthorizationError("device confirmation did not match the selected device")
    return input(f"Type the confirmation token {plan.token}: ").strip()


# --------------------------------------------------------------------------- #
# USB device commands
# --------------------------------------------------------------------------- #
def cmd_usb_discover(args: argparse.Namespace) -> int:
    """List whole disks with their safety status. Read-only."""
    context = Context.load(args)
    views, error = _usb_service(context, args).discover()
    rows = [
        {
            "path": view.path,
            "name": view.name,
            "sysfs": view.sysfs,
            "size_bytes": view.size_bytes,
            "model": view.model,
            "vendor": view.vendor,
            "serial": view.serial,
            "wwn": view.wwn,
            "transport": view.transport,
            "removable": view.removable,
            "partition_table": view.partition_table,
            "partitions": [
                {
                    "path": part.path,
                    "size_bytes": part.size_bytes,
                    "filesystem": part.filesystem,
                    "label": part.label,
                    "uuid": part.uuid,
                    "mountpoints": list(part.mountpoints),
                }
                for part in view.partitions
            ],
            "eligible": view.eligible,
            "blocked_by": list(view.blocked_by),
            "confirmation_token": view.token,
        }
        for view in views
    ]
    if args.json:
        print(json.dumps(rows, indent=2))
        return EXIT_OK
    if error:
        print(f"discovery failed: {error}", file=sys.stderr)
        return EXIT_ERROR
    if not rows:
        print("no block devices found")
        return EXIT_OK
    print(f"{'device':12s} {'size':>8s} {'tran':6s} {'rm':3s} {'eligible':9s} identity")
    for row in rows:
        print(
            f"{row['path']:12s} {row['size_bytes'] / 1024**3:7.1f}G {row['transport'] or '-':6s} {str(row['removable']):3s} {'yes' if row['eligible'] else 'no':9s} {row['vendor']} {row['model']}"
        )
    return EXIT_OK


def cmd_usb_inspect(args: argparse.Namespace) -> int:
    """Show the full identity and safety report for one device. Read-only."""
    context = Context.load(args)
    view = _usb_service(context, args).inspect(args.device)
    payload = {
        "device": {
            "path": view.path,
            "name": view.name,
            "sysfs": view.sysfs,
            "major_minor": view.major_minor,
            "size_bytes": view.size_bytes,
            "vendor": view.vendor,
            "model": view.model,
            "serial": view.serial,
            "wwn": view.wwn,
            "transport": view.transport,
            "removable": view.removable,
            "read_only": view.read_only,
            "partition_table": view.partition_table,
            "confirmation_token": view.token,
        },
        "partitions": [
            {
                "path": part.path,
                "size_bytes": part.size_bytes,
                "filesystem": part.filesystem,
                "label": part.label,
                "uuid": part.uuid,
                "mountpoints": list(part.mountpoints),
            }
            for part in view.partitions
        ],
        "safety": {"eligible": view.eligible, "problems": list(view.blocked_by)},
    }
    if args.json:
        print(json.dumps(payload, indent=2))
        return EXIT_INVALID if view.blocked_by else EXIT_OK
    print(f"device      {view.path}")
    print(f"identity    {view.identity_line}")
    print(f"sysfs       {view.sysfs}  ({view.major_minor})")
    print(f"transport   {view.transport or 'unknown'}  removable={view.removable}  read_only={view.read_only}")
    print(f"partition   {view.partition_table or 'none'}")
    for part in view.partitions:
        print(f"  {part.path:14s} {part.size_gib:7.2f} GiB {part.filesystem:6s} {part.label:9s} {part.uuid}")
    print(f"safety: {'PASS' if view.eligible else 'REFUSED'} for {view.path}")
    for problem in view.blocked_by:
        print(f"  blocked: {problem}")
    print(f"confirmation token: {view.token}")
    return EXIT_INVALID if view.blocked_by else EXIT_OK


def cmd_usb_plan(args: argparse.Namespace) -> int:
    """Print the destructive plan for a device without touching it."""
    context = Context.load(args)
    plan = _usb_service(context, args).plan(args.device, _grub_options(args, context.app))
    if args.json:
        print(json.dumps(_plan_payload(plan), indent=2))
        return EXIT_OK
    print(_render_plan(plan))
    print("\ndry run: no device was modified.")
    return EXIT_OK


# --------------------------------------------------------------------------- #
# TUI
# --------------------------------------------------------------------------- #
def cmd_tui(args: argparse.Namespace) -> int:
    """Launch the Textual console."""
    from provisioning.tui import INSTALL_HINT, TEXTUAL_AVAILABLE, launch

    if not TEXTUAL_AVAILABLE:
        print(f"error: {INSTALL_HINT}", file=sys.stderr)
        return EXIT_ERROR
    context = Context.load(args)
    for problem in context.app.health():
        print(f"warning: {problem}", file=sys.stderr)
    return launch(context.app, workspace=args.workspace)


# --------------------------------------------------------------------------- #
# shared helpers
# --------------------------------------------------------------------------- #
def _resolve_targets(value: str) -> list[str]:
    """Expand a ``--target`` value into a list of targets."""
    if value == "both":
        return ["usb", "pxe"]
    return [value]


def _grub_options(args: argparse.Namespace, application: ProvisioningApplication):  # noqa: ANN201
    """Build renderer options from CLI arguments and configuration."""
    return grub_options(
        application,
        uuid=getattr(args, "uuid", "") or "",
        theme=getattr(args, "theme", None) or None,
        timeout=getattr(args, "timeout", None),
        label=getattr(args, "label", None) or None,
        http_base=getattr(args, "http_base", None) or None,
        tftp_server=getattr(args, "tftp_server", None) or None,
    )


def _toml(value: str) -> str:
    """Escape a string for a TOML basic string."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


# --------------------------------------------------------------------------- #
# argument parsing
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    """Return the top level argument parser."""
    parser = argparse.ArgumentParser(prog="ugrpc", description="uGRUB provisioning control plane")
    parser.add_argument("--version", action="version", version=f"ugrpc {__version__}")
    parser.add_argument("--repo", help="repository root (default: auto-detected)")
    parser.add_argument("--root", help="content store root (default: <repo>/state)")
    parser.add_argument("--log-level", default="warning", choices=["debug", "info", "warning", "error"])
    parser.add_argument("--json", action="store_true", help="emit JSON instead of human readable output")

    provision = parser.add_subparsers(dest="command", required=True)
    top = provision.add_parser("provision", help="media and deployment operations")
    commands = top.add_subparsers(dest="action", required=True)

    def common(sub: argparse.ArgumentParser) -> argparse.ArgumentParser:
        sub.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON output")
        sub.add_argument("--target", default="both", choices=["usb", "pxe", "both"], help="deployment target")
        return sub

    def overrides(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--category", help="category override (production, security, diagnostics)")
        sub.add_argument("--family", help="OS family override (debian, rhel, windows, freebsd, utility)")
        sub.add_argument("--distro", help="distribution override (debian, kali, ubuntu, ...)")

    inspect = commands.add_parser("inspect", help="inspect an ISO without staging")
    inspect.add_argument("--iso", required=True, type=Path)
    inspect.add_argument("--with-live-root", action="store_true", help="also report the live squashfs payload")
    inspect.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON output")
    overrides(inspect)
    inspect.set_defaults(func=cmd_inspect)

    add = commands.add_parser("add-media", help="inspect, stage and register media")
    add.add_argument("--iso", required=True, type=Path)
    add.add_argument("--name", help="display name override")
    add.add_argument("--profile", action="append", default=[], help="restrict unattended profiles to these ids")
    add.add_argument("--with-live-root", action="store_true", help="extract the live squashfs payload")
    add.add_argument("--dry-run", action="store_true")
    add.add_argument("--non-interactive", action="store_true", help="never prompt; requires unambiguous metadata")
    add.add_argument("--overwrite", action="store_true")
    overrides(add)
    common(add)
    add.set_defaults(func=cmd_add_media)

    auto = commands.add_parser(
        "proxmox-auto",
        help="generate a Proxmox answer file, prepare the ISO that fetches it over HTTP, optionally stage it",
    )
    auto.add_argument("--iso", required=True, type=Path, help="original Proxmox VE ISO")
    auto.add_argument("--answer", type=Path, help="use this answer file verbatim instead of generating one")
    auto.add_argument("--name", default="answer", help="file stem for the saved and published answer (default: answer)")
    auto.add_argument("--save-dir", type=Path, help="operator-owned copy (default: ~/.config/ugrub/proxmox)")
    auto.add_argument("--out", type=Path, help="prepared ISO (default: <root>/incoming/<iso>-auto.iso)")
    auto.add_argument("--url", help="override the answer URL pinned into the ISO")
    auto.add_argument(
        "--root-password-hash-file",
        type=Path,
        help="file holding a crypt(3) hash from 'openssl passwd -6' (preferred: never on the command line)",
    )
    auto.add_argument("--root-password-hash", help="crypt(3) hash inline (visible in the process list)")
    auto.add_argument("--timezone", help="installer timezone (default: [proxmox] timezone, else UTC)")
    auto.add_argument("--keyboard", help="console keyboard layout (default: en-us)")
    auto.add_argument("--country", help="country code (default: us)")
    auto.add_argument("--fqdn", help="fully-qualified node name (default: pve.local)")
    auto.add_argument("--mailto", help="administrator mailbox (default: root@<fqdn>)")
    auto.add_argument("--ssh-key-file", action="append", default=[], help="OpenSSH public key for root (repeatable)")
    auto.add_argument("--network", choices=["dhcp", "static"], help="network source (default: dhcp)")
    auto.add_argument("--cidr", help="static address, A.B.C.D/NN (with --network static)")
    auto.add_argument("--gateway", help="static default gateway (with --network static)")
    auto.add_argument("--dns", help="static resolver IP (with --network static; the schema carries one)")
    auto.add_argument(
        "--nic-filter",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="UDEV match selecting the interface, as 'device-match network' accepts it (repeatable)",
    )
    auto.add_argument(
        "--filesystem",
        choices=list(proxmox.FILESYSTEMS),
        help="root filesystem (default: [proxmox] filesystem, else ext4)",
    )
    auto.add_argument("--disk", action="append", default=[], help="explicit device, /dev/... (repeatable)")
    auto.add_argument(
        "--disk-filter",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="UDEV match the installer resolves on the target, as 'device-match disk' accepts it (repeatable)",
    )
    auto.add_argument("--filter-match", choices=["any", "all"], default="all", help="combine disk filters (default all)")
    auto.add_argument("--zfs-raid", choices=list(proxmox.ZFS_RAIDS), help="ZFS raid level (default RAID0)")
    auto.add_argument("--generate-only", action="store_true", help="generate and validate only; publish nothing")
    auto.add_argument("--stage", action="store_true", help="stage the prepared ISO for pxe and rebuild the menus")
    auto.add_argument("--dry-run", action="store_true")
    auto.set_defaults(func=cmd_proxmox_auto)

    remove = commands.add_parser("remove-media", help="remove staged media")
    remove.add_argument("--media-id", required=True)
    remove.add_argument("--yes", action="store_true", help="confirm deletion")
    remove.add_argument("--dry-run", action="store_true")
    common(remove)
    remove.set_defaults(func=cmd_remove_media)

    listing = commands.add_parser("list-media", help="list registered media")
    common(listing)
    listing.set_defaults(func=cmd_list_media)

    discover_cmd = commands.add_parser("usb-discover", help="list block devices with safety status (read-only)")
    discover_cmd.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    discover_cmd.set_defaults(func=cmd_usb_discover)

    inspect_cmd = commands.add_parser("usb-inspect", help="show device identity and safety report (read-only)")
    inspect_cmd.add_argument("--device", required=True)
    inspect_cmd.add_argument("--allow-non-removable", action="store_true")
    inspect_cmd.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    inspect_cmd.set_defaults(func=cmd_usb_inspect)

    usb_plan = commands.add_parser("usb-plan", help="plan the USB device workflow without executing it")
    usb_plan.add_argument("--device", required=True)
    usb_plan.add_argument("--mount-root", default=None)
    usb_plan.add_argument("--allow-non-removable", action="store_true")
    usb_plan.add_argument("--theme", default=None)
    usb_plan.add_argument("--uuid", default="")
    usb_plan.add_argument("--label", default=None)
    usb_plan.add_argument("--http-base", default=None)
    usb_plan.add_argument("--tftp-server", default=None)
    usb_plan.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    usb_plan.set_defaults(func=cmd_usb_plan)

    profiles = commands.add_parser("list-profiles", help="list provisioning profiles")
    common(profiles)
    profiles.set_defaults(func=cmd_list_profiles)

    add_profile = commands.add_parser("add-profile", help="register a provisioning profile")
    add_profile.add_argument("--id", required=True)
    add_profile.add_argument("--family", required=True)
    add_profile.add_argument("--label")
    add_profile.add_argument("--description")
    add_profile.add_argument("--preseed", action="append", default=[])
    add_profile.add_argument("--packages", action="append", default=[])
    add_profile.add_argument("--copy-from", help="copy an external preseed into profiles/<family>/<id>.cfg and register it")
    add_profile.add_argument("--force", action="store_true", help="replace an existing copied preseed")
    add_profile.add_argument("--no-build", dest="build", action="store_false", help="register only; do not rebuild the pxe menus")
    add_profile.add_argument("--dry-run", action="store_true")
    common(add_profile)
    add_profile.set_defaults(func=cmd_add_profile)

    validate = commands.add_parser("validate", help="validate manifests, profiles and menus")
    common(validate)
    validate.set_defaults(func=cmd_validate)

    menu = commands.add_parser("build-menu", help="generate GRUB menus only")
    menu.add_argument("--theme", default=None)
    menu.add_argument("--timeout", type=int, default=None)
    menu.add_argument("--uuid", default="", help="filesystem UUID for removable media")
    menu.add_argument("--label", default=None, help="filesystem label for removable media")
    menu.add_argument("--http-base", default=None)
    menu.add_argument("--tftp-server", default=None)
    menu.add_argument("--dry-run", action="store_true")
    common(menu)
    menu.set_defaults(func=cmd_build_menu)

    deploy = commands.add_parser("deploy", help="apply a validated deployment plan")
    deploy.add_argument("--destination", type=Path, help="deployment root (mounted USB root, HTTP root)")
    deploy.add_argument("--device", help="USB block device for the physical workflow")
    deploy.add_argument("--execute", action="store_true", help="execute the physical USB workflow (requires --confirm or a terminal)")
    deploy.add_argument("--confirm", help="device confirmation token from usb-plan")
    deploy.add_argument("--mount-root", default=None, help="dedicated mount root for the physical workflow")
    deploy.add_argument("--allow-non-removable", action="store_true", help="permit a fixed disk that passes every other safety check")
    deploy.add_argument("--theme", default=None)
    deploy.add_argument("--uuid", default="")
    deploy.add_argument("--label", default=None)
    deploy.add_argument("--http-base", default=None)
    deploy.add_argument("--tftp-server", default=None)
    deploy.add_argument("--dry-run", action="store_true")
    common(deploy)
    deploy.set_defaults(func=cmd_deploy)

    tui = provision.add_parser("tui", help="launch the interactive Textual console")
    tui.add_argument("--workspace", default="dashboard", choices=["dashboard", "media", "profiles", "usb", "pxe", "history", "settings"])
    tui.set_defaults(func=cmd_tui)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the CLI.

    Args:
        argv: Optional argument vector, defaults to ``sys.argv[1:]``.

    Returns:
        Process exit code.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    configure(getattr(args, "log_level", "warning"))
    try:
        return int(args.func(args))
    except UnsafeDeviceError as exc:
        print(exc.report.describe(), file=sys.stderr)
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INVALID
    except WorkflowFailure as exc:
        print(exc.report, file=sys.stderr)
        return EXIT_ERROR
    except (AuthorizationError, IdentityChangedError, DeviceNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INVALID
    except ValidationError as exc:
        for problem in exc.problems:
            print(f"problem: {problem}", file=sys.stderr)
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INVALID
    except ProvisioningError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
