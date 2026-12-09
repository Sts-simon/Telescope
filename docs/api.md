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
- Zone automatique : chaque objet du catalogue porte `width_arcmin` et
  `height_arcmin` (rectangle qui l'englobe). Sans `zone`, le CM4 centre ce
  rectangle sur la cible et le découpe seul en champs (20 % de
  recouvrement). Une étoile de taille nulle donne un seul champ.
- `zone` reste accepté en option :
  `"zone": [[ra1, dec1], [ra2, dec2]]`, deux coins opposés en degrés ICRS
  (AD 0–360, DEC ±89), pour une zone libre. Le plafond
  `mosaic.max_patches` (1024 par défaut) protège d'une zone démesurée ;
  au-delà, `BAD_REQUEST`.
  La cible (`GET /api/state`, `POST /api/target`) donne `plan` :
  `cols`, `rows`, `patches`, `frames_per_patch`, `seconds_per_patch` et
  `seconds_per_frame` (pose plus le coût processeur d'une image,
  `mosaic.frame_processing_s`, 1,1 s par défaut), pour afficher le nombre de
  champs et le temps par champ avant le démarrage,
  et `bytes` (volume des images brutes, 10 bits par pixel), `free_bytes`
  (espace libre du disque) et `storage_ok` (faux si la session ne tient pas
  dans l'espace libre moins la réserve `storage.free_space_min_mb`).
  L'état (`GET /api/state`) donne dans `mosaic` : `overlap`, `max_patches`,
  `fov_width_deg` et `fov_height_deg` pour afficher le nombre de champs.
  Le CM4 calcule le temps restant avant que la zone passe sous l'horizon
  (coins et centre) ou que le Soleil se lève, puis le partage également
  entre les champs : chaque champ reçoit `frames_per_patch` poses. La
  session s'arrête d'elle-même à l'échéance (`end_reason`).
  Pendant l'acquisition, le pointage est mesuré sur une pose scientifique
  sur deux, réutilisée pour le plate solving (pas de pose dédiée). Un petit
  écart (plus de `safety.correct_error_arcsec`, 5" par défaut) est recadré
  après l'image, sans la jeter. Si l'écart dépasse
  `safety.max_center_error_arcsec`, l'image est jetée (fichier supprimé,
  compteurs rendus), le champ est repointé et la pose reprise. Deux échecs
  de plate solving de suite comptent comme une erreur de pointage et
  donnent le même traitement. Une mesure au plus toutes les 15 s. Hors session (`TRACKING`), le fil de fond mesure
  le pointage toutes les 8 s.
  Les poses d'un champ ne sont pas prises d'un seul bloc : la session fait
  `mosaic.passes` passages (4 par défaut) sur toute la grille. Si la météo
  change, chaque champ reçoit la même part de bon et de mauvais ciel. Plus
  de passages lissent mieux, mais chaque passage repointe tous les champs
  (coût `overhead_s` par passage et par champ). `mosaic.frame_processing_s`
  (1,1 s par défaut) est le temps processeur d'une image sur le CM4,
  mesuré par `cm4/tools/bench_steps.py` : il s'ajoute à chaque pose.
  Les fichiers s'appellent `<id>_p<numéro>_<date>_<séquence>.raw10` et le
  sidecar JSON contient un bloc `patch` (index, ligne, colonne, offsets).
- `POST /api/session` `{"action": "stop"}` → `{"ok": true, "session": {...}}`
- Champs utiles de `session` : `zone`, `patch_cols`, `patch_rows`, `patch_total`,
  `patch_index`, `patch_frames`, `frames_per_patch`,
  `minutes_left`, `deadline_reason`, `end_reason`.
- `GET /api/images?limit=20` →
  `{"frames": [{"file": "M042_20261208T210500_000123.raw10", "target": "M042",
    "at": "2026-12-08T21:05:00Z", "exposure_s": 10.0, "bytes": 10096640}]}`

## Sécurité

- `POST /api/safety/estop` `{"action": "engage"|"clear"}` → `{"ok": true}`
- `GET /api/health` → `{"ok": true, "mode": "sim"|"hardware", "uptime_s": 12.4}`
