# syntax=docker/dockerfile:1
#
# Image du reseau Thread simule (TP IoT RT908).
#
# Etage 1 (build) : compile OpenThread en mode "simulation" — la radio est
#   remplacee par des paquets UDP multicast, envoyes sur l'interface choisie par
#   -L : les noeuds, chacun dans son conteneur, forment un vrai maillage
#   IPv6/6LoWPAN sur un reseau Docker, sans materiel ni simulateur central.
#   Le routeur de bordure est compile comme sur un vrai OTBR : ot-cli POSIX
#   (pile Thread sur Linux, interface wpan0) + ot-rcp, le firmware radio, ici
#   en version simulee branchee sur la meme radio virtuelle.
#   Le patch kMaxBufferSize est indispensable : la CLI limite le contenu d'une
#   ressource CoAP a 15 octets, le JSON du capteur en fait ~69.
#
# Etage 2 (runtime) : image minimale (python + paho-mqtt + aiocoap + les binaires).
#   Les sources et la chaine de compilation ne sont pas embarquees.

ARG OT_REPO=https://github.com/openthread/openthread.git
# Commit epingle = celui qui a ete teste sur l'hote (v2026.09.0-35-g22cc9c363).
ARG OT_SHA=22cc9c363224b0fa6fe4dcc9befe732aacae27d0

# ---------------------------------------------------------------------------
FROM ubuntu:24.04 AS build

ARG OT_REPO
ARG OT_SHA

RUN apt-get update && apt-get install -y --no-install-recommends \
        git ca-certificates build-essential cmake ninja-build \
        autoconf automake libtool pkg-config python3 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src
# Un seul commit, pas tout l'historique : build plus court et reproductible.
RUN git init -q openthread \
    && cd openthread \
    && git remote add origin "${OT_REPO}" \
    && git fetch -q --depth 1 origin "${OT_SHA}" \
    && git checkout -q FETCH_HEAD \
    && git submodule update -q --init --recursive --depth 1

# Patch : tampon de debug de la CLI trop court pour le JSON du capteur.
RUN sed -i \
        's/static constexpr uint16_t kMaxBufferSize = 16;/static constexpr uint16_t kMaxBufferSize = 256; \/\/ [TP-RT908] JSON capteur (69 octets)/' \
        /src/openthread/src/cli/cli_coap.hpp \
    && grep -q "kMaxBufferSize = 256" /src/openthread/src/cli/cli_coap.hpp

WORKDIR /src/openthread
# Seuls les executables utiles : ot-cli-ftd (Leader/routeur), ot-cli-mtd
# (enfant), ot-rcp (radio du routeur de bordure) et ot-cli POSIX (routeur de
# bordure). Compiler tout OpenThread prendrait beaucoup plus long.
RUN OT_CMAKE_NINJA_TARGET="ot-cli-ftd ot-cli-mtd ot-rcp" ./script/cmake-build simulation
RUN OT_CMAKE_NINJA_TARGET="ot-cli" ./script/cmake-build posix -DOT_PLATFORM_NETIF=ON

# ---------------------------------------------------------------------------
FROM ubuntu:24.04

RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-venv iproute2 iputils-ping \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir paho-mqtt==2.2.0 aiocoap==0.4.17

COPY --from=build \
     /src/openthread/build/simulation/examples/apps/cli/ot-cli-ftd \
     /opt/ot/bin/ot-cli-ftd
COPY --from=build \
     /src/openthread/build/simulation/examples/apps/cli/ot-cli-mtd \
     /opt/ot/bin/ot-cli-mtd
COPY --from=build \
     /src/openthread/build/simulation/examples/apps/ncp/ot-rcp \
     /opt/ot/bin/ot-rcp
COPY --from=build \
     /src/openthread/build/posix/src/posix/ot-cli \
     /opt/ot/bin/ot-cli

# Une seule image pour tous les noeuds : un conteneur par noeud. Le routeur de
# bordure lance routeur.py (commande par defaut), un capteur lance capteur.py.
COPY routeur.py capteur.py /app/
COPY threadnet /app/threadnet

# L'etat du noeud (flash simulee, journaux de la CLI) va dans son volume.
ENV OT_BIN_DIR=/opt/ot/bin \
    THREAD_STATE_DIR=/app/state \
    PYTHONUNBUFFERED=1

WORKDIR /app
CMD ["/opt/venv/bin/python", "/app/routeur.py"]
