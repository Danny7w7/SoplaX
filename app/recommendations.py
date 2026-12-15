"""Recomendaciones personalizadas («Para ti»), Continuar viendo y feed Siguiendo."""

from collections import Counter
from dataclasses import dataclass
from functools import reduce
import operator

from django.db.models import Case, Count, ExpressionWrapper, IntegerField, Q, Sum, Value, When

from .hubs import _descendant_ids, studio_rollup
from .member_models import (
    FavoritoVideo, HistorialVideo, ReaccionVideo, SeguimientoActor, SeguimientoEstudio,
)
from .models import ReproduccionesDiarias, Videos
from .reproducciones import con_reproducciones, ordenar_catalogo_inicio


@dataclass(frozen=True)
class UserSignals:
    liked_video_ids: frozenset[int] = frozenset()
    disliked_video_ids: frozenset[int] = frozenset()
    saved_video_ids: frozenset[int] = frozenset()
    completed_video_ids: frozenset[int] = frozenset()
    recent_history_ids: frozenset[int] = frozenset()
    followed_actor_ids: frozenset[int] = frozenset()
    followed_studio_ids: frozenset[int] = frozenset()
    affinity_actor_ids: frozenset[int] = frozenset()
    affinity_studio_ids: frozenset[int] = frozenset()
    liked_category_ids: frozenset[int] = frozenset()
    history_category_ids: frozenset[int] = frozenset()
    disliked_category_ids: frozenset[int] = frozenset()

    @property
    def has_signals(self):
        return bool(
            self.liked_video_ids
            or self.disliked_video_ids
            or self.saved_video_ids
            or self.recent_history_ids
            or self.followed_actor_ids
            or self.followed_studio_ids
        )


def public_playable_videos():
    return Videos.objects.publicos().exclude(video="")


def expanded_studio_ids(root_ids):
    roots = {pk for pk in root_ids if pk}
    if not roots:
        return frozenset()
    studios_by_pk, _top_of = studio_rollup()
    expanded = set()
    for root_pk in roots:
        if root_pk in studios_by_pk:
            expanded |= _descendant_ids(root_pk, studios_by_pk)
        else:
            expanded.add(root_pk)
    return frozenset(expanded)


def _top_related_ids(model_through, video_ids, field_name, *, limit=15, exclude=frozenset()):
    if not video_ids:
        return frozenset()
    counts = Counter(
        model_through.objects.filter(videos_id__in=video_ids).values_list(field_name, flat=True)
    )
    for excluded_id in exclude:
        counts.pop(excluded_id, None)
    return frozenset(item_id for item_id, _ in counts.most_common(limit))


def user_signals(user):
    if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return UserSignals()

    reactions = list(
        ReaccionVideo.objects.filter(usuario=user)
        .order_by("-actualizado_en", "-pk")
        .values_list("video_id", "valor")[:200]
    )
    liked_ids = frozenset(vid for vid, val in reactions if val == ReaccionVideo.Valor.ME_GUSTA)
    disliked_ids = frozenset(vid for vid, val in reactions if val == ReaccionVideo.Valor.NO_ME_GUSTA)
    saved_ids = frozenset(
        FavoritoVideo.objects.filter(usuario=user)
        .order_by("-creado_en", "-pk")
        .values_list("video_id", flat=True)[:100]
    )
    history_rows = list(
        HistorialVideo.objects.filter(usuario=user)
        .order_by("-visto_en", "-pk")
        .values_list("video_id", "completado")[:60]
    )
    recent_history_ids = frozenset(vid for vid, _done in history_rows)
    completed_ids = frozenset(vid for vid, done in history_rows if done)

    followed_actor_ids = frozenset(
        SeguimientoActor.objects.filter(usuario=user).values_list("actor_id", flat=True)[:100]
    )
    raw_followed_studios = list(
        SeguimientoEstudio.objects.filter(usuario=user).values_list("estudio_id", flat=True)[:100]
    )
    followed_studio_ids = expanded_studio_ids(raw_followed_studios)

    positive_ids = (liked_ids | saved_ids) - disliked_ids
    history_only_ids = recent_history_ids - positive_ids - disliked_ids

    category_through = Videos.categorias.through
    actor_through = Videos.actores.through

    liked_category_ids = _top_related_ids(category_through, positive_ids, "categoria_id", limit=15)
    history_category_ids = _top_related_ids(
        category_through, history_only_ids, "categoria_id", limit=10, exclude=liked_category_ids,
    )
    disliked_category_ids = _top_related_ids(
        category_through, disliked_ids, "categoria_id", limit=10,
        exclude=liked_category_ids | history_category_ids,
    )
    affinity_actor_ids = _top_related_ids(
        actor_through, positive_ids, "actor_id", limit=20, exclude=followed_actor_ids,
    )
    affinity_studio_ids = frozenset(
        Videos.objects.filter(pk__in=positive_ids, estudio_id__isnull=False)
        .exclude(estudio_id__in=followed_studio_ids)
        .values_list("estudio_id", flat=True)[:20]
    )

    return UserSignals(
        liked_video_ids=liked_ids,
        disliked_video_ids=disliked_ids,
        saved_video_ids=saved_ids,
        completed_video_ids=completed_ids,
        recent_history_ids=recent_history_ids,
        followed_actor_ids=followed_actor_ids,
        followed_studio_ids=followed_studio_ids,
        affinity_actor_ids=affinity_actor_ids,
        affinity_studio_ids=affinity_studio_ids,
        liked_category_ids=liked_category_ids,
        history_category_ids=history_category_ids,
        disliked_category_ids=disliked_category_ids,
    )


def _score_queryset(candidates, signals, *, current_video=None, prefer_unseen=False):
    score_parts = []
    if current_video is not None:
        current_cat_ids = list(current_video.categorias.values_list("pk", flat=True))
        if current_cat_ids:
            score_parts.append(
                Count("categorias", filter=Q(categorias__in=current_cat_ids), distinct=True) * Value(4)
            )
        current_actor_ids = list(current_video.actores.values_list("pk", flat=True))
        if current_actor_ids:
            score_parts.append(
                Count("actores", filter=Q(actores__in=current_actor_ids), distinct=True) * Value(3)
            )
        if current_video.estudio_id:
            score_parts.append(
                Case(
                    When(estudio_id=current_video.estudio_id, then=Value(2)),
                    default=Value(0),
                    output_field=IntegerField(),
                )
            )

    if signals.followed_actor_ids:
        score_parts.append(
            Count("actores", filter=Q(actores__in=signals.followed_actor_ids), distinct=True) * Value(6)
        )
    if signals.followed_studio_ids:
        score_parts.append(
            Case(
                When(estudio_id__in=signals.followed_studio_ids, then=Value(5)),
                default=Value(0),
                output_field=IntegerField(),
            )
        )
    if signals.affinity_actor_ids:
        score_parts.append(
            Count("actores", filter=Q(actores__in=signals.affinity_actor_ids), distinct=True) * Value(3)
        )
    if signals.affinity_studio_ids:
        score_parts.append(
            Case(
                When(estudio_id__in=signals.affinity_studio_ids, then=Value(2)),
                default=Value(0),
                output_field=IntegerField(),
            )
        )
    if signals.liked_category_ids:
        score_parts.append(
            Count("categorias", filter=Q(categorias__in=signals.liked_category_ids), distinct=True) * Value(2)
        )
    if signals.history_category_ids:
        score_parts.append(
            Count("categorias", filter=Q(categorias__in=signals.history_category_ids), distinct=True)
        )
    if signals.disliked_category_ids:
        score_parts.append(
            Count("categorias", filter=Q(categorias__in=signals.disliked_category_ids), distinct=True) * Value(-2)
        )
    if prefer_unseen:
        seen_ids = signals.liked_video_ids | signals.saved_video_ids | signals.recent_history_ids
        if seen_ids:
            score_parts.append(
                Case(
                    When(pk__in=seen_ids, then=Value(-6)),
                    default=Value(0),
                    output_field=IntegerField(),
                )
            )

    if score_parts:
        score_expr = ExpressionWrapper(reduce(operator.add, score_parts), output_field=IntegerField())
    else:
        score_expr = Value(0, output_field=IntegerField())

    return candidates.annotate(_rec_score=score_expr).order_by("-_rec_score", "-visitas", "-pk")


def for_you_videos(user, *, exclude_ids=(), limit=None):
    """Devuelve ``(queryset, signals)`` para el feed «Para ti» del usuario."""
    signals = user_signals(user)
    base_excluded = set(exclude_ids) | set(signals.disliked_video_ids)
    full_excluded = base_excluded | set(signals.completed_video_ids)

    candidates = public_playable_videos().exclude(pk__in=full_excluded)
    if not candidates.exists() and signals.completed_video_ids:
        candidates = public_playable_videos().exclude(pk__in=base_excluded)

    if not signals.has_signals:
        ordered = ordenar_catalogo_inicio(con_reproducciones(candidates))
    else:
        ordered = _score_queryset(con_reproducciones(candidates), signals, prefer_unseen=True)

    return (ordered[:limit] if limit is not None else ordered), signals


def default_play_recommendations(video, *, limit=12):
    """Orden clásico de recomendados en reproducción (anónimos y usuarios sin señales)."""
    candidates = con_reproducciones(
        public_playable_videos().exclude(pk=video.pk).order_by("-visitas", "pk")
    )
    recommendations = list(
        candidates.filter(categorias__in=video.categorias.all())
        .alias(shared_categories=Count("categorias"))
        .order_by("-shared_categories", "-visitas", "pk")[:limit]
    )
    remaining = limit - len(recommendations)
    if remaining:
        recommended_ids = [item.pk for item in recommendations]
        recommendations.extend(candidates.exclude(pk__in=recommended_ids)[:remaining])
    return recommendations


def personalized_play_recommendations(video, user, *, limit=12):
    signals = user_signals(user)
    if not signals.has_signals:
        return default_play_recommendations(video, limit=limit)

    excluded = {video.pk} | set(signals.disliked_video_ids)
    candidates = con_reproducciones(public_playable_videos().exclude(pk__in=excluded))
    scored = _score_queryset(candidates, signals, current_video=video)
    return list(scored[:limit])


def attach_reproducciones(videos):
    video_list = list(videos)
    if not video_list:
        return video_list
    totals = dict(
        ReproduccionesDiarias.objects.filter(video_id__in=[v.pk for v in video_list])
        .values("video_id")
        .annotate(total=Sum("total"))
        .values_list("video_id", "total")
    )
    for item in video_list:
        item.reproducciones = totals.get(item.pk, 0) or 0
    return video_list


def continue_watching_entries(user, *, limit=4):
    if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return []
    raw_entries = list(
        HistorialVideo.objects.filter(
            usuario=user,
            completado=False,
            posicion_segundos__gte=HistorialVideo.RESUME_MIN_SECONDS,
            video__in=public_playable_videos(),
        )
        .select_related("video")
        .order_by("-visto_en", "-pk")[: limit * 3]
    )
    entries = [entry for entry in raw_entries if entry.es_reanudable][:limit]
    attach_reproducciones(entry.video for entry in entries)
    return entries


def following_videos(user):
    if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return public_playable_videos().none()

    actor_ids = set(SeguimientoActor.objects.filter(usuario=user).values_list("actor_id", flat=True))
    raw_studio_ids = set(SeguimientoEstudio.objects.filter(usuario=user).values_list("estudio_id", flat=True))
    studio_ids = expanded_studio_ids(raw_studio_ids)

    if not actor_ids and not studio_ids:
        return public_playable_videos().none()

    condition = Q()
    if actor_ids:
        condition |= Q(actores__in=actor_ids)
    if studio_ids:
        condition |= Q(estudio_id__in=studio_ids)

    return con_reproducciones(
        public_playable_videos().filter(condition).distinct().order_by("-pk")
    )
