# Protocole UART TSP1 — spécification

Version 1.0 (2026-12-08). Ce document est la référence unique pour les deux
liaisons UART du système :

| Liaison | Débit | Rôle |
| --- | --- | --- |
| ESP32 n°1 (web) ↔ CM4 | 921600 bauds, 8N1 | transport des requêtes HTTP `/api/*` |
| CM4 ↔ ESP32 n°2 (moteur) | 115200 bauds, 8N1 | commandes et télémétrie de la monture |

Les deux liaisons partagent la **même trame binaire**. Seuls les types de
messages diffèrent (espaces de noms séparés, voir §4 et §5).

## 1. Trame

```
 offset  taille  champ
 ------  ------  -------------------------------------------------------
   0       1     SOF1 = 0xAA
   1       1     SOF2 = 0x55
   2       1     VER  = 0x01
   3       1     TYPE
   4       1     FLAGS
   5       1     SEQ
   6       2     LEN  (uint16 little-endian, 0..1024)
   8     LEN     PAYLOAD
 8+LEN     2     CRC16 (uint16 little-endian)
```

- Taille totale : 10 à 1034 octets.
- `CRC16` = CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, non réfléchi,
  xor final 0x0000) calculé sur les octets `[2 .. 8+LEN)` (VER → PAYLOAD).
  Valeur de contrôle de `"123456789"` : **0x29B1**.
- Les entiers multi-octets sont **little-endian**.
- Les flottants sont interdits dans les charges utiles : les angles et les
  positions sont des entiers en unités explicites (voir §6).

### FLAGS

| Bit | Nom | Sens |
| --- | --- | --- |
| 0x01 | `ACK_REQ` | l'émetteur attend un `ACK`/`NACK` portant le même SEQ |
| 0x02 | `REPLY` | la trame est une réponse (ACK, NACK, ou résultat) |
| 0x04 | `MORE` | fragment : d'autres trames de même TYPE suivent |
| 0x08 | `URGENT` | à traiter avant toute trame de données (ESTOP) |

### Réassemblage et resynchronisation

Le récepteur est un automate octet par octet : il cherche `AA 55`, lit
l'en-tête, accumule `LEN` octets, vérifie le CRC. Sur CRC invalide ou
`LEN > 1024`, il répond `NACK(0x01 CRC)` si `ACK_REQ` était positionné puis
reprend sa recherche à l'octet suivant le premier `0xAA`. Les octets hors
trame sont ignorés silencieusement.

### Fiabilité

- Toute commande est envoyée avec `ACK_REQ`. Le répondeur envoie `ACK`
  (ou `NACK` + code) **avant** d'exécuter, puis une trame de résultat
  (`*_DONE`, `STATUS`, `HTTP_RES`…).
- L'émetteur fait du *stop-and-wait* : timeout 150 ms, 3 retransmissions
  avec le même SEQ, puis erreur de liaison.
- Un SEQ identique déjà exécuté est **acquitté sans être réexécuté**
  (idempotence : le récepteur mémorise les 8 derniers SEQ exécutés).
- Les trames de télémétrie périodiques sont envoyées sans `ACK_REQ`.

## 2. Codes d'erreur (`NACK` / `ERROR`)

| Code | Nom | Sens |
| --- | --- | --- |
| 0x01 | `CRC` | trame corrompue |
| 0x02 | `UNKNOWN_TYPE` | type inconnu |
| 0x03 | `BAD_LEN` | longueur de charge utile incorrecte |
| 0x04 | `BAD_ARG` | argument hors domaine |
| 0x05 | `BAD_STATE` | commande impossible dans l'état courant |
| 0x10 | `BUSY` | mouvement en cours |
| 0x11 | `NOT_HOMED` | axe non référencé |
| 0x12 | `OUT_OF_RANGE` | cible hors limites logicielles |
| 0x13 | `EXPIRED` | TTL de la commande dépassé |
| 0x20 | `DRIVER_FAULT` | défaut TMC2209 |
| 0x21 | `HOME_NOT_FOUND` | capteur Home non atteint |
| 0x30 | `ESTOP_ACTIVE` | arrêt d'urgence engagé |
| 0x40 | `INTERNAL` | erreur interne |
| 0x50 | `NOT_HANDLED` | requête HTTP non prise en charge (nœud web) |

## 3. Masques et conventions

- `axis_mask` : bit0 = `AD` (0x01), bit1 = `DEC` (0x02), `0x03` = les deux.
- Positions : micro-pas entiers signés `int32`, après micro-pas et
  réduction, dans le repère mécanique de l'axe (voir §6).
- Vitesses : `int32` en **milli-micro-pas par seconde** (µpas/s × 1000).
  Permet de représenter le suivi sidéral (≈ 6685 pour l'axe AD avec la
  configuration par défaut) comme les déplacements rapides.
- Accélération : `uint16` en µpas/s².

## 4. Liaison CM4 ↔ ESP32 n°2 (moteur)

### Charges utiles

| Type | Nom | Charge utile | Réponse |
| --- | --- | --- | --- |
| 0x01 | `PING` | — | `PONG` |
| 0x02 | `PONG` | u32 uptime_ms, u8 proto_ver | — |
| 0x03 | `HELLO` | u8 proto_ver, u8 fw_maj, u8 fw_min, u8 fw_patch | `HELLO_ACK` |
| 0x04 | `HELLO_ACK` | u8 proto_ver, u16 max_payload, u8 axes, u8 flags | — |
| 0x05 | `ACK` | — (SEQ = SEQ acquitté) | — |
| 0x06 | `NACK` | u8 code | — |
| 0x07 | `ERROR` | u8 code, u8 detail | — |
| 0x10 | `HOME` | u8 axis_mask, u16 search_rate, u16 backoff_rate | `HOME_DONE` |
| 0x11 | `HOME_DONE` | u8 axis_mask, i32 pos_ad, i32 pos_dec, u8 result | — |
| 0x20 | `MOVE` | u8 axis_mask, i32 target_ad, i32 target_dec, u16 max_rate, u16 accel, u16 ttl_ms | `MOVE_DONE` |
| 0x21 | `MOVE_DONE` | u8 axis_mask, i32 pos_ad, i32 pos_dec, u8 result | — |
| 0x22 | `STOP` | u8 axis_mask, u8 mode (0 = arrêt libre, 1 = décéléré) | `STOP_DONE` |
| 0x23 | `STOP_DONE` | u8 axis_mask, i32 pos_ad, i32 pos_dec | — |
| 0x30 | `SET_TRACK` | u8 axis_mask, i32 rate_ad, i32 rate_dec | `TRACK_STATUS` |
| 0x31 | `TRACK_STATUS` | u8 tracking_mask, i32 rate_ad, i32 rate_dec | — |
| 0x32 | `TRACK_STOP` | u8 axis_mask | `TRACK_STATUS` |
| 0x40 | `GET_STATUS` | — | `STATUS` |
| 0x41 | `STATUS` | voir ci-dessous (30 octets) | — |
| 0x42 | `HEARTBEAT` | u16 compteur | — |
| 0x50 | `SET_LIMITS` | i32 ad_min, i32 ad_max, i32 dec_min, i32 dec_max | `ACK` |
| 0x51 | `ESTOP` | — | `ACK` |
| 0x52 | `CLEAR_ESTOP` | — | `ACK` |

`STATUS` (30 octets, dans l'ordre) :

```
u8  state         0 idle, 1 moving, 2 homing, 3 tracking, 4 error, 5 estop
u8  flags         bit0 estop, bit1 link_loss, bit2 ad_fault, bit3 dec_fault, bit4 limits_active
i32 pos_ad
i32 pos_dec
i32 rate_ad
i32 rate_dec
u16 ad_flags      bit0 homed, bit1 home_sensor, bit2 limit_min, bit3 limit_max,
                  bit4 moving, bit5 driver_fault, bit6 stall
u16 dec_flags     idem
u16 vbus_mv
u16 temp_cx10
u32 uptime_ms
```

### Sémantique

- `MOVE` est **absolu**, en micro-pas. `ttl_ms` : si la trame n'est pas
  exécutée dans ce délai (vérifié à la réception), répondre
  `NACK(EXPIRED)`. `ttl_ms = 0` désactive le contrôle.
- Refus si un axe demandé n'est pas référencé (`NOT_HOMED`), si la cible
  dépasse les limites logicielles (`OUT_OF_RANGE`), si l'arrêt d'urgence
  est engagé (`ESTOP_ACTIVE`) ou si un mouvement est déjà en cours
  (`BUSY`).
- `MOVE_DONE.result` : 0 = terminé, 1 = arrêté par `STOP`, 2 = limite
  atteinte, 3 = erreur driver, 4 = perte de liaison.
- `HOME` : recherche du capteur à `search_rate`, puis approche lente à
  `backoff_rate`, puis position = `home_offset` (constante du firmware).
  `HOME_DONE.result` : 0 = ok, 1 = capteur non trouvé, 2 = timeout.
- `SET_TRACK` : consigne de vitesse continue, appliquée immédiatement.
  Elle est annulée par `STOP`, `ESTOP` ou une perte de liaison.
- **Surveillance de liaison** (exigence §10.1 du cahier des charges) :
  si aucune trame valide n'est reçue pendant 1500 ms alors que la monture
  se déplace, le firmware décélère et s'arrête (`MOVE_DONE.result = 4`,
  `STATUS.flags.link_loss = 1`). Pendant le suivi, le seuil est 5000 ms
  puis le suivi est arrêté. Le suivi ne reprend que sur `SET_TRACK`
  explicite.
- `ESTOP` : arrêt immédiat, désactivation des drivers (EN haut),
  drapeau persistant. Seul `CLEAR_ESTOP` le lève, et uniquement si
  l'entrée d'arrêt d'urgence physique est relâchée.
- `HEARTBEAT` est envoyé par le CM4 toutes les 500 ms.

## 5. Liaison ESP32 n°1 ↔ CM4 (nœud web)

L'ESP32 ne traduit pas les requêtes : il **relaie** le couple
méthode/chemin/corps vers le CM4, qui exécute la même API HTTP que celle
utilisée en développement (voir `docs/api.md`).

| Type | Nom | Charge utile |
| --- | --- | --- |
| 0x01 | `PING` | — |
| 0x05 | `ACK` | — |
| 0x06 | `NACK` | u8 code |
| 0x60 | `HTTP_REQ` | u8 method (0 GET, 1 POST), u16 path_len, chemin UTF-8, corps JSON (reste) |
| 0x61 | `HTTP_RES` | u16 status, corps JSON (reste) |
| 0x62 | `HELLO` | u8 proto_ver, u8 fw_maj, u8 fw_min, u8 fw_patch |
| 0x63 | `HELLO_ACK` | u8 proto_ver, u8 fw_maj, u8 fw_min, u8 fw_patch |

- Une réponse plus longue que `max_payload` (1000 octets) est découpée en
  trames `HTTP_RES` successives avec `FLAGS.MORE` positionné sauf sur la
  dernière, et `SEQ` croissant. Le CM4 acquitte chaque fragment.
- Requête sans réponse dans 5 s : l'ESP32 renvoie `504`.
- Un `HTTP_REQ` de plus de 1000 octets est refusé (`NACK(BAD_LEN)`).

## 6. Conventions mécaniques

Repère mécanique, identique dans le firmware et dans le CM4 :

- **AD** : `pos_ad` croît avec l'angle horaire (vers l'ouest céleste).
  `ha_deg = (pos_ad / steps_per_deg) - home_ad_deg`.
- **DEC** : `pos_dec` croît vers le nord céleste.
  `dec_deg = (pos_dec / steps_per_deg) - home_dec_deg`.
- `steps_per_deg` et les offsets Home sont des constantes de
  configuration (`config.yaml` côté CM4, `config.h` côté firmware),
  identiques des deux côtés. Configuration par défaut :

| Grandeur | Valeur |
| --- | --- |
| Pas moteur | 200 pas/tour |
| Micro-pas (TMC2209) | 1/16 |
| Réduction AD / DEC | 1:180 (roue + vis sans fin) |
| `steps_per_deg` | 1600 µpas/deg |
| Butée AD | ±180° |
| Butée DEC | −95°…+95° |
| Vitesse max | 800 µpas/s (0,5 °/s) |
| Accélération | 400 µpas/s² |
