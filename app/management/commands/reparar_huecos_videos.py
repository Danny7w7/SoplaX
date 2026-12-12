from botocore.exceptions import BotoCoreError, ClientError
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, router

from app.models import Videos
from app.video_jumps import JumpPolicy, VideoJumpError, jumps_as_list, jumps_from_list, plan_jumps
from app.video_repair import StoredMP4
from app.video_timeline import VideoTimelineError


def positive_int(value):
    number = int(value)
    if number < 1:
        raise ValueError
    return number


class Command(BaseCommand):
    help = (
        "Convierte en saltos los huecos de los MP4 guardados (segmentos que el origen perdió) y "
        "señala los videos que dejan de ser disfrutables por sus cortes. Simula por defecto."
    )

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Solo revisa e informa.")
        mode.add_argument(
            "--aplicar", action="store_true",
            help="Repara los MP4 en el almacenamiento. El original se reemplaza solo tras comprobar la copia.",
        )
        parser.add_argument("--video", type=positive_int, action="append", help="Revisa solo este ID (repetible).")
        parser.add_argument("--limite", type=positive_int, help="Revisa como máximo esta cantidad de videos.")

    def handle(self, *args, **options):
        apply = options["aplicar"]
        policy = JumpPolicy.from_settings()
        using = router.db_for_write(Videos)
        videos = Videos.objects.using(using).exclude(video="").order_by("pk")
        if options["video"]:
            videos = videos.filter(pk__in=options["video"])
        try:
            rows = videos.values_list("pk", "video", "saltos")
            candidates = list(rows[: options["limite"]] if options["limite"] else rows)
        except DatabaseError as error:
            raise CommandError("Comprueba la conexión y las migraciones del catálogo de SoplaX.") from error

        storage = Videos._meta.get_field("video").storage
        self.stdout.write(
            f"Límite de video no disfrutable: más de {policy.max_cuts} cortes, más del "
            f"{policy.max_lost_percent:g} % de contenido perdido o más de {policy.max_frozen_seconds:g} s "
            "de imagen congelada."
        )
        clean = repaired = pending = restored = 0
        jumps_total = 0
        seconds_total = 0.0
        not_enjoyable = []
        without_audio = []
        failures = []

        for video_id, key, saved in candidates:
            try:
                stored = StoredMP4(storage, key)
                offset, moov = stored.read_moov()
                plan = plan_jumps(moov)
                existing = jumps_from_list(saved)
                if not plan.jumps and not existing:
                    # Una reparación anterior deja los saltos en el propio MP4 por si no llegaron a la base.
                    recorded = stored.recorded_jumps()
                    if recorded:
                        existing = recorded
                        if apply and self.save(
                            using, video_id, key, jumps=recorded, duration=max(1, int(plan.duration)),
                        ):
                            restored += 1
                            self.stdout.write(f"Video {video_id}: se recuperaron {len(recorded)} saltos anotados en el MP4.")
                        elif not apply:
                            self.stdout.write(f"Video {video_id}: se recuperarán {len(recorded)} saltos anotados en el MP4.")
                jumps = plan.merge_jumps(existing)
                problems = policy.problems(
                    duration=plan.repaired_duration, jumps=jumps, freezes=plan.freezes, silences=plan.silences,
                )
                if not plan.has_audio:
                    without_audio.append(video_id)
                    self.stdout.write(f"Video {video_id}: el MP4 no tiene pista de audio.")
                details = self.describe(plan)

                if plan.jumps:
                    jumps_total += len(plan.jumps)
                    seconds_total += plan.removed
                    if apply:
                        stored.repair(offset, moov, plan, jumps)
                        changed = self.save(
                            using, video_id, key, jumps=jumps, duration=max(1, int(plan.repaired_duration)),
                        )
                        repaired += 1
                        note = "" if changed else " La base cambió mientras tanto: los saltos quedan anotados en el MP4."
                        self.stdout.write(f"Video {video_id}: reparado; {details}.{note}")
                    else:
                        pending += 1
                        self.stdout.write(f"Video {video_id}: {details}.")
                elif plan.freezes or plan.silences:
                    self.stdout.write(f"Video {video_id}: {details}.")
                elif not existing:
                    clean += 1

                if problems:
                    not_enjoyable.append(video_id)
                    self.stdout.write(f"Video {video_id}: NO DISFRUTABLE: {'; '.join(problems)}.")
            except (VideoTimelineError, VideoJumpError, BotoCoreError, ClientError, DatabaseError) as error:
                failures.append(video_id)
                message = str(error) if isinstance(error, (VideoTimelineError, VideoJumpError)) else type(error).__name__
                self.stderr.write(f"Video {video_id}: {message}")

        if apply:
            result = f"Aplicado: {repaired} videos reparados ({jumps_total} saltos, {seconds_total:.0f} s quitados)"
            if restored:
                result += f". Saltos recuperados: {restored}"
        else:
            result = f"Simulación: {pending} videos por reparar ({jumps_total} saltos, {seconds_total:.0f} s por quitar)"
        self.stdout.write(
            f"{result}. Revisados: {len(candidates)}. Sin huecos: {clean}. No disfrutables: {len(not_enjoyable)}. "
            f"Sin audio: {len(without_audio)}. Errores: {len(failures)}."
        )
        if not_enjoyable:
            self.stdout.write("IDs no disfrutables (busca otra fuente): " + ", ".join(map(str, not_enjoyable)) + ".")
        if without_audio:
            self.stdout.write("IDs sin audio: " + ", ".join(map(str, without_audio)) + ".")
        if failures:
            raise CommandError("Algunos videos fallaron. Revisa los errores y repite la simulación.")

    @staticmethod
    def save(using, video_id, key, *, jumps, duration=None):
        """Guarda los saltos solo si el registro sigue apuntando al mismo MP4."""
        changes = {"saltos": jumps_as_list(jumps)}
        if duration is not None:
            changes["duracion_segundos"] = duration
        return bool(Videos.objects.using(using).filter(pk=video_id, video=key).update(**changes))

    @staticmethod
    def describe(plan):
        parts = []
        if plan.jumps:
            parts.append(
                f"{len(plan.jumps)} huecos → saltos ({plan.removed:.0f} s menos; "
                f"{plan.duration:.0f} s → {plan.repaired_duration:.0f} s)"
            )
        if plan.freezes:
            frozen = sum(cut.seconds for cut in plan.freezes)
            parts.append(f"{len(plan.freezes)} tramos de imagen congelada que no se pueden saltar ({frozen:.0f} s)")
        if plan.silences:
            mute = sum(cut.seconds for cut in plan.silences)
            parts.append(f"{len(plan.silences)} tramos de audio mudo que no se pueden saltar ({mute:.0f} s)")
        return "; ".join(parts)
