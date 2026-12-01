"""Profile service: registry access, composition and previews."""

from __future__ import annotations

from dataclasses import dataclass

from provisioning.api.application import ProvisioningApplication
from provisioning.api.models import ProfileView
from provisioning.errors import ValidationError
from provisioning.packages.manifest import PKGSEL_PLACEHOLDER, PackageManifest, load_package_files
from provisioning.preseed.compose import PreseedDocument, compose_preseed
from provisioning.preseed.validate import validate_preseed
from provisioning.profiles.load import Profile
from provisioning.profiles.validate import validate_registry


@dataclass(frozen=True)
class ProfilePreview:
    """Composed preview of one profile.

    Attributes:
        profile_id: Profile identifier.
        preseed: Rendered preseed text.
        packages: Resolved package names.
        problems: Validation problems.
    """

    profile_id: str
    preseed: str
    packages: tuple[str, ...]
    problems: tuple[str, ...]

    @property
    def valid(self) -> bool:
        """Return whether the preview validated."""
        return not self.problems


class ProfileService:
    """Profile operations shared by every interface."""

    def __init__(self, application: ProvisioningApplication) -> None:
        """Bind the service to an application.

        Args:
            application: Shared application service.
        """
        self.app = application

    def views(self) -> list[ProfileView]:
        """Return every profile with its validation state, sorted by id."""
        rows: list[ProfileView] = []
        for profile_id in self.app.registry.ids():
            profile = self.app.registry.get(profile_id)
            problems = list(profile.validate())
            packages: tuple[str, ...] = ()
            try:
                manifest = load_package_files(profile.package_files)
                packages = tuple(manifest.packages)
                document = compose_preseed(profile, packages=manifest)
                problems.extend(validate_preseed(document))
            except ValidationError as exc:
                problems.append(str(exc))
                problems.extend(exc.problems)
            rows.append(
                ProfileView(
                    profile_id=profile.id,
                    label=profile.label,
                    family=profile.family,
                    description=profile.description,
                    preseed_files=tuple(_relative(path, self.app.repository) for path in profile.preseed_files),
                    package_files=tuple(_relative(path, self.app.repository) for path in profile.package_files),
                    packages=packages,
                    problems=tuple(problems),
                )
            )
        return rows

    def get(self, profile_id: str) -> ProfileView:
        """Return one profile view.

        Raises:
            ValidationError: If the id is unknown.
        """
        for view in self.views():
            if view.profile_id == profile_id:
                return view
        raise ValidationError(f"unknown profile {profile_id!r}")

    def preview(self, profile_id: str) -> ProfilePreview:
        """Compose a profile and return the rendered preseed."""
        profile = self.app.registry.get(profile_id)
        manifest = load_package_files(profile.package_files)
        document = compose_preseed(profile, packages=manifest)
        problems = validate_preseed(document)
        return ProfilePreview(
            profile_id=profile_id,
            preseed=document.render(profile_id=profile_id),
            packages=tuple(manifest.packages),
            problems=tuple(problems),
        )

    def documents(self) -> dict[str, PreseedDocument]:
        """Compose every profile for a family present in the manifest."""
        documents: dict[str, PreseedDocument] = {}
        families = {record.family for record in self.app.manifest.records.values()}
        for family in sorted(families):
            for profile in self.app.registry.for_family(family):
                documents[profile.id] = self._document(profile)
        return documents

    def all_documents(self) -> dict[str, PreseedDocument]:
        """Compose every registered profile."""
        return {profile_id: self._document(self.app.registry.get(profile_id)) for profile_id in self.app.registry.ids()}

    def validate(self) -> list[str]:
        """Validate the whole registry."""
        problems = validate_registry(self.app.registry, set(self.app.rules.families))
        return problems

    def package_manifest(self, profile_id: str) -> PackageManifest:
        """Return the merged package manifest for a profile."""
        profile = self.app.registry.get(profile_id)
        return load_package_files(profile.package_files)

    def render_pkgsel(self, profile_id: str) -> str:
        """Return the package selection rendered for ``pkgsel/include``."""
        manifest = self.package_manifest(profile_id)
        return manifest.render_pkgsel() or PKGSEL_PLACEHOLDER

    def _document(self, profile: Profile) -> PreseedDocument:
        """Compose one profile, validating the result."""
        manifest = load_package_files(profile.package_files)
        document = compose_preseed(profile, packages=manifest)
        problems = validate_preseed(document)
        if problems:
            raise ValidationError(f"profile {profile.id} produced an invalid preseed", problems)
        return document


def _relative(path, repository) -> str:  # noqa: ANN001
    """Return a path relative to the repository when possible."""
    try:
        return path.relative_to(repository).as_posix()
    except ValueError:
        return str(path)
