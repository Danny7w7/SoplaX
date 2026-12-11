from datetime import timedelta
from urllib.error import HTTPError, URLError

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from app.seo.indexnow import MAX_URLS_PER_BATCH, build_payload, collect_public_urls, submit_batch


class Command(BaseCommand):
    help = "Envía URLs públicas a IndexNow (Bing, DuckDuckGo, Yandex). Solo lectura salvo --enviar."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Muestra el plan sin enviar solicitudes HTTP.")
        parser.add_argument("--enviar", action="store_true", help="Envía los lotes a https://api.indexnow.org/indexnow.")
        parser.add_argument("--idioma", choices=("en", "es", "all"), default="all", help="Idioma de URLs a incluir.")
        parser.add_argument("--horas", type=int, default=0, help="Solo contenido publicado/actualizado en las últimas N horas.")
        parser.add_argument("--limite", type=int, default=0, help="Límite máximo de URLs a incluir.")

    def handle(self, *args, **options):
        key = getattr(settings, "INDEXNOW_KEY", "")
        if not key:
            raise CommandError("Define SOPLAX_INDEXNOW_KEY (8-128 caracteres alfanuméricos o guiones) antes de usar IndexNow.")

        languages = None if options["idioma"] == "all" else [options["idioma"]]
        since = timezone.now() - timedelta(hours=options["horas"]) if options["horas"] > 0 else None
        limit = options["limite"] if options["limite"] > 0 else None
        urls = collect_public_urls(languages=languages, since=since, limit=limit)

        if not urls:
            self.stdout.write("No hay URLs públicas para enviar a IndexNow.")
            return

        batches = [urls[i:i + MAX_URLS_PER_BATCH] for i in range(0, len(urls), MAX_URLS_PER_BATCH)]
        if not options["enviar"] or options["dry_run"]:
            sample = build_payload(batches[0][:5], key=key)
            self.stdout.write(
                f"[DRY-RUN] {len(urls)} URLs listas en {len(batches)} lote(s) para host={sample['host']} "
                f"(keyLocation={sample['keyLocation']})."
            )
            for item in sample["urlList"]:
                self.stdout.write(f"  - {item}")
            return

        for idx, batch in enumerate(batches, start=1):
            try:
                status, body = submit_batch(batch, key=key)
            except HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:200]
                raise CommandError(f"IndexNow rechazó el lote {idx}/{len(batches)}: HTTP {exc.code} {detail}") from exc
            except (URLError, TimeoutError) as exc:
                raise CommandError(f"No se pudo conectar con IndexNow en el lote {idx}/{len(batches)}: {exc}") from exc
            self.stdout.write(self.style.SUCCESS(
                f"{timezone.now():%Y-%m-%d %H:%M} Lote {idx}/{len(batches)} ({len(batch)} URLs): HTTP {status} {body[:120]}"
            ))
