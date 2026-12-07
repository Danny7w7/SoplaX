from django import forms
from django.conf import settings

from app.models import SEOOverride, SEOSettings, SEOTemplate
from .rules import META_FIELDS, PageType, TEXT_FIELDS


class SEOFormMixin:
    def setup(self):
        self.fields["revision"].initial = self.instance.revision
        for name in TEXT_FIELDS:
            self.fields[name].help_text = "Vacío: heredar el siguiente nivel. La longitud se muestra como orientación, sin límites SEO universales."
            self.fields[name].widget = forms.Textarea(attrs={"rows": 2}) if "description" in name else forms.TextInput()
        for field in self.fields.values():
            if not isinstance(field.widget, (forms.CheckboxInput, forms.HiddenInput)):
                field.widget.attrs.setdefault("class", "input")
        if "social_image" in self.fields:
            self.fields["social_image"].help_text = "URL pública de una imagen de marca no explícita del propio dominio. Nunca uses miniaturas ni URLs firmadas."


class SettingsForm(SEOFormMixin, forms.ModelForm):
    revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    class Meta:
        model = SEOSettings
        fields = ("brand", "separator", "language_code", "title", "description", "title_template", "description_template",
                  "og_title", "og_description", "social_image", "image_approved", "og_enabled",
                  "twitter_enabled", "twitter_title", "twitter_description")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setup()
        choices = [("", "Heredar el idioma de la página")]
        choices += list(settings.LANGUAGES)
        if settings.LANGUAGE_CODE not in dict(choices):
            choices.append((settings.LANGUAGE_CODE, settings.LANGUAGE_CODE))
        self.fields["language_code"].widget = forms.Select(choices=choices, attrs={"class": "input"})
        self.fields["language_code"].label = "Idioma del texto SEO"
        self.fields["language_code"].help_text = "El texto guardado se aplica a las páginas de este idioma. Deja el campo vacío para usarlo en ambas versiones."
        self.fields["title_template"].help_text = "Solo variables de la lista blanca, por ejemplo {{titulo}} {{separador}} {{marca}}."
        self.fields["description_template"].help_text = "Solo variables de la lista blanca. Vacía: usar la descripción global o de la aplicación."


class TemplateForm(SEOFormMixin, forms.ModelForm):
    revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    class Meta:
        model = SEOTemplate
        fields = ("name", "page_type", "active", *TEXT_FIELDS)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setup()
        self.fields["active"].help_text = "La vista previa muestra esta plantilla aunque esté inactiva. Solo una plantilla activa por tipo se aplica al sitio."


class OverrideForm(SEOFormMixin, forms.ModelForm):
    revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    class Meta:
        model = SEOOverride
        fields = ("active", *META_FIELDS, "notes")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setup()


def default_template(page_type):
    title = "{{marca}}" if page_type == PageType.HOME else "{{titulo}} {{separador}} {{marca}}"
    if page_type == PageType.PAGINATED:
        title = "{{nombre_pagina}} {{separador}} Página {{numero_pagina}} {{separador}} {{marca}}"
    return {"title": title, "description": "{{descripcion}}", "og_title": "", "og_description": "", "twitter_title": "", "twitter_description": ""}
