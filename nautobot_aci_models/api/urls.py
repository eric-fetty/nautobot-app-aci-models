"""REST API router and workflow routes for ``/api/plugins/nautobot-aci-models/``."""

from django.urls import path
from nautobot.apps.api import OrderedDefaultRouter

from nautobot_aci_models.api import views
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS

router = OrderedDefaultRouter()

for _spec in MODEL_ROUTE_SPECS:
    router.register(_spec.slug, views.API_VIEWSETS_BY_MODEL[_spec.model])

urlpatterns = [
    path("intent-schema/", views.IntentSchemaAPIView.as_view(), name="intent-schema"),
    path("plans/preview/", views.PlanPreviewAPIView.as_view(), name="plan-preview"),
    path("plans/<uuid:pk>/commit/", views.PlanCommitAPIView.as_view(), name="plan-commit"),
    path("plans/<uuid:pk>/", views.PlanDetailAPIView.as_view(), name="plan-detail"),
    path("exports/", views.ExportCreateAPIView.as_view(), name="export-create"),
    path("artifacts/<uuid:pk>/", views.ArtifactDownloadAPIView.as_view(), name="artifact-download"),
    path("sources/<uuid:pk>/test/", views.SourceTestAPIView.as_view(), name="source-test"),
    path("sources/<uuid:pk>/collect/", views.SourceCollectAPIView.as_view(), name="source-collect"),
    path("runs/<uuid:pk>/adoption-preview/", views.RunAdoptionPreviewAPIView.as_view(), name="run-adoption-preview"),
    path("runs/<uuid:pk>/", views.SyncRunDetailAPIView.as_view(), name="run-detail"),
] + router.urls
