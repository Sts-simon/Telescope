# ESP32 n°1 — nœud web

Point d'accès Wi-Fi et relais de l'API vers le CM4 (voir
`docs/protocole-uart.md` §5 et `docs/api.md`).

## Construction

```bash
cd firmware/web
idf.py set-target esp32          # ESP-IDF v5.x
idf.py menuconfig                # menu « Web node »
idf.py build flash monitor
```

`menuconfig` → *Web node (ESP32 n°1)* :

| Option | Défaut | Rôle |
| --- | --- | --- |
| SSID | `Telescope` | nom du réseau créé |
| Mot de passe WPA2 | `telescope1234` | 8 caractères minimum, sinon démarrage refusé |
| GPIO TX vers le CM4 | `17` | UART2, 921600 bauds 8N1 |
| GPIO RX depuis le CM4 | `16` | à relier au TX du CM4 |

Rien d'autre n'est à régler : l'interface web est embarquée dans le binaire
(`EMBED_FILES` sur `web/index.html`, `web/app.js`, `web/style.css`) et
aucun accès Internet n'est nécessaire.

## Câblage

```
ESP32 GPIO17 (TX) ──> UART RX du CM4
ESP32 GPIO16 (RX) <── UART TX du CM4
GND ──── GND            (masse commune obligatoire)
```

L'UART0 (console, 115200) n'est pas utilisé par l'application. UART2 est
configuré sur 921600 bauds : c'est le débit nécessaire pour transmettre
l'état complet (≈ 3 Kio) en moins de 100 ms, sachant qu'une trame porte au
plus 1024 octets utiles et que la liaison est en *stop-and-wait*.

## fonctionnement

- L'ESP32 sert `/`, `/app.js`, `/style.css` (cache 5 min) et relaie toute
  requête `/api/...` au CM4 sous forme de trames `HTTP_REQ` ; les fragments
  `HTTP_RES` sont réassemblés puis renvoyés au navigateur avec le statut
  d'origine (202, 409, 422…).
- Une seule requête relayée à la fois (la liaison est en *stop-and-wait*) ;
  les autres patientent jusqu'à 6 s. Au-delà : `504`.
- Si aucune trame valide n'a été reçue du CM4 depuis 10 s, les requêtes
  reçoivent `503` avec le code `LINK` (l'interface affiche « calculateur
  injoignable »).
- Au démarrage, puis toutes les 2 s tant qu'il n'a pas répondu, le nœud
  envoie `HELLO` ; ensuite un `PING` toutes les 5 s entretient la
  surveillance de liaison.

## Mémoire

`webnode_t` (≈ 70 Kio) est statique, dont 64 Kio pour le tampon de réponse
plafonné ; aucun `malloc` par requête. Le corps de requête est borné à
768 octets et le chemin à 192 octets (charge utile d'une trame TSP1).
