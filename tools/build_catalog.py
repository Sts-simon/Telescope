#!/usr/bin/env python3
"""Génère le catalogue local du CM4 depuis OpenNGC.

Source : https://github.com/mattiaverga/OpenNGC (CC-BY-SA-4.0), fichier
`NGC.csv`. Le fichier est téléchargé s'il est absent, puis filtré :

  - tous les objets Messier (colonne M) ;
  - NGC/IC de magnitude V <= 9,0 ;
  - déclinaison > -35° (hémisphère nord et zodiaque, cahier des charges §6.2).

Les planètes et la Lune ne sont pas dans le fichier : le CM4 les calcule à
la date d'observation (`body` renseigné, position dynamique).

Usage :
    python3 tools/build_catalog.py [--source NGC.csv] [--out chemin.json]
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import urllib.request
from pathlib import Path

SOURCE_URL = (
    "https://raw.githubusercontent.com/mattiaverga/OpenNGC/master/"
    "database_files/NGC.csv"
)

# Types OpenNGC -> (type interne, libellé français)
TYPE_MAP = {
    "G": ("galaxy", "Galaxie"),
    "GPair": ("galaxy", "Groupe de galaxies"),
    "GTrpl": ("galaxy", "Groupe de galaxies"),
    "GGroup": ("galaxy", "Groupe de galaxies"),
    "PN": ("planetary", "Nébuleuse planétaire"),
    "HII": ("nebula", "Région HII"),
    "EmN": ("nebula", "Nébuleuse en émission"),
    "RfN": ("nebula", "Nébuleuse par réflexion"),
    "Neb": ("nebula", "Nébuleuse"),
    "DrkN": ("nebula", "Nébuleuse obscure"),
    "SNR": ("nebula", "Rémanent de supernova"),
    "Cl+N": ("cluster", "Amas avec nébulosité"),
    "OCl": ("cluster", "Amas ouvert"),
    "GCl": ("cluster", "Amas globulaire"),
    "**": ("star", "Étoile double"),
    "*": ("star", "Étoile"),
    "*Ass": ("cluster", "Association stellaire"),
    "MOC": ("cluster", "Amas"),
    "Dup": (None, None),
    "NonEx": (None, None),
    "Other": ("other", "Objet"),
}

# Étoiles brillantes pour l'alignement (ascension droite, déclinaison J2000,
# magnitude). Sélection : étoiles bien réparties dans l'hémisphère nord.
ALIGN_STARS = [
    ("Polaris", "Polaris", 2.53029, 89.26411, 1.98),
    ("Vega", "Véga", 18.61565, 38.78369, 0.03),
    ("Arcturus", "Arcturus", 14.26103, 19.18241, -0.05),
    ("Capella", "Capella", 5.27816, 45.99799, 0.08),
    ("Rigel", "Rigel", 5.24230, -8.20164, 0.13),
    ("Betelgeuse", "Bételgeuse", 5.91953, 7.40706, 0.50),
    ("Sirius", "Sirius", 6.75248, -16.71611, -1.46),
    ("Procyon", "Procyon", 7.65503, 5.22500, 0.34),
    ("Aldebaran", "Aldébaran", 4.59868, 16.50930, 0.85),
    ("Altair", "Altaïr", 19.84639, 8.86832, 0.77),
    ("Deneb", "Deneb", 20.69053, 45.28034, 1.25),
    ("Dubhe", "Dubhe", 11.06213, 61.75084, 1.79),
    ("Alkaid", "Alkaïd", 13.79234, 49.31330, 1.86),
    ("Mizar", "Mizar", 13.39875, 54.92536, 2.23),
    ("Alioth", "Alioth", 12.90049, 55.95982, 1.77),
    ("Merak", "Merak", 11.03069, 56.38243, 2.37),
    ("Phecda", "Phecda", 11.89718, 53.69476, 2.44),
    ("Megrez", "Megrez", 12.25710, 57.03261, 3.31),
    ("Kochab", "Kochab", 14.84509, 74.15550, 2.08),
    ("Schedar", "Schedar", 0.67511, 56.53733, 2.24),
    ("Mirfak", "Mirfak", 3.40538, 49.86118, 1.79),
    ("Alpheratz", "Alphératz", 0.13979, 29.09043, 2.06),
    ("Markab", "Markab", 23.07935, 15.20526, 2.49),
    ("Scheat", "Scheat", 23.06290, 28.08279, 2.42),
    ("Enif", "Enif", 21.73643, 9.87501, 2.39),
    ("Rasalhague", "Rasalhague", 17.58224, 12.56004, 2.08),
    ("Sadr", "Sadr", 20.37047, 40.25668, 2.23),
    ("Albireo", "Albireo", 19.51203, 27.95968, 3.08),
    ("Algol", "Algol", 3.13615, 40.95565, 2.12),
    ("Alphard", "Alphard", 9.45979, -8.65860, 2.00),
    ("Regulus", "Régulus", 10.13953, 11.96721, 1.35),
    ("Spica", "Spica", 13.41988, -11.16132, 0.98),
    ("Antares", "Antarès", 16.49013, -26.43200, 1.06),
    ("Fomalhaut", "Fomalhaut", 22.96084, -29.62224, 1.16),
    ("Alnair", "Alnair", 22.13722, -46.96097, 1.74),
    ("Hamal", "Hamal", 2.11956, 23.46242, 2.00),
    ("Diphda", "Diphda", 0.72649, -17.98661, 2.04),
]

# Planètes et Lune : position calculée à la date d'observation par le CM4.
BODIES = [
    ("MOON", "Lune", "moon", 0.0),
    ("MERCURY", "Mercure", "planet", -0.5),
    ("VENUS", "Vénus", "planet", -4.0),
    ("MARS", "Mars", "planet", 1.0),
    ("JUPITER", "Jupiter", "planet", -2.0),
    ("SATURN", "Saturne", "planet", 0.8),
    ("URANUS", "Uranus", "planet", 5.7),
    ("NEPTUNE", "Neptune", "planet", 7.9),
]


def parse_ra(value: str) -> float:
    h, m, s = (float(x) for x in value.split(":"))
    return (h + m / 60.0 + s / 3600.0) * 15.0


def parse_dec(value: str) -> float:
    sign = -1.0 if value.strip().startswith("-") else 1.0
    d, m, s = (float(x) for x in value.strip().lstrip("+-").split(":"))
    return sign * (d + m / 60.0 + s / 3600.0)


# Taille par défaut (arcmin) quand OpenNGC ne donne pas MajAx/MinAx.
DEFAULT_SIZE = {
    "star": (0.0, 0.0),
    "galaxy": (2.0, 1.4),
    "cluster": (5.0, 5.0),
    "nebula": (6.0, 4.0),
    "planetary": (1.5, 1.5),
    "other": (1.5, 1.5),
    "planet": (0.5, 0.5),
    "moon": (31.0, 31.0),
}

# Taille approchée des corps du système solaire (arcmin).
BODY_SIZE = {
    "MOON": (31.0, 31.0),
    "MERCURY": (0.2, 0.2),
    "VENUS": (0.4, 0.4),
    "MARS": (0.3, 0.3),
    "JUPITER": (0.67, 0.63),
    "SATURN": (0.3, 0.17),
    "URANUS": (0.06, 0.06),
    "NEPTUNE": (0.04, 0.04),
}

# Objets célèbres dont la taille manque dans OpenNGC (arcmin).
EXTRA_SIZE = {
    "M045": (110.0, 110.0),
}


def parse_axis(value: str) -> float | None:
    value = (value or "").strip().replace(",", ".")
    try:
        number = float(value)
    except ValueError:
        return None
    return number if number > 0 else None


def size_of(oid: str, otype: str, row: dict | None = None) -> tuple[float, float]:
    if oid in EXTRA_SIZE:
        return EXTRA_SIZE[oid]
    if oid in BODY_SIZE:
        return BODY_SIZE[oid]
    if row is not None:
        width = parse_axis(row.get("MajAx", ""))
        height = parse_axis(row.get("MinAx", ""))
        if width or height:
            return (width or height or 0.0, height or width or 0.0)
    return DEFAULT_SIZE.get(otype, (1.5, 1.5))


def parse_mag(value: str) -> float | None:
    value = value.strip()
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def messier_number(value: str) -> int | None:
    value = value.strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def download(dest: Path) -> None:
    print(f"téléchargement de OpenNGC vers {dest}…", file=sys.stderr)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(SOURCE_URL, timeout=60) as resp:
        dest.write_bytes(resp.read())


def build(source: Path) -> dict:
    objects: dict[str, dict] = {}

    with source.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh, delimiter=";"):
            otype, type_label = TYPE_MAP.get(row["Type"].strip(), ("other", "Objet"))
            if otype is None:
                continue
            mnum = messier_number(row.get("M", ""))
            mag = parse_mag(row.get("V-Mag", "")) or parse_mag(row.get("B-Mag", ""))
            if mnum is None and (mag is None or mag > 9.0):
                continue
            try:
                ra = parse_ra(row["RA"])
                dec = parse_dec(row["Dec"])
            except (KeyError, ValueError):
                continue
            if dec < -35.0:
                continue

            name = row["Name"].strip()
            common = (row.get("Common names") or "").split(",")[0].strip()
            aliases = [name]
            for extra in (row.get("Identifiers") or "").split(","):
                extra = extra.strip()
                if extra and extra != name:
                    aliases.append(extra)

            if mnum is not None:
                oid = f"M{mnum:03d}"
                label = common or name
                obj_name = f"M{mnum} — {label}" if label else f"M{mnum}"
                category = "messier"
            else:
                oid = name
                label = common or name
                obj_name = f"{label} ({name})" if common and common != name else name
                category = "ngc"

            width, height = size_of(oid, otype, row)
            objects[oid] = {
                "id": oid,
                "name": obj_name,
                "aliases": aliases[:6],
                "type": otype,
                "type_label": type_label,
                "category": category,
                "magnitude": mag,
                "ra": round(ra, 5),
                "dec": round(dec, 5),
                "width_arcmin": round(width, 2),
                "height_arcmin": round(height, 2),
            }

    for sid, label, ra, dec, mag in ALIGN_STARS:
        objects[sid] = {
            "id": sid,
            "name": f"{label} ({sid})" if label != sid else sid,
            "aliases": [sid, "étoile d'alignement"],
            "type": "star",
            "type_label": "Étoile",
            "category": "star",
            "magnitude": mag,
            "ra": round(ra, 5),
            "dec": round(dec, 5),
            "width_arcmin": 0.0,
            "height_arcmin": 0.0,
        }

    for bid, label, kind, mag in BODIES:
        objects[bid] = {
            "id": bid,
            "name": label,
            "aliases": [label, bid.lower()],
            "type": "moon" if kind == "moon" else "planet",
            "type_label": "Lune" if kind == "moon" else "Planète",
            "category": "moon" if kind == "moon" else "planet",
            "magnitude": mag,
            "ra": None,
            "dec": None,
            "body": bid.lower(),
            "width_arcmin": BODY_SIZE.get(bid, (0.5, 0.5))[0],
            "height_arcmin": BODY_SIZE.get(bid, (0.5, 0.5))[1],
        }

    # Quelques objets Messier célèbres absents du fichier principal.
    extra = [
        ("M045", "M45 — Les Pléiades", ["Pleiades", "Pléiades"], "cluster",
         "Amas ouvert", "messier", 1.6, 56.75, 24.1167),
        ("M040", "M40 — Winnecke 4", ["Winnecke 4"], "star", "Étoile double",
         "messier", 8.4, 185.5383, 58.0833),
    ]
    for oid, name, aliases, otype, tlabel, cat, mag, ra, dec in extra:
        width, height = size_of(oid, otype)
        objects.setdefault(oid, {
            "id": oid, "name": name, "aliases": aliases, "type": otype,
            "type_label": tlabel, "category": cat, "magnitude": mag,
            "ra": ra, "dec": dec,
            "width_arcmin": width, "height_arcmin": height,
        })

    ordered = dict(sorted(objects.items()))
    categories = {
        "messier": "Messier",
        "ngc": "NGC / IC lumineux",
        "star": "Étoiles de référence",
        "planet": "Planètes",
        "moon": "Lune",
    }
    counts = {key: 0 for key in categories}
    for obj in ordered.values():
        counts[obj["category"]] = counts.get(obj["category"], 0) + 1

    return {
        "version": 2,
        "source": "OpenNGC (CC-BY-SA-4.0) + étoiles d'alignement + corps du système solaire",
        "epoch": "J2000.0",
        "categories": [
            {"id": key, "label": label, "count": counts.get(key, 0)}
            for key, label in categories.items()
        ],
        "objects": list(ordered.values()),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source", type=Path, default=Path("data/vendor/NGC.csv"))
    ap.add_argument("--out", type=Path,
                    default=Path("cm4/telescope/data/catalog.json"))
    args = ap.parse_args()

    if not args.source.exists():
        download(args.source)

    catalog = build(args.source)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(catalog, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    total = len(catalog["objects"])
    print(f"{total} objets écrits dans {args.out}")
    for cat in catalog["categories"]:
        print(f"  {cat['id']:<8} {cat['count']:>4}  {cat['label']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
