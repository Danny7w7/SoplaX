import os

from django.contrib.admin.models import CHANGE, LogEntry
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction

from app.metadata_import import plan_import
from app.models import Usuario, Videos
from app.theporndb import ThePornDBError, read_scene


def resolve_operator(username):
    if not username:
        return None
    user = Usuario.objects.filter(username=username, is_active=True, is_staff=True).first()
    if user is None or not user.has_perms(("app.change_videos", "app.change_referenciametadatos")):
        raise CommandError("El usuario debe ser administrador activo con permisos sobre videos y metadatos.")
    return user


class Command(BaseCommand):
    help = "Prepara metadatos de ThePornDB para un video existente. Simula por defecto."

    def add_arguments(self, parser):
        parser.add_argument("--video", type=int, required=True, help="ID del video existente en SoplaX.")
        parser.add_argument("--titulo-esperado", required=True, help="Título actual exacto en SoplaX.")
        parser.add_argument("--escena", required=True, help="UUID de la escena de ThePornDB.")
        parser.add_argument("--archivo", help="Respuesta JSON local. Sin este argumento se consulta la API.")
        parser.add_argument("--completar-vacios", action="store_true", help="Incluye en el plan campos editoriales vacíos.")
        parser.add_argument("--auto-aprobar", action="store_true", help="Crea categorías nuevas y aprueba metadatos y marcadores.")
        parser.add_argument("--usuario", help="Nombre del administrador que firma la aplicación en el historial.")
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Consulta y muestra el plan sin escrituras.")
        mode.add_argument("--aplicar", action="store_true", help="Guarda el plan validado.")

    def handle(self, *args, **options):
        apply = options["aplicar"]
        if apply and options["dry_run"]:
            raise CommandError("Elige --dry-run o --aplicar.")
        try:
            scene = read_scene(options["escena"], token=os.getenv("THEPORNDB_API_TOKEN", ""), path=options["archivo"])
        except ThePornDBError as error:
            raise CommandError(str(error)) from None

        target = (scene, options["video"], options["titulo_esperado"])
        complete = options["completar_vacios"]
        auto_approve = options["auto_aprobar"]
        try:
            operator = resolve_operator(options["usuario"])
            if apply:
                with transaction.atomic():
                    plan = plan_import(*target, lock=True, complete=complete, auto_approve=auto_approve)
                    plan.apply()
                    if operator and (plan.records or plan.relations):
                        LogEntry.objects.log_actions(
                            user_id=operator.pk, queryset=[Videos.objects.get(pk=options["video"])],
                            action_flag=CHANGE, change_message=f"Importación {scene['proveedor']}. {plan.summary()}",
                        )
            else:
                plan = plan_import(*target, complete=complete, auto_approve=auto_approve)
        except DatabaseError:
            message = "Se revirtieron los cambios." if apply else "No se pudo preparar el plan."
            raise CommandError(f"{message} Comprueba la base y sus migraciones antes de volver a simular.") from None

        self.stdout.write(f"Video {options['video']} · escena {scene['id']}.")
        plan.report(self.stdout, applied=apply)
