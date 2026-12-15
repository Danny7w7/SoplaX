"""Acciones interactivas de miembros, biblioteca personal y controles de privacidad."""

from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import InvalidPage, Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _, pgettext
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST, require_safe
from django_ratelimit.core import is_ratelimited
from redis.exceptions import RedisError

from .forms import MemberProfileForm
from .hubs import studio_logos
from .member_models import (
    FavoritoVideo, HistorialVideo, ReaccionVideo, SeguimientoActor, SeguimientoEstudio,
)
from .models import Actor, EstadoRevision, Estudio, RecursoMetadato, Videos
from .recommendations import (
    attach_reproducciones, continue_watching_entries, following_videos, for_you_videos, public_playable_videos,
)
from .sfw import is_member


LIBRARY_PAGE_SIZE = 24
MAX_VIDEO_SECONDS = 86_400


def _wants_json(request):
    accept = request.headers.get("Accept", "")
    return "application/json" in accept or request.headers.get("X-Requested-With") == "XMLHttpRequest"


def _safe_redirect_target(request, fallback):
    candidates = (request.POST.get("next", ""), request.META.get("HTTP_REFERER", ""))
    for raw in candidates:
        candidate = (raw or "").strip()
        if not candidate:
            continue
        if url_has_allowed_host_and_scheme(
            candidate, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            return candidate
    return fallback


def _json_response(payload, *, status=200):
    response = JsonResponse(payload, status=status)
    response["Cache-Control"] = "no-store"
    response["X-Robots-Tag"] = "noindex, nofollow"
    return response


def _private_render(request, template, context):
    response = render(request, template, context)
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Cache-Control"] = "private, no-store"
    return response


def _require_member_action(request, *, group, rate):
    """Valida autenticación activa y límite de tasa para acciones POST de miembro."""
    if not is_member(request):
        login_url = reverse("login")
        next_target = _safe_redirect_target(request, "")
        if next_target and next_target.startswith("/"):
            login_url = f"{login_url}?{urlencode({'next': next_target})}"
        if _wants_json(request):
            return _json_response({"error": "authentication_required", "login_url": login_url}, status=401)
        return redirect(login_url)
    try:
        limited = is_ratelimited(
            request,
            group=group,
            key=lambda _g, req: str(req.user.pk),
            rate=rate,
            method="POST",
            increment=True,
        )
    except RedisError:
        if _wants_json(request):
            return _json_response({"error": "unavailable"}, status=503)
        return HttpResponse(status=503, headers={"Cache-Control": "no-store"})
    if limited:
        if _wants_json(request):
            return _json_response({"error": "rate_limited"}, status=429)
        return HttpResponse(status=429, headers={"Cache-Control": "no-store"})
    return None


def _reaction_summary(video_id, *, user_reaction=0):
    counts = ReaccionVideo.objects.filter(video_id=video_id).aggregate(
        likes=Count("pk", filter=Q(valor=ReaccionVideo.Valor.ME_GUSTA)),
        dislikes=Count("pk", filter=Q(valor=ReaccionVideo.Valor.NO_ME_GUSTA)),
    )
    likes = counts["likes"] or 0
    dislikes = counts["dislikes"] or 0
    total_votes = likes + dislikes
    approval_percent = round((likes / total_votes) * 100) if total_votes else None
    return {
        "reaction": user_reaction,
        "likes": likes,
        "dislikes": dislikes,
        "total_votes": total_votes,
        "approval_percent": approval_percent,
    }


def video_member_context(request, video):
    """Contexto de valoraciones, guardado y reanudación para ``play.html``."""
    user_reaction = 0
    user_saved = False
    resume_seconds = 0
    history_paused = False

    if is_member(request):
        existing_reaction = (
            ReaccionVideo.objects.filter(usuario=request.user, video=video)
            .values_list("valor", flat=True)
            .first()
        )
        user_reaction = int(existing_reaction or 0)
        user_saved = FavoritoVideo.objects.filter(usuario=request.user, video=video).exists()
        history_paused = bool(request.user.historial_pausado)
        history_entry = HistorialVideo.objects.filter(usuario=request.user, video=video).first()
        if history_entry is not None:
            history_entry.video = video
            if history_entry.es_reanudable:
                resume_seconds = history_entry.posicion_segundos

    summary = _reaction_summary(video.pk, user_reaction=user_reaction)
    summary.update({
        "saved": user_saved,
        "resume_seconds": resume_seconds,
        "history_paused": history_paused,
    })
    return summary


def actor_follow_context(request, actor):
    following = False
    if is_member(request):
        following = SeguimientoActor.objects.filter(usuario=request.user, actor=actor).exists()
    followers_count = SeguimientoActor.objects.filter(actor=actor).count()
    return {"following": following, "followers_count": followers_count}


def studio_follow_context(request, studio):
    following = False
    if is_member(request):
        following = SeguimientoEstudio.objects.filter(usuario=request.user, estudio=studio).exists()
    followers_count = SeguimientoEstudio.objects.filter(estudio=studio).count()
    return {"following": following, "followers_count": followers_count}


def _paginate_member_list(queryset, request, *, page_size=LIBRARY_PAGE_SIZE):
    try:
        return Paginator(queryset, page_size).page(request.GET.get("page", 1))
    except InvalidPage as exc:
        raise Http404(_("This library page does not exist.")) from exc


def _member_tabs(active):
    return (
        {"key": "library", "label": _("Overview"), "url": reverse("member_library"), "current": active == "library"},
        {"key": "for_you", "label": _("For you"), "url": reverse("member_for_you"), "current": active == "for_you"},
        {"key": "saved", "label": pgettext("library tab", "Saved"), "url": reverse("member_saved"), "current": active == "saved"},
        {"key": "likes", "label": _("Likes"), "url": reverse("member_likes"), "current": active == "likes"},
        {"key": "history", "label": _("History"), "url": reverse("member_history"), "current": active == "history"},
        {"key": "following", "label": _("Following"), "url": reverse("member_following"), "current": active == "following"},
    )


def _page_navigation_urls(base_path, page):
    prev_url = ""
    if page.has_previous():
        prev_num = page.previous_page_number()
        prev_url = f"{base_path}?page={prev_num}" if prev_num > 1 else base_path
    next_url = f"{base_path}?page={page.next_page_number()}" if page.has_next() else ""
    return prev_url, next_url


# ---------------------------------------------------------------------------
# Acciones interactivas (POST)
# ---------------------------------------------------------------------------


@require_POST
@never_cache
@csrf_protect
def video_reaction(request, video_id):
    blocked = _require_member_action(request, group="member_reaction", rate="60/m")
    if blocked is not None:
        return blocked

    video = get_object_or_404(public_playable_videos(), pk=video_id)
    raw_value = (request.POST.get("valor") or "").strip()
    if raw_value not in {"1", "-1"}:
        if _wants_json(request):
            return _json_response({"error": "invalid_value"}, status=400)
        return HttpResponse(status=400, headers={"Cache-Control": "no-store"})

    target_value = int(raw_value)
    with transaction.atomic():
        existing = ReaccionVideo.objects.select_for_update().filter(
            usuario=request.user, video=video
        ).first()
        if existing is not None and existing.valor == target_value:
            existing.delete()
            active_reaction = 0
        elif existing is not None:
            existing.valor = target_value
            existing.save(update_fields=["valor", "actualizado_en"])
            active_reaction = target_value
        else:
            ReaccionVideo.objects.create(usuario=request.user, video=video, valor=target_value)
            active_reaction = target_value

    summary = _reaction_summary(video.pk, user_reaction=active_reaction)
    if _wants_json(request):
        return _json_response(summary)
    return redirect(_safe_redirect_target(request, video.get_absolute_url()))


@require_POST
@never_cache
@csrf_protect
def video_save_toggle(request, video_id):
    blocked = _require_member_action(request, group="member_save", rate="60/m")
    if blocked is not None:
        return blocked

    video = get_object_or_404(public_playable_videos(), pk=video_id)
    with transaction.atomic():
        deleted, _ = FavoritoVideo.objects.filter(usuario=request.user, video=video).delete()
        if deleted:
            saved = False
        else:
            FavoritoVideo.objects.get_or_create(usuario=request.user, video=video)
            saved = True

    saved_count = FavoritoVideo.objects.filter(usuario=request.user).count()
    if _wants_json(request):
        return _json_response({"saved": saved, "saved_count": saved_count})
    return redirect(_safe_redirect_target(request, video.get_absolute_url()))


def _parse_non_negative_int(raw, *, maximum=MAX_VIDEO_SECONDS):
    try:
        value = int(float((raw or "").strip()))
    except (TypeError, ValueError):
        return None
    if value < 0:
        return None
    return min(value, maximum)


@require_POST
@never_cache
@csrf_protect
def video_progress(request, video_id):
    blocked = _require_member_action(request, group="member_progress", rate="120/m")
    if blocked is not None:
        return blocked

    if request.user.historial_pausado:
        return HttpResponse(status=204, headers={"Cache-Control": "no-store"})

    video = public_playable_videos().filter(pk=video_id).only("pk", "duracion_segundos").first()
    if video is None:
        return HttpResponse(status=404, headers={"Cache-Control": "no-store"})

    position = _parse_non_negative_int(request.POST.get("posicion_segundos"))
    if position is None:
        return HttpResponse(status=400, headers={"Cache-Control": "no-store"})

    raw_duration = request.POST.get("duracion_segundos", "")
    parsed_duration = _parse_non_negative_int(raw_duration) if raw_duration.strip() else None
    duration = parsed_duration if parsed_duration and parsed_duration > 0 else video.duracion_segundos
    if duration and duration > 0:
        position = min(position, duration)

    completed = HistorialVideo.es_posicion_completada(position, duration)
    stored_position = duration if completed and duration else position

    HistorialVideo.objects.update_or_create(
        usuario=request.user,
        video_id=video.pk,
        defaults={
            "posicion_segundos": stored_position,
            "duracion_segundos": duration,
            "completado": completed,
            "visto_en": timezone.now(),
        },
    )
    return HttpResponse(status=204, headers={"Cache-Control": "no-store"})


@require_POST
@never_cache
@csrf_protect
def actor_follow_toggle(request, actor_id):
    blocked = _require_member_action(request, group="member_follow_actor", rate="60/m")
    if blocked is not None:
        return blocked

    actor = get_object_or_404(Actor, pk=actor_id, estado=EstadoRevision.APROBADO)
    with transaction.atomic():
        deleted, _ = SeguimientoActor.objects.filter(usuario=request.user, actor=actor).delete()
        if deleted:
            following = False
        else:
            SeguimientoActor.objects.get_or_create(usuario=request.user, actor=actor)
            following = True

    followers_count = SeguimientoActor.objects.filter(actor=actor).count()
    if _wants_json(request):
        return _json_response({"following": following, "followers_count": followers_count})
    return redirect(_safe_redirect_target(request, actor.get_absolute_url()))


@require_POST
@never_cache
@csrf_protect
def studio_follow_toggle(request, studio_id):
    blocked = _require_member_action(request, group="member_follow_studio", rate="60/m")
    if blocked is not None:
        return blocked

    studio = get_object_or_404(Estudio, pk=studio_id, estado=EstadoRevision.APROBADO)
    with transaction.atomic():
        deleted, _ = SeguimientoEstudio.objects.filter(usuario=request.user, estudio=studio).delete()
        if deleted:
            following = False
        else:
            SeguimientoEstudio.objects.get_or_create(usuario=request.user, estudio=studio)
            following = True

    followers_count = SeguimientoEstudio.objects.filter(estudio=studio).count()
    if _wants_json(request):
        return _json_response({"following": following, "followers_count": followers_count})
    return redirect(_safe_redirect_target(request, studio.get_absolute_url()))


@require_POST
@never_cache
@csrf_protect
def member_history_pause(request):
    blocked = _require_member_action(request, group="member_history_pause", rate="30/m")
    if blocked is not None:
        return blocked

    paused = not bool(request.user.historial_pausado)
    request.user.historial_pausado = paused
    request.user.save(update_fields=["historial_pausado"])
    if _wants_json(request):
        return _json_response({"paused": paused})
    messages.success(
        request,
        _("Watch history is now paused.") if paused else _("Watch history is active again."),
    )
    return redirect(_safe_redirect_target(request, reverse("member_history")))


@require_POST
@never_cache
@csrf_protect
def member_history_delete_item(request, video_id):
    blocked = _require_member_action(request, group="member_history_delete", rate="60/m")
    if blocked is not None:
        return blocked

    deleted, _ = HistorialVideo.objects.filter(usuario=request.user, video_id=video_id).delete()
    if _wants_json(request):
        return _json_response({"removed": bool(deleted)})
    if deleted:
        messages.success(request, _("Video removed from your watch history."))
    return redirect(_safe_redirect_target(request, reverse("member_history")))


@require_POST
@never_cache
@csrf_protect
def member_history_clear(request):
    blocked = _require_member_action(request, group="member_history_clear", rate="10/m")
    if blocked is not None:
        return blocked

    deleted, _ = HistorialVideo.objects.filter(usuario=request.user).delete()
    if _wants_json(request):
        return _json_response({"cleared": deleted})
    messages.success(request, _("Your watch history has been cleared."))
    return redirect(_safe_redirect_target(request, reverse("member_history")))


@require_POST
@never_cache
@csrf_protect
def member_profile_update(request):
    blocked = _require_member_action(request, group="member_profile", rate="20/m")
    if blocked is not None:
        return blocked

    form = MemberProfileForm(request.POST, instance=request.user)
    if form.is_valid():
        form.save()
        messages.success(request, _("Your display name has been updated."))
    else:
        messages.error(request, _("Could not update your display name. Check the value and try again."))
    return redirect(_safe_redirect_target(request, reverse("member_library")))


# ---------------------------------------------------------------------------
# Páginas privadas de Mi biblioteca y «Para ti»
# ---------------------------------------------------------------------------


@require_safe
@never_cache
@login_required
def member_library(request):
    public_videos = public_playable_videos()
    continue_entries = continue_watching_entries(request.user, limit=4)

    saved_entries = list(
        FavoritoVideo.objects.filter(usuario=request.user, video__in=public_videos)
        .select_related("video")
        .order_by("-creado_en", "-pk")[:4]
    )
    saved_videos = attach_reproducciones(entry.video for entry in saved_entries)

    liked_entries = list(
        ReaccionVideo.objects.filter(
            usuario=request.user,
            valor=ReaccionVideo.Valor.ME_GUSTA,
            video__in=public_videos,
        )
        .select_related("video")
        .order_by("-actualizado_en", "-pk")[:4]
    )
    liked_videos = attach_reproducciones(entry.video for entry in liked_entries)

    recent_history = list(
        HistorialVideo.objects.filter(usuario=request.user, video__in=public_videos)
        .select_related("video")
        .order_by("-visto_en", "-pk")[:4]
    )
    attach_reproducciones(entry.video for entry in recent_history)

    counts = {
        "saved": FavoritoVideo.objects.filter(usuario=request.user, video__in=public_videos).count(),
        "likes": ReaccionVideo.objects.filter(
            usuario=request.user, valor=ReaccionVideo.Valor.ME_GUSTA, video__in=public_videos
        ).count(),
        "history": HistorialVideo.objects.filter(usuario=request.user, video__in=public_videos).count(),
        "following": (
            SeguimientoActor.objects.filter(usuario=request.user, actor__estado=EstadoRevision.APROBADO).count()
            + SeguimientoEstudio.objects.filter(usuario=request.user, estudio__estado=EstadoRevision.APROBADO).count()
        ),
    }

    return _private_render(
        request,
        "member/library.html",
        {
            "tabs": _member_tabs("library"),
            "page_heading": _("My library"),
            "page_lead": _("Your saved videos, watch history, likes and followed profiles in one private place."),
            "continue_entries": continue_entries,
            "saved_videos": saved_videos,
            "liked_videos": liked_videos,
            "recent_history": recent_history,
            "counts": counts,
            "profile_form": MemberProfileForm(instance=request.user),
        },
    )


@require_safe
@never_cache
@login_required
def member_saved(request):
    entries = (
        FavoritoVideo.objects.filter(usuario=request.user, video__in=public_playable_videos())
        .select_related("video")
        .order_by("-creado_en", "-pk")
    )
    page = _paginate_member_list(entries, request)
    items = list(page.object_list)
    attach_reproducciones(entry.video for entry in items)
    prev_url, next_url = _page_navigation_urls(reverse("member_saved"), page)
    return _private_render(
        request,
        "member/video_list.html",
        {
            "tabs": _member_tabs("saved"),
            "section_kind": "saved",
            "page_heading": _("Saved videos"),
            "page_lead": _("Videos you saved to watch later."),
            "empty_title": _("No saved videos yet."),
            "empty_copy": _("Use the Save button on any video page to build your private list."),
            "entries": items,
            "videos": [entry.video for entry in items],
            "page": page,
            "previous_page_url": prev_url,
            "next_page_url": next_url,
        },
    )


@require_safe
@never_cache
@login_required
def member_likes(request):
    entries = (
        ReaccionVideo.objects.filter(
            usuario=request.user,
            valor=ReaccionVideo.Valor.ME_GUSTA,
            video__in=public_playable_videos(),
        )
        .select_related("video")
        .order_by("-actualizado_en", "-pk")
    )
    page = _paginate_member_list(entries, request)
    items = list(page.object_list)
    attach_reproducciones(entry.video for entry in items)
    prev_url, next_url = _page_navigation_urls(reverse("member_likes"), page)
    return _private_render(
        request,
        "member/video_list.html",
        {
            "tabs": _member_tabs("likes"),
            "section_kind": "likes",
            "page_heading": _("Liked videos"),
            "page_lead": _("Videos you liked. We also use these to improve your For you feed."),
            "empty_title": _("No liked videos yet."),
            "empty_copy": _("Like videos you enjoy to save them here and tune your recommendations."),
            "entries": items,
            "videos": [entry.video for entry in items],
            "page": page,
            "previous_page_url": prev_url,
            "next_page_url": next_url,
        },
    )


@require_safe
@never_cache
@login_required
def member_history(request):
    entries = (
        HistorialVideo.objects.filter(usuario=request.user, video__in=public_playable_videos())
        .select_related("video")
        .order_by("-visto_en", "-pk")
    )
    page = _paginate_member_list(entries, request)
    items = list(page.object_list)
    attach_reproducciones(entry.video for entry in items)
    prev_url, next_url = _page_navigation_urls(reverse("member_history"), page)
    return _private_render(
        request,
        "member/history.html",
        {
            "tabs": _member_tabs("history"),
            "page_heading": _("Watch history"),
            "page_lead": _("Pick up where you left off. You can pause recording or clear your history anytime."),
            "entries": items,
            "page": page,
            "history_paused": bool(request.user.historial_pausado),
            "previous_page_url": prev_url,
            "next_page_url": next_url,
        },
    )


@require_safe
@never_cache
@login_required
def member_following(request):
    followed_actors = list(
        Actor.objects.filter(seguidores__usuario=request.user, estado=EstadoRevision.APROBADO)
        .order_by("-seguidores__creado_en", "nombre")
    )
    if followed_actors and not request.sfw_active:
        portraits = {}
        assets = (
            RecursoMetadato.objects.filter(
                actor_id__in=[actor.pk for actor in followed_actors],
                estado=EstadoRevision.APROBADO,
                tipo=RecursoMetadato.Tipo.RETRATO,
            )
            .exclude(archivo="")
            .exclude(autorizacion="")
            .order_by("orden", "pk")
        )
        for asset in assets:
            portraits.setdefault(asset.actor_id, asset.archivo)
        for actor in followed_actors:
            actor.public_portrait = portraits.get(actor.pk)

    followed_studios = list(
        Estudio.objects.filter(seguidores__usuario=request.user, estado=EstadoRevision.APROBADO)
        .order_by("-seguidores__creado_en", "nombre")
    )
    if followed_studios:
        logos = studio_logos([studio.pk for studio in followed_studios])
        for studio in followed_studios:
            studio.public_logo = logos.get(studio.pk)

    videos_qs = following_videos(request.user)
    page = _paginate_member_list(videos_qs, request)
    prev_url, next_url = _page_navigation_urls(reverse("member_following"), page)
    return _private_render(
        request,
        "member/following.html",
        {
            "tabs": _member_tabs("following"),
            "page_heading": _("Following"),
            "page_lead": _("Latest videos from performers and studios you follow."),
            "followed_actors": followed_actors,
            "followed_studios": followed_studios,
            "videos": page.object_list,
            "page": page,
            "previous_page_url": prev_url,
            "next_page_url": next_url,
        },
    )


@require_safe
@never_cache
@login_required
def member_for_you(request):
    videos_qs, signals = for_you_videos(request.user)
    page = _paginate_member_list(videos_qs, request)
    prev_url, next_url = _page_navigation_urls(reverse("member_for_you"), page)
    return _private_render(
        request,
        "member/video_list.html",
        {
            "tabs": _member_tabs("for_you"),
            "section_kind": "for_you",
            "page_heading": _("For you"),
            "page_lead": (
                _("Personalized picks based on your likes, saved videos, watch history and followed profiles.")
                if signals.has_signals
                else _("Start liking videos or following performers and studios to personalize this feed.")
            ),
            "empty_title": _("No recommendations available yet."),
            "empty_copy": _("Explore the catalog and like or save videos to shape your feed."),
            "has_personal_signals": signals.has_signals,
            "videos": page.object_list,
            "page": page,
            "previous_page_url": prev_url,
            "next_page_url": next_url,
        },
    )
