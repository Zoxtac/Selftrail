import io
import math
from contextvars import ContextVar
from datetime import date as _date

from fpdf import FPDF
from PIL import Image, ImageDraw, ImageFont, ImageOps

import i18n
import pdf_fonts as pf

INK = (44, 38, 35)
MUTED = (110, 99, 91)
ACCENT = (200, 109, 81)
RULE = (225, 214, 200)

MOOD_LABELS = {"happy": "Joyeux", "amazed": "Émerveillé", "adventurous": "Aventurier",
               "relaxed": "Paisible", "foodie": "Gourmand", "tired": "Fatigué mais comblé"}
WEATHER_LABELS = {"sunny": "Ensoleillé", "partly": "Éclaircies", "cloudy": "Nuageux",
                  "rainy": "Pluie", "windy": "Venté", "stormy": "Orage"}

# Langue, unité de température et format de l'heure de l'export en cours
_ctx = ContextVar("pdf_ctx", default={"lang": "fr", "unit": "C", "time_format": "fr"})


def tr(key: str, **params) -> str:
    return i18n.translator(_ctx.get()["lang"])(key, **params)


LATIN1_FIXES = {
    "’": "'", "‘": "'", "“": '"', "”": '"', "«": '"', "»": '"',
    "–": "-", "—": "-", "…": "...", "œ": "oe", "Œ": "OE", "€": "EUR",
    "\u00a0": " ", "\u202f": " ", "•": "-", "→": "->",
}


def temp_label(value) -> str:
    """Température enregistrée en °C, affichée dans l'unité choisie ; un texte libre est conservé."""
    c = _ctx.get()
    return clean(i18n.format_temp(clean(value), c["unit"], c["lang"]))


def time_label(value) -> str:
    return i18n.format_time(value, _ctx.get()["time_format"])


def clean(text) -> str:
    """Les polices PDF intégrées ne gèrent que le latin-1 : on remplace le reste."""
    out = []
    for ch in str(text or ""):
        ch = LATIN1_FIXES.get(ch, ch)
        try:
            ch.encode("latin-1")
            out.append(ch)
        except UnicodeEncodeError:
            pass
    return "".join(out)


def long_date(iso: str) -> str:
    try:
        d = _date.fromisoformat(iso[:10])
        return i18n.format_date(d, _ctx.get()["lang"], weekday=True)
    except Exception:
        return iso or ""


def short_date(iso: str) -> str:
    try:
        d = _date.fromisoformat(iso[:10])
        return i18n.format_date(d, _ctx.get()["lang"])
    except Exception:
        return iso or ""


def prepare_image(data: bytes, max_side: int = 1000):
    """Réduit l'image sans la recadrer et renvoie (flux JPEG, largeur, hauteur)."""
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
        img.thumbnail((max_side, max_side), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=82)
        buf.seek(0)
        return buf, img.width, img.height
    except Exception:
        return None


def draw_image_contained(pdf, img, x, y, box_w, box_h):
    """Dessine l'image entière, centrée dans la boîte donnée."""
    buf, w, h = img
    scale = min(box_w / w, box_h / h)
    dw, dh = w * scale, h * scale
    pdf.image(buf, x=x + (box_w - dw) / 2, y=y + (box_h - dh) / 2, w=dw, h=dh)


def draw_polaroid(pdf, img, x, y, box_w, box_h):
    """Photo encadrée façon polaroïd (papier crème, marge basse plus large, ombre légère), comme dans l'application."""
    buf, w, h = img
    side, top, bottom = 2.6, 2.6, 7.5
    scale = min((box_w - 2 * side) / w, (box_h - top - bottom) / h)
    dw, dh = w * scale, h * scale
    fx, fy, fw, fh = x + (box_w - dw) / 2 - side, y + (box_h - dh - top - bottom) / 2, dw + 2 * side, dh + top + bottom
    with pdf.local_context(fill_opacity=0.10):
        pdf.set_fill_color(44, 38, 35)
        pdf.rect(fx + 0.8, fy + 1.2, fw, fh, style="F", round_corners=True, corner_radius=1.2)
    pdf.set_fill_color(250, 246, 240)
    pdf.set_draw_color(*RULE)
    pdf.set_line_width(0.2)
    pdf.rect(fx, fy, fw, fh, style="DF", round_corners=True, corner_radius=1.2)
    pdf.image(buf, x=fx + side, y=fy + top, w=dw, h=dh)


# --- Carte de l'itinéraire (tuiles OpenStreetMap + tracé dessiné avec Pillow) ---
TILE = 256
MAP_W, MAP_H = 1200, 1000
MAP_PAD = 70
ROUTE_COLOR = (10, 132, 255)


def _world_px(lat: float, lng: float, z: int):
    n = TILE * (2 ** z)
    lat = max(min(lat, 85.0511), -85.0511)
    x = (lng + 180.0) / 360.0 * n
    y = (1 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2 * n
    return x, y


def map_view(points):
    """Choisit le zoom et la fenêtre qui contiennent tout l'itinéraire. points : [(lat, lng), ...]."""
    z = 11
    if len(points) > 1:
        for z in range(16, 0, -1):
            xs, ys = zip(*(_world_px(la, ln, z) for la, ln in points))
            if max(xs) - min(xs) <= MAP_W - 2 * MAP_PAD and max(ys) - min(ys) <= MAP_H - 2 * MAP_PAD:
                break
    xs, ys = zip(*(_world_px(la, ln, z) for la, ln in points))
    ox = (min(xs) + max(xs)) / 2 - MAP_W / 2
    oy = (min(ys) + max(ys)) / 2 - MAP_H / 2
    n = 2 ** z
    tiles = [(z, tx % n, ty)
             for tx in range(math.floor(ox / TILE), math.floor((ox + MAP_W) / TILE) + 1)
             for ty in range(max(math.floor(oy / TILE), 0), min(math.floor((oy + MAP_H) / TILE), n - 1) + 1)]
    return {"z": z, "ox": ox, "oy": oy, "tiles": tiles}


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except Exception:
        return ImageFont.load_default()


def render_map(points, view, tile_bytes: dict):
    """Assemble les tuiles disponibles (fond clair sinon) et trace l'itinéraire numéroté. Renvoie des octets JPEG."""
    z, ox, oy = view["z"], view["ox"], view["oy"]
    n = 2 ** z
    img = Image.new("RGB", (MAP_W, MAP_H), (232, 238, 243))
    for tz, tx, ty in view["tiles"]:
        data = tile_bytes.get((tz, tx, ty))
        if not data:
            continue
        try:
            tile = Image.open(io.BytesIO(data)).convert("RGB")
        except Exception:
            continue
        # tx est ramené dans [0, n) : on retrouve la position réelle la plus proche de la fenêtre
        base = math.floor(ox / TILE)
        real_tx = tx + n * round((base - tx) / n)
        img.paste(tile, (int(real_tx * TILE - ox), int(ty * TILE - oy)))

    draw = ImageDraw.Draw(img)
    pts = [(x - ox, y - oy) for x, y in (_world_px(la, ln, z) for la, ln in points)]
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        dist = math.hypot(x2 - x1, y2 - y1)
        if dist == 0:
            continue
        dx, dy = (x2 - x1) / dist, (y2 - y1) / dist
        pos = 0.0
        while pos < dist:
            end = min(pos + 16, dist)
            draw.line([(x1 + dx * pos, y1 + dy * pos), (x1 + dx * end, y1 + dy * end)], fill=ROUTE_COLOR, width=6)
            pos += 28
    font = _font(26)
    r = 22
    for i, (x, y) in enumerate(pts, start=1):
        draw.ellipse([x - r - 3, y - r - 3, x + r + 3, y + r + 3], fill=(255, 255, 255))
        draw.ellipse([x - r, y - r, x + r, y + r], fill=ROUTE_COLOR)
        draw.text((x, y), str(i), fill=(255, 255, 255), font=font, anchor="mm")
    if tile_bytes:
        label = "© OpenStreetMap contributors"
        small = _font(18)
        tw = draw.textlength(label, font=small)
        draw.rectangle([MAP_W - tw - 16, MAP_H - 28, MAP_W, MAP_H], fill=(255, 255, 255))
        draw.text((MAP_W - tw - 8, MAP_H - 4), label, fill=(60, 60, 60), font=small, anchor="ls")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def fit_text(pdf, text: str, width: float) -> str:
    text = clean(text)
    if pdf.get_string_width(text) <= width:
        return text
    while text and pdf.get_string_width(text + "...") > width:
        text = text[:-1]
    return text.rstrip() + "..."


MOOD_ICONS = {"happy": "\U0001F60A", "amazed": "\U0001F929", "adventurous": "\U0001F9ED",
              "relaxed": "\U0001F33F", "foodie": "\U0001F950", "tired": "\U0001F634"}
WEATHER_ICONS = {"sunny": "\u2600", "partly": "\u26C5", "cloudy": "\u2601",
                 "rainy": "\U0001F327", "windy": "\U0001F32C", "stormy": "\u26C8"}


class JournalPDF(FPDF):
    def __init__(self, title: str, opts: dict):
        super().__init__(format="A4")
        self.trip_title = clean(title)
        self.cover_page = True
        self.show_numbers = opts["numbers"]
        self.set_margins(20, 20, 20)
        self.set_auto_page_break(True, margin=22)
        # "Times" (titres) et "Helvetica" (texte, étiquettes) sont des rôles mappés sur la combinaison choisie.
        self.roles = {"Times": "Times", "Helvetica": "Helvetica"}
        spec = pf.FONTS[opts["font"]]
        if pf.is_installed(opts["font"]):
            for role, family in (("body", spec["body"]), ("heading", spec["heading"])):
                for style in ("", "B", "I"):
                    self.add_font(role, style, pf.family_path(family, style) or pf.family_path(family, ""))
            self.roles = {"Times": "heading", "Helvetica": "body"}
        self.has_emoji = False
        emoji = pf.emoji_font_path()
        if emoji:
            try:
                self.add_font("emoji", "", emoji)
                self.has_emoji = True
            except Exception:
                pass

    def set_font(self, family=None, style="", size=0):
        super().set_font(self.roles.get(family, family), style, size)

    def icon_tags(self, items, accent, size=10):
        """Ligne d'étiquettes : icône (police d'icônes, couleur d'accent) puis libellé. items = [(icône, libellé)]."""
        for n, (icon, label) in enumerate(items):
            if n:
                self.set_font("Helvetica", "", size)
                self.cell(self.get_string_width("      "), 6, "", new_x="RIGHT", new_y="TOP")
            if icon and self.has_emoji:
                FPDF.set_font(self, "emoji", "", size + 2)
                self.set_text_color(*accent)
                self.cell(self.get_string_width(icon) + 1.5, 6, icon, new_x="RIGHT", new_y="TOP")
            self.set_text_color(*MUTED)
            self.set_font("Helvetica", "", size)
            self.cell(self.get_string_width(label), 6, label, new_x="RIGHT", new_y="TOP")
        self.ln(6)

    def header(self):
        pass

    def footer(self):
        if self.cover_page:
            return
        self.set_y(-14)
        self.set_draw_color(*RULE)
        self.line(20, self.get_y(), self.w - 20, self.get_y())
        self.ln(2)
        self.set_font("Helvetica", "", 8)
        self.set_text_color(*MUTED)
        self.cell(0, 5, self.trip_title, align="L")
        if self.show_numbers:
            self.set_x(20)
            self.cell(0, 5, str(self.page_no() - 1), align="R")


def normalize_options(raw) -> dict:
    """Valide les options (liste blanche) ; toute valeur inconnue retombe sur le défaut."""
    raw = raw or {}
    o = dict(pf.DEFAULTS)
    if raw.get("font") in pf.FONTS and pf.is_installed(raw["font"]):
        o["font"] = raw["font"]
    if raw.get("size") in pf.SIZES:
        o["size"] = raw["size"]
    if raw.get("accent") in pf.ACCENTS:
        o["accent"] = raw["accent"]
    if raw.get("scope") in ("full", "day", "summary"):
        o["scope"] = raw["scope"]
    if isinstance(raw.get("day"), str) and len(raw["day"]) == 10:
        o["day"] = raw["day"]
    for k in ("map", "tags", "photos", "numbers"):
        if isinstance(raw.get(k), bool):
            o[k] = raw[k]
    if raw.get("lang") in i18n.LANGS:
        o["lang"] = raw["lang"]
    if raw.get("unit") in i18n.TEMP_UNITS:
        o["unit"] = raw["unit"]
    if raw.get("time_format") in i18n.TIME_FORMATS:
        o["time_format"] = raw["time_format"]
    return o


def _bookings_pages(pdf, bookings, images, ACCENT):
    """Pages « Réservations » : une carte par réservation (type, fournisseur, date, référence, adresse, notes, image jointe)."""
    page_w = pdf.w - 40

    def header():
        pdf.add_page()
        pdf.cover_page = False
        pdf.set_text_color(*ACCENT)
        pdf.set_font("Helvetica", "B", 9)
        pdf.cell(0, 6, tr("RESERVATIONS"), new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(*INK)
        pdf.set_font("Times", "B", 24)
        pdf.cell(0, 12, tr("Réservations"), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)
        pdf.set_draw_color(*RULE)
        pdf.line(20, pdf.get_y(), pdf.w - 20, pdf.get_y())
        pdf.ln(6)

    header()
    for b in sorted(bookings, key=lambda x: x.get("start_datetime") or ""):
        start = b.get("start_datetime") or ""
        when = short_date(start) + (f" - {time_label(start[11:16])}" if len(start) >= 16 else "") if start else ""
        img = images.get(b["id"])
        lines = [("Helvetica", "", 9, tr("Réf. {ref}", ref=clean(b['ref_number']).strip()))] if clean(b.get("ref_number")).strip() else []
        for key in ("address", "notes"):
            if clean(b.get(key)).strip():
                lines.append(("Helvetica", "", 9, clean(b[key]).strip().replace("\n", " ")))
        card_h = max(22 + len(lines) * 5.5, 40 if img else 0)
        if pdf.get_y() + card_h > pdf.h - 22:
            header()
        x, y = 20, pdf.get_y()
        pdf.set_fill_color(250, 246, 240)
        pdf.set_draw_color(*RULE)
        pdf.rect(x, y, page_w, card_h, style="DF", round_corners=True, corner_radius=3)
        text_w = page_w - 12 - (36 if img else 0)
        pdf.set_xy(x + 6, y + 4)
        pdf.set_text_color(*ACCENT)
        pdf.set_font("Helvetica", "B", 8)
        pdf.cell(text_w, 5, fit_text(pdf, clean(b.get("type")).upper() + (f"   {when}" if when else ""), text_w), new_x="LEFT", new_y="NEXT")
        pdf.set_x(x + 6)
        pdf.set_text_color(*INK)
        pdf.set_font("Times", "B", 14)
        pdf.cell(text_w, 8, fit_text(pdf, clean(b.get("provider")), text_w), new_x="LEFT", new_y="NEXT")
        pdf.set_text_color(*MUTED)
        for family, style, size, text in lines:
            pdf.set_x(x + 6)
            pdf.set_font(family, style, size)
            pdf.cell(text_w, 5.5, fit_text(pdf, text, text_w), new_x="LEFT", new_y="NEXT")
        if img:
            buf, w, h = img
            scale = min(30 / w, (card_h - 10) / h)
            pdf.image(buf, x=x + page_w - 36 + (30 - w * scale) / 2, y=y + 5, w=w * scale, h=h * scale)
        pdf.set_y(y + card_h + 4)


def _km(a, b):
    r = math.radians
    h = math.sin(r(b["lat"] - a["lat"]) / 2) ** 2 + math.cos(r(a["lat"])) * math.cos(r(b["lat"])) * math.sin(r(b["lng"] - a["lng"]) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def _summary_page(pdf, ordered, activities, expenses, photos, day_info, day_dates, trip, ACCENT):
    pdf.add_page()
    pdf.cover_page = False
    pdf.set_text_color(*ACCENT)
    pdf.set_font("Helvetica", "B", 9)
    pdf.cell(0, 6, tr("BILAN"), new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(*INK)
    pdf.set_font("Times", "B", 24)
    pdf.cell(0, 12, tr("Bilan du voyage"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    pdf.set_draw_color(*RULE)
    pdf.line(20, pdf.get_y(), pdf.w - 20, pdf.get_y())
    pdf.ln(6)
    km = sum(_km(ordered[i], ordered[i + 1]) for i in range(len(ordered) - 1))
    n_photos = sum(len(photos.get(e["id"], [])) for e in ordered)
    stats = [(tr("Jours"), len(day_dates)), (tr("Étapes"), len(ordered)), (tr("Activités"), len(activities)),
             (tr("Distance (à vol d'oiseau)"), f"{round(km)} km"), (tr("Photos"), n_photos)]
    col_w = (pdf.w - 40 - 12) / 3
    top = pdf.get_y()
    for i, (label, value) in enumerate(stats):
        x, y = 20 + (i % 3) * (col_w + 6), top + (i // 3) * 24
        pdf.set_fill_color(250, 246, 240)
        pdf.set_draw_color(*RULE)
        pdf.rect(x, y, col_w, 20, style="DF", round_corners=True, corner_radius=2)
        pdf.set_xy(x + 4, y + 3)
        pdf.set_text_color(*MUTED)
        pdf.set_font("Helvetica", "", 8)
        pdf.cell(col_w - 8, 5, clean(label), new_x="LEFT", new_y="NEXT")
        pdf.set_x(x + 4)
        pdf.set_text_color(*INK)
        pdf.set_font("Times", "B", 16)
        pdf.cell(col_w - 8, 8, clean(str(value)))
    pdf.set_y(top + 52)

    def section(title):
        pdf.set_x(20)
        pdf.set_text_color(*ACCENT)
        pdf.set_font("Helvetica", "B", 9)
        pdf.cell(0, 7, title, new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(*INK)
        pdf.set_font("Helvetica", "", 10)

    spent = sum(x.get("amount") or 0 for x in expenses)
    if expenses:
        section(tr("BUDGET"))
        limit = trip.get("budget_limit") or 0
        pdf.cell(0, 6, tr("Dépensé : {amount} EUR", amount=f"{spent:.2f}") + ("   " + tr("(prévu : {amount} EUR)", amount=f"{limit:.2f}") if limit else ""), new_x="LMARGIN", new_y="NEXT")
        cats = {}
        for x in expenses:
            c = clean(x.get("category")).strip() or "Autre"
            cats[c] = cats.get(c, 0) + (x.get("amount") or 0)
        for c, t in sorted(cats.items(), key=lambda kv: -kv[1]):
            pdf.set_text_color(*MUTED)
            pdf.cell(0, 5.5, f"{tr(c)} : {t:.2f} EUR", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(4)
    moods, weathers = {}, {}
    for d in day_dates:
        info = day_info.get(d, {})
        es = [e for e in ordered if e["date"] == d]
        m = info.get("mood") or next((e["mood"] for e in es if e.get("mood")), None)
        w = info.get("weather") or next((e["weather"] for e in es if e.get("weather")), None)
        if m in MOOD_LABELS:
            moods[tr(MOOD_LABELS[m])] = moods.get(tr(MOOD_LABELS[m]), 0) + 1
        if w in WEATHER_LABELS:
            weathers[tr(WEATHER_LABELS[w])] = weathers.get(tr(WEATHER_LABELS[w]), 0) + 1
    for title, data in ((tr("RESSENTIS"), moods), (tr("METEO"), weathers)):
        if data:
            section(title)
            pdf.set_text_color(*MUTED)
            pdf.cell(0, 6, clean("   ".join(f"{k} x{v}" for k, v in data.items())), new_x="LMARGIN", new_y="NEXT")
            pdf.ln(3)


# --- Pages d'étape (style « carnet » : bandeau, cadres, lignes, pictos météo) ---
PAGE_W, PAGE_H = 210, 297
M = 15
BOX_W = PAGE_W - 2 * M


def mix(color, white):
    """Éclaircit une couleur : white=0 → couleur, 1 → blanc."""
    return tuple(int(c + (255 - c) * white) for c in color)


def draw_banner(pdf, x, y, w, h, color):
    """Bandeau de silhouettes simples (tour, pagode, dôme, tour penchée, montagnes) tracées en vectoriel."""
    pdf.set_draw_color(*color)
    pdf.set_line_width(0.45)
    shapes = [  # points en unités (0..1 de la largeur d'une forme, 0 = base, 1 = sommet)
        [(0, 0), (0.35, 0.75), (0.45, 1), (0.55, 0.75), (1, 0)],                                    # tour
        [(0, 0), (0, 0.35), (-0.1, 0.4), (0.5, 0.55), (1.1, 0.4), (1, 0.35), (1, 0)],              # pagode
        [(0, 0), (0, 0.4), (0.15, 0.75), (0.5, 0.95), (0.85, 0.75), (1, 0.4), (1, 0)],              # dôme
        [(0, 0), (0.1, 0.9), (0.55, 1), (0.65, 0.05), (0.6, 0)],                                    # tour penchée
        [(0, 0), (0.3, 0.7), (0.45, 0.45), (0.7, 1), (1, 0)],                                       # montagnes
    ]
    n = len(shapes)
    slot = w / n
    base = y + h
    for i, pts in enumerate(shapes):
        sw = slot * 0.7
        x0 = x + i * slot + slot * 0.15
        poly = [(x0 + px * sw, base - py * h) for px, py in pts]
        pdf.polyline(poly, style="D")
    pdf.line(x, base, x + w, base)


def draw_frame(pdf, x, y, w, h, label, accent):
    pdf.set_fill_color(255, 255, 255)
    pdf.set_draw_color(*accent)
    pdf.set_line_width(0.35)
    pdf.rect(x, y, w, h, style="DF")
    if label:
        pdf.set_xy(x + 3, y + 2)
        pdf.set_text_color(*accent)
        pdf.set_font("Helvetica", "B", 8)
        pdf.cell(w - 6, 5, label, new_x="LEFT", new_y="NEXT")


def draw_weather(pdf, kind, cx, cy, r, color):
    """Picto météo vectoriel plein, centré en (cx, cy)."""
    pdf.set_fill_color(*color)
    pdf.set_draw_color(*color)
    pdf.set_line_width(0.5)

    def cloud(ox, oy, s):
        pdf.ellipse(ox - 1.0 * s, oy - 0.1 * s, 1.1 * s, 1.1 * s, style="F")
        pdf.ellipse(ox - 0.4 * s, oy - 0.6 * s, 1.3 * s, 1.3 * s, style="F")
        pdf.ellipse(ox + 0.3 * s, oy - 0.2 * s, 1.0 * s, 1.0 * s, style="F")
        pdf.rect(ox - 0.5 * s, oy + 0.3 * s, 1.3 * s, 0.6 * s, style="F")

    def sun(ox, oy, rr):
        pdf.ellipse(ox - rr * 0.5, oy - rr * 0.5, rr, rr, style="F")
        for k in range(8):
            a = k * math.pi / 4
            pdf.line(ox + math.cos(a) * rr * 0.7, oy + math.sin(a) * rr * 0.7,
                     ox + math.cos(a) * rr * 1.0, oy + math.sin(a) * rr * 1.0)

    if kind == "sunny":
        sun(cx, cy, r * 1.5)
    elif kind == "partly":
        sun(cx + r * 0.5, cy - r * 0.45, r * 1.1)
        cloud(cx - r * 0.1, cy + r * 0.1, r * 1.0)
    elif kind == "cloudy":
        cloud(cx, cy - r * 0.1, r * 1.3)
    elif kind == "rainy":
        cloud(cx, cy - r * 0.55, r * 1.1)
        for k in (-0.55, 0, 0.55):
            pdf.line(cx + k * r, cy + r * 0.45, cx + k * r - r * 0.25, cy + r * 0.95)
    elif kind == "windy":
        for k, dy in enumerate((-0.6, 0, 0.6)):
            pdf.line(cx - r * 0.9, cy + dy * r, cx + r * (0.7 - 0.15 * k), cy + dy * r)
            pdf.line(cx + r * (0.7 - 0.15 * k), cy + dy * r, cx + r * (0.95 - 0.15 * k), cy + (dy - 0.25) * r)
    elif kind == "stormy":
        cloud(cx, cy - r * 0.55, r * 1.1)
        pdf.polygon([(cx + r * 0.1, cy + r * 0.1), (cx - r * 0.35, cy + r * 0.65), (cx - r * 0.05, cy + r * 0.65),
                     (cx - r * 0.25, cy + r * 1.1), (cx + r * 0.35, cy + r * 0.45), (cx + r * 0.05, cy + r * 0.45)], style="F")


def draw_ruled_text(pdf, x, y, w, h, text, size_max, line_color):
    """Texte sur lignes : taille réduite puis texte tronqué pour tenir dans la hauteur ; les lignes restantes restent vides."""
    pad = 3
    size = size_max
    while True:
        line_h = max(size * 0.5 + 1.8, 5.5)
        pdf.set_font("Times", "", size)
        lines = pdf.multi_cell(w - 2 * pad, line_h, text, dry_run=True, output="LINES") if text else []
        rows = int(h // line_h)
        if len(lines) <= rows or size <= 7:
            break
        size -= 0.5
    if len(lines) > rows:
        lines = lines[:max(rows, 1)]
        lines[-1] = lines[-1].rstrip() + "..."
    pdf.set_draw_color(*line_color)
    pdf.set_line_width(0.2)
    for k in range(rows):
        ly = y + (k + 1) * line_h
        pdf.line(x + pad, ly, x + w - pad, ly)
    pdf.set_text_color(*INK)
    for k, line in enumerate(lines):
        pdf.set_xy(x + pad, y + k * line_h)
        pdf.cell(w - 2 * pad, line_h, line.strip(), new_x="LEFT", new_y="NEXT")


def photo_layout(imgs, box_w, box_h, gap=3):
    """Choisit la grille qui montre les photos entières les plus grandes (aucun recadrage)."""
    n = len(imgs)
    options = {1: [(1, 1)], 2: [(2, 1), (1, 2)], 3: [(3, 1), (1, 3)], 4: [(4, 1), (2, 2), (1, 4)]}[n]
    best, best_score = options[0], -1
    for cols, rows in options:
        cw, ch = (box_w - (cols - 1) * gap) / cols, (box_h - (rows - 1) * gap) / rows
        score = 0
        for buf, w, h in imgs:
            s = min((cw - 5.2) / w, (ch - 10.1) / h)
            score += max(s, 0) ** 2 * w * h
        if score > best_score:
            best, best_score = (cols, rows), score
    return best


def _entry_page(pdf, e, idx, total, imgs, acts, day_info, opts, ACCENT, base_size):
    pdf.add_page()
    pdf.cover_page = False
    pdf.set_fill_color(*mix(ACCENT, 0.9))
    pdf.rect(0, 0, PAGE_W, PAGE_H, style="F")
    rule = mix(ACCENT, 0.55)

    # Bandeau
    draw_banner(pdf, M, 12, 100, 20, ACCENT)
    pdf.set_xy(M + 106, 12)
    pdf.set_text_color(*ACCENT)
    pdf.set_font("Helvetica", "B", 9)
    pdf.cell(BOX_W - 106, 5, tr("ETAPE {n} / {total}", n=idx, total=total), align="R", new_x="LEFT", new_y="NEXT")
    pdf.set_xy(M + 106, 18)
    pdf.set_text_color(*INK)
    pdf.set_font("Times", "B", 16)
    pdf.cell(BOX_W - 106, 8, fit_text(pdf, pdf.trip_title, BOX_W - 106), align="R", new_x="LEFT", new_y="NEXT")

    # Date et lieu
    half = (BOX_W - 4) / 2
    y = 38
    when = clean(long_date(e.get("date") or ""))
    time_txt = time_label(e.get("time"))
    place = clean(e.get("location_name")).strip()
    temp = temp_label(e.get("temp"))
    for col, (label, value) in enumerate((
        (tr("DATE"), when + (f"  -  {time_txt}" if time_txt else "")),
        (tr("LIEU"), place + (f", {temp}" if place and temp else temp)),
    )):
        x = M + col * (half + 4)
        draw_frame(pdf, x, y, half, 16, label, ACCENT)
        pdf.set_xy(x + 3, y + 8)
        pdf.set_text_color(*INK)
        pdf.set_font("Helvetica", "", 10)
        pdf.cell(half - 6, 6, fit_text(pdf, value, half - 6), new_x="LEFT", new_y="NEXT")

    # Géométrie : photos en bas, météo/activités au milieu, récit au-dessus
    bottom = PAGE_H - 18
    show_tags = opts["tags"]
    row_h = 46
    photos_h = 78 if imgs else 0
    did_y = y + 16 + 4
    row_y = bottom - photos_h - (4 if imgs else 0) - row_h
    did_h = row_y - 4 - did_y

    # Ce qu'on a fait
    draw_frame(pdf, M, did_y, BOX_W, did_h, tr("CE QU'ON A FAIT"), ACCENT)
    pdf.set_xy(M + 3, did_y + 8)
    pdf.set_text_color(*INK)
    pdf.set_font("Times", "B", 15)
    title = clean(e.get("title")).strip()
    pdf.cell(BOX_W - 6, 8, fit_text(pdf, title, BOX_W - 6), new_x="LEFT", new_y="NEXT")
    paragraphs = []
    if day_info.get("notes") and idx_first(e, day_info):
        paragraphs.append(clean(day_info["notes"]).strip())
    paragraphs.append(clean(e.get("content")).strip())
    draw_ruled_text(pdf, M, did_y + 17, BOX_W, did_h - 19, "\n\n".join(p for p in paragraphs if p), base_size, rule)

    # Météo / ressenti
    saw_x, saw_w = M, BOX_W
    if show_tags:
        wx_w = 100
        draw_frame(pdf, M, row_y, wx_w, row_h, tr("METEO ET RESSENTI"), ACCENT)
        weather = e.get("weather") or day_info.get("weather")
        mood = e.get("mood") or day_info.get("mood")
        cell = (wx_w - 6) / 6
        for k, kind in enumerate(WEATHER_LABELS):
            cx = M + 3 + cell * k + cell / 2
            on = kind == weather
            draw_weather(pdf, kind, cx, row_y + 18, 4.2, ACCENT if on else rule)
            pdf.set_xy(cx - cell / 2, row_y + 26)
            pdf.set_font("Helvetica", "", 6)
            pdf.set_text_color(*(INK if on else MUTED))
            pdf.cell(cell, 4, tr(WEATHER_LABELS[kind]), align="C", new_x="LEFT", new_y="NEXT")
        if mood in MOOD_LABELS:
            pdf.set_xy(M + 3, row_y + 35)
            pdf.icon_tags([(MOOD_ICONS[mood], tr(MOOD_LABELS[mood]))], ACCENT, size=9)
        saw_x, saw_w = M + wx_w + 4, BOX_W - wx_w - 4

    # On a vu (activités de l'étape)
    draw_frame(pdf, saw_x, row_y, saw_w, row_h, tr("ON A VU"), ACCENT)
    items = [((time_label(a.get("time")) + "  " if a.get("time") else "") + clean(a.get("title")).strip()) for a in acts]
    draw_ruled_text(pdf, saw_x, row_y + 9, saw_w, row_h - 11, "\n".join(items), 9.5, rule)

    # Photos
    if imgs:
        py = row_y + row_h + 4
        draw_frame(pdf, M, py, BOX_W, photos_h, "", ACCENT)
        inner_x, inner_y, inner_w, inner_h = M + 3, py + 3, BOX_W - 6, photos_h - 6
        cols, rows = photo_layout(imgs, inner_w, inner_h)
        gap = 3
        cw, ch = (inner_w - (cols - 1) * gap) / cols, (inner_h - (rows - 1) * gap) / rows
        for i, img in enumerate(imgs):
            draw_polaroid(pdf, img, inner_x + (i % cols) * (cw + gap), inner_y + (i // cols) * (ch + gap), cw, ch)


def idx_first(e, day_info):
    """Les notes de journée (anciennes données) ne sont reprises que sur la première étape du jour."""
    return day_info.get("_first_entry") == e["id"]


def build_pdf(trip: dict, entries: list, cover_bytes, photos: dict, map_image=None, options=None,
              days=None, activities=None, expenses=None, bookings=None, booking_images=None) -> bytes:
    """photos : {entry_id: [bytes, ...]} (4 premières photos déjà récupérées). map_image : JPEG de l'itinéraire."""
    opts = normalize_options(options)
    _ctx.set({"lang": opts.get("lang", "fr"), "unit": opts.get("unit", "C"), "time_format": opts.get("time_format", "fr")})
    ACCENT = pf.ACCENTS[opts["accent"]]["rgb"]
    base_size = pf.SIZES[opts["size"]]["pt"]
    scope = opts.get("scope", "full")
    if not opts["map"] or scope != "full":
        map_image = None
    pdf = JournalPDF(trip["title"], opts)
    pdf.set_auto_page_break(False)
    pdf.add_page()
    page_w = pdf.w - 40

    # --- Couverture : image entière, titre superposé en bas ---
    cover = prepare_image(cover_bytes, 1600) if cover_bytes else None
    start, end = trip.get("start_date"), trip.get("end_date")
    if start and end:
        dates = f"{short_date(start)}  -  {short_date(end)}"
    elif start:
        dates = tr("A partir du {date}", date=short_date(start))
    else:
        dates = ""
    steps = tr("{n} étapes" if len(entries) > 1 else "{n} étape", n=len(entries))
    n_days = len({e["date"] for e in entries})
    if n_days:
        steps = tr("{n} jours" if n_days > 1 else "{n} jour", n=n_days) + f"  -  {steps}"
    title_text = clean(trip["title"])

    def title_lines(width):
        pdf.set_font("Times", "B", 32)
        return len(pdf.multi_cell(width, 13, title_text, dry_run=True, output="LINES"))

    if cover:
        _, cw, ch = cover
        img_h = min(pdf.w * ch / cw, pdf.h)
        img_w = img_h * cw / ch
        img_x = (pdf.w - img_w) / 2
        pdf.image(cover[0], x=img_x, y=0, w=img_w, h=img_h)
        text_w = max(img_w - 40, 60)
        text_x = img_x + 20
        band_h = min(img_h, 28 + title_lines(text_w) * 13 + (7 if dates else 0) + 7)
        band_y = img_h - band_h
        with pdf.local_context(fill_opacity=0.62):
            pdf.set_fill_color(0, 0, 0)
            pdf.rect(img_x, band_y, img_w, band_h, style="F")
        pdf.set_xy(text_x, band_y + 8)
        pdf.set_text_color(255, 255, 255)
        pdf.set_font("Helvetica", "B", 9)
        pdf.cell(text_w, 6, "SELFTRAIL", new_x="LEFT", new_y="NEXT")
        pdf.set_font("Times", "B", 32)
        pdf.multi_cell(text_w, 13, title_text, new_x="LEFT", new_y="NEXT")
        pdf.ln(2)
        pdf.set_font("Helvetica", "", 11)
        if dates:
            pdf.cell(text_w, 7, dates, new_x="LEFT", new_y="NEXT")
        pdf.cell(text_w, 7, steps, new_x="LEFT", new_y="NEXT")
        pdf.set_x(20)
    else:
        pdf.set_fill_color(*ACCENT)
        pdf.rect(0, 0, pdf.w, 150, style="F")
        pdf.set_y(168)
        pdf.set_text_color(*ACCENT)
        pdf.set_font("Helvetica", "B", 9)
        pdf.cell(0, 6, "SELFTRAIL", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)
        pdf.set_text_color(*INK)
        pdf.set_font("Times", "B", 32)
        pdf.multi_cell(0, 13, title_text, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(3)
        pdf.set_draw_color(*ACCENT)
        pdf.set_line_width(0.8)
        pdf.line(20, pdf.get_y(), 45, pdf.get_y())
        pdf.set_line_width(0.2)
        pdf.ln(5)
        pdf.set_text_color(*MUTED)
        pdf.set_font("Helvetica", "", 11)
        if dates:
            pdf.cell(0, 7, dates, new_x="LMARGIN", new_y="NEXT")
        pdf.cell(0, 7, steps, new_x="LMARGIN", new_y="NEXT")

    # --- Journal ---
    ordered = sorted(entries, key=lambda e: (e.get("date") or "", e.get("position") or 0, e["id"]))
    by_date, acts_by, spent_by = {}, {}, {}
    for e in ordered:
        by_date.setdefault(e["date"], []).append(e)
    entry_ids = {e["id"] for e in ordered}
    activities = [a for a in activities or [] if a.get("entry_id") in entry_ids]
    for a in activities:
        acts_by.setdefault(a["date"], []).append(a)
    for x in expenses or []:
        spent_by[x["date"]] = spent_by.get(x["date"], 0) + (x.get("amount") or 0)
    day_info = {d["date"]: d for d in days or []}
    described = {dt for dt, d in day_info.items() if any(d.get(k) for k in ("title", "notes", "mood", "weather", "temp"))}
    day_dates = sorted(set(by_date) | described | set(acts_by))
    if not day_dates:
        pdf.add_page()
        pdf.cover_page = False
        pdf.set_font("Helvetica", "I", 11)
        pdf.set_text_color(*MUTED)
        pdf.cell(0, 8, tr("Aucune étape dans ce voyage."))
    bottom = pdf.h - 22
    if ordered and map_image:
        pdf.add_page()
        pdf.cover_page = False
        pdf.set_text_color(*ACCENT)
        pdf.set_font("Helvetica", "B", 9)
        pdf.cell(0, 6, tr("ITINERAIRE"), new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(*INK)
        pdf.set_font("Times", "B", 24)
        pdf.cell(0, 12, tr("Le parcours du voyage"), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)
        pdf.set_draw_color(*RULE)
        pdf.line(20, pdf.get_y(), pdf.w - 20, pdf.get_y())
        pdf.ln(6)
        map_h = page_w * MAP_H / MAP_W
        y = pdf.get_y()
        pdf.image(io.BytesIO(map_image), x=20, y=y, w=page_w, h=map_h)
        pdf.set_y(y + map_h + 6)
        col_w, row_h = (page_w - 6) / 2, 5
        rows = max(int((bottom - pdf.get_y()) // row_h), 1)
        shown = ordered if len(ordered) <= rows * 2 else ordered[:rows * 2 - 1]
        top = pdf.get_y()
        pdf.set_font("Helvetica", "", 9)
        for i, e in enumerate(shown):
            pdf.set_xy(20 + (i // rows) * (col_w + 6), top + (i % rows) * row_h)
            place = clean(e.get("location_name")).strip()
            label = f"{i + 1}.  {clean(e.get('title'))}" + (f" - {place}" if place else "")
            pdf.set_text_color(*INK)
            pdf.cell(col_w, row_h, fit_text(pdf, label, col_w), new_x="LEFT", new_y="TOP")
        if len(shown) < len(ordered):
            i = len(shown)
            pdf.set_xy(20 + (i // rows) * (col_w + 6), top + (i % rows) * row_h)
            pdf.set_text_color(*MUTED)
            pdf.cell(col_w, row_h, tr("... et {n} autres étapes", n=len(ordered) - len(shown)), new_x="LEFT", new_y="TOP")

    if scope != "summary":
        shown_entries = [e for e in ordered if scope != "day" or e.get("date") == opts.get("day")]
        for date, info in day_info.items():
            first = next((e for e in ordered if e.get("date") == date), None)
            info["_first_entry"] = first["id"] if first else None
        for e in shown_entries:
            imgs = []
            if opts["photos"]:
                imgs = [i for i in (prepare_image(b, 1000) for b in photos.get(e["id"], [])) if i][:4]
            acts = sorted((a for a in activities if a.get("entry_id") == e["id"]), key=lambda a: (a.get("time") or "", a["id"]))
            _entry_page(pdf, e, ordered.index(e) + 1, len(ordered), imgs, acts, day_info.get(e.get("date"), {}), opts, ACCENT, base_size)

    if scope == "full" and bookings:
        _bookings_pages(pdf, bookings, booking_images or {}, ACCENT)

    if scope in ("full", "summary") and (ordered or expenses):
        _summary_page(pdf, ordered, activities or [], expenses or [], photos, day_info, day_dates, trip, ACCENT)

    return bytes(pdf.output())
