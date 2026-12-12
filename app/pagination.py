"""Ventana de números de página para saltar a cualquier página sin recorrer las intermedias."""
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Páginas vecinas a cada lado de la actual. Las de distancia 2 se ocultan en pantallas angostas.
WINDOW = 2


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
    """Elementos para la plantilla: número, URL, si es la actual y si es lejana a ella."""
    items = []
    for number in page_numbers(page.number, page.paginator.num_pages):
        if number is None:
            items.append({"gap": True})
            continue
        items.append({
            "number": number,
            "url": url_for_page(sample_url, number, keep_first=keep_first),
            "current": number == page.number,
            # Las lejanas se ocultan en móvil, pero nunca la primera ni la última.
            "far": abs(number - page.number) > 1 and number not in (1, page.paginator.num_pages),
        })
    return items


def hidden_params(sample_url):
    """Parámetros, sin «page», que el formulario de salto envía como campos ocultos."""
    return [(key, value) for key, value in parse_qsl(urlsplit(sample_url).query, keep_blank_values=True) if key != "page"]
