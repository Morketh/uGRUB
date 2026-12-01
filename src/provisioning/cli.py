"""Command line interface for the provisioning control plane.

``ugrpc provision ...`` is the only entry point. Every command is a thin wrapper
around a library function so the behaviour is unit testable without a terminal.
Commands never activate services and never touch a block device.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path

from provisioning import __version__
from provisioning.deployment.base import DeploymentPlan
from provisioning.deployment.pxe import NetworkOptions, PxeBackend
from provisioning.deployment.usb import UsbBackend
from provisioning.deployment.usb_device import (
    SubprocessRunner,
    SystemProbe,
    UsbWorkflow,
    check_device,
    discover_devices,
)
from provisioning.deployment.usb_device.discover import DeviceNotFoundError, inspect_device
from provisioning.deployment.usb_device.workflow import (
    AuthorizationError,
    IdentityChangedError,
    UnsafeDeviceError,
    WorkflowFailure,
)
from provisioning.errors import ProvisioningError, ValidationError
from provisioning.grub.generate import GrubOptions
from provisioning.grub.model import MENU_CAPABLE_HANDLERS, build_menu_model
from provisioning.log import configure, get_logger
from provisioning.media.detect import HANDLERS, ClassificationRules, classify
from provisioning.media.inspect import IsoImage, inspect_iso
from provisioning.media.manifest import BootCapabilities, MediaManifest, MediaRecord, TargetState
from provisioning.media.stage import StageRequest, prune, stage_media
from provisioning.packages.manifest import load_package_files
from provisioning.preseed.compose import PreseedDocument, compose_preseed
from provisioning.preseed.validate import validate_preseed
from provisioning.profiles.load import ProfileRegistry
from provisioning.profiles.validate import validate_registry
from provisioning.workspace import Workspace

LOG = get_logger("cli")
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_INVALID = 2


@dataclass
class Context:
    """Resolved paths and configuration for one command invocation.

    Attributes:
        repo: Repository root.
        workspace: Content store root.
        rules: Classification rules.
        registry: Profile registry.
    """

    repo: Path
    workspace: Workspace
    rules: ClassificationRules
    registry: ProfileRegistry
    manifest: MediaManifest = field(default_factory=MediaManifest)

    @classmethod
    def load(cls, args: argparse.Namespace) -> Context:
        """Build a context from parsed arguments."""
        repo = Path(getattr(args, "repo", None) or Path(__file__).resolve().parents[2]).resolve()
        root = Path(getattr(args, "root", None) or repo / "state")
        rules = ClassificationRules.load(repo / "config")
        registry = ProfileRegistry.load(repo)
        workspace = Workspace(root=root)
        manifest = MediaManifest.load(workspace.manifest_path)
        return cls(repo=repo, workspace=workspace, rules=rules, registry=registry, manifest=manifest)


# --------------------------------------------------------------------------- #
# inspect
# --------------------------------------------------------------------------- #
def cmd_inspect(args: argparse.Namespace) -> int:
    """Inspect an ISO without staging it."""
    context = Context.load(args)
    image = inspect_iso(args.iso)
    metadata = classify(
        image,
        context.rules,
        distro=args.distro,
        family=args.family,
        category=args.category,
        unattended_profiles=tuple(profile.id for profile in context.registry.for_family(args.family or "debian")),
    )
    payloads = _payload_map(image, metadata.handler, metadata.family, args.with_live_root)
    report = {
        "iso": str(image.path),
        "volume_id": image.volume_id,
        "size": image.size,
        "classification": {
            "category": metadata.category,
            "family": metadata.family,
            "distro": metadata.distro,
            "label": metadata.label,
            "version": metadata.version,
            "arch": metadata.arch,
            "handler": metadata.handler,
            "bios": metadata.bios,
            "uefi": metadata.uefi,
            "usb": metadata.usb,
            "pxe": metadata.pxe,
            "unattended": metadata.unattended,
        },
        "payloads": payloads,
        "notes": list(metadata.notes),
        "eltorito": [entry.platform for entry in image.eltorito],
    }
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(metadata.describe())
        for role, path in sorted(payloads.items()):
            print(f"  payload {role:8s} {path}")
        for note in metadata.notes:
            print(f"  note    {note}")
    return EXIT_OK


# --------------------------------------------------------------------------- #
# add-media
# --------------------------------------------------------------------------- #
def cmd_add_media(args: argparse.Namespace) -> int:
    """Inspect, classify, stage and register media, then refresh menus."""
    context = Context.load(args)
    image = inspect_iso(args.iso)
    metadata = classify(
        image,
        context.rules,
        distro=args.distro,
        family=args.family,
        category=args.category,
    )
    targets = _resolve_targets(args.target)

    if "pxe" in targets and not metadata.pxe:
        raise ValidationError(
            f"{image.path.name}: media is not network boot capable (handler {metadata.handler!r}); "
            "add it to USB only, or supply a dedicated network boot adapter"
        )
    if "usb" in targets and not metadata.usb:
        raise ValidationError(f"{image.path.name}: media has no removable-media boot payload")

    if metadata.handler not in MENU_CAPABLE_HANDLERS:
        raise ValidationError(
            f"{image.path.name}: handler {metadata.handler!r} has no implemented boot adapter (deferred); this media cannot be deployed by ugrpc yet"
        )

    payloads = _payload_map(image, metadata.handler, metadata.family, args.with_live_root)
    if not payloads.get("kernel"):
        raise ValidationError(f"{image.path.name}: no kernel payload found for handler {metadata.handler!r}")
    if "pxe" in targets and metadata.handler in {"debian_live", "casper_live"} and "squashfs" not in payloads:
        raise ValidationError(
            f"{image.path.name}: live media needs its root filesystem over the network; re-run with --with-live-root, or restrict this media to --target usb"
        )

    media_id = _media_id(metadata)
    existing = context.manifest.records.get(media_id)
    if existing is not None and not args.overwrite:
        raise ValidationError(f"media {media_id} is already registered; pass --overwrite to replace it")

    profiles = [profile.id for profile in context.registry.for_family(metadata.family)]
    capabilities = BootCapabilities(
        bios=metadata.bios,
        uefi=metadata.uefi,
        usb=metadata.usb,
        pxe=metadata.pxe,
        normal=metadata.usb or metadata.pxe,
        unattended=bool(profiles) and metadata.family == "debian" and metadata.pxe,
    )

    record = MediaRecord(
        media_id=media_id,
        name=args.name or f"{metadata.label} {metadata.version}".strip(),
        category=metadata.category,
        family=metadata.family,
        distro=metadata.distro,
        version=metadata.version,
        arch=metadata.arch,
        handler=metadata.handler,
        iso_filename=image.path.name,
        iso_size=image.size,
        sha256="",
        capabilities=capabilities,
        profiles=profiles,
        targets={},
        notes=list(metadata.notes),
        payload_sources=dict(payloads),
    )

    for target in targets:
        request = StageRequest(
            iso_path=image.path,
            target=target,
            category=metadata.category,
            family=metadata.family,
            slug=media_id,
            payloads=payloads,
            dry_run=args.dry_run,
            overwrite=args.overwrite,
        )
        result = stage_media(context.workspace, request)
        record.sha256 = record.sha256 or result.sha256
        record.targets[target] = TargetState(
            staged=not args.dry_run,
            path=_deployment_path(target, metadata.category, metadata.family, media_id),
            payloads={role: str(path) for role, path in result.payload_paths.items()},
        )
        print(f"{'would stage' if args.dry_run else 'staged'} {image.path.name} -> {target} at {result.staged_dir}")

    if args.dry_run:
        print("dry run: manifest and menus were not modified")
        return EXIT_OK

    problems = record.validate(set(context.rules.categories))
    if problems:
        raise ValidationError("records produced by this add-media run are invalid", problems)

    context.manifest.add(record)
    context.manifest.save(context.workspace.manifest_path)
    print(f"registered media {media_id}")
    build_menu_core(context, targets, _grub_options(args))
    return EXIT_OK


# --------------------------------------------------------------------------- #
# remove-media
# --------------------------------------------------------------------------- #
def cmd_remove_media(args: argparse.Namespace) -> int:
    """Remove staged media for one or both targets."""
    context = Context.load(args)
    record = context.manifest.records.get(args.media_id)
    if record is None:
        raise ValidationError(f"unknown media id: {args.media_id}")
    targets = _resolve_targets(args.target)
    if not args.yes and not args.dry_run:
        raise ProvisioningError("remove-media requires --yes; re-run with --yes to confirm")

    for target in targets:
        state = record.targets.get(target)
        if state is None or not state.staged:
            print(f"{target}: nothing staged for {args.media_id}")
            continue
        if args.dry_run:
            print(f"would remove {target} media at {state.path}")
            continue
        prune(context.workspace, target, record.category, record.family, record.media_id)
        record.targets.pop(target, None)
        print(f"removed {target} media for {args.media_id}")

    if args.dry_run:
        return EXIT_OK

    if record.targets:
        context.manifest.add(record)
    else:
        context.manifest.remove(record.media_id)
    context.manifest.save(context.workspace.manifest_path)
    build_menu_core(context, targets, _grub_options(args))
    return EXIT_OK


# --------------------------------------------------------------------------- #
# USB device commands
# --------------------------------------------------------------------------- #
def _usb_workflow(context: Context, args: argparse.Namespace) -> UsbWorkflow:
    """Build a USB hardware workflow with the control plane as staging provider.

    Args:
        context: Loaded command context.
        args: Parsed arguments carrying device, mount root and theme options.

    Returns:
        A workflow whose staging callback renders menus with the verified UUID.
    """
    options = _grub_options(args)
    records = list(context.manifest.records.values())
    documents: dict[str, PreseedDocument] | None = None

    def stage(mount_root: Path, uuid: str) -> list[Path]:
        nonlocal documents
        if documents is None:
            documents = _preseed_documents(context)
        staged_options = replace(options, uuid=uuid)
        model = build_menu_model(records, context.registry, context.rules, "usb")
        plan = UsbBackend().plan(
            model,
            staged_options,
            preseed_documents=documents,
            media_root=context.workspace.media_root,
            device="",
        )
        problems = plan.validate()
        if problems:
            raise ValidationError("USB staging plan is invalid", problems)
        return UsbBackend().apply(plan, mount_root)

    return UsbWorkflow(
        args.device,
        mount_root=getattr(args, "mount_root", "/mnt/ugrub") or "/mnt/ugrub",
        runner=SubprocessRunner(),
        probe=SystemProbe(),
        allow_non_removable=bool(getattr(args, "allow_non_removable", False)),
        stage_callback=stage,
    )


def cmd_usb_discover(args: argparse.Namespace) -> int:
    """List whole disks with their safety status. Read-only."""
    runner = SubprocessRunner()
    probe = SystemProbe()
    devices = discover_devices(runner, probe)
    rows = []
    for device in devices:
        report = check_device(device, devices, probe, extra_mount_root=None)
        rows.append(
            {
                "path": device.path,
                "name": device.name,
                "sysfs": device.sysfs_path,
                "size_bytes": device.size_bytes,
                "model": device.model,
                "vendor": device.vendor,
                "serial": device.serial,
                "wwn": device.wwn,
                "transport": device.transport,
                "removable": device.removable,
                "partition_table": device.partition_table,
                "partitions": [
                    {
                        "path": part.path,
                        "size_bytes": part.size_bytes,
                        "filesystem": part.filesystem,
                        "label": part.label,
                        "uuid": part.uuid,
                        "mountpoints": list(part.mountpoints),
                    }
                    for part in device.partitions
                ],
                "eligible": report.eligible,
                "blocked_by": report.problems,
                "confirmation_token": device.confirmation_token(),
            }
        )
    if args.json:
        print(json.dumps(rows, indent=2))
        return EXIT_OK
    if not rows:
        print("no block devices found")
        return EXIT_OK
    print(f"{'device':12s} {'size':>8s} {'tran':6s} {'rm':3s} {'eligible':9s} identity")
    for row in rows:
        size = f"{row['size_bytes'] / (1024**3):.1f}G"
        print(
            f"{row['path']:12s} {size:>8s} {row['transport'] or '-':6s} {str(row['removable']):3s} {'yes' if row['eligible'] else 'no':9s} {row['vendor']} {row['model']}"
        )
    return EXIT_OK


def cmd_usb_inspect(args: argparse.Namespace) -> int:
    """Show the full identity and safety report for one device. Read-only."""
    runner = SubprocessRunner()
    probe = SystemProbe()
    devices = discover_devices(runner, probe)
    device = inspect_device(runner, probe, args.device)
    report = check_device(device, devices, probe, allow_non_removable=bool(args.allow_non_removable), extra_mount_root=None)
    payload = {
        "device": {
            "path": device.path,
            "name": device.name,
            "sysfs": device.sysfs_path,
            "major_minor": device.major_minor,
            "size_bytes": device.size_bytes,
            "vendor": device.vendor,
            "model": device.model,
            "serial": device.serial,
            "wwn": device.wwn,
            "transport": device.transport,
            "removable": device.removable,
            "read_only": device.read_only,
            "partition_table": device.partition_table,
            "confirmation_token": device.confirmation_token(),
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
            for part in device.descendants()
        ],
        "safety": {"eligible": report.eligible, "problems": report.problems, "notes": report.notes},
    }
    if args.json:
        print(json.dumps(payload, indent=2))
        return EXIT_INVALID if report.problems else EXIT_OK
    for line in device.describe_lines():
        print(line)
    print(report.describe())
    print(f"confirmation token: {device.confirmation_token()}")
    return EXIT_INVALID if report.problems else EXIT_OK


def cmd_usb_plan(args: argparse.Namespace) -> int:
    """Print the destructive plan for a device without touching it."""
    context = Context.load(args)
    workflow = _usb_workflow(context, args)
    plan = workflow.plan()
    if args.json:
        print(
            json.dumps(
                {
                    "device": plan.device.path,
                    "token": plan.token,
                    "mount_root": plan.mount_root,
                    "eligible": plan.safety.eligible,
                    "steps": [
                        {"index": step.index, "description": step.description, "argv": list(step.argv), "target": step.target, "destructive": step.destructive}
                        for step in plan.steps
                    ],
                    "warnings": plan.warnings,
                },
                indent=2,
            )
        )
        return EXIT_OK
    print(plan.describe())
    print("\ndry run: no device was modified.")
    return EXIT_OK


# --------------------------------------------------------------------------- #
# read-only commands
# --------------------------------------------------------------------------- #
def cmd_list_media(args: argparse.Namespace) -> int:
    """List registered media."""
    context = Context.load(args)
    records: list[MediaRecord] | object = list(context.manifest.records.values())
    if args.target == "both":
        records = list(context.manifest.records.values())
    else:
        records = context.manifest.for_target(args.target)
    rows = [
        {
            "media_id": record.media_id,
            "name": record.name,
            "category": record.category,
            "family": record.family,
            "version": record.version,
            "arch": record.arch,
            "targets": sorted(record.targets),
            "bios": record.capabilities.bios,
            "uefi": record.capabilities.uefi,
        }
        for record in sorted(records, key=lambda item: item.media_id)
    ]
    if args.json:
        print(json.dumps(rows, indent=2))
        return EXIT_OK
    if not rows:
        print("no media registered")
        return EXIT_OK
    print(f"{'media_id':40s} {'category':12s} {'family':9s} {'targets':10s} name")
    for row in rows:
        print(f"{row['media_id']:40s} {row['category']:12s} {row['family']:9s} {','.join(row['targets']):10s} {row['name']}")
    return EXIT_OK


def cmd_list_profiles(args: argparse.Namespace) -> int:
    """List registered provisioning profiles."""
    context = Context.load(args)
    rows = [
        {"id": profile.id, "family": profile.family, "label": profile.label, "description": profile.description}
        for profile in context.registry.profiles.values()
    ]
    rows.sort(key=lambda row: row["id"])
    if args.json:
        print(json.dumps(rows, indent=2))
        return EXIT_OK
    print(f"{'id':24s} {'family':9s} {'label':14s} description")
    for row in rows:
        print(f"{row['id']:24s} {row['family']:9s} {row['label']:14s} {row['description']}")
    return EXIT_OK


def cmd_add_profile(args: argparse.Namespace) -> int:
    """Register a profile by appending to the declarative registry."""
    context = Context.load(args)
    registry_path = context.repo / "config" / "profiles.toml"
    if args.id in context.registry.profiles:
        raise ValidationError(f"profile {args.id} already registered")
    for relative in [*args.preseed, *args.packages]:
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
        *[f'    "{_toml(item)}",' for item in args.preseed],
        "]",
        "packages = [",
        *[f'    "{_toml(item)}",' for item in args.packages],
        "]",
        "",
    ]
    original = registry_path.read_text(encoding="utf-8")
    candidate = original.rstrip() + "\n" + "\n".join(block)
    if args.dry_run:
        print("dry run: would append profile block:")
        print("\n".join(block))
        return EXIT_OK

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
    print(f"registered profile {args.id}")
    return EXIT_OK


def cmd_validate(args: argparse.Namespace) -> int:
    """Validate manifests, profiles, preseed composition and GRUB references."""
    context = Context.load(args)
    problems: list[str] = []
    problems.extend(context.manifest.validate(set(context.rules.categories)))
    problems.extend(validate_registry(context.registry, set(context.rules.families)))

    for target in _resolve_targets(args.target):
        for firmware in ("bios", "uefi"):
            plan = _plan_for(context, target, _grub_options(args), firmware)
            problems.extend(f"{target}/{firmware}: {problem}" for problem in plan.validate())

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
    written = build_menu_core(context, _resolve_targets(args.target), _grub_options(args), dry_run=args.dry_run)
    for path in written:
        print(f"{'would write' if args.dry_run else 'wrote'} {path}")
    return EXIT_OK


def cmd_deploy(args: argparse.Namespace) -> int:
    """Apply a validated deployment plan, or plan a physical USB workflow."""
    context = Context.load(args)
    targets = _resolve_targets(args.target)
    device = getattr(args, "device", "") or ""
    if "usb" in targets and device:
        return _deploy_usb_device(context, args)
    problems: list[str] = []
    plans: list[tuple[str, DeploymentPlan]] = []
    for target in targets:
        plan = _plan_for(context, target, _grub_options(args), None, device=device)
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
    """Plan, authorize and optionally execute the physical USB workflow.

    Args:
        context: Loaded command context.
        args: Parsed arguments.

    Returns:
        Process exit code.
    """
    workflow = _usb_workflow(context, args)
    plan = workflow.plan()

    if args.json:
        print(
            json.dumps(
                {
                    "device": plan.device.path,
                    "token": plan.token,
                    "mount_root": plan.mount_root,
                    "eligible": plan.safety.eligible,
                    "steps": [
                        {"index": step.index, "description": step.description, "argv": list(step.argv), "target": step.target, "destructive": step.destructive}
                        for step in plan.steps
                    ],
                    "warnings": plan.warnings,
                },
                indent=2,
            )
        )
    else:
        print(plan.describe())

    if not getattr(args, "execute", False):
        print("\ndry run: no device was modified. Re-run with --execute --confirm <token> after reviewing the plan.")
        return EXIT_OK

    token = getattr(args, "confirm", None)
    if not token:
        token = _interactive_confirm(plan)
    authorization = workflow.authorize(token)
    results = workflow.execute(authorization)
    if args.json:
        print(
            json.dumps(
                {"steps": [{"description": item.description, "argv": list(item.argv), "exit_code": item.exit_code, "detail": item.detail} for item in results]},
                indent=2,
            )
        )
    else:
        for item in results:
            print(f"ok  {item.description}" + (f"  [{item.detail}]" if item.detail else ""))
        print(f"\nUSB media prepared on {plan.device.path}. Unmount verification is complete; remove the device safely.")
    return EXIT_OK


def _interactive_confirm(plan) -> str:  # noqa: ANN001
    """Ask the operator for the device node and the identity token.

    Args:
        plan: Workflow plan describing the selected device.

    Returns:
        The confirmation token typed by the operator.

    Raises:
        AuthorizationError: If the terminal is not interactive or the device
            node does not match the selected device.
    """
    if not sys.stdin.isatty():
        raise AuthorizationError("--execute without --confirm requires an interactive terminal")
    typed = input(f"Type the device node {plan.device.path} to confirm destruction: ").strip()
    if typed != plan.device.path:
        raise AuthorizationError("device confirmation did not match the selected device")
    print(f"This will destroy: {', '.join(part.path for part in plan.device.partitions) or plan.device.path}")
    token = input(f"Type the confirmation token {plan.token}: ").strip()
    return token


# --------------------------------------------------------------------------- #
# shared helpers
# --------------------------------------------------------------------------- #
def build_menu_core(
    context: Context,
    targets: list[str],
    options: GrubOptions,
    *,
    dry_run: bool = False,
) -> list[Path]:
    """Write generated menus and preseed files for the given targets.

    Args:
        context: Loaded command context.
        targets: Deployment targets to regenerate.
        options: GRUB renderer options.
        dry_run: Report destinations without writing.

    Returns:
        Paths written, or would-be paths for a dry run.

    Raises:
        ValidationError: If the menu model or a deployment plan is invalid.
    """
    written: list[Path] = []
    for target in targets:
        records = list(context.manifest.records.values())
        model = build_menu_model(records, context.registry, context.rules, target)
        for media_id, reason in model.suppressed:
            LOG.debug("menu entry suppressed", extra={"media": media_id, "target": target, "reason": reason})
        plan = _plan_for(context, target, options, None)
        problems = plan.validate()
        if problems:
            raise ValidationError(f"{target} deployment plan is invalid", problems)

        for artifact in plan.artifacts:
            if artifact.content is None:
                continue
            destination = _artifact_destination(context, target, artifact.relative_path)
            if destination is None:
                continue
            if dry_run:
                written.append(destination)
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(artifact.content, encoding="utf-8")
            destination.chmod(artifact.mode)
            written.append(destination)
    return written


def _artifact_destination(context: Context, target: str, relative_path: str) -> Path | None:
    """Map a plan artifact to a workspace path, or ``None`` when build-menu must skip it.

    ``build-menu`` owns generated configuration only: ``generated/`` menus and the
    preseed files served or copied by a deployment. Boot media, themes and ISOs
    belong to ``deploy``.
    """
    if not relative_path.startswith(("generated/", "preseed/")):
        return None
    return context.workspace.root / relative_path


def _plan_for(context: Context, target: str, options: GrubOptions, firmware: str | None, device: str = "") -> DeploymentPlan:
    """Build a deployment plan, optionally restricted to one firmware output."""
    records = list(context.manifest.records.values())
    model = build_menu_model(records, context.registry, context.rules, target)
    documents = _preseed_documents(context)
    if target == "usb":
        plan = UsbBackend().plan(
            model,
            options,
            theme_source=context.repo / "grub" / "themes",
            preseed_documents=documents,
            media_root=context.workspace.media_root,
            device=device,
        )
    else:
        plan = PxeBackend().plan(
            model,
            options,
            network=_network_options(options),
            preseed_documents=documents,
            http_root=context.workspace.root,
        )
    if firmware is not None:
        plan.artifacts = [item for item in plan.artifacts if f"/{firmware}/" in item.relative_path or firmware not in {"bios", "uefi"}]
    return plan


def _preseed_documents(context: Context) -> dict[str, PreseedDocument]:
    """Compose every registered profile for the family present in the manifest."""
    families = {record.family for record in context.manifest.records.values()}
    documents: dict[str, PreseedDocument] = {}
    for family in sorted(families):
        for profile in context.registry.for_family(family):
            packages = load_package_files(profile.package_files)
            document = compose_preseed(profile, packages=packages)
            problems = validate_preseed(document)
            if problems:
                raise ValidationError(f"profile {profile.id} produced an invalid preseed", problems)
            documents[profile.id] = document
    return documents


def _network_options(options: GrubOptions) -> NetworkOptions:
    """Derive network options from GRUB options."""
    host, _, _port = options.http_base.partition(":")
    octets = host.split(".")
    network = ".".join([*octets[:3], "0"]) if len(octets) == 4 else "192.168.2.0"
    return NetworkOptions(
        interface="vmbr0",
        network=network,
        netmask="255.255.255.0",
        http_base=options.http_base,
        tftp_server=options.tftp_server,
    )


def _payload_map(image: IsoImage, handler: str, family: str, with_live_root: bool) -> dict[str, str]:
    """Return the payload paths a handler needs from an image.

    Args:
        image: Inspected image.
        handler: Layout adapter name.
        family: OS family.
        with_live_root: Whether to extract the live squashfs as well.

    Returns:
        Mapping of payload role to in-image path.
    """
    spec = HANDLERS.get(handler, {})
    payloads: dict[str, str] = {}
    kernel_glob = str(spec.get("kernel_glob", ""))
    initrd_glob = str(spec.get("initrd_glob", ""))
    kernels = image.find(kernel_glob) if kernel_glob else []
    initrds = image.find(initrd_glob) if initrd_glob else []
    if kernels:
        payloads["kernel"] = kernels[0]
    if initrds:
        payloads["initrd"] = initrds[0]
    if with_live_root:
        squashfs = image.find("*filesystem.squashfs")
        if squashfs:
            payloads["squashfs"] = squashfs[0]
    return payloads


def _media_id(metadata) -> str:  # noqa: ANN001
    """Return a stable media identifier."""
    return f"{metadata.distro}-{metadata.version}-{metadata.arch}".replace("/", "-").lower()


def _deployment_path(target: str, category: str, family: str, media_id: str) -> str:
    """Return the deployment relative path recorded in the manifest."""
    if target == "usb":
        return f"images/{category}/{family}/{media_id}"
    return f"media/pxe/{category}/{family}/{media_id}"


def _resolve_targets(value: str) -> list[str]:
    """Expand a ``--target`` value into a list of targets."""
    if value == "both":
        return ["usb", "pxe"]
    return [value]


def _grub_options(args: argparse.Namespace) -> GrubOptions:
    """Build renderer options from CLI arguments."""
    return GrubOptions(
        theme=getattr(args, "theme", "Stylish"),
        timeout=int(getattr(args, "timeout", 10) or 10),
        uuid=getattr(args, "uuid", "") or "",
        label=getattr(args, "label", "MULTIBOOT") or "MULTIBOOT",
        http_base=getattr(args, "http_base", "192.168.2.104:8080") or "192.168.2.104:8080",
        tftp_server=getattr(args, "tftp_server", "192.168.2.104") or "192.168.2.104",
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
    usb_plan.add_argument("--mount-root", default="/mnt/ugrub")
    usb_plan.add_argument("--allow-non-removable", action="store_true")
    usb_plan.add_argument("--theme", default="Stylish")
    usb_plan.add_argument("--uuid", default="")
    usb_plan.add_argument("--label", default="MULTIBOOT")
    usb_plan.add_argument("--http-base", default="192.168.2.104:8080")
    usb_plan.add_argument("--tftp-server", default="192.168.2.104")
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
    add_profile.add_argument("--dry-run", action="store_true")
    common(add_profile)
    add_profile.set_defaults(func=cmd_add_profile)

    validate = commands.add_parser("validate", help="validate manifests, profiles and menus")
    common(validate)
    validate.set_defaults(func=cmd_validate)

    menu = commands.add_parser("build-menu", help="generate GRUB menus only")
    menu.add_argument("--theme", default="Stylish")
    menu.add_argument("--timeout", type=int, default=10)
    menu.add_argument("--uuid", default="", help="filesystem UUID for removable media")
    menu.add_argument("--label", default="MULTIBOOT", help="filesystem label for removable media")
    menu.add_argument("--http-base", default="192.168.2.104:8080")
    menu.add_argument("--tftp-server", default="192.168.2.104")
    menu.add_argument("--dry-run", action="store_true")
    common(menu)
    menu.set_defaults(func=cmd_build_menu)

    deploy = commands.add_parser("deploy", help="apply a validated deployment plan")
    deploy.add_argument("--destination", type=Path, help="deployment root (mounted USB root, HTTP root)")
    deploy.add_argument("--device", help="USB block device for the physical workflow")
    deploy.add_argument("--execute", action="store_true", help="execute the physical USB workflow (requires --confirm or a terminal)")
    deploy.add_argument("--confirm", help="device confirmation token from usb-plan")
    deploy.add_argument("--mount-root", default="/mnt/ugrub", help="dedicated mount root for the physical workflow")
    deploy.add_argument("--allow-non-removable", action="store_true", help="permit a fixed disk that passes every other safety check")
    deploy.add_argument("--theme", default="Stylish")
    deploy.add_argument("--uuid", default="")
    deploy.add_argument("--label", default="MULTIBOOT")
    deploy.add_argument("--http-base", default="192.168.2.104:8080")
    deploy.add_argument("--tftp-server", default="192.168.2.104")
    deploy.add_argument("--dry-run", action="store_true")
    common(deploy)
    deploy.set_defaults(func=cmd_deploy)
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
    configure(args.log_level)
    try:
        return int(args.func(args))
    except ValidationError as exc:
        for problem in exc.problems:
            print(f"problem: {problem}", file=sys.stderr)
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INVALID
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
    except ProvisioningError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
