"""App declaration for nautobot_aci_models."""

from importlib import metadata

from nautobot.apps import NautobotAppConfig

__version__ = metadata.version(__name__)


class NautobotAciModelsConfig(NautobotAppConfig):
    """App configuration for the nautobot_aci_models app."""

    name = "nautobot_aci_models"
    verbose_name = "Nautobot ACI Models"
    version = __version__
    author = "Eric Fetty"
    description = "Vendor-neutral Cisco ACI intent modeling, reconciliation, and automation for Nautobot."
    base_url = "nautobot-aci-models"
    min_version = "3.1.0"
    max_version = "3.9999"
    required_settings = []
    default_settings = {}
    constance_config = {
        "collection_enabled": (
            False,
            "Enable read-only controller collection jobs for configured ACI/NDO/ND sources.",
            bool,
        ),
        "deploy_enabled": (
            False,
            "Allow people with the deploy permission to change fabrics. Each fabric also needs a deployment integration.",
            bool,
        ),
        "require_approval": (
            False,
            "Require approval before a change is deployed. Turning this on creates a Nautobot approval workflow "
            "definition that you can edit.",
            bool,
        ),
        "endpoint_sampling": (
            False,
            "Enable bounded operational endpoint sample caching (off by default; excluded from intent exports).",
            bool,
        ),
        "snapshot_full_hours": (
            48,
            "Hours to keep every fabric snapshot. Older snapshots are thinned to one per day (1-336).",
            int,
        ),
        "snapshot_retention_days": (
            30,
            "Days to retain superseded observation snapshots and closed findings (1-365).",
            int,
        ),
        "sample_retention_hours": (
            24,
            "Hours to retain optional endpoint samples before expiration (1-24).",
            int,
        ),
        "dashboard_page_size": (
            50,
            "Default page size for ACI dashboard previews and paginated lists (10-100).",
            int,
        ),
    }
    home_view_name = "plugins:nautobot_aci_models:overview"
    config_view_name = "plugins:nautobot_aci_models:settings"
    docs_view_name = "plugins:nautobot_aci_models:docs"
    searchable_models = [
        "fabric",
        "pod",
        "fabricnode",
        "acitenant",
        "context",
        "bridgedomain",
        "endpointgroup",
        "contract",
        "l3out",
        "orchestrator",
        "site",
        "template",
    ]

    def ready(self):
        """Register signal handlers after Nautobot finishes loading the app."""
        super().ready()
        from nautobot_aci_models.signals import connect_signals  # pylint: disable=import-outside-toplevel

        connect_signals()


config = NautobotAciModelsConfig  # pylint:disable=invalid-name
