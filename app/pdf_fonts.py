"""Catalogue des polices et options de l'export PDF.

Les familles Google Fonts (SIL OFL) et la police d'icônes sont téléchargées une fois
(`python pdf_fonts.py`, lancé par install-journal.sh) dans FONTS_DIR.
"""
import io
import os
import sys
import zipfile
import tempfile

FONTS_DIR = os.getenv("FONTS_DIR", "fonts")

_GF = "https://raw.githubusercontent.com/google/fonts/main/ofl"

# Familles (Google Fonts, SIL OFL). Les polices variables servent de graisse normale ;
# en PDF, le gras reprend la graisse normale. style : "" = normal, "I" = italique.
FAMILIES = {
    "jakarta": {"label": "Plus Jakarta Sans", "url": f"{_GF}/plusjakartasans",
                "remote": {"": "PlusJakartaSans[wght].ttf", "I": "PlusJakartaSans-Italic[wght].ttf"},
                "files": {"": "PlusJakartaSans.ttf", "I": "PlusJakartaSans-Italic.ttf"},
                "stack": "'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, sans-serif"},
    "playfair": {"label": "Playfair Display", "url": f"{_GF}/playfairdisplay",
                 "remote": {"": "PlayfairDisplay[wght].ttf", "I": "PlayfairDisplay-Italic[wght].ttf"},
                 "files": {"": "PlayfairDisplay.ttf", "I": "PlayfairDisplay-Italic.ttf"},
                 "stack": "'Playfair Display', Georgia, serif"},
    "lora": {"label": "Lora", "url": f"{_GF}/lora",
             "remote": {"": "Lora[wght].ttf", "I": "Lora-Italic[wght].ttf"},
             "files": {"": "Lora.ttf", "I": "Lora-Italic.ttf"},
             "stack": "'Lora', Georgia, serif"},
    "caveat": {"label": "Caveat", "url": f"{_GF}/caveat",
               "remote": {"": "Caveat[wght].ttf"}, "files": {"": "Caveat.ttf"},
               "stack": "'Caveat', cursive"},
    "dancing": {"label": "Dancing Script", "url": f"{_GF}/dancingscript",
                "remote": {"": "DancingScript[wght].ttf"}, "files": {"": "DancingScript.ttf"},
                "stack": "'Dancing Script', cursive"},
    "patrick": {"label": "Patrick Hand", "url": f"{_GF}/patrickhand",
                "remote": {"": "PatrickHand-Regular.ttf"}, "files": {"": "PatrickHand.ttf"},
                "stack": "'Patrick Hand', cursive"},
}

# Combinaisons proposées (application et PDF) : corps / titres / notes manuscrites
FONTS = {
    "jakarta-playfair": {"label": "Moderne", "desc": "Plus Jakarta Sans & Playfair Display",
                         "body": "jakarta", "heading": "playfair", "note": "caveat",
                         "size": "15px", "line": "1.65", "preview": "Un matin clair sur les sentiers du littoral..."},
    "patrick-carnet": {"label": "Patrick Hand", "desc": "Patrick Hand & Lora",
                       "body": "patrick", "heading": "lora", "note": "caveat",
                       "size": "19px", "line": "1.52", "preview": "Notes de route, étapes et découvertes du jour..."},
    "lora-script": {"label": "Éditorial Poétique", "desc": "Lora & Dancing Script",
                    "body": "lora", "heading": "playfair", "note": "dancing",
                    "size": "15.5px", "line": "1.72", "preview": "La lumière dorée du soir sur les ruelles..."},
    "caveat-editorial": {"label": "Manuscrit d'Explorateur", "desc": "Caveat & Lora",
                         "body": "caveat", "heading": "lora", "note": "caveat",
                         "size": "21px", "line": "1.42", "preview": "Journal de bord — notes prises sur le vif !"},
    "dancing-classic": {"label": "Calligraphie Souvenir", "desc": "Dancing Script & Playfair Display",
                        "body": "dancing", "heading": "playfair", "note": "dancing",
                        "size": "21px", "line": "1.45", "preview": "Souvenirs doux et instants partagés..."},
    "playfair-clean": {"label": "Revue de Voyage", "desc": "Plus Jakarta Sans & Playfair Display",
                       "body": "jakarta", "heading": "playfair", "note": "lora",
                       "size": "14.5px", "line": "1.65", "preview": "Récits, étapes et découvertes du jour."},
}

# Police d'icônes monochrome (smileys et météo des étapes)
EMOJI_FONT = {"url": f"{_GF}/notoemoji/NotoEmoji%5Bwght%5D.ttf", "file": "NotoEmoji.ttf"}

CSS_STYLE_NAMES = {"": "regular", "B": "bold", "I": "italic"}

ACCENTS = {
    "terracotta": {"label": "Terracotta", "rgb": (200, 109, 81)},
    "sage": {"label": "Sauge", "rgb": (107, 142, 120)},
    "azure": {"label": "Azur", "rgb": (74, 124, 155)},
    "ochre": {"label": "Ocre", "rgb": (217, 155, 82)},
    "ink": {"label": "Encre", "rgb": (44, 38, 35)},
}

# taille de base du texte des étapes (pt)
SIZES = {"small": {"label": "Petite", "pt": 10.5},
         "normal": {"label": "Normale", "pt": 12},
         "large": {"label": "Grande", "pt": 13.5}}

DEFAULTS = {"font": "jakarta-playfair", "size": "normal", "accent": "terracotta",
            "map": True, "tags": True, "photos": True, "numbers": True}


def family_path(family_id: str, style: str = ""):
    spec = FAMILIES.get(family_id)
    if not spec:
        return None
    name = spec["files"].get(style) or spec["files"][""]
    path = os.path.join(FONTS_DIR, family_id, name)
    return path if os.path.isfile(path) else None


def is_installed(font_id: str) -> bool:
    spec = FONTS.get(font_id)
    return bool(spec) and family_path(spec["body"]) is not None and family_path(spec["heading"]) is not None


def emoji_font_path():
    path = os.path.join(FONTS_DIR, EMOJI_FONT["file"])
    return path if os.path.isfile(path) else None


def _targets():
    for family_id, spec in FAMILIES.items():
        for style, remote in spec["remote"].items():
            yield (f"{spec['url']}/{remote.replace('[', '%5B').replace(']', '%5D')}",
                   os.path.join(FONTS_DIR, family_id, spec["files"][style]), None)
        yield f"{spec['url']}/OFL.txt", os.path.join(FONTS_DIR, family_id, "OFL.txt"), None
    yield EMOJI_FONT["url"], os.path.join(FONTS_DIR, EMOJI_FONT["file"]), None
    yield f"{_GF}/notoemoji/OFL.txt", os.path.join(FONTS_DIR, "OFL-NotoEmoji.txt"), None


def download_missing() -> int:
    """Télécharge les polices absentes. Renvoie le nombre d'échecs (non bloquant)."""
    import httpx
    failures = 0
    for url, dest, member in _targets():
        if os.path.isfile(dest):
            continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        try:
            r = httpx.get(url, timeout=60.0, follow_redirects=True,
                          headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.dafont.com/"})
            r.raise_for_status()
            content = r.content
            if member:
                with zipfile.ZipFile(io.BytesIO(content)) as z:
                    content = z.read(member)
            if len(content) < 1000:
                raise ValueError("fichier trop petit")
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dest))
            with os.fdopen(fd, "wb") as f:
                f.write(content)
            os.replace(tmp, dest)
            os.chmod(dest, 0o644)
            print(f"  téléchargée : {os.path.relpath(dest, FONTS_DIR)}")
        except Exception as e:
            failures += 1
            print(f"  ÉCHEC : {url} ({e})", file=sys.stderr)
    return failures


if __name__ == "__main__":
    print(f"Polices du PDF -> {os.path.abspath(FONTS_DIR)}")
    sys.exit(1 if download_missing() else 0)
