from django.urls import path
from . import views

urlpatterns = [
    path("", views.dashboard, name="studio_seo_dashboard"),
    path("configuracion/", views.settings_edit, name="studio_seo_settings"),
    path("plantillas/", views.templates_list, name="studio_seo_templates"),
    path("plantillas/nueva/", views.template_edit, name="studio_seo_template_add"),
    path("plantillas/<int:pk>/", views.template_edit, name="studio_seo_template_edit"),
    path("plantillas/<int:pk>/<slug:action>/", views.template_action, name="studio_seo_template_action"),
    path("registros/", views.records, name="studio_seo_records"),
    path("registros/<slug:entity>/<str:key>/", views.override_edit, name="studio_seo_override"),
    path("vista-previa/", views.preview, name="studio_seo_preview"),
    path("restaurar-herencia/", views.bulk, name="studio_seo_bulk"),
    path("reporte.csv", views.export, name="studio_seo_export"),
    path("historial/", views.history, name="studio_seo_history"),
    path("historial/<int:pk>/restaurar/", views.history_restore, name="studio_seo_restore"),
]
