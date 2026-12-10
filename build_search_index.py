"""Fabrique les index de recherche d'adresses hors ligne de TribuCap (France).

Trois bases SQLite indépendantes, téléchargeables séparément :

- communes.sqlite : communes, rues et lieux-dits (Base Adresse Nationale,
  format Addok) ; index plein texte FTS4 sans contenu (texte normalisé :
  minuscules ASCII, sans mots vides, abréviations ajoutées) ;
- lieux.sqlite : lieux nommés d'OpenStreetMap (commerces, services,
  équipements), même schéma ; commune la plus proche ;
- numeros.sqlite : numéros de chaque rue de communes.sqlite (même version
  obligatoire : identifiants de rue partagés).

Usage :
  python build_search_index.py communes <sortie> <tag> <fichiers addok .ndjson.gz…>
  python build_search_index.py numeros <sortie> <tag> <communes.sqlite> <fichiers addok…>
  python build_search_index.py lieux <sortie> <tag> <communes.sqlite> <lieux.geojsonseq>

La normalisation doit rester identique à celle de l'application
(lib/features/itinerary/domain/offline_search.dart, normalizeSearch).
"""
import gzip
import json
import math
import re
import sqlite3
import struct
import sys
import unicodedata
from pathlib import Path

# Mots ignorés à l'indexation et à la recherche (identiques dans l'application).
STOP = {"de", "du", "des", "la", "le", "les", "l", "d", "a", "au", "aux", "et", "en", "sur", "sous"}
# Abréviations ajoutées au texte indexé (le mot complet reste indexé).
ABBREV = {
    "avenue": "av", "boulevard": "bd", "saint": "st", "sainte": "ste", "place": "pl",
    "route": "rte", "chemin": "ch", "impasse": "imp", "allee": "all", "faubourg": "fg",
    "residence": "res", "square": "sq", "quai": "q", "general": "gal", "docteur": "dr",
}

KIND_COMMUNE, KIND_RUE, KIND_LIEU_DIT, KIND_LIEU = 0, 1, 2, 3


def normalize(text):
    """Minuscules ASCII, sans accents ni ponctuation, sans mots vides."""
    t = unicodedata.normalize("NFKD", text or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    t = t.replace("œ", "oe").replace("æ", "ae").replace("ß", "ss")
    words = re.findall(r"[a-z0-9]+", t)
    return [w for w in words if w not in STOP]


def index_text(*parts):
    words = []
    for part in parts:
        for w in normalize(part):
            words.append(w)
            if w in ABBREV:
                words.append(ABBREV[w])
    # Doublons retirés, ordre gardé.
    return " ".join(dict.fromkeys(words))


def first(v):
    return v[0] if isinstance(v, list) and v else v if isinstance(v, str) else ""


def create(path, tag, source):
    path = Path(path)
    if path.exists():
        path.unlink()
    db = sqlite3.connect(path)
    db.executescript("""
        PRAGMA page_size = 4096;
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE entries (
          id INTEGER PRIMARY KEY, kind INTEGER NOT NULL, name TEXT NOT NULL,
          city TEXT, postcode TEXT, category TEXT,
          lat REAL NOT NULL, lon REAL NOT NULL, importance REAL NOT NULL);
        CREATE VIRTUAL TABLE search USING fts4(content="", text);
    """)
    db.executemany("INSERT INTO meta VALUES (?, ?)", [("format", "1"), ("tag", tag), ("source", source)])
    return db


def finish(db):
    db.execute("INSERT INTO search(search) VALUES ('optimize')")
    db.commit()
    db.execute("VACUUM")
    db.close()


def addok_records(files):
    for f in files:
        with gzip.open(f, "rt", encoding="utf-8") as lines:
            for line in lines:
                if line.strip():
                    yield json.loads(line)


def build_communes(out, tag, files):
    db = create(out, tag, "Base Adresse Nationale (Licence Ouverte 2.0)")
    n = 0
    rows, texts = [], []
    for r in addok_records(files):
        kind = {"municipality": KIND_COMMUNE, "street": KIND_RUE, "locality": KIND_LIEU_DIT}.get(r.get("type"))
        if kind is None or r.get("lat") is None or r.get("lon") is None:
            continue
        n += 1
        name = r.get("name") or ""
        city = first(r.get("city")) or ""
        postcode = first(r.get("postcode")) or ""
        rows.append((n, kind, name, "" if kind == KIND_COMMUNE else city, postcode, None,
                     round(r["lat"], 6), round(r["lon"], 6), float(r.get("importance") or 0)))
        texts.append((n, index_text(name, city if kind != KIND_COMMUNE else "", postcode)))
        if len(rows) >= 50000:
            db.executemany("INSERT INTO entries VALUES (?,?,?,?,?,?,?,?,?)", rows)
            db.executemany("INSERT INTO search(docid, text) VALUES (?, ?)", texts)
            rows, texts = [], []
    db.executemany("INSERT INTO entries VALUES (?,?,?,?,?,?,?,?,?)", rows)
    db.executemany("INSERT INTO search(docid, text) VALUES (?, ?)", texts)
    db.execute("INSERT INTO meta VALUES ('count', ?)", (str(n),))
    finish(db)
    print(f"{out} : {n} entrées")


def build_numeros(out, tag, communes_db, files):
    src = sqlite3.connect(communes_db)
    if src.execute("SELECT value FROM meta WHERE key='tag'").fetchone()[0] != tag:
        sys.exit("numeros : communes.sqlite d'une autre version")
    src.close()
    path = Path(out)
    if path.exists():
        path.unlink()
    db = sqlite3.connect(path)
    db.executescript("""
        PRAGMA page_size = 4096;
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE numeros (street INTEGER PRIMARY KEY, data BLOB NOT NULL);
    """)
    db.executemany("INSERT INTO meta VALUES (?, ?)",
                   [("format", "1"), ("tag", tag), ("source", "Base Adresse Nationale (Licence Ouverte 2.0)")])
    # Même parcours que build_communes : le n° d'entrée de chaque rue s'en déduit.
    n = 0
    total = 0
    rows = []
    for r in addok_records(files):
        kind = {"municipality": KIND_COMMUNE, "street": KIND_RUE, "locality": KIND_LIEU_DIT}.get(r.get("type"))
        if kind is None or r.get("lat") is None or r.get("lon") is None:
            continue
        n += 1
        numbers = r.get("housenumbers") or {}
        if not numbers:
            continue
        lat0, lon0 = round(r["lat"], 6), round(r["lon"], 6)
        blob = bytearray()
        for label, h in numbers.items():
            if h.get("lat") is None or h.get("lon") is None:
                continue
            raw = label.encode("utf-8")[:255]
            blob += struct.pack("<B", len(raw)) + raw
            blob += struct.pack("<ii", round((h["lat"] - lat0) * 1e6), round((h["lon"] - lon0) * 1e6))
            total += 1
        rows.append((n, bytes(blob)))
        if len(rows) >= 20000:
            db.executemany("INSERT INTO numeros VALUES (?, ?)", rows)
            rows = []
    db.executemany("INSERT INTO numeros VALUES (?, ?)", rows)
    db.execute("INSERT INTO meta VALUES ('count', ?)", (str(total),))
    db.commit()
    db.execute("VACUUM")
    db.close()
    print(f"{out} : {total} numéros")


# Catégories des lieux : clé=valeur OpenStreetMap → libellé français.
CATEGORIES = {
    "amenity": {
        "restaurant": "Restaurant", "fast_food": "Restauration rapide", "cafe": "Café", "bar": "Bar",
        "pub": "Bar", "pharmacy": "Pharmacie", "hospital": "Hôpital", "clinic": "Clinique",
        "doctors": "Médecin", "dentist": "Dentiste", "school": "École", "college": "Collège ou lycée",
        "university": "Université", "kindergarten": "École maternelle", "library": "Bibliothèque",
        "townhall": "Mairie", "post_office": "Bureau de poste", "police": "Police", "fire_station": "Pompiers",
        "bank": "Banque", "fuel": "Station-service", "charging_station": "Borne de recharge",
        "parking": "Parking", "cinema": "Cinéma", "theatre": "Théâtre", "place_of_worship": "Lieu de culte",
        "marketplace": "Marché", "veterinary": "Vétérinaire", "car_wash": "Lavage auto",
        "car_rental": "Location de voitures", "community_centre": "Salle municipale", "arts_centre": "Centre culturel",
        "nightclub": "Discothèque", "ice_cream": "Glacier", "bus_station": "Gare routière",
    },
    "shop": None,  # tout commerce nommé : « Commerce » ou libellé connu ci-dessous
    "tourism": {
        "hotel": "Hôtel", "museum": "Musée", "camp_site": "Camping", "attraction": "Site touristique",
        "viewpoint": "Point de vue", "guest_house": "Chambre d’hôtes", "zoo": "Zoo", "theme_park": "Parc de loisirs",
        "information": None, "artwork": None,
    },
    "leisure": {
        "sports_centre": "Centre sportif", "fitness_centre": "Salle de sport", "swimming_pool": "Piscine",
        "stadium": "Stade", "park": "Parc", "golf_course": "Golf", "ice_rink": "Patinoire",
        "water_park": "Parc aquatique", "sports_hall": "Salle de sport",
    },
    "railway": {"station": "Gare", "halt": "Halte ferroviaire"},
    "aeroway": {"aerodrome": "Aéroport"},
    "office": None,
    "healthcare": None,
}
SHOPS = {
    "supermarket": "Supermarché", "convenience": "Supérette", "bakery": "Boulangerie", "butcher": "Boucherie",
    "hairdresser": "Coiffeur", "clothes": "Vêtements", "doityourself": "Bricolage", "hardware": "Quincaillerie",
    "car_repair": "Garage", "car": "Concession automobile", "florist": "Fleuriste", "optician": "Opticien",
    "books": "Librairie", "furniture": "Meubles", "garden_centre": "Jardinerie", "sports": "Sport",
    "electronics": "Électronique", "mall": "Centre commercial", "department_store": "Grand magasin",
    "pastry": "Pâtisserie", "beauty": "Institut de beauté", "tobacco": "Tabac", "pet": "Animalerie",
}


def category(props):
    for key, table in CATEGORIES.items():
        value = props.get(key)
        if not value:
            continue
        if key == "shop":
            return SHOPS.get(value, "Commerce")
        if table is None:
            return {"office": "Bureau", "healthcare": "Santé"}[key]
        if value in table:
            return table[value]
    return None


def centroid(geom):
    t, c = geom.get("type"), geom.get("coordinates")
    if t == "Point":
        return c[1], c[0]
    pts = []

    def walk(x):
        if isinstance(x[0], (int, float)):
            pts.append(x)
        else:
            for y in x:
                walk(y)
    walk(c)
    if not pts:
        return None
    return sum(p[1] for p in pts) / len(pts), sum(p[0] for p in pts) / len(pts)


class CommuneGrid:
    """Commune la plus proche (centre BAN), grille de 0,1°."""

    def __init__(self, communes_db):
        src = sqlite3.connect(communes_db)
        self.cells = {}
        for name, postcode, lat, lon in src.execute(
                "SELECT name, postcode, lat, lon FROM entries WHERE kind = 0"):
            self.cells.setdefault((int(lat * 10), int(lon * 10)), []).append((name, postcode, lat, lon))
        src.close()

    def nearest(self, lat, lon):
        best, bd = None, math.inf
        ci, cj = int(lat * 10), int(lon * 10)
        for r in range(0, 4):
            for i in range(ci - r, ci + r + 1):
                for j in range(cj - r, cj + r + 1):
                    if max(abs(i - ci), abs(j - cj)) != r:
                        continue
                    for c in self.cells.get((i, j), ()):
                        d = (c[2] - lat) ** 2 + ((c[3] - lon) * math.cos(math.radians(lat))) ** 2
                        if d < bd:
                            best, bd = c, d
            if best is not None and r >= 1:
                break
        return best


def build_lieux(out, tag, communes_db, geojsonseq):
    grid = CommuneGrid(communes_db)
    db = create(out, tag, "OpenStreetMap (ODbL)")
    n = 0
    rows, texts = [], []
    seen = set()
    with open(geojsonseq, encoding="utf-8") as lines:
        for line in lines:
            line = line.strip().lstrip("\x1e")
            if not line:
                continue
            f = json.loads(line)
            props = f.get("properties") or {}
            name = props.get("name")
            cat = category(props)
            if not name or not cat or not f.get("geometry"):
                continue
            c = centroid(f["geometry"])
            if c is None:
                continue
            lat, lon = c
            commune = grid.nearest(lat, lon)
            city = props.get("addr:city") or (commune[0] if commune else "")
            postcode = props.get("addr:postcode") or (commune[1] if commune else "")
            key = (name.lower(), round(lat, 3), round(lon, 3))
            if key in seen:  # même lieu en point et en contour
                continue
            seen.add(key)
            n += 1
            rows.append((n, KIND_LIEU, name, city, postcode, cat, round(lat, 6), round(lon, 6), 0.3))
            texts.append((n, index_text(name, city, cat)))
            if len(rows) >= 50000:
                db.executemany("INSERT INTO entries VALUES (?,?,?,?,?,?,?,?,?)", rows)
                db.executemany("INSERT INTO search(docid, text) VALUES (?, ?)", texts)
                rows, texts = [], []
    db.executemany("INSERT INTO entries VALUES (?,?,?,?,?,?,?,?,?)", rows)
    db.executemany("INSERT INTO search(docid, text) VALUES (?, ?)", texts)
    db.execute("INSERT INTO meta VALUES ('count', ?)", (str(n),))
    finish(db)
    print(f"{out} : {n} lieux")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    what, out, tag = sys.argv[1:4]
    if what == "communes":
        build_communes(out, tag, sys.argv[4:])
    elif what == "numeros":
        build_numeros(out, tag, sys.argv[4], sys.argv[5:])
    elif what == "lieux":
        build_lieux(out, tag, sys.argv[4], sys.argv[5])
    else:
        sys.exit(__doc__)
