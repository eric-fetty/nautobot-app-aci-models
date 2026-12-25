"""Django urlpatterns declaration for nautobot_aci_models app."""

from django.templatetags.static import static
from django.urls import path
from django.views.generic import RedirectView
from nautobot.apps.urls import NautobotUIViewSetRouter

from nautobot_aci_models import change_builder_views, change_views, mapping_views, views
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS

app_name = "nautobot_aci_models"
router = NautobotUIViewSetRouter()

for _spec in MODEL_ROUTE_SPECS:
    router.register(_spec.slug, views.UI_VIEWSETS_BY_MODEL[_spec.model])

urlpatterns = [
    path("", views.OverviewDashboardView.as_view(), name="overview"),
    path("settings/", views.SettingsView.as_view(), name="settings"),
    path("what-changed/", change_views.WhatChangedView.as_view(), name="what_changed"),
    path("what-changed/<str:kind>/<uuid:pk>/", change_views.DraftFromEventView.as_view(), name="draft_from_event"),
    path("new-change/", change_views.NewChangeView.as_view(), name="new_change"),
    path("new-change/spreadsheet/", change_builder_views.BulkView.as_view(), name="bulk"),
    path("new-change/retire/", change_builder_views.RetireView.as_view(), name="retire"),
    path("new-change/copy/", change_builder_views.CopyView.as_view(), name="copy"),
    path("changes/<uuid:pk>/details/", change_views.ChangeEditView.as_view(), name="change_details"),
    path("changes/<uuid:pk>/ticket/", change_views.ChangeTicketView.as_view(), name="change_ticket"),
    path("changes/<uuid:pk>/step/<str:step>/", change_views.ChangeActionView.as_view(), name="change_step"),
    path("impact/<str:model>/<uuid:pk>/", change_views.ImpactView.as_view(), name="impact"),
    path("tenants/<uuid:pk>/control/", change_views.TenantControlView.as_view(), name="tenant_control"),
    path("wizard/", views.FirstRunWizardView.as_view(), name="wizard"),
    path("fabrics/<uuid:pk>/checklist/", mapping_views.FabricChecklistView.as_view(), name="fabric_checklist"),
    path(
        "fabrics/<uuid:pk>/checklist/decide/",
        mapping_views.MappingDecisionView.as_view(),
        name="fabric_mapping_decision",
    ),
    path("trace/binding/<uuid:pk>/", views.WorkloadTraceView.as_view(), name="trace_binding"),
    path("trace/contract/<uuid:pk>/", views.ContractTraceView.as_view(), name="trace_contract"),
    path("csv/<slug:model_slug>/", views.SafeCsvExportView.as_view(), name="csv_export"),
    path("docs/", RedirectView.as_view(url=static("nautobot_aci_models/docs/index.html")), name="docs"),
]

urlpatterns += router.urls
