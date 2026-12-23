"""Django urlpatterns declaration for nautobot_aci_models app."""

from django.templatetags.static import static
from django.urls import path
from django.views.generic import RedirectView
from nautobot.apps.urls import NautobotUIViewSetRouter

from nautobot_aci_models import views
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS

app_name = "nautobot_aci_models"
router = NautobotUIViewSetRouter()

for _spec in MODEL_ROUTE_SPECS:
    router.register(_spec.slug, views.UI_VIEWSETS_BY_MODEL[_spec.model])

urlpatterns = [
    path("", views.OverviewDashboardView.as_view(), name="overview"),
    path("settings/", views.SettingsView.as_view(), name="settings"),
    path("wizard/", views.FirstRunWizardView.as_view(), name="wizard"),
    path("fabrics/<uuid:pk>/checklist/", views.FabricChecklistView.as_view(), name="fabric_checklist"),
    path("trace/binding/<uuid:pk>/", views.WorkloadTraceView.as_view(), name="trace_binding"),
    path("trace/contract/<uuid:pk>/", views.ContractTraceView.as_view(), name="trace_contract"),
    path("csv/<slug:model_slug>/", views.SafeCsvExportView.as_view(), name="csv_export"),
    path("docs/", RedirectView.as_view(url=static("nautobot_aci_models/docs/index.html")), name="docs"),
]

urlpatterns += router.urls
