"""uGRUB provisioning control plane.

One shared Python control plane drives two independent deployment backends:
removable USB media and networked PXE boot. Media inspection, classification,
manifests, profiles and the GRUB menu model are target agnostic; only the
deployment backends know how to lay files out for a specific target.
"""

__all__ = ["__version__"]

__version__ = "0.1.0"
