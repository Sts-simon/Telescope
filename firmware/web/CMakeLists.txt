# ESP32 n°1 — nœud web (point d'accès Wi-Fi + relais UART vers le CM4).
#
# Construction :
#   cd firmware/web
#   idf.py set-target esp32
#   idf.py menuconfig        # menu « Web node » : SSID, mot de passe, GPIO
#   idf.py build flash monitor
#
# L'interface web (répertoire web/ à la racine du dépôt) est embarquée dans
# l'application : le nœud n'a besoin d'aucun système de fichiers ni d'Internet.
cmake_minimum_required(VERSION 3.16)

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(web_node)
