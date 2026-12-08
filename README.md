# Télescope GoTo — logiciel V1

Implémentation logicielle du [cahier des charges](docs/cahier_des_charges.md)
(NEWTON 200 mm, fourche équatoriale, deux axes motorisés).

Le matériel n'est pas encore construit. Tout le logiciel est donc livré
avec un **mode simulation** complet (`--sim`, par défaut) qui remplace
l'ESP32 moteur, la caméra et le plate solving, afin de valider les
procédures de bout en bout : initialisation, pointage, correction par
mesure du champ, suivi, acquisition RAW.

## Contenu

| Répertoire | Rôle | Correspondance |
| --- | --- | --- |
| `cm4/telescope/` | calculateur central (Python 3.11+, astropy) | lots 4, 7, 8, 10 |
| `cm4/telescope/web.py` | serveur HTTP de l'API + interface statique | lot 5 (développement) |
| `web/` | interface web (HTML/CSS/JS, sans build) | lot 5 |
| `firmware/motor/` | ESP32 n°2 + TMC2209 : mouvement, Home, limites | lot 3 |
| `firmware/web/` | ESP32 n°1 : point d'accès Wi-Fi, interface, relais UART | lot 5 |
| `firmware/common/` | trame TSP1, CRC, analyseur — testé sur hôte | lot 3 |
| `docs/protocole-uart.md` | protocole UART des deux liaisons | lot 3 |
| `docs/api.md` | contrat de l'API HTTP | lot 5 |

## Démarrage (mode simulation)

```bash
cd cm4
python3 -m telescope --sim            # http://127.0.0.1:8080
```

Options utiles : `--host`, `--port`, `--ssd /chemin/images`,
`--site LAT,LON[,ALT]`, `--hardware` (UART réels + ASTAP).

L'interface est servie à la racine ; l'API sous `/api`. La démo simule un
ciel réel (catalogue local, calculs astropy), une monture avec erreur de
mise en station, une caméra IMX219 et un solveur astrométrique qui mesure
la position du champ sur les étoiles détectées — la boucle de correction
fonctionne donc sur des mesures, pas sur la vérité terrain.

## Lots livrés

- **Lot 2** — dimensionnement : `docs/dimensionnement.md` (couples,
  réduction, alimentation) et constantes de configuration.
- **Lot 3** — firmware moteur ESP-IDF + cœur portable testé sur hôte.
- **Lot 4** — calcul astronomique (astropy/ERFA), catalogue local
  (Messier + NGC lumineux + étoiles + planètes/Lune dynamiques).
- **Lot 5** — interface web téléphone/ordinateur.
- **Lot 6** — pointage GoTo, alignement 1/2/3 étoiles, modèle de monture.
- **Lot 7** — caméra RAW 10 bits, plate solving ASTAP (ou simulé),
  mesure d'erreur.
- **Lot 8** — suivi AD/DEC, corrections mesurées, suspension des poses.
- **Lot 9** — protection solaire, limites, perte de liaison, ESTOP.
- **Lot 10** — intégration et tests.

## Tests

```bash
cd cm4 && python3 -m pytest -q          # astronomie, protocole, monture, service
cd firmware && make test                # trame TSP1 + planificateur de mouvement (hôte)
```

## Performances

Mesures faites sur la machine de développement (Python 3.12, astropy 6),
en simulation, avec l'interface ouverte :

| Chemin | Avant | Après |
| --- | --- | --- |
| `GET /api/state`, aller-retour sur connexion persistante | 46 ms | **3,4 ms** (p95 4,6 ms) |
| Calcul de l'état côté CM4 | 26 ms | **0,6 ms** |
| Résolution astrométrique simulée | 593 ms | **~20 ms** |

La latence de 46 ms venait de l'algorithme de Nagle sur les connexions
persistantes ; celle de 593 ms du tri lexicographique du vote de translation
du solveur simulé. Un GoTo complet (deux résolutions, hors référencement)
prend 1,5 à 3 s selon la distance à parcourir, dont ~20 ms de solveur par
mesure.

Côté interface : horloge interpolée localement chaque seconde (aucune
requête), rafraîchissement toutes les 0,8 s pendant un mouvement, 1,5 s au
repos, 5 s quand le navigateur signale l'onglet masqué (retour immédiat au
premier plan), et abandon des requêtes sans réponse au bout de 6 s.

## Limites connues

- Le firmware n'est pas compilé dans cet environnement (chaîne ESP-IDF
  absente) ; seuls ses modules portables le sont, via `gcc`.
- Les valeur de couple, de jeu et de réduction restent à mesurer sur le
  télescope (voir `docs/dimensionnement.md`, §à mesurer).
- Pas d'empilement, pas d'alignement d'images, pas de carte du ciel
  (hors périmètre V1).
- L'interface web n'a pas de test automatisé (pas de chaîne Node dans cet
  environnement) : ses comportements sont vérifiés dans un navigateur, les
  tests Python couvrant le serveur et la logique métier.
