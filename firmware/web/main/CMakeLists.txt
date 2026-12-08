# Composant principal du nœud web.
#
# Les sources partagées (firmware/common/tsp1.c) et le cœur portable
# (firmware/web/core/webnode.c) sont référencés par chemin absolu : ils ne
# vivent pas dans le répertoire du composant, mais restent compilés dans la
# même unité applicative (aucune bibliothèque à partager).
set(WEBNODE_ROOT "${CMAKE_CURRENT_LIST_DIR}/../..")
set(WEBNODE_WEB_DIR "${WEBNODE_ROOT}/../../web" CACHE PATH
    "Répertoire de l'interface web embarquée (index.html, app.js, style.css)")

if(NOT EXISTS "${WEBNODE_WEB_DIR}/index.html")
    message(FATAL_ERROR
        "Interface web absente : ${WEBNODE_WEB_DIR}/index.html introuvable. "
        "Construire depuis un dépôt complet (le répertoire web/ est à la racine).")
endif()

idf_component_register(
    SRCS
        "main.c"
        "${WEBNODE_ROOT}/web/core/webnode.c"
        "${WEBNODE_ROOT}/common/tsp1.c"
    INCLUDE_DIRS
        "."
        "${WEBNODE_ROOT}/web/core"
        "${WEBNODE_ROOT}/common"
    EMBED_FILES
        "${WEBNODE_WEB_DIR}/index.html"
        "${WEBNODE_WEB_DIR}/app.js"
        "${WEBNODE_WEB_DIR}/style.css"
    REQUIRES
        esp_http_server
        esp_wifi
        nvs_flash
        driver
        esp_timer
)
