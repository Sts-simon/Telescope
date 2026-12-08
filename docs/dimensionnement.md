# Dimensionnement mécanique et électrique (lot 2)

Note d'ingénierie pour la fourche équatoriale du Newton 200 mm. Les valeurs
ci-dessous sont des **estimations de conception** ; les points marqués
« à mesurer » doivent être relevés sur la mécanique réelle avant de figer les
choix. Les constantes logicielles correspondantes vivent dans
`cm4/telescope/config.py` et `firmware/motor/main/board.h` : elles doivent
rester synchronisées.

## 1. Hypothèses de masse

| Élément | Masse estimée | Bras de levier | Source |
|---|---|---|---|
| Tube Newton 200/1000–1500 (avec anneaux, PO, chercheur) | 9 à 11 kg | 0,30 à 0,40 m | à peser |
| Queue d'aronde + platine | 1,0 kg | 0,20 m | à peser |
| Contrepoids (AD) | 5 kg réglable | 0,40 à 0,50 m | à ajuster |
| Fourche (2 bras + tête) | 6 à 8 kg | 0,15 m | à peser |
| Caméra + câblage | 0,2 kg | 0,25 m | — |

Masse tournante autour de l'axe AD ≈ **16 à 20 kg** avec contrepoids ;
autour de l'axe DEC ≈ **11 à 13 kg**.

## 2. Couples

Couple gravitationnel maximal (bras horizontal) :

- **DEC** : 11 kg × 9,81 × 0,35 m ≈ **38 N·m**
- **AD** : écart de couple entre tube et contrepoids ; avec un équilibrage à
  ± 5 % sur 20 kg et 0,45 m : 0,05 × 20 × 9,81 × 0,45 ≈ **4,4 N·m**.
  Un déséquilibre volontairement faible est préférable : le couple AD doit
  rester dominé par les frottements, sinon le suivi sidéral devient saccadé.

Couple moteur nécessaire, avec réduction par vis sans fin **1:180** et
rendement 0,4 (vis sans fin bronze/acier, graissée) :

```
C_moteur = C_charge / (i × η) = 38 / (180 × 0,4) ≈ 0,53 N·m   (DEC)
```

Coefficient de sécurité 2 (vent, raideur, vieillissement) → viser
**1,0 N·m en pointe** sur DEC. Cela impose un moteur pas-à-pas **NEMA23**
(1,8 N·m, 4,2 A) ou un NEMA17 haute densité (0,9 N·m) avec une réduction
supplémentaire 1:2 par poulie crantée. Le NEMA17 standard (0,4 N·m) est
**insuffisant** pour le DEC d'un 200 mm ; il reste acceptable sur l'AD.

Vitesse : à 1:180 et 200 pas/tour, 1 tour moteur = 2°/s de rotation finale.
Le suivi sidéral demande 15"/s en sortie, soit **0,12 tr/min** en entrée :
largement dans la plage des TMC2209 (microstepping 1/16 → 1600 µpas/deg,
valeur codée en dur dans `config.py` (`steps_per_deg = 1600`)).

## 3. Réduction et capteurs

- Vis sans fin 1:180 sur les deux axes, roue de 180 dents (module 1).
- Codeur d'index (fourche optique) sur la vis pour le référencement : un tour
  de vis = 2°, ce qui donne une résolution de référence de 2° avant
  plate solving — suffisant puisque le GoTo se recale ensuite sur la caméra.
- Fins de course matérielles en série avec l'alimentation des drivers
  (indépendantes du logiciel), en complément des butées logicielles
  (`±180°` en AD, `±95°` en DEC).

## 4. Alimentation

| Consommateur | Tension | Courant | Puissance |
|---|---|---|---|
| 2 × TMC2209 + moteurs (pointe) | 12 V | 2 × 1,2 A | 29 W |
| CM4 (pointe, Wi-Fi) | 5 V | 3,0 A | 15 W |
| Caméra IMX219 | 3,3 V | 0,25 A | 1 W |
| ESP32 × 2 + écran | 3,3 V | 0,5 A | 2 W |
| Réserves / pertes | — | — | 8 W |
| **Total** | | | **≈ 55 W** |

Alimentation **12 V / 6 A (72 W)** minimum, avec conversion 5 V / 5 A dédiée
au CM4 (buck synchrone, pas de linéaire). Câblage moteur en 0,75 mm²,
blindage de la liaison UART, masse commune étoile au niveau de
l'alimentation.

## 5. Raideur et suivi

- Défaut périodique de la vis sans fin : à corriger par PEC en V2. En V1, la
  correction périodique de suivi est assurée par le recalage plate solving
  (`max_center_error_arcsec`, 30" par défaut).
- Fréquence de résonance de la fourche : viser > 15 Hz. À mesurer par test
  d'impact (accéléromètre ou simple prise de vue à fort grossissement).
- Jeu dans la vis : précontrainte par ressort ou excentrique, jeu cible
  < 5' d'arc en sortie (0,5 tour moteur ≈ 1° de jeu total acceptable si le
  GoTo est toujours abordé dans le même sens).

## 6. Points à mesurer sur la mécanique réelle (lot 1)

1. Masse exacte du tube équipé et position du centre de gravité.
2. Couple de frottement statique des deux axes (bras de levier + dynamomètre).
3. Jeu angulaire réel de chaque vis sans fin, dans les deux sens.
4. Couple moteur disponible à la vitesse de suivi (courbe du driver).
5. Fréquence de résonance de la fourche et amplitude des vibrations au vent.
6. Consommation réelle en pointe, moteurs à l'arrêt et en suivi.

Ces valeurs permettront d'ajuster `max_rate_steps_s`, `accel_steps_s2` et les
offsets de référence (`Home`) codés dans `config.py` et `board.h`.
