# -*- coding: utf-8 -*-
"""Lecture d'un fichier de points (CSV, TXT, Excel, ODS) sans le charger dans QGIS,
et décodage des coordonnées : DMS (06°39'46,50"), degrés-minutes, degrés décimaux
ou coordonnées projetées, virgule ou point décimal, hémisphère N/S/E/W/O."""
import csv
import io
import os
import re
import unicodedata

CSV_EXTENSIONS = (".csv", ".txt", ".tsv")
SHEET_EXTENSIONS = (".xlsx", ".xls", ".ods")
FILE_FILTER = "Fichiers de points (*.csv *.txt *.tsv *.xlsx *.xls *.ods);;Tous les fichiers (*)"

_NUM = re.compile(r"\d+(?:[.,]\d+)?")


def _plain(text):
    """Minuscules sans accents, pour reconnaître les noms de colonnes."""
    text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode("ascii")
    return text.lower().strip()


# ---------------------------------------------------------------------------
# Lecture
# ---------------------------------------------------------------------------
def _decode(raw):
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError as e:
            last_error = e  # encodage suivant
    del last_error
    return raw.decode("latin-1")


def _read_csv(path):
    with open(path, "rb") as fh:
        text = _decode(fh.read())
    sample = text[:20000]
    try:
        delim = csv.Sniffer().sniff(sample, delimiters=";\t,|").delimiter
    except csv.Error:
        counts = {d: sample.count(d) for d in ";\t|,"}
        delim = max(counts, key=counts.get) if any(counts.values()) else ";"
    rows = [r for r in csv.reader(io.StringIO(text), delimiter=delim)
            if any(c.strip() for c in r)]
    return rows


def _cell(v):
    if v is None:
        return ""
    if hasattr(v, "isNull") and v.isNull():
        return ""
    if isinstance(v, float):
        return repr(v) if v != int(v) or abs(v) >= 1e15 else str(int(v))
    return str(v)


def _read_sheet(path):
    """Première feuille d'un classeur, lue par GDAL/OGR (aucune dépendance)."""
    from osgeo import gdal
    from qgis.core import QgsVectorLayer
    for opt in ("OGR_XLSX_HEADERS", "OGR_XLS_HEADERS", "OGR_ODS_HEADERS"):
        gdal.SetConfigOption(opt, "DISABLE")
    try:
        lyr = QgsVectorLayer(path, "lecture", "ogr")
        if not lyr.isValid():
            raise ValueError("Fichier illisible : " + os.path.basename(path))
        rows = [[_cell(v) for v in f.attributes()] for f in lyr.getFeatures()]
    finally:
        for opt in ("OGR_XLSX_HEADERS", "OGR_XLS_HEADERS", "OGR_ODS_HEADERS"):
            gdal.SetConfigOption(opt, None)
    return [r for r in rows if any(c.strip() for c in r)]


def read_table(path):
    """Renvoie (en-têtes, lignes) ; chaque ligne est une liste de textes."""
    ext = os.path.splitext(path)[1].lower()
    rows = _read_sheet(path) if ext in SHEET_EXTENSIONS else _read_csv(path)
    if not rows:
        raise ValueError("Le fichier est vide.")
    width = max(len(r) for r in rows)
    header = [c.strip() for c in rows[0]] + [""] * (width - len(rows[0]))
    names, seen = [], set()
    for i, h in enumerate(header, start=1):
        name = h or f"colonne_{i}"
        base, k = name, 1
        while name.lower() in seen:
            k += 1
            name = f"{base}_{k}"
        seen.add(name.lower())
        names.append(name)
    data = [[c.strip() for c in r] + [""] * (width - len(r)) for r in rows[1:]]
    return names, data


# ---------------------------------------------------------------------------
# Colonnes
# ---------------------------------------------------------------------------
_X_KEYS = ("longitude", "long", "lon", "lng", "easting", "est", "ouest", "west", "x")
_Y_KEYS = ("latitude", "lat", "northing", "nord", "north", "sud", "south", "y")
_NAME_KEYS = ("pts", "pt", "point", "points", "borne", "bornes", "nom", "name", "num",
              "numero", "id", "matricule", "code")


def _words(name):
    return re.findall(r"[a-z0-9]+", _plain(name))


def guess_columns(names):
    """Devine (colonne X / longitude, colonne Y / latitude, colonne du nom) ;
    chaque valeur est un indice ou None."""
    def find(keys, exclude=()):
        for key in keys:
            for i, n in enumerate(names):
                if i in exclude:
                    continue
                w = _words(n)
                if key in w or (len(key) > 3 and any(x.startswith(key) for x in w)):
                    return i
        return None
    y = find(_Y_KEYS)
    x = find(_X_KEYS, exclude=(y,))
    if y is None:
        y = find(_Y_KEYS, exclude=(x,))
    parcel = guess_parcel_column(names, exclude=(x, y))
    name = find(_NAME_KEYS, exclude=(x, y, parcel))
    return x, y, name


_PARCEL_KEYS = ("parcelle", "parcelles", "parcel", "lot", "lots", "polygone", "terrain", "titre",
                "tf", "dossier")


def guess_parcel_column(names, exclude=()):
    """Indice de la colonne qui dit à quelle parcelle appartient chaque point, ou None."""
    for key in _PARCEL_KEYS:
        for i, n in enumerate(names):
            if i in exclude:
                continue
            w = _words(n)
            if key in w or (len(key) > 4 and any(x.startswith(key) for x in w)):
                return i
    return None


def header_sign(name):
    """-1 si l'en-tête indique l'ouest ou le sud (« longitude ouest »), sinon +1."""
    w = _words(name)
    return -1 if any(k in w for k in ("ouest", "west", "w", "o", "sud", "south", "s")) else 1


# ---------------------------------------------------------------------------
# Coordonnées
# ---------------------------------------------------------------------------
def parse_coord(text):
    """Décode une coordonnée. Renvoie (valeur, est_sexagesimal, signe_explicite)
    ou None si illisible. Accepte : 06°39'46,50" · 6 39 46.5 · 6°39.775' ·
    -5.2083 · 5,2083 · 05°12'30,10"W · O 5°12'30" · 345678,12 (projeté)."""
    if text is None:
        return None
    t = str(text).strip().replace("−", "-")
    if not t:
        return None
    up = _plain(t).upper()
    letters = re.sub(r"[^A-Z]", "", up)
    sign, explicit = 1, False
    if t.lstrip().startswith("-"):
        sign, explicit = -1, True
    elif t.lstrip().startswith("+"):
        explicit = True
    if letters in ("S", "W", "O"):
        sign, explicit = -1, True
    elif letters in ("N", "E"):
        explicit = True
    elif letters:
        return None
    # Une seule valeur avec séparateur de milliers « 345 678,12 » : pas de DMS sans symbole.
    nums = _NUM.findall(t)
    if not nums:
        return None
    has_symbols = bool(re.search("[°º'’′\"”″:]", t))
    if len(nums) > 1 and not has_symbols and " " in t:
        # « 6 39 46.5 » (DMS séparé par des espaces) si les parties sont cohérentes
        vals = [float(n.replace(",", ".")) for n in nums]
        if len(vals) > 3 or any(v >= 60 for v in vals[1:]):
            return None
    vals = [float(n.replace(",", ".")) for n in nums]
    if len(vals) == 1:
        return sign * vals[0], False, explicit
    if len(vals) > 3 or any(v >= 60 for v in vals[1:]):
        return None
    deg = vals[0] + vals[1] / 60.0 + (vals[2] / 3600.0 if len(vals) == 3 else 0.0)
    return sign * deg, True, explicit


def decode_points(names, rows, ix, iy):
    """Décode les colonnes X et Y. Renvoie (liste de (x, y) ou None par ligne,
    nature) où nature vaut « geographique » ou « projete ». En géographique, une
    valeur sans signe ni lettre prend le sens de l'en-tête (« longitude ouest » → -)."""
    raw, sexa, big = [], False, False
    for r in rows:
        px, py = parse_coord(r[ix]), parse_coord(r[iy])
        if px is None or py is None:
            raw.append(None)
            continue
        sexa = sexa or px[1] or py[1]
        big = big or abs(px[0]) > 360 or abs(py[0]) > 360
        raw.append((px, py))
    nature = "geographique" if sexa or not big else "projete"
    sx = header_sign(names[ix]) if nature == "geographique" else 1
    sy = header_sign(names[iy]) if nature == "geographique" else 1
    pts = []
    for item in raw:
        if item is None:
            pts.append(None)
            continue
        px, py = item
        pts.append((px[0] if px[2] else px[0] * sx, py[0] if py[2] else py[0] * sy))
    return pts, nature
