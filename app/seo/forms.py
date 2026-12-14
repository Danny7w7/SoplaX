from django import forms
from django.conf import settings

from app.models import SEOOverride, SEOSettings, SEOTemplate
from .rules import ALL_TEXT_FIELDS, META_FIELDS, PageType


class SEOFormMixin:
    def setup(self):
        self.fields["revision"].initial = self.instance.revision
        for name in ALL_TEXT_FIELDS:
            if name in self.fields:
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
        fields = (
            "brand", "separator", "language_code",
            "title", "description", "title_template", "description_template",
            "og_title", "og_description", "social_image", "image_approved",
            "og_enabled", "twitter_enabled", "twitter_title", "twitter_description",
            "title_es", "description_es", "title_template_es", "description_template_es",
            "og_title_es", "og_description_es", "twitter_title_es", "twitter_description_es",
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setup()
        choices = [("", "Heredar el idioma de la página")]
        choices += list(settings.LANGUAGES)
        if settings.LANGUAGE_CODE not in dict(choices):
            choices.append((settings.LANGUAGE_CODE, settings.LANGUAGE_CODE))
        self.fields["language_code"].widget = forms.Select(choices=choices, attrs={"class": "input"})
        self.fields["language_code"].label = "Idioma principal del texto SEO"
        self.fields["language_code"].help_text = "Los campos principales aplican a este idioma (EN recomendado para USA/UK). Los campos (ES) aplican siempre a /es/."
        for tpl in ("title_template", "title_template_es"):
            self.fields[tpl].help_text = "Solo variables de la lista blanca, por ejemplo {{titulo}} {{separador}} {{marca}}."
        for tpl in ("description_template", "description_template_es"):
            self.fields[tpl].help_text = "Solo variables de la lista blanca. Vacía: usar la descripción global o de la aplicación."


class TemplateForm(SEOFormMixin, forms.ModelForm):
    revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)

    class Meta:
        model = SEOTemplate
        fields = ("name", "page_type", "active", *ALL_TEXT_FIELDS)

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
    title_es = title
    if page_type == PageType.PAGINATED:
        title = "{{nombre_pagina}} {{separador}} Page {{numero_pagina}} {{separador}} {{marca}}"
        title_es = "{{nombre_pagina}} {{separador}} Página {{numero_pagina}} {{separador}} {{marca}}"
    elif page_type == PageType.CATEGORY:
        title = "{{titulo}} Porn Videos {{separador}} {{marca}}"
        title_es = "Videos porno de {{titulo}} {{separador}} {{marca}}"
    elif page_type == PageType.ACTOR:
        title = "{{titulo}} Porn Videos & Profile {{separador}} {{marca}}"
        title_es = "Videos y perfil de {{titulo}} {{separador}} {{marca}}"
    elif page_type == PageType.STUDIO:
        title = "{{titulo}} Porn Videos {{separador}} {{marca}}"
        title_es = "Videos de {{titulo}} {{separador}} {{marca}}"
    elif page_type == PageType.POSITION:
        title = "{{titulo}} Sex Position Videos {{separador}} {{marca}}"
        title_es = "Videos de postura {{titulo}} {{separador}} {{marca}}"
    return {
        "title": title,
        "description": "{{descripcion}}",
        "og_title": "",
        "og_description": "",
        "twitter_title": "",
        "twitter_description": "",
        "title_es": title_es,
        "description_es": "{{descripcion}}",
        "og_title_es": "",
        "og_description_es": "",
        "twitter_title_es": "",
        "twitter_description_es": "",
    }
