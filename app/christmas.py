"""Modo navideño de las vistas públicas (temporada 2026-2027).

Se apaga solo el 8 de enero de 2027 a medianoche, hora de Colombia. Para retirarlo
del todo, borra:

- este módulo y su línea en TEMPLATES (project/settings.py);
- static/css/seasonal/christmas.css;
- el bloque «christmas» de base.html y de studio/base.html;
- partials/christmas_countdown.html y sus usos en partials/footer.html e index.html;
- las cadenas navideñas de django.po (y recompila el .mo);
- app/tests/test_christmas.py.
"""

from datetime import date, timedelta

from django.utils import timezone


ENDS_ON = date(2027, 1, 8)


def christmas_active(today=None):
    return (today or timezone.localdate()) < ENDS_ON


def christmas_countdown(today):
    """Lo que toca anunciar hoy: días para Navidad, Nochebuena, Navidad, días para el año nuevo o el año nuevo."""
    if today.month == 1:
        return {"kind": "happy_new_year", "year": str(today.year)}
    christmas = date(today.year, 12, 25)
    if today < christmas - timedelta(days=1):
        return {"kind": "christmas", "days": (christmas - today).days}
    if today < christmas:
        return {"kind": "christmas_eve"}
    if today == christmas:
        return {"kind": "christmas_day"}
    new_year = date(today.year + 1, 1, 1)
    return {"kind": "new_year", "days": (new_year - today).days, "year": str(new_year.year)}


def christmas_context(request):
    today = timezone.localdate()
    if not christmas_active(today):
        return {"christmas_mode": False}
    return {"christmas_mode": True, "christmas_countdown": christmas_countdown(today)}
