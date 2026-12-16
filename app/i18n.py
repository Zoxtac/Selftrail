"""Traductions de l'interface et du PDF.

Le français est la langue source : les clés des fichiers `i18n/<langue>.json` sont les textes français.
Un texte absent d'un fichier reste en français. Les paramètres s'écrivent {nom}.
"""
import json
import os
import re

I18N_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "i18n")

LANGS = {"fr": "Français", "en": "English", "es": "Español", "de": "Deutsch", "it": "Italiano", "pt": "Português"}
TEMP_UNITS = ("C", "F")
TIME_FORMATS = ("fr", "en")  # fr : 14:30, en : 2:30 PM
DEFAULT_SETTINGS = {"lang": "fr", "temp_unit": "C", "time_format": "fr"}

# Paramètres régionaux de chaque langue pour les dates et les nombres
LOCALES = {"fr": "fr-FR", "en": "en-GB", "es": "es-ES", "de": "de-DE", "it": "it-IT", "pt": "pt-PT"}

_cache = {}


def load(lang: str) -> dict:
    if lang not in LANGS or lang == "fr":
        return {}
    path = os.path.join(I18N_DIR, f"{lang}.json")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    if lang not in _cache or _cache[lang][0] != mtime:
        try:
            with open(path, "r", encoding="utf-8") as f:
                _cache[lang] = (mtime, json.load(f))
        except (OSError, ValueError):
            _cache[lang] = (mtime, {})
    return _cache[lang][1]


def translator(lang: str):
    table = load(lang)

    def tr(key: str, **params) -> str:
        text = table.get(key) or key
        if params:
            text = re.sub(r"\{(\w+)\}", lambda m: str(params.get(m.group(1), m.group(0))), text)
        return text

    return tr


def format_temp(value, unit: str, lang: str) -> str:
    """Convertit une température enregistrée en °C vers l'unité choisie ; un texte libre est conservé."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        celsius = float(text.replace(",", "."))
    except ValueError:
        return text
    number = celsius * 9 / 5 + 32 if unit == "F" else celsius
    shown = f"{number:.1f}".rstrip("0").rstrip(".")
    if lang != "en":
        shown = shown.replace(".", ",")
    return f"{shown}°{'F' if unit == 'F' else 'C'}"


def format_time(value, time_format: str) -> str:
    """HH:MM (24 h) vers l'affichage choisi (fr : 14:30, en : 2:30 PM)."""
    text = str(value or "").strip()
    m = re.match(r"^(\d{1,2}):(\d{2})", text)
    if not m or time_format != "en":
        return text
    h, mn = int(m.group(1)), m.group(2)
    return f"{(h % 12) or 12}:{mn} {'AM' if h < 12 else 'PM'}"


MONTHS = {
    "fr": ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"],
    "en": ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"],
    "es": ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"],
    "de": ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember"],
    "it": ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre"],
    "pt": ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"],
}
WEEKDAYS = {
    "fr": ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"],
    "en": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
    "es": ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"],
    "de": ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"],
    "it": ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"],
    "pt": ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"],
}
_DATE_PATTERNS = {
    "fr": "{d} {m} {y}", "en": "{d} {m} {y}", "es": "{d} de {m} de {y}",
    "de": "{d}. {m} {y}", "it": "{d} {m} {y}", "pt": "{d} de {m} de {y}",
}


def format_date(d, lang: str, weekday: bool = False) -> str:
    """Date longue localisée (ex. « 2 de diciembre de 2026 »), avec le jour de la semaine en option."""
    lang = lang if lang in LANGS else "fr"
    text = _DATE_PATTERNS[lang].format(d=d.day, m=MONTHS[lang][d.month - 1], y=d.year)
    if weekday:
        name = WEEKDAYS[lang][d.weekday()]
        return f"{name[0].upper()}{name[1:]} {text}"
    return text
