from django import template


register = template.Library()


@register.filter
def vistas(value):
    """Formatea un contador de visitas de forma compacta: «12,4 k vistas»."""
    return _contador_compacto(value, "vista", "vistas")


@register.filter
def reproducciones(value):
    return _contador_compacto(value, "reproducción", "reproducciones")


def _contador_compacto(value, singular, plural):
    try:
        count = int(value)
    except (TypeError, ValueError):
        return ""
    if count < 1000:
        return f"1 {singular}" if count == 1 else f"{count} {plural}"
    number, suffix = round(count / 1000, 1), "k"
    if number >= 1000:
        number, suffix = round(count / 1_000_000, 1), "M"
    text = f"{number:.1f}".removesuffix(".0").replace(".", ",")
    return f"{text} {suffix} {plural}"


@register.filter
def duracion_video(value):
    """Formatea los segundos guardados de un video como M:SS o H:MM:SS."""
    minutes, seconds = divmod(value, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"
