"""IndexNow verification endpoint and batch URL submission helpers (Bing, DuckDuckGo, Yandex)."""
import json
import secrets
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from django.conf import settings
from django.http import Http404, HttpResponse
from django.urls import reverse
from django.utils.translation import override
from django.views.decorators.http import require_safe

from app.models import Actor, EstadoRevision, Videos


INDEXNOW_ENDPOINT = "https://api.indexnow.org/indexnow"
MAX_URLS_PER_BATCH = 10_000


@require_safe
def key_file(request, key):
    configured = getattr(settings, "INDEXNOW_KEY", "")
    if not configured or not secrets.compare_digest(key, configured):
        raise Http404
    return HttpResponse(configured, content_type="text/plain; charset=utf-8")


def collect_public_urls(*, languages=None, since=None, limit=None):
    allowed_languages = [code for code, _ in settings.PUBLIC_LANGUAGES]
    selected = [code for code in (languages or allowed_languages) if code in allowed_languages]
    base = settings.PUBLIC_BASE_URL
    urls = []

    for code in selected:
        with override(code):
            urls.append(f"{base}{reverse('home')}")
            urls.append(f"{base}{reverse('privacy')}")

    videos = Videos.objects.publicos().exclude(video="").only("pk", "nombre").order_by("-pk")
    if since is not None:
        videos = videos.filter(fecha_publicacion__gte=since)
    actors = Actor.objects.filter(estado=EstadoRevision.APROBADO).only("pk", "nombre").order_by("-pk")
    if since is not None:
        actors = actors.filter(actualizado_en__gte=since)

    for code in selected:
        with override(code):
            for video in videos.iterator(chunk_size=250):
                urls.append(f"{base}{video.get_absolute_url()}")
                if limit and len(urls) >= limit:
                    return urls[:limit]
            for actor in actors.iterator(chunk_size=250):
                urls.append(f"{base}{actor.get_absolute_url()}")
                if limit and len(urls) >= limit:
                    return urls[:limit]

    return urls[:limit] if limit else urls


def build_payload(urls, *, key=None):
    configured = key if key is not None else getattr(settings, "INDEXNOW_KEY", "")
    host = urlsplit(settings.PUBLIC_BASE_URL).netloc
    return {
        "host": host,
        "key": configured,
        "keyLocation": f"{settings.PUBLIC_BASE_URL}/{configured}.txt",
        "urlList": list(urls),
    }


def submit_batch(urls, *, key=None, endpoint=INDEXNOW_ENDPOINT, timeout=15):
    payload = build_payload(urls, key=key)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(
        endpoint,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    with urlopen(request, timeout=timeout) as response:
        return response.status, response.read().decode("utf-8", errors="replace")
