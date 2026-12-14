from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from .seo.rules import PAGE_REGISTRY, PERMISSIONS, PageType, clean_metadata, validate_pattern, validate_text


class SEOText(models.Model):
    title = models.CharField("Título (EN)", max_length=512, blank=True)
    description = models.TextField("Descripción (EN)", max_length=2000, blank=True)
    og_title = models.CharField("Título Open Graph (EN)", max_length=512, blank=True)
    og_description = models.TextField("Descripción Open Graph (EN)", max_length=2000, blank=True)
    twitter_title = models.CharField("Título Twitter Card (EN)", max_length=512, blank=True)
    twitter_description = models.TextField("Descripción Twitter Card (EN)", max_length=2000, blank=True)
    title_es = models.CharField("Título (ES)", max_length=512, blank=True, default="")
    description_es = models.TextField("Descripción (ES)", max_length=2000, blank=True, default="")
    og_title_es = models.CharField("Título Open Graph (ES)", max_length=512, blank=True, default="")
    og_description_es = models.TextField("Descripción Open Graph (ES)", max_length=2000, blank=True, default="")
    twitter_title_es = models.CharField("Título Twitter Card (ES)", max_length=512, blank=True, default="")
    twitter_description_es = models.TextField("Descripción Twitter Card (ES)", max_length=2000, blank=True, default="")

    class Meta:
        abstract = True


class SEOEditable(models.Model):
    revision = models.PositiveIntegerField(default=0, editable=False)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, editable=False, related_name="+")

    class Meta:
        abstract = True


class SEOSettings(SEOText, SEOEditable):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    brand = models.CharField("Marca pública", max_length=100, default="SoplaX", validators=[validate_text])
    separator = models.CharField("Separador", max_length=5, default="·", validators=[validate_text])
    title_template = models.CharField("Plantilla global de título (EN)", max_length=512, default="{{titulo}} {{separador}} {{marca}}", blank=True)
    description_template = models.TextField("Plantilla global de descripción (EN)", max_length=2000, default="{{descripcion}}", blank=True)
    title_template_es = models.CharField("Plantilla global de título (ES)", max_length=512, blank=True, default="")
    description_template_es = models.TextField("Plantilla global de descripción (ES)", max_length=2000, blank=True, default="")
    social_image = models.URLField("Imagen social de marca", max_length=1000, blank=True)
    image_approved = models.BooleanField("Imagen autorizada, de marca y no explícita", default=False)
    og_enabled = models.BooleanField("Publicar Open Graph", default=True)
    twitter_enabled = models.BooleanField("Publicar Twitter Cards", default=True)
    language_code = models.CharField("Idioma principal (vacío: configuración de Django)", max_length=20, blank=True, default="en")

    class Meta:
        default_permissions = ()
        permissions = PERMISSIONS
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="seo_settings_singleton")]
        verbose_name = "configuración SEO"

    def clean(self):
        clean_metadata(self)
        for name in ("title_template", "description_template", "title_template_es", "description_template_es"):
            try:
                validate_pattern(getattr(self, name))
            except ValidationError as error:
                raise ValidationError({name: error.messages})
        allowed = {key for key, _ in settings.LANGUAGES} | {settings.LANGUAGE_CODE}
        if self.language_code and self.language_code not in allowed:
            raise ValidationError({"language_code": "Elige un idioma disponible en Django."})


class SEOTemplate(SEOText, SEOEditable):
    name = models.CharField("Nombre administrativo", max_length=100, validators=[validate_text])
    page_type = models.CharField("Tipo de página", max_length=24, choices=PageType.choices)
    active = models.BooleanField("Activa", default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        ordering = ("page_type", "name", "pk")
        constraints = [models.UniqueConstraint(fields=("page_type",), condition=models.Q(active=True), name="seo_one_active_template_type")]

    def clean(self):
        clean_metadata(self, templates=True, page_type=self.page_type)


PAGE_KEY_CHOICES = [
    ("home", "Inicio"),
    ("popular", "Videos populares"),
    ("latest", "Videos recientes"),
    ("categories", "Categorías"),
    ("actors", "Actores"),
    ("studios", "Estudios"),
    ("positions", "Posiciones"),
    ("privacy", "Privacidad y cookies"),
]


class SEOOverride(SEOText, SEOEditable):
    video = models.OneToOneField("app.Videos", on_delete=models.CASCADE, null=True, blank=True, related_name="seo_override")
    page_key = models.CharField("Página", max_length=40, blank=True, choices=PAGE_KEY_CHOICES)
    active = models.BooleanField("Personalización activa", default=True)
    social_image = models.URLField("Imagen social autorizada", max_length=1000, blank=True)
    image_approved = models.BooleanField("Imagen autorizada, de marca y no explícita", default=False)
    notes = models.TextField("Observaciones internas", max_length=2000, blank=True, validators=[validate_text])

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=(models.Q(video__isnull=False, page_key="") | (models.Q(video__isnull=True) & ~models.Q(page_key=""))), name="seo_override_exactly_one_target"),
            models.UniqueConstraint(fields=("page_key",), condition=~models.Q(page_key=""), name="seo_override_page_unique"),
        ]

    def clean(self):
        clean_metadata(self)
        if self.page_key and self.page_key not in PAGE_REGISTRY:
            raise ValidationError({"page_key": "La página no está registrada en SoplaX."})


class SEOChangeLog(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    target_kind = models.CharField(max_length=12, choices=(("settings", "Configuración"), ("template", "Plantilla"), ("override", "Personalización")))
    target_key = models.CharField(max_length=64)
    operation = models.CharField(max_length=20)
    changed_fields = models.JSONField(default=list)
    before = models.JSONField(default=dict)
    after = models.JSONField(default=dict)
    source = models.CharField(max_length=32, default="studio")

    class Meta:
        default_permissions = ()
        ordering = ("-pk",)
        indexes = [models.Index(fields=("target_kind", "target_key", "-id"), name="seo_history_target")]
