# API HTTP locale — contrat

Servie par le CM4 (dev/direct) et relayée telle quelle par l'ESP32 n°1
(voir `docs/protocole-uart.md` §5). Toutes les routes sont sous `/api`,
réponses JSON UTF-8, `Cache-Control: no-store`.

En cas d'erreur : statut 4xx/5xx et corps

```json
{"ok": false, "error": {"code": "SUN_EXCLUSION", "message": "Pointage interdit : Soleil dans la zone d'exclusion."}}
```

Codes d'erreur : `BAD_REQUEST`, `NOT_FOUND`, `BUSY`, `NOT_HOMED`,
`NOT_ALIGNED`, `UNAVAILABLE_TARGET`, `SUN_EXCLUSION`, `LIMIT`,
`NO_SITE`, `NO_CAMERA`, `STORAGE`, `LINK`, `ESTOP`, `INTERNAL`.

## État complet — `GET /api/state`

```json
{
  "system": {
    "state": "IDLE",              // BOOT|IDLE|HOMING|GOTO|SETTLING|ALIGN|TRACKING|SESSION|ERROR|ESTOP
    "message": "Prêt",
    "errors": [{"code": "LINK", "message": "Liaison moteur perdue"}],
    "utc": "2026-12-08T21:04:05Z",
    "local": "2026-12-08T22:04:05+01:00",
    "site": {"lat": 45.0, "lon": 5.0, "height_m": 300.0, "source": "phone", "valid": true},
    "homed": true,
    "aligned": true,
    "alignment": {"stars": 2, "rms_arcsec": 11.3},
    "link": {"motor": "ok", "last_rx_ms": 120},
    "sun": {"alt": -34.2, "az": 12.5, "exclusion_deg": 10.0},
    "version": {"cm4": "1.0.0", "motor_fw": "1.0.0", "protocol": 1},
    "storage": {"path": "/mnt/ssd/telescope", "ok": true, "free_gb": 118.4}
  },
  "target": {
    "id": "M042", "name": "M42 — Nébuleuse d'Orion", "type": "nebula",
    "category": "messier", "magnitude": 4.0, "ra": 83.822, "dec": -5.391,
    "alt": 31.4, "az": 142.6, "visible": true, "reason": null,
    "minutes_to_horizon": 238.2, "goto_allowed": true
  },
  "pointing": {
    "ra": 83.80, "dec": -5.40, "alt": 31.3, "az": 142.4,
    "error_arcsec": 7.9, "source": "solve", "age_s": 4.1
  },
  "mount": {
    "ad":  {"position_deg": 12.31, "steps": 19696, "rate_msteps_s": 6685,
            "homed": true, "moving": false, "limit": false, "fault": false},
    "dec": {"position_deg": -5.40, "steps": -8640, "rate_msteps_s": 0,
            "homed": true, "moving": false, "limit": false, "fault": false},
    "tracking": false, "tracking_rate_arcsec_s": 15.041, "busy": false,
    "state": "idle"
  },
  "camera": {"present": true, "mode": "raw10", "width": 3280, "height": 2464,
             "exposure_s": 10.0, "scale_arcsec_px": 1.02},
  "platesolve": {"solver": "sim", "last": {"ok": true, "ra": 83.80, "dec": -5.40,
     "rotation_deg": 12.1, "scale_arcsec_px": 1.02, "stars": 41,
     "duration_s": 3.1, "at": "2026-12-08T21:04:01Z"}},
  "session": {
    "active": false, "paused": false, "pause_reason": null,
    "target_id": null, "frames": 0, "exposure_s": 10.0,
    "started_at": null, "last_frame": null
  },
  "align": {"active": false, "step": 0, "stars_total": 2, "star": null}
}
```

`target`, `pointing` et `platesolve.last` peuvent être `null`.
`minutes_to_horizon` peut être `null` (objet sous l'horizon ou circumpolaire).

## Catalogue

- `GET /api/catalog?q=&category=&limit=50` →
  `{"count": 3, "objects": [{"id","name","type","category","magnitude","ra","dec"}]}`
  `q` : recherche insensible à la casse sur id, nom, alias ; vide = liste.
- `GET /api/catalog/categories` → `{"categories": [{"id","label","count"}]}`
- `GET /api/objects/{id}` → `{"object": {...}}` (objet + `alt`, `az`,
  `visible`, `reason`, `minutes_to_horizon`, `goto_allowed`)

## Site, date et heure — `POST /api/site`

```json
{"lat": 45.0, "lon": 5.0, "height_m": 300, "utc": "2026-12-08T21:04:05Z", "tz_offset_min": 60}
```

`utc` et `tz_offset_min` sont facultatifs (le téléphone fournit son heure
locale). Un `utc` fourni est validé : écart maximal de 10 minutes avec
l'horloge du CM4, sinon `BAD_REQUEST` (protection contre une heure
aberrante). Réponse : `{"ok": true, "system": {...}}`.

## Cible et pointage

- `POST /api/target` `{"id": "M042"}` → `{"ok": true, "target": {...}}`
- `POST /api/goto` `{"id": "M042"}` → `{"ok": true, "accepted": true, "state": "GOTO"}`
  (202 si la séquence est lancée ; 409 `BUSY` si déjà en mouvement ;
  422 `SUN_EXCLUSION` / `UNAVAILABLE_TARGET` / `LIMIT`)
- `POST /api/abort` → `{"ok": true}` (arrêt des mouvements et de la séquence)
- `POST /api/homing` → `{"ok": true}` (référencement des deux axes)

## Alignement

- `POST /api/align` `{"action": "start", "stars": 2}` →
  `{"ok": true, "align": {"active": true, "step": 1, "stars_total": 2, "star": {...}}}`
  `stars` ∈ {1, 2, 3}
- `POST /api/align` `{"action": "point", "id": "Vega"}` → enregistre le
  centrage de l'étoile courante ; passe à l'étape suivante ou termine
  (`{"ok": true, "align": {...}, "system": {...}}`)
- `POST /api/align` `{"action": "cancel"}` → `{"ok": true}`

## Session d'acquisition

- `POST /api/session` `{"action": "start", "id": "M042", "exposure_s": 10}` →
  `{"ok": true, "session": {...}}`
- `POST /api/session` `{"action": "stop"}` → `{"ok": true, "session": {...}}`
- `GET /api/images?limit=20` →
  `{"frames": [{"file": "M042_20261208T210500_000123.raw10", "target": "M042",
    "at": "2026-12-08T21:05:00Z", "exposure_s": 10.0, "bytes": 10096640}]}`

## Sécurité

- `POST /api/safety/estop` `{"action": "engage"|"clear"}` → `{"ok": true}`
- `GET /api/health` → `{"ok": true, "mode": "sim"|"hardware", "uptime_s": 12.4}`
