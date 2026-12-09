"""Catalogue astronomique local (cahier des charges §6.2).

Le fichier `data/catalog.json` est généré par `tools/build_catalog.py` depuis
OpenNGC. Les planètes et la Lune n'ont pas de coordonnées fixes : elles
portent un champ `body` et leur position est calculée à la date demandée.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from astropy.coordinates import SkyCoord
from astropy.time import Time

from . import astronomy
from .astronomy import Observer

DEFAULT_PATH = Path(__file__).resolve().parent / "data" / "catalog.json"

CATEGORY_LABELS = {
    "messier": "Messier",
    "ngc": "NGC / IC lumineux",
    "star": "Étoiles de référence",
    "planet": "Planètes",
    "moon": "Lune",
}


_MESSIER_ZEROS = re.compile(r"m0+(\d)")


def _fold(text: str) -> str:
    """Minuscules sans accents et identifiants Messier normalisés.

    Le catalogue stocke `M042` ; l'utilisateur écrit `M42`, et les deux
    doivent se retrouver.
    """
    decomposed = unicodedata.normalize("NFKD", text)
    folded = "".join(c for c in decomposed if not unicodedata.combining(c)).lower()
    return _MESSIER_ZEROS.sub(r"m\1", folded)


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    id: str
    name: str
    type: str
    type_label: str
    category: str
    magnitude: float | None
    ra: float | None
    dec: float | None
    body: str | None
    aliases: tuple[str, ...]
    width_arcmin: float | None = None
    height_arcmin: float | None = None

    @classmethod
    def from_dict(cls, data: dict) -> "CatalogEntry":
        return cls(
            id=data["id"],
            name=data["name"],
            type=data.get("type", "other"),
            type_label=data.get("type_label", "Objet"),
            category=data.get("category", "other"),
            magnitude=data.get("magnitude"),
            ra=data.get("ra"),
            dec=data.get("dec"),
            body=data.get("body"),
            aliases=tuple(data.get("aliases") or ()),
            width_arcmin=data.get("width_arcmin"),
            height_arcmin=data.get("height_arcmin"),
        )

    @property
    def is_dynamic(self) -> bool:
        return bool(self.body)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "type": self.type,
            "type_label": self.type_label,
            "category": self.category,
            "magnitude": self.magnitude,
            "ra": self.ra,
            "dec": self.dec,
            "width_arcmin": self.width_arcmin,
            "height_arcmin": self.height_arcmin,
        }


class Catalog:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else DEFAULT_PATH
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.entries: dict[str, CatalogEntry] = {
            item["id"]: CatalogEntry.from_dict(item) for item in raw["objects"]
        }
        self._order = list(self.entries)
        counts: dict[str, int] = {}
        for entry in self.entries.values():
            counts[entry.category] = counts.get(entry.category, 0) + 1
        self.categories = [
            {"id": key, "label": label, "count": counts.get(key, 0)}
            for key, label in CATEGORY_LABELS.items()
            if counts.get(key, 0)
        ]
        self._search_index = {
            oid: _fold(" ".join((e.id, e.name, *e.aliases)))
            for oid, e in self.entries.items()
        }

    def __len__(self) -> int:
        return len(self.entries)

    def get(self, object_id: str) -> CatalogEntry | None:
        if object_id in self.entries:
            return self.entries[object_id]
        folded = _fold(object_id).strip()
        for oid, entry in self.entries.items():
            if _fold(oid) == folded or any(_fold(a) == folded for a in entry.aliases):
                return entry
        return None

    def search(
        self, query: str = "", category: str | None = None, limit: int = 50
    ) -> list[CatalogEntry]:
        limit = max(1, min(int(limit), 200))
        query = (query or "").strip()
        needle = _fold(query)
        if category and category not in CATEGORY_LABELS:
            category = None

        results: list[tuple[tuple[int, float, str], CatalogEntry]] = []
        for oid in self._order:
            entry = self.entries[oid]
            if category and entry.category != category:
                continue
            if needle:
                haystack = self._search_index[oid]
                if needle not in haystack:
                    continue
                folded_id = _fold(entry.id)
                if folded_id == needle:
                    rank = (0, 0.0)
                elif folded_id.startswith(needle):
                    rank = (1, len(entry.id))
                elif _fold(entry.name).startswith(needle):
                    rank = (2, 0.0)
                else:
                    rank = (3, 0.0)
            else:
                bright = entry.magnitude if entry.magnitude is not None else 99.0
                rank = (4, bright)
            results.append(((rank[0], rank[1], entry.id), entry))
        results.sort(key=lambda item: item[0])
        return [entry for _, entry in results[:limit]]

    # ------------------------------------------------------------------
    def coord(self, entry: CatalogEntry, t: Time, observer: Observer) -> SkyCoord:
        """Coordonnée ICRS de l'objet : fixe, ou calculée pour les corps."""
        if entry.body:
            return astronomy.body_coord(entry.body, t, observer)
        if entry.ra is None or entry.dec is None:
            raise ValueError(f"coordonnées absentes pour {entry.id}")
        return astronomy.equatorial(entry.ra, entry.dec)
