"""Pages for what went wrong before or outside a view."""

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render


def not_understood(request: HttpRequest, exception: Exception) -> HttpResponse:
    why = "Запит не вдалося прочитати. Поверніться назад і спробуйте ще раз."
    return render(request, "desk/refused.html", {"why": why}, status=400)


def stale_form(request: HttpRequest, reason: str = "") -> HttpResponse:
    why = "Сторінка застаріла. Відкрийте її знову й повторіть."
    return render(request, "desk/refused.html", {"why": why}, status=403)


def not_found(request: HttpRequest, exception: Exception) -> HttpResponse:
    why = "Такої сторінки немає."
    return render(request, "desk/refused.html", {"why": why}, status=404)


def broken(request: HttpRequest) -> HttpResponse:
    """Uses no template of ours: the mistake may be in one of them."""
    trace = getattr(request, "trace", "")
    body = (
        "<!doctype html><html lang='uk'><meta charset='utf-8'><title>Помилка</title>"
        "<h1>Щось зламалося</h1><p>Це наша помилка, вона вже в журналі. "
        f"Номер для служби доступів: {trace}</p>"
    )
    return HttpResponse(body, status=500)
