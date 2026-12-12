from django.conf import settings
from django.conf.urls.i18n import i18n_patterns
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth.views import LoginView, LogoutView, PasswordResetCompleteView
from django.urls import include, path
from django.utils.translation import gettext_lazy as _
from django.views.generic import RedirectView

from app import (
    hubs, ingest_api, pause_ad, preroll, privacy, reproducciones, sfw, studio, studio_ops, studio_rendimiento,
    video_sitemaps, video_slider, views,
)
from app.forms import EmailLoginForm
from app.seo import indexnow

from .local_media import serve_local_media


account_routes = [
    ("register/", views.register, "register"),
    ("register/confirm/", views.register_confirm, "register_confirm"),
    ("register/confirm/<str:token>/", views.register_token, "register_token"),
    ("accounts/login/", LoginView.as_view(template_name="login.html", form_class=EmailLoginForm), "login"),
    ("accounts/email_sent/", views.account_email_sent, "account_email_sent"),
    ("logout/", LogoutView.as_view(), "logout"),
    ("recover_password/", views.recover_password, "recover"),
    (
        "recover_password/confirm/<str:uidb64>/<str:token>/",
        views.AccountPasswordResetConfirmView.as_view(),
        "password_reset_confirm",
    ),
    (
        "recover_password/complete/",
        PasswordResetCompleteView.as_view(template_name="password_reset_complete.html"),
        "password_reset_complete",
    ),
]


urlpatterns = [
    path("api/v1/videos/", ingest_api.cargar_video, name="api_video_carga"),
    path("api/v1/videos/<int:video_id>/", ingest_api.video_detalle, name="api_video_detalle"),
    path("api/v1/videos/<int:video_id>/miniatura/", ingest_api.actualizar_miniatura_video, name="api_video_miniatura"),
    path("api/v1/videos/<int:video_id>/theporndb/", ingest_api.importar_theporndb_video, name="api_video_theporndb"),
    path("api/v1/actores/<int:actor_id>/fotos/", ingest_api.cargar_foto_actor, name="api_actor_foto"),
    path("api/v1/estudios/<int:estudio_id>/logo/", ingest_api.cargar_logo_estudio, name="api_estudio_logo"),
    path("api/v1/catalogo/<slug:tipo>/", ingest_api.catalogo, name="api_catalogo"),
    path("preferencias/sfw/", sfw.set_sfw, name="legacy_set_sfw"),
    path("admin/seo/", include("app.seo.urls")),
    path("ads/preroll/", preroll.preroll_ad, name="legacy_preroll_ad"),
    path("ads/pause/", pause_ad.pause_ad, name="legacy_pause_ad"),
    path("ads/slider/", video_slider.video_slider_ad, name="legacy_video_slider_ad"),
    path("admin/videos/", views.video_manager, name="video_manager"),
    path("admin/videos/nuevo/", views.video_manager_add, name="video_manager_add"),
    path("admin/videos/<int:video_id>/editar/", views.video_manager_edit, name="video_manager_edit"),
    path(
        "admin/videos/<int:video_id>/miniatura/descargar/",
        views.video_manager_thumbnail_download,
        name="video_manager_thumbnail_download",
    ),
    path("admin/videos/<int:video_id>/eliminar/", views.video_manager_delete, name="video_manager_delete"),
    path("admin/panel/", studio.dashboard, name="studio_dashboard"),
    path("admin/rendimiento/", studio_rendimiento.performance, name="studio_performance"),
    path("admin/rendimiento/<int:video_id>/", studio_rendimiento.performance_video, name="studio_performance_video"),
    path("admin/derechos/", studio_ops.rights_list, name="studio_rights"),
    path("admin/derechos/<int:video_id>/", studio_ops.rights_edit, name="studio_rights_edit"),
    path("admin/derechos/<int:pk>/evidencia/", studio_ops.rights_evidence_download, name="studio_rights_evidence"),
    path("admin/recursos/", studio_ops.resources_list, name="studio_resources"),
    path("admin/recursos/nuevo/", studio_ops.resource_edit, name="studio_resource_add"),
    path("admin/recursos/<int:pk>/editar/", studio_ops.resource_edit, name="studio_resource_edit"),
    path("admin/recursos/<int:pk>/eliminar/", studio_ops.resource_delete, name="studio_resource_delete"),
    path("admin/marcadores/", studio_ops.markers_list, name="studio_markers"),
    path("admin/marcadores/nuevo/", studio_ops.marker_edit, name="studio_marker_add"),
    path("admin/marcadores/<int:pk>/editar/", studio_ops.marker_edit, name="studio_marker_edit"),
    path("admin/marcadores/<int:pk>/eliminar/", studio_ops.marker_delete, name="studio_marker_delete"),
    path("admin/actores/publicar-basicas/", studio_ops.actors_publish_basic, name="studio_actors_publish_basic"),
    path("admin/actores/<int:pk>/", studio_ops.actor_profile, name="studio_actor_profile"),
    path("admin/actores/<int:pk>/alias/", studio_ops.actor_alias_add, name="studio_actor_alias_add"),
    path("admin/actores/<int:pk>/alias/<int:alias_pk>/eliminar/", studio_ops.actor_alias_delete, name="studio_actor_alias_delete"),
    path("admin/catalogo/estudios/", studio_ops.studio_list, name="studio_studios"),
    path("admin/catalogo/estudios/nuevo/", studio_ops.studio_edit, name="studio_studio_add"),
    path("admin/catalogo/estudios/<int:pk>/editar/", studio_ops.studio_edit, name="studio_studio_edit"),
    path("admin/catalogo/estudios/<int:pk>/eliminar/", studio_ops.studio_delete, name="studio_studio_delete"),
    path("admin/catalogo/<slug:kind>/", studio.catalog_list, name="studio_catalog"),
    path("admin/catalogo/<slug:kind>/nuevo/", studio.catalog_add, name="studio_catalog_add"),
    path("admin/catalogo/<slug:kind>/<int:pk>/editar/", studio.catalog_edit, name="studio_catalog_edit"),
    path("admin/catalogo/<slug:kind>/<int:pk>/eliminar/", studio.catalog_delete, name="studio_catalog_delete"),
    path("admin/catalogo/categorias/<int:pk>/portadas/", studio.category_cover_add, name="studio_category_cover_add"),
    path("admin/catalogo/categorias/<int:pk>/portadas/aprobar/", studio.category_covers_approve_all, name="studio_category_covers_approve_all"),
    path("admin/portadas/<int:pk>/estado/", studio.category_cover_action, name="studio_category_cover_action"),
    path("admin/usuarios/", studio.user_list, name="studio_users"),
    path("admin/usuarios/nuevo/", studio.user_add, name="studio_user_add"),
    path("admin/usuarios/<int:pk>/editar/", studio.user_edit, name="studio_user_edit"),
    path("admin/usuarios/<int:pk>/contrasena/", studio.user_password, name="studio_user_password"),
    path("admin/roles/", studio.role_list, name="studio_roles"),
    path("admin/roles/nuevo/", studio.role_form, name="studio_role_add"),
    path("admin/roles/<int:pk>/editar/", studio.role_form, name="studio_role_edit"),
    path("admin/roles/<int:pk>/eliminar/", studio.role_delete, name="studio_role_delete"),
    path("admin/api/", studio_ops.api_credentials_list, name="studio_api_credentials"),
    path("admin/api/nueva/", studio_ops.api_credential_add, name="studio_api_credential_add"),
    path("admin/api/<int:pk>/editar/", studio_ops.api_credential_edit, name="studio_api_credential_edit"),
    path("admin/api/<int:pk>/estado/", studio_ops.api_credential_toggle, name="studio_api_credential_toggle"),
    path("admin/api/<int:pk>/eliminar/", studio_ops.api_credential_delete, name="studio_api_credential_delete"),
    path("admin/avanzado/", studio_ops.advanced_hub, name="studio_advanced"),
    path("admin/", admin.site.urls),
    path("robots.txt", video_sitemaps.robots_txt, name="robots_txt"),
    path("<slug:key>.txt", indexnow.key_file, name="indexnow_key"),
    path("sitemap.xml", video_sitemaps.sitemap_index, name="sitemap_index"),
    path("sitemap-videos-<int:page>.xml", video_sitemaps.sitemap_videos, name="sitemap_videos"),
    path("sitemap-actors-<int:page>.xml", video_sitemaps.sitemap_actors, name="sitemap_actors"),
    path("sitemap-categories-<int:page>.xml", video_sitemaps.sitemap_categories, name="sitemap_categories"),
    path("sitemap-studios-<int:page>.xml", video_sitemaps.sitemap_studios, name="sitemap_studios"),
    path("sitemap-positions-<int:page>.xml", video_sitemaps.sitemap_positions, name="sitemap_positions"),
    path("videos/<int:id>/reproduccion/", reproducciones.registrar_reproduccion, name="registrar_reproduccion"),
    path("videos/<int:id>/apertura/", reproducciones.registrar_apertura, name="registrar_apertura"),
    # Send unprefixed and old links to the canonical page in the default language.
    path("watch/<slug:slug>-<int:id>/", views.play_),
    path("watch/<slug:slug>-<int:id>", views.play_),
    path("videos/<slug:slug>-<int:id>/", views.play_),
    path("videos/<slug:slug>-<int:id>", views.play_),
    path("actores/<slug:slug>-<int:id>/", views.actor_detail),
    path("play/<int:id>/", views.play_),
    path("play/<int:id>", views.play_),
    path("", views.legacy_home),
    path("privacidad/", RedirectView.as_view(pattern_name="privacy", permanent=True, query_string=True)),
    path("redirect/", RedirectView.as_view(pattern_name="redirect", permanent=True, query_string=True)),
    *(path(route, views.legacy_account, {"destination": name}) for route, _, name in account_routes),
]

urlpatterns += i18n_patterns(
    path("", views.index, name="home"),
    path("search/suggest/", views.search_suggest, name="search_suggest"),
    path(_("popular/"), hubs.popular_videos, name="popular_videos"),
    path(_("latest/"), hubs.latest_videos, name="latest_videos"),
    path(_("categories/"), hubs.categories_index, name="categories_index"),
    path(_("categories/<slug:slug>/"), hubs.category_detail, name="category_detail"),
    path(_("actors/"), hubs.actors_index, name="actors_index"),
    path(_("actors/<slug:slug>-<int:id>/"), views.actor_detail, name="actor_detail"),
    path(_("studios/"), hubs.studios_index, name="studios_index"),
    path(_("studios/<slug:slug>-<int:id>/"), hubs.studio_detail, name="studio_detail"),
    path(_("positions/"), hubs.positions_index, name="positions_index"),
    path(_("positions/<slug:slug>/"), hubs.position_detail, name="position_detail"),
    path(_("privacy/"), privacy.privacy_policy, name="privacy"),
    path("watch/<slug:slug>-<int:id>/", views.play_, name="video_detail"),
    path("watch/<slug:slug>-<int:id>", views.play_),
    path("videos/<slug:slug>-<int:id>/", views.play_),
    path("videos/<slug:slug>-<int:id>", views.play_),
    path("play/<int:id>/", views.play_, name="play"),
    path("play/<int:id>", views.play_),
    path("redirect/", views.redirect_, name="redirect"),
    path("preferencias/sfw/", sfw.set_sfw, name="set_sfw"),
    path("ads/preroll/", preroll.preroll_ad, name="preroll_ad"),
    path("ads/pause/", pause_ad.pause_ad, name="pause_ad"),
    path("ads/slider/", video_slider.video_slider_ad, name="video_slider_ad"),
    *(path(route, view, name=name) for route, view, name in account_routes),
)

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, view=serve_local_media, document_root=settings.MEDIA_ROOT)
