"""Ventana de números de página para saltar a cualquier página sin recorrer las intermedias."""
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Páginas vecinas a cada lado de la actual en escritorio.
WINDOW = 2

# Ventana de cada ancho de pantalla, de mayor a menor. Cada ancho calcula su propia secuencia,
# así los puntos suspensivos siempre marcan dónde faltan páginas.
SCREEN_WINDOWS = (("wide", WINDOW), ("medium", 1), ("narrow", 0))


def page_numbers(current, total, window=WINDOW):
    """Primera, última y vecinas de la actual; ``None`` marca un salto de varias páginas.

    Un hueco de una sola página muestra esa página en lugar de los puntos suspensivos.
    """
    shown = {1, total, *range(max(1, current - window), min(total, current + window) + 1)}
    numbers = []
    previous = 0
    for number in sorted(shown):
        if number - previous == 2:
            numbers.append(number - 1)
        elif number - previous > 2:
            numbers.append(None)
        numbers.append(number)
        previous = number
    return numbers


def url_for_page(sample_url, number, keep_first=False):
    """Cambia el número de página de una URL ya construida, conservando el resto de parámetros.

    La página 1 pierde el parámetro para coincidir con la URL canónica, salvo con ``keep_first``.
    """
    parts = urlsplit(sample_url)
    params = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != "page"]
    if number != 1 or keep_first:
        params.append(("page", str(number)))
    return urlunsplit(parts._replace(query=urlencode(params)))


def pagination_items(page, sample_url, keep_first=False):
    """Elementos para la plantilla: número o salto, URL, si es la actual y en qué anchos se oculta.

    Une las secuencias de cada ancho de pantalla; ``hidden_on`` lista los anchos donde un
    elemento no forma parte de su secuencia, para que la plantilla lo oculte allí.
    """
    total = page.paginator.num_pages
    tokens = {}
    for screen, window in SCREEN_WINDOWS:
        previous = 0
        for number in page_numbers(page.number, total, window):
            # Un salto se identifica por la página que lo precede; se ordena justo después de ella.
            key = (previous, 1) if number is None else (number, 0)
            tokens.setdefault(key, set()).add(screen)
            previous = number or previous
    items = []
    for (number, is_gap), screens in sorted(tokens.items()):
        hidden_on = [screen for screen, _ in SCREEN_WINDOWS if screen not in screens]
        if is_gap:
            items.append({"gap": True, "hidden_on": hidden_on})
            continue
        items.append({
            "number": number,
            "url": url_for_page(sample_url, number, keep_first=keep_first),
            "current": number == page.number,
            "hidden_on": hidden_on,
        })
    return items
