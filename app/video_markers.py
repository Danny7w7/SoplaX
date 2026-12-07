from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.forms import BaseInlineFormSet, inlineformset_factory

from .models import EstadoRevision, MarcadorVideo, Videos


MAX_MARCADORES = 200
PREFIJO_MARCADORES = "marcadores"


class MarcadorEdicionForm(forms.ModelForm):
    class Meta:
        model = MarcadorVideo
        fields = ("titulo", "inicio", "fin")
        labels = {"titulo": "Etiqueta", "inicio": "Inicio (segundos)", "fin": "Fin (segundos)"}
        widgets = {
            "titulo": forms.TextInput(attrs={"class": "input"}),
            "inicio": forms.NumberInput(attrs={"class": "input"}),
            "fin": forms.NumberInput(attrs={"class": "input"}),
        }
        help_texts = {"inicio": "", "fin": ""}

    def clean(self):
        data = super().clean()
        self.instance.estado = EstadoRevision.PENDIENTE
        self.instance.archivo_validado = ""
        return data


class MarcadoresVideoFormSet(BaseInlineFormSet):
    def __init__(self, *args, usuario, **kwargs):
        self.puede_agregar = usuario.has_perm("app.add_marcadorvideo")
        self.puede_editar = usuario.has_perm("app.change_marcadorvideo")
        self.puede_eliminar = usuario.has_perm("app.delete_marcadorvideo")
        self.can_delete = self.puede_eliminar
        self.extra = int(self.puede_agregar)
        if not (self.puede_editar or self.puede_eliminar):
            kwargs["queryset"] = MarcadorVideo.objects.none()
        super().__init__(*args, **kwargs)

    def add_fields(self, form, index):
        super().add_fields(form, index)
        form.fields["id"].queryset = self.get_queryset()
        if form.instance.pk and not self.puede_editar:
            for name in MarcadorEdicionForm.Meta.fields:
                form.fields[name].disabled = True

    def clean(self):
        super().clean()
        duration = self.instance.duracion_segundos
        seen = set()
        for index, form in enumerate(self.forms):
            selected = form.cleaned_data.get("id")
            if selected is not None:
                if selected.pk != form.instance.pk or selected.pk in seen:
                    raise ValidationError("Cada marcador debe pertenecer a este video y aparecer una sola vez.")
                seen.add(selected.pk)
            if not form.has_changed() or form.errors or self._should_delete_form(form):
                continue
            can_write = self.puede_editar if index < self.initial_form_count() else self.puede_agregar
            if not can_write:
                raise ValidationError("Tu cuenta no tiene permiso para guardar esos marcadores.")
            start = form.cleaned_data["inicio"]
            end = form.cleaned_data["fin"]
            if duration is not None and start >= duration:
                form.add_error("inicio", "El inicio debe estar dentro de la duración del video.")
            if duration is not None and end is not None and end > duration:
                form.add_error("fin", "El final supera la duración del video.")

    def save_existing(self, form, instance, commit=True):
        marker = form.save(commit=False)
        if commit:
            marker.save(update_fields=["titulo", "inicio", "fin", "estado", "archivo_validado"])
        return marker


MarcadoresFormSet = inlineformset_factory(
    Videos, MarcadorVideo, form=MarcadorEdicionForm, formset=MarcadoresVideoFormSet,
    extra=1, max_num=MAX_MARCADORES, absolute_max=MAX_MARCADORES, validate_max=True,
)


def editor_marcadores(request, video):
    data = request.POST if any(key.startswith(f"{PREFIJO_MARCADORES}-") for key in request.POST) else None
    permissions = ("app.add_marcadorvideo", "app.change_marcadorvideo", "app.delete_marcadorvideo")
    if not any(request.user.has_perm(permission) for permission in permissions):
        if data is not None:
            raise PermissionDenied
        return None
    formset = MarcadoresFormSet(data, instance=video, prefix=PREFIJO_MARCADORES, usuario=request.user)
    if not formset.is_bound and formset.initial_form_count() > MAX_MARCADORES:
        return None
    return formset


def guardar_marcadores(formset, video):
    if formset is not None and formset.is_bound:
        formset.instance = video
        formset.save()
