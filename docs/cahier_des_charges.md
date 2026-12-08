# Cahier des charges technique --- Télescope GoTo automatisé

-   **Version :** 1.0 --- cahier des charges fonctionnel provisoire
-   **Date :** 8 décembre 2026
-   **Statut :** architecture générale définie ; dimensionnement
    mécanique et électrique à compléter

------------------------------------------------------------------------

## 1. Présentation du projet

Développer un système informatisé de pilotage pour un télescope Newton
artisanal de 200 mm, monté sur une fourche équatoriale.

L'utilisateur doit pouvoir sélectionner un objet céleste depuis un
navigateur web sur téléphone ou ordinateur. Le système calcule ensuite
la position de l'objet, commande les deux axes de la monture, vérifie le
champ observé à l'aide d'une caméra, corrige les erreurs de pointage et
assure le suivi de l'objet.

Le système doit également acquérir et enregistrer des images RAW 10
bits, sans alignement ni empilement automatique des images.

Le fonctionnement doit être possible sans connexion Internet.

### 1.1 Objectifs principaux

-   Sélectionner un objet astronomique depuis une interface web locale.
-   Calculer sa position apparente à partir de la date, de l'heure et de
    la position géographique.
-   Pointer automatiquement le télescope.
-   Déterminer le champ réel photographié par plate solving.
-   Corriger automatiquement les erreurs de pointage.
-   Assurer le suivi de l'objet sur les deux axes si nécessaire.
-   Acquérir des poses successives de 10 secondes.
-   Stocker les images RAW originales sur un SSD USB.
-   Fonctionner sans Internet.

### 1.2 Éléments hors périmètre de la V1

-   Empilement automatique des images.
-   Alignement des images entre elles.
-   Traitement esthétique ou amélioration automatique des photographies.
-   Carte du ciel interactive.
-   Historique avancé des sessions d'observation.
-   Fonctionnement sur batterie.
-   Mise en station entièrement automatisée.

------------------------------------------------------------------------

## 2. État des connaissances sur le télescope

  -----------------------------------------------------------------------
  Paramètre                           Valeur ou état
  ----------------------------------- -----------------------------------
  Type optique                        Newton

  Diamètre du miroir primaire         Environ 200 mm

  Focale                              Environ 1500 mm, estimation à
                                      confirmer

  Monture                             Fourche équatoriale artisanale

  Motorisation actuelle               Aucune

  Équilibrage                         Contrepoids à ajouter si nécessaire

  Poids du tube                       Inconnu

  Poids de la monture                 Inconnu, monture décrite comme
                                      assez lourde

  État mécanique des axes             Résistance légère à la rotation
                                      manuelle

  Roulements                          Présence et type inconnus

  Possibilité de modification         Oui : perçage, supports,
                                      engrenages, courroies et autres
                                      adaptations autorisés
  -----------------------------------------------------------------------

### 2.1 Axes mécaniques

La monture possède deux axes :

-   **AD (ascension droite)** : rotation de la fourche entière autour de
    l'axe polaire. Cet axe assure principalement le suivi de la rotation
    terrestre.
-   **DEC (déclinaison)** : rotation du tube à l'intérieur de la
    fourche. Cet axe sert principalement au positionnement nord-sud
    céleste et aux corrections de suivi.

Le tube peut pivoter dans la fourche. Selon l'inclinaison de la monture
et l'équilibrage, le poids du tube peut également exercer un couple sur
l'axe AD.

L'équilibrage mécanique devra être étudié avant le dimensionnement
définitif des moteurs.

### 2.2 Modifications mécaniques possibles

Les modifications suivantes sont autorisées :

-   Création de supports moteurs.
-   Perçage et adaptation de la structure.
-   Ajout de poulies et courroies.
-   Ajout de roues dentées ou de vis sans fin.
-   Remplacement ou ajout de roulements.
-   Ajout de contrepoids.
-   Adaptation des butées et capteurs de référencement.

------------------------------------------------------------------------

## 3. Architecture matérielle

### 3.1 Vue d'ensemble

``` text
Téléphone / ordinateur
  - Navigateur web
  - Position GPS
  - Date et heure
          |
          | Wi-Fi local
          v
ESP32 n°1 — Serveur web
  - Interface utilisateur
  - Recherche dans le catalogue
  - Sélection des objets
  - Transmission des commandes
          |
          | UART bidirectionnel
          v
Raspberry Pi Compute Module 4 Lite — 2 Go
  - Calcul astronomique
  - Calcul des déplacements
  - Orchestration du pointage
  - Acquisition caméra
  - Plate solving
  - Calcul des corrections
  - Gestion du SSD
          |
          +--------------------------+
          |                          |
          | UART                     | CSI
          v                          v
ESP32 n°2                     Raspberry Pi Camera V2
  - Commande moteurs           - Acquisition RAW
  - Référencement              - Poses de 10 secondes
  - Limites et sécurités
          |
          v
2 × drivers TMC2209
          |
          v
2 × moteurs NEMA 17 envisagés
  - Axe AD
  - Axe DEC

CM4
  |
  | USB
  v
SSD externe
  - Catalogue astronomique
  - Images RAW
  - Données de configuration
```

### 3.2 ESP32 n°1 --- Interface web

Responsabilités :

-   Héberger le site web.
-   Fournir une interface adaptée au téléphone et à l'ordinateur.
-   Permettre la recherche d'objets.
-   Présenter les informations de pointage.
-   Transmettre les sélections et commandes au CM4.
-   Afficher l'état du système et les erreurs utiles.

L'ESP32 sera accessible par Wi-Fi local. Le téléphone pourra lui
transmettre sa position géographique ainsi que la date et l'heure.

### 3.3 Raspberry Pi Compute Module 4

Configuration connue :

-   Compute Module 4 Lite.
-   2 Go de RAM.
-   Sans Wi-Fi intégré.
-   Stockage principal des images sur SSD USB.

Le CM4 est le calculateur central du système.

Responsabilités :

-   Recevoir les demandes de l'ESP32 serveur.
-   Gérer la date, l'heure et la position géographique.
-   Calculer les coordonnées astronomiques.
-   Convertir les coordonnées célestes en consignes mécaniques.
-   Gérer les procédures d'initialisation et d'alignement.
-   Envoyer les consignes à l'ESP32 moteur.
-   Commander l'acquisition de la caméra.
-   Effectuer le plate solving.
-   Calculer les erreurs de pointage et de suivi.
-   Demander les corrections nécessaires.
-   Enregistrer les images originales sur le SSD.
-   Gérer le catalogue astronomique local.

Le CM4 ne doit pas effectuer d'empilement ni d'alignement des images. Le
traitement d'image doit rester limité à ce qui est nécessaire à
l'identification astrométrique et à la mesure des erreurs.

### 3.4 ESP32 n°2 --- Contrôle des moteurs

Responsabilités :

-   Piloter les deux moteurs pas-à-pas.
-   Commander les drivers TMC2209.
-   Générer les signaux STEP/DIR.
-   Gérer les accélérations et décélérations.
-   Effectuer le référencement Home.
-   Surveiller les capteurs de référence et les limites.
-   Exécuter les consignes reçues du CM4.
-   Signaler les états et les erreurs.

L'ESP32 moteur ne réalise aucun calcul astronomique. Il exécute les
consignes mécaniques reçues du CM4.

### 3.5 Caméra

Caméra prévue : Raspberry Pi Camera V2, basée sur le capteur IMX219.

Elle sera utilisée pour :

-   Déterminer le champ réellement observé.
-   Vérifier le pointage.
-   Mesurer les dérives des étoiles.
-   Permettre le recentrage automatique.
-   Acquérir les images astronomiques.

Deux configurations optiques sont envisagées :

1.  Montage derrière un oculaire pour les premiers essais.
2.  Montage au foyer primaire, sans objectif devant le capteur, pour
    l'utilisation définitive.

Le montage au foyer devra être vérifié mécaniquement et optiquement :
distance au foyer, adaptateur, tirage disponible et compatibilité du
capteur.

### 3.6 Stockage

Un SSD USB connecté au CM4 servira à stocker :

-   Le catalogue astronomique.
-   Les images RAW originales.
-   Les fichiers de configuration nécessaires.

Les images originales devront être conservées sans modification. Les
traitements nécessaires au plate solving devront être effectués sur des
copies temporaires.

------------------------------------------------------------------------

## 4. Motorisation et mécanique

### 4.1 Choix envisagés

  Élément         Choix provisoire
  --------------- -------------------------------------
  Moteurs         2 × NEMA 17
  Drivers         2 × TMC2209
  Réduction       À déterminer
  Axe AD          Un moteur dédié
  Axe DEC         Un moteur dédié
  Encodeurs       Non prévus dans la première version
  Référencement   Capteurs Home
  Contrepoids     À ajouter selon équilibrage

Les NEMA 17 ne sont pas encore validés. Leur couple devra être comparé
aux efforts réels sur chaque axe.

### 4.2 Réductions mécaniques

Le rapport de réduction n'est pas encore choisi.

La réduction devra être dimensionnée en fonction :

-   Du couple nécessaire.
-   Du poids du tube et de la monture mobile.
-   Du diamètre des axes.
-   De la vitesse de pointage souhaitée.
-   De la précision angulaire nécessaire.
-   Du jeu mécanique.
-   De la vitesse extrêmement faible requise pour le suivi sidéral.

Une réduction planétaire peut être envisagée, mais son jeu mécanique
devra être évalué. Une transmission par vis sans fin et roue dentée peut
être intéressante, particulièrement sur l'axe AD. Une transmission par
courroie crantée peut être étudiée sur l'axe DEC.

Ces solutions ne sont pas encore des décisions définitives.

### 4.3 Vitesse de déplacement

La vitesse de pointage n'est pas une priorité. Un déplacement initial
pouvant durer jusqu'à environ 10 minutes est acceptable.

Les priorités sont :

1.  Précision.
2.  Stabilité.
3.  Absence de perte de pas.
4.  Faible jeu mécanique.
5.  Fonctionnement fiable du suivi sidéral.

Le suivi devra être suffisamment lent et régulier pour compenser la
rotation terrestre.

### 4.4 Équilibrage

Le tube devra être équilibré dans la fourche. Des contrepoids pourront
être ajoutés.

Le dimensionnement des moteurs ne devra pas supposer que la mécanique
est parfaitement équilibrée. Une marge devra être conservée.

### 4.5 Référencement et limites

Des capteurs Home permettront de retrouver une position mécanique connue
au démarrage.

Le nombre exact de capteurs et leur implantation restent à déterminer.
Il n'est pas décidé d'installer quatre capteurs.

Il faudra distinguer :

-   Les capteurs de référencement Home.
-   Les limites logicielles de déplacement.
-   Les éventuelles butées ou protections physiques de fin de course.

Les capteurs Home ne remplacent pas à eux seuls les protections contre
un déplacement dangereux.

------------------------------------------------------------------------

## 5. Alimentation électrique

### 5.1 Architecture prévue

Alimentation secteur avec conversion vers les tensions nécessaires.

  Source                        Destination
  ----------------------------- ---------------------------------
  Secteur 230 V                 Alimentation principale
  Convertisseur 12 V            Moteurs et drivers
  Convertisseur 12 V vers 5 V   CM4 et électronique
  Régulation complémentaire     ESP32 et capteurs si nécessaire

Le fonctionnement sur batterie n'est pas prévu. Le télescope étant lourd
et déplacé régulièrement, une rallonge secteur sera utilisée.

### 5.2 Contraintes électriques

Les alimentations devront être dimensionnées après choix des moteurs et
mesure de leur courant.

Prévoir :

-   Protection contre les courts-circuits.
-   Protection contre les inversions de polarité.
-   Convertisseurs suffisamment dimensionnés.
-   Câblage adapté aux courants des moteurs.
-   Gestion correcte des masses et des perturbations électriques.
-   Séparation et découplage appropriés entre alimentation moteur et
    logique.
-   Arrêt d'urgence physique indépendant du logiciel.

L'installation devra être protégée contre l'humidité et les intempéries.
Le matériel électronique ne restera pas dehors durablement.

------------------------------------------------------------------------

## 6. Calcul astronomique et pointage

### 6.1 Informations nécessaires

Le calculateur doit connaître :

-   La latitude de l'observateur.
-   La longitude de l'observateur.
-   La date.
-   L'heure et le fuseau horaire.
-   Les coordonnées célestes de l'objet.
-   La position mécanique actuelle de la monture.

La position GPS et l'heure seront fournies par le téléphone. Le système
devra vérifier la cohérence des données reçues.

### 6.2 Catalogue astronomique

Le catalogue sera stocké localement sur le SSD du CM4.

L'ESP32 serveur ne devra pas héberger le catalogue complet. Il
transmettra les recherches et affichera les résultats fournis par le
CM4.

Le catalogue initial sera limité aux objets les plus lumineux de
l'hémisphère nord.

Catégories prévues :

-   Objets Messier.
-   Planètes.
-   Lune.
-   Étoiles de référence.
-   Objets NGC lumineux.
-   Autres objets éventuellement ajoutés par la suite.

Chaque objet devra comporter au minimum :

-   Identifiant.
-   Nom.
-   Ascension droite.
-   Déclinaison.
-   Type d'objet.
-   Magnitude lorsque disponible.

### 6.3 Informations de pointage

Pour un objet sélectionné, le logiciel devra calculer et afficher :

-   Altitude actuelle.
-   Azimut actuel.
-   Temps estimé avant le passage sous l'horizon.
-   Disponibilité du pointage.

Les objets sous l'horizon devront être signalés comme indisponibles.

### 6.4 Initialisation et alignement

Au démarrage :

1.  Initialisation des cartes et vérification des communications.
2.  Référencement mécanique des axes.
3.  Récupération de la date, de l'heure et de la position géographique.
4.  Initialisation du modèle de monture.
5.  Alignement astronomique.

Le système devra permettre un alignement sur une, deux ou trois étoiles
afin d'estimer la relation entre les coordonnées célestes et les
coordonnées mécaniques.

Une procédure guidée par caméra pourra être ajoutée ultérieurement pour
aider à corriger une erreur de mise en station. Elle n'est pas
obligatoire pour la première version.

### 6.5 Gestion des erreurs de position

Le système doit pouvoir corriger une erreur de positionnement initiale
de l'utilisateur.

La position mécanique issue du référencement Home ne suffit pas à
connaître précisément l'orientation réelle du télescope dans le ciel.
L'alignement sur étoiles et le plate solving serviront à déterminer
cette orientation.

En cas de perte de pas ou d'incohérence détectée :

-   Comparer la position calculée à la position mesurée par caméra.
-   Recalculer l'erreur.
-   Corriger la position si cela reste possible.
-   Signaler une erreur si la position ne peut pas être retrouvée de
    manière fiable.

------------------------------------------------------------------------

## 7. Plate solving et recentrage

### 7.1 Objectif

Le plate solving doit permettre de déterminer les coordonnées célestes
du champ photographié à partir des étoiles visibles.

Il sert à :

-   Vérifier le pointage.
-   Mesurer l'erreur de centrage.
-   Corriger le pointage initial.
-   Mesurer les dérives pendant le suivi.
-   Détecter une incohérence entre la position calculée et le champ
    réel.

### 7.2 Fonctionnement

1.  Acquérir une image RAW.
2.  Conserver l'image originale.
3.  Créer une copie de travail si une conversion ou un prétraitement est
    nécessaire.
4.  Détecter les étoiles.
5.  Effectuer le plate solving.
6.  Obtenir les coordonnées et l'orientation du champ.
7.  Comparer la position mesurée à la position théorique.
8.  Calculer l'erreur sur AD et DEC.
9.  Envoyer les corrections à l'ESP32 moteur.
10. Vérifier le résultat par une nouvelle mesure si nécessaire.

### 7.3 Fréquence

Le plate solving sera effectué périodiquement et aussi fréquemment que
possible, sans saturer le CM4.

Il ne sera pas nécessairement exécuté après chaque pose de 10 secondes.

La fréquence devra être déterminée par les performances mesurées sur le
CM4 et par la précision de suivi obtenue.

### 7.4 Logiciels à évaluer

-   ASTAP.
-   astrometry.net.

Le choix final dépendra du temps de résolution, de la mémoire utilisée,
de la compatibilité avec les images de la Pi Camera V2 et de la facilité
d'intégration.

### 7.5 Suivi sur deux axes

Le système devra mesurer les dérives et pouvoir corriger les deux axes.

-   **AD :** correction de la vitesse de suivi.
-   **DEC :** correction des dérives constatées.

Le suivi sidéral normal repose principalement sur l'axe AD. Les
corrections DEC serviront notamment à compenser les erreurs de mise en
station et les dérives résiduelles.

------------------------------------------------------------------------

## 8. Acquisition photographique

### 8.1 Spécifications

  Paramètre                    Valeur
  ---------------------------- --------------------------------
  Caméra                       Raspberry Pi Camera V2
  Capteur                      Sony IMX219
  Résolution nominale          3280 × 2464
  Format                       RAW Bayer
  Profondeur souhaitée         10 bits
  Durée standard des poses     10 secondes
  Acquisition                  Continue pendant l'observation
  Alignement des images        Non
  Empilement                   Non
  Conservation des originaux   Oui
  Stockage                     SSD USB

La profondeur de 10 bits devra être vérifiée dans la configuration
réelle du pilote et du mode caméra. Les fichiers devront conserver les
données brutes du capteur et les métadonnées utiles.

### 8.2 Enchaînement des poses

Les poses de 10 secondes doivent s'enchaîner automatiquement pendant
l'observation.

Exception : si le télescope n'est plus correctement pointé ou si une
erreur importante est détectée, les acquisitions destinées à
l'observation doivent être suspendues. Le système tente alors de
corriger le pointage. L'acquisition reprend lorsque la cible est de
nouveau dans les limites de centrage définies.

### 8.3 Conservation des images

Les fichiers RAW originaux ne doivent pas être modifiés.

Les opérations de détection d'étoiles et de plate solving doivent
utiliser des données temporaires ou des copies de travail.

Aucun empilement ni alignement automatique des images n'est prévu dans
la V1.

------------------------------------------------------------------------

## 9. Interface web

### 9.1 Principes

L'interface doit être sobre, légère et adaptée aux téléphones.

Elle sera hébergée sur l'ESP32 n°1 et accessible en Wi-Fi local.

### 9.2 Fonctions obligatoires

-   Barre de recherche par nom ou identifiant.
-   Menu déroulant pour les catégories.
-   Affichage de l'objet sélectionné.
-   Affichage de l'altitude.
-   Affichage de l'azimut.
-   Affichage du temps estimé avant le passage sous l'horizon.
-   Indication de la disponibilité du pointage.
-   Bouton de lancement du pointage.
-   État général du système.
-   Messages d'erreur utiles.

### 9.3 Fonctions non prévues dans la V1

-   Carte du ciel interactive.
-   Galerie d'images.
-   Gestion avancée des sessions.
-   Historique détaillé des observations.
-   Interface de traitement photographique.

------------------------------------------------------------------------

## 10. Sécurité et gestion des erreurs

### 10.1 Communications

En cas de perte de communication entre le CM4 et l'ESP32 moteur :

-   L'ESP32 moteur doit arrêter ou interrompre les mouvements de manière
    contrôlée.
-   Le système doit signaler la perte de communication.
-   Aucune nouvelle commande de déplacement ne doit être exécutée tant
    que la communication n'est pas rétablie et l'état vérifié.

En cas de perte de communication avec l'interface web, le suivi déjà
engagé pourra continuer si le CM4 et l'ESP32 moteur restent
opérationnels.

### 10.2 Protection mécanique

Prévoir :

-   Limites logicielles de déplacement.
-   Détection des positions Home.
-   Protection contre les mouvements incompatibles avec les limites
    mécaniques.
-   Arrêt d'urgence physique.
-   Détection des erreurs de référencement.
-   Surveillance des erreurs de communication.

### 10.3 Protection solaire

Le système doit interdire tout pointage susceptible de diriger le
télescope vers le Soleil.

Cette protection devra :

-   Utiliser la position calculée du Soleil.
-   Tenir compte de l'incertitude de pointage.
-   Prévoir une zone d'exclusion avec marge de sécurité.
-   Refuser les commandes dangereuses.
-   Être appliquée aussi aux déplacements automatiques et aux
    corrections.

Cette protection logicielle ne rend pas sûre l'observation directe du
Soleil. Toute observation solaire nécessiterait un équipement et des
procédures spécifiques adaptés.

### 10.4 Redémarrage

Après un redémarrage :

-   Vérifier les composants.
-   Vérifier les communications.
-   Effectuer le référencement mécanique.
-   Réinitialiser l'état de position.
-   Refaire ou vérifier l'alignement astronomique avant un pointage
    précis.

Le système ne doit pas supposer que la position précédente est toujours
correcte.

------------------------------------------------------------------------

## 11. Technologies logicielles à étudier

  Domaine                      Technologie envisagée
  ---------------------------- ------------------------------
  Firmware ESP32               C++ / ESP-IDF
  Interface web                HTML, CSS, JavaScript
  Communication inter-cartes   UART
  Calcul astronomique          ERFA / Astropy à évaluer
  Plate solving                ASTAP ou astrometry.net
  Acquisition caméra           libcamera / Picamera2
  Système CM4                  Raspberry Pi OS Lite 64 bits
  Stockage                     SSD USB
  Catalogue                    Base locale sur SSD

Ces technologies sont des pistes, pas des choix définitifs. Leur
compatibilité avec le CM4 Lite 2 Go et les contraintes de temps réel
devra être vérifiée.

Le CM4 ne dispose pas de Wi-Fi intégré dans la configuration retenue. La
communication réseau avec le téléphone passe donc par l'ESP32 serveur.

------------------------------------------------------------------------

## 12. Protocole de communication

Les communications UART devront être documentées et structurées.

Deux liaisons principales sont prévues :

1.  ESP32 serveur ↔ CM4.
2.  CM4 ↔ ESP32 moteur.

Le protocole devra prévoir au minimum :

-   Identification du type de message.
-   Numéro de séquence ou identifiant de commande.
-   Données utiles.
-   Contrôle d'intégrité, par exemple CRC.
-   Accusé de réception.
-   Codes d'erreur.
-   Détection des commandes expirées.
-   Gestion des pertes de communication.

Les unités devront être explicites. Les coordonnées astronomiques,
angles, vitesses, accélérations et positions moteur ne devront pas être
mélangés sans convention définie.

### 12.1 Exemples de commandes à prévoir

Vers l'ESP32 moteur :

-   Référencer l'axe AD.
-   Référencer l'axe DEC.
-   Déplacer AD vers une position.
-   Déplacer DEC vers une position.
-   Déplacer les deux axes.
-   Régler la vitesse de suivi.
-   Appliquer une correction de suivi.
-   Arrêter les mouvements.
-   Lire l'état des axes.

Depuis l'ESP32 moteur :

-   État des moteurs.
-   Position moteur estimée.
-   État des capteurs Home.
-   État des limites.
-   Mouvement terminé.
-   Erreur de driver.
-   Perte de référencement.
-   Arrêt d'urgence.

Les positions moteur seront des positions estimées à partir des pas
commandés, et non des mesures réelles puisqu'aucun encodeur n'est prévu.

------------------------------------------------------------------------

## 13. Plan de développement

Le développement sera divisé en lots indépendants. Chaque lot devra
disposer de tests et de critères de validation avant de passer au
suivant.

### Lot 1 --- Inventaire et mesures mécaniques

Objectifs :

-   Identifier précisément les deux axes.
-   Mesurer les diamètres et dimensions.
-   Identifier les roulements.
-   Mesurer les jeux mécaniques.
-   Estimer ou mesurer le poids du tube et des éléments mobiles.
-   Vérifier l'équilibrage.
-   Mesurer les débattements mécaniques.
-   Déterminer les emplacements possibles des moteurs et capteurs.

Livrable : dossier mécanique avec mesures et contraintes.

### Lot 2 --- Conception de la motorisation

Objectifs :

-   Calculer le couple nécessaire sur chaque axe.
-   Choisir les moteurs.
-   Choisir les réductions.
-   Concevoir les supports.
-   Définir les capteurs Home.
-   Dimensionner l'alimentation.

Livrable : conception mécanique et électrique de la motorisation.

### Lot 3 --- Firmware ESP32 moteur

Objectifs :

-   Piloter les TMC2209.
-   Générer les signaux STEP/DIR.
-   Gérer les accélérations et décélérations.
-   Référencer les axes.
-   Gérer les limites.
-   Implémenter le protocole UART.
-   Gérer les erreurs et l'arrêt d'urgence.

Livrable : firmware moteur testable indépendamment du CM4.

### Lot 4 --- Calculateur astronomique CM4

Objectifs :

-   Configurer le système.
-   Gérer la date, l'heure et les coordonnées géographiques.
-   Intégrer le catalogue local.
-   Calculer les coordonnées célestes.
-   Calculer altitude et azimut.
-   Convertir les coordonnées en positions de monture.
-   Définir les limites de pointage.

Livrable : service de calcul astronomique avec tests.

### Lot 5 --- Interface web ESP32

Objectifs :

-   Héberger l'interface.
-   Ajouter la recherche.
-   Ajouter les catégories.
-   Afficher les informations de pointage.
-   Transmettre les demandes au CM4.
-   Afficher l'état du système.

Livrable : interface web fonctionnelle.

### Lot 6 --- Pointage GoTo

Objectifs :

-   Initialiser la monture.
-   Effectuer l'alignement sur une, deux ou trois étoiles.
-   Calculer les déplacements.
-   Commander les deux axes.
-   Vérifier la position atteinte.
-   Gérer les objets indisponibles ou dangereux.

Livrable : pointage automatique sans correction caméra avancée.

### Lot 7 --- Caméra et plate solving

Objectifs :

-   Configurer la Pi Camera V2.
-   Acquérir des images RAW.
-   Vérifier la profondeur et le format.
-   Stocker les originaux.
-   Tester ASTAP et astrometry.net.
-   Mesurer les performances sur le CM4.
-   Déterminer l'erreur de pointage à partir du champ.

Livrable : identification astrométrique fonctionnelle.

### Lot 8 --- Suivi astronomique

Objectifs :

-   Implémenter le suivi sidéral.
-   Mesurer périodiquement les dérives.
-   Corriger la vitesse AD.
-   Corriger DEC si nécessaire.
-   Vérifier les corrections par caméra.
-   Suspendre et reprendre les acquisitions selon l'état du centrage.

Livrable : suivi automatique avec correction.

### Lot 9 --- Sécurité et fiabilité

Objectifs :

-   Tester la perte de communication.
-   Tester les capteurs Home.
-   Tester les limites mécaniques.
-   Intégrer la protection solaire.
-   Tester l'arrêt d'urgence.
-   Tester les redémarrages.
-   Vérifier la gestion des erreurs.

Livrable : système sécurisé et récupérable après incident.

### Lot 10 --- Intégration et validation

Objectifs :

-   Tester plusieurs objets célestes.
-   Mesurer la précision de pointage.
-   Mesurer le temps de plate solving.
-   Mesurer la dérive de suivi.
-   Vérifier la continuité des acquisitions.
-   Vérifier l'intégrité des fichiers RAW.
-   Tester des observations prolongées.

Livrable : version intégrée et documentée.

------------------------------------------------------------------------

## 14. Critères de réussite

  Fonction               Résultat attendu
  ---------------------- ------------------------------------------------
  Démarrage              Initialisation autonome des composants
  Référencement          Retour fiable sur Home pour les deux axes
  Catalogue              Recherche et sélection d'un objet
  Calcul astronomique    Coordonnées cohérentes avec date et position
  Alignement             Compensation des erreurs initiales
  GoTo                   Pointage automatique
  Plate solving          Identification du champ photographié
  Recentrage             Correction automatique sur AD et DEC
  Suivi                  Maintien de la cible dans les limites définies
  Acquisition            Poses RAW 10 bits de 10 secondes
  Stockage               Conservation des images originales
  Sécurité solaire       Refus des pointages dangereux
  Fonctionnement local   Utilisation sans Internet

Les valeurs chiffrées de précision, de fréquence de correction et de
temps de résolution devront être définies après les premiers essais.

------------------------------------------------------------------------

## 15. Points restant à mesurer ou décider

  Élément                       État
  ----------------------------- ----------------
  Poids du tube                 À mesurer
  Poids de la monture mobile    À mesurer
  Couple nécessaire sur AD      À calculer
  Couple nécessaire sur DEC     À calculer
  Modèle exact des NEMA 17      À choisir
  Rapport de réduction AD       À déterminer
  Rapport de réduction DEC      À déterminer
  Type de transmission          À déterminer
  Diamètre des axes             À mesurer
  Type et état des roulements   À identifier
  Jeu mécanique                 À mesurer
  Débattement des axes          À mesurer
  Focale réelle                 À vérifier
  Position du foyer             À mesurer
  Adaptateur caméra             À concevoir
  Courant des moteurs           À déterminer
  Alimentation 12 V             À dimensionner
  Convertisseur 5 V             À dimensionner
  Capteurs Home                 À choisir
  Limites physiques             À définir
  Fréquence de plate solving    À mesurer
  Seuil de centrage             À définir
  Précision de pointage cible   À définir

------------------------------------------------------------------------

## 16. Risques techniques principaux

### 16.1 Mécanique

Le poids du télescope et les jeux de la monture peuvent limiter la
précision. C'est actuellement le risque principal.

Mesures prévues :

-   Équilibrage.
-   Réduction adaptée.
-   Réduction du jeu mécanique.
-   Mesure du couple réel.
-   Essais de déplacement avec charge.

### 16.2 Calcul astronomique

La conversion entre coordonnées célestes et positions mécaniques dépend
de la géométrie réelle de la monture et de son alignement.

Mesures prévues :

-   Tests unitaires des calculs.
-   Alignement sur étoiles.
-   Vérification par plate solving.
-   Comparaison entre position théorique et position mesurée.

### 16.3 Performances du CM4

Le CM4 Lite dispose de 2 Go de RAM. Le plate solving peut être coûteux
en CPU et en mémoire.

Mesures prévues :

-   Comparaison ASTAP / astrometry.net.
-   Mesure du temps de résolution.
-   Limitation des traitements simultanés.
-   Conservation des originaux et utilisation de copies de travail.
-   Réglage de la fréquence de vérification.

### 16.4 Caméra et optique

Le montage au foyer primaire nécessite de vérifier le tirage, la mise au
point et le champ obtenu.

Mesures prévues :

-   Essais derrière oculaire.
-   Mesure de la position du foyer.
-   Adaptateur mécanique.
-   Calibration du champ et de l'échelle en secondes d'arc par pixel.

### 16.5 Sécurité solaire

Une erreur de positionnement ne doit pas conduire à un pointage
dangereux vers le Soleil.

Mesures prévues :

-   Zone d'exclusion calculée.
-   Marge tenant compte des erreurs de position.
-   Vérification avant chaque mouvement.
-   Arrêt ou refus des commandes dangereuses.

------------------------------------------------------------------------

## 17. Recommandations de conception

1.  Garder le CM4 comme calculateur central et l'ESP32 moteur comme
    contrôleur temps réel.
2.  Ne pas faire dépendre la précision uniquement du nombre de
    micro-pas.
3.  Mesurer les jeux mécaniques avant de choisir les réductions.
4.  Conserver les images RAW originales intactes.
5.  Effectuer les traitements du plate solving sur des copies
    temporaires.
6.  Tester chaque composant indépendamment avant l'intégration.
7.  Prévoir des protocoles UART documentés avec accusés de réception et
    gestion des erreurs.
8.  Ne pas considérer les positions calculées des moteurs comme des
    mesures réelles en l'absence d'encodeurs.
9.  Prévoir des limites physiques et un arrêt d'urgence indépendants du
    logiciel.
10. Ne pas valider définitivement les NEMA 17 avant le calcul des
    couples nécessaires.

------------------------------------------------------------------------

## 18. Décisions de référence

Les décisions suivantes constituent la base de la V1 :

-   Télescope Newton de 200 mm.
-   Focale estimée à 1500 mm, à vérifier.
-   Monture équatoriale à fourche artisanale.
-   Deux axes motorisés AD et DEC.
-   Deux NEMA 17 envisagés, avec deux TMC2209.
-   Réductions mécaniques à dimensionner.
-   Référencement par capteurs Home.
-   Pas d'encodeurs dans la première version.
-   Téléphone fournissant position, date et heure.
-   ESP32 n°1 hébergeant l'interface web.
-   CM4 Lite 2 Go sans Wi-Fi comme calculateur central.
-   ESP32 n°2 contrôlant les moteurs.
-   Pi Camera V2 pour le pointage et l'acquisition.
-   Poses RAW 10 bits de 10 secondes.
-   Acquisition continue pendant l'observation, suspendue si le pointage
    devient incorrect.
-   Plate solving périodique aussi fréquent que les performances le
    permettent.
-   Correction automatique sur AD et DEC.
-   Catalogue local sur SSD, limité initialement aux objets lumineux de
    l'hémisphère nord.
-   Stockage des images originales sur SSD USB.
-   Fonctionnement sans Internet.
-   Alimentation secteur avec distribution 12 V et conversion 5 V.
-   Protection solaire obligatoire.
-   Pas d'alignement ni d'empilement automatique des photographies dans
    la V1.

------------------------------------------------------------------------

**Fin du cahier des charges technique V1.**

Ce document définit les fonctions et l'architecture générale. Il ne
constitue pas encore un dossier de fabrication : les dimensions,
couples, rapports de réduction, courants et seuils de précision devront
être établis à partir des mesures réelles du télescope.
