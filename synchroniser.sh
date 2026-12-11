#!/bin/sh
# Recopie dans ce dépôt le code des réseaux, depuis leurs dépôts de travail clonés à côté :
#   ../lorawan  ../projet_rt908_zigbee  ../openthread
# La plateforme (collecteur, API, dashboard, broker) vit directement dans ce dépôt.
# Seuls les fichiers suivis par git sont copiés (pas de .env, de volumes, ...),
# dans leur version actuelle sur disque.
#
#   ./synchroniser.sh && git status

set -eu
cd "$(dirname "$0")"
SOURCE=..

# copier <dépôt> <dossier cible> [motif à exclure]
copier() {
    rm -rf "$2"
    mkdir -p "$2"
    git -C "$SOURCE/$1" ls-files | grep -v -E "${3:-^$}" | while read -r f; do
        [ -f "$SOURCE/$1/$f" ] || continue   # supprimé mais pas encore commité
        mkdir -p "$2/$(dirname "$f")"
        cp "$SOURCE/$1/$f" "$2/$f"
    done
    echo "$1 -> $2"
}

# réseaux : seulement ce que le compose de la plateforme utilise, plus la doc
copier lorawan lorawan
copier projet_rt908_zigbee zigbee '^(docker-compose.yml|mosquitto/|\.env\.example|tp\.md|rapport/)|\.DS_Store$'
copier openthread thread '^(docker-compose.yml|docker/|\.env\.example|rapport/)'

