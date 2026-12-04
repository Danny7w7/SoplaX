from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth.views import LoginView, LogoutView, PasswordResetCompleteView
from django.urls import include, path

from app import pause_ad, preroll, privacy, reproducciones, sfw, studio, video_sitemaps, views
from app.forms import EmailLoginForm


urlpatterns = [
    path("preferencias/sfw/", sfw.set_sfw, name="set_sfw"),
    path("admin/seo/", include("app.seo.urls")),
    path("ads/preroll/", preroll.preroll_ad, name="preroll_ad"),
    path("ads/pause/", pause_ad.pause_ad, name="pause_ad"),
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
    path("admin/catalogo/<slug:kind>/", studio.catalog_list, name="studio_catalog"),
    path("admin/catalogo/<slug:kind>/nuevo/", studio.catalog_add, name="studio_catalog_add"),
    path("admin/catalogo/<slug:kind>/<int:pk>/editar/", studio.catalog_edit, name="studio_catalog_edit"),
    path("admin/catalogo/<slug:kind>/<int:pk>/eliminar/", studio.catalog_delete, name="studio_catalog_delete"),
    path("admin/usuarios/", studio.user_list, name="studio_users"),
    path("admin/usuarios/nuevo/", studio.user_add, name="studio_user_add"),
    path("admin/usuarios/<int:pk>/editar/", studio.user_edit, name="studio_user_edit"),
    path("admin/usuarios/<int:pk>/contrasena/", studio.user_password, name="studio_user_password"),
    path("admin/roles/", studio.role_list, name="studio_roles"),
    path("admin/roles/nuevo/", studio.role_form, name="studio_role_add"),
    path("admin/roles/<int:pk>/editar/", studio.role_form, name="studio_role_edit"),
    path("admin/roles/<int:pk>/eliminar/", studio.role_delete, name="studio_role_delete"),
    path("admin/", admin.site.urls),
    path("", views.index, name="home"),
    path("privacidad/", privacy.privacy_policy, name="privacy"),
    path("robots.txt", video_sitemaps.robots_txt, name="robots_txt"),
    path("sitemap.xml", video_sitemaps.sitemap_index, name="sitemap_index"),
    path("sitemap-videos-<int:page>.xml", video_sitemaps.sitemap_videos, name="sitemap_videos"),
    path("register/", views.register, name="register"),
    path("register/confirm/", views.register_confirm, name="register_confirm"),
    path("register/confirm/<str:token>/", views.register_token, name="register_token"),
    path("accounts/login/", LoginView.as_view(template_name="login.html", form_class=EmailLoginForm), name="login"),
    path("accounts/email_sent/", views.account_email_sent, name="account_email_sent"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("recover_password/", views.recover_password, name="recover"),
    path(
        "recover_password/confirm/<str:uidb64>/<str:token>/",
        views.AccountPasswordResetConfirmView.as_view(),
        name="password_reset_confirm",
    ),
    path(
        "recover_password/complete/",
        PasswordResetCompleteView.as_view(template_name="password_reset_complete.html"),
        name="password_reset_complete",
    ),
    path("videos/<slug:slug>-<int:id>/", views.play_, name="video_detail"),
    path("actores/<slug:slug>-<int:id>/", views.actor_detail, name="actor_detail"),
    path("videos/<int:id>/reproduccion/", reproducciones.registrar_reproduccion, name="registrar_reproduccion"),
    path("videos/<slug:slug>-<int:id>", views.play_),
    path("play/<int:id>/", views.play_, name="play"),
    path("play/<int:id>", views.play_),
    path("redirect/", views.redirect_, name="redirect"),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
