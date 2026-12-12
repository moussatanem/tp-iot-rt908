# TP IoT RT908 — Supervision multi-réseaux

Supervision de capteurs IoT répartis sur trois réseaux simulés (LoRaWAN, Zigbee,
Thread), sans matériel : tout tourne dans Docker.

> **État actuel : tranche Thread + broker MQTT.** Les réseaux LoRaWAN et Zigbee,
> le collecteur, l'API d'interrogation et le tableau de bord sont prévus mais pas
> encore intégrés (voir la section [Limites](#limites)).

## Ce que fait cette tranche

- **Broker Mosquitto** central, en **TLS uniquement** (8883, CA créée au premier
  démarrage), avec authentification obligatoire, ACL par topic, persistance,
  messages retenus et sessions persistantes.
- **Réseau Thread réel** : pile OpenThread compilée en mode `simulation`
  (radio virtuelle UDP), avec **4 capteurs** (1 Leader + 1 routeur + 2 objets
  terminaux, dont un objet terminal endormi / SED) et **1 routeur de bordure**
  (nœud 5).
- **Un vrai routeur de bordure** : le nœud 5 est `ot-cli` en version POSIX, qui
  pilote un RCP simulé (`ot-rcp`), comme un OTBR. Il crée l'interface `wpan0`
  dans le Linux du conteneur, annonce le **préfixe OMR** `fd11:22::/64` (chaque
  nœud s'y donne une adresse par SLAAC) et **route les paquets IPv6** entre le
  maillage et Linux. Le noyau route ensuite vers le réseau `iot-thread` (IPv6).
- **Les mesures traversent le maillage** : toutes les 4 s, chaque capteur envoie
  un `POST` CoAP confirmable vers `/measure`, à l'adresse OMR du routeur de
  bordure. Le serveur CoAP est un programme Linux (aiocoap) sur l'hôte du
  routeur de bordure : il ne publie que ce qu'il a reçu, après validation,
  dédoublonnage par numéro de séquence et ajout de la qualité de liaison (RSSI
  moyen, LQ 0-3, lus chez le parent ou le voisin du capteur).
- Chaque capteur expose aussi la ressource **CoAP `/sensor` sur IPv6**, interrogée
  à la demande par `GET` confirmable depuis l'hôte du routeur de bordure, à son
  **adresse OMR**. Les mesures sont publiées sous l'**ML-EID**, l'identifiant stable.
- Preuve du routage, depuis un autre conteneur du réseau `iot-thread` :

  ```sh
  BR=$(docker inspect tpiot-thread-1 --format '{{(index .NetworkSettings.Networks "tpiot_iot-thread").GlobalIPv6Address}}')
  docker run --rm --network tpiot_iot-thread --cap-add NET_ADMIN tpiot-thread \
    sh -c "ip -6 route add fd11:22::/64 via $BR && ping -6 -c3 <adresse OMR d'un capteur>"
  ```
- Interrogations à la demande comme une vraie passerelle : session MQTT 5
  persistante, durée de vie des demandes, PUBACK après enregistrement, reprise
  après un redémarrage (`interrogations.json` dans le volume).
- **Scénarios de démonstration** exécutés au premier démarrage (`THREAD_DEMOS`) :
  rejet d'une mesure hors plage, interrogation CoAP des capteurs, arrêt puis
  retour du nœud 4, interrogation du nœud endormi (SED). Le redémarrage du broker et le LWT
  sont des mécanismes en place, à démontrer manuellement.

## Prérequis

- Docker Engine + Docker Compose v2 (`docker compose`).
- Rien d'autre : Python, OpenThread et paho-mqtt sont dans l'image.

## Démarrage

```bash
docker compose up -d --build
```

Le premier build compile OpenThread (environ **4 minutes**). Le maillage se forme
seul, la démonstration CoAP s'exécute, puis `nodes.json` est écrit et le service
`thread` passe **healthy**.

Aucun mot de passe par défaut : au premier démarrage, le broker génère un mot de
passe **aléatoire** dans le volume `mqtt-secrets`, partagé en lecture seule avec
le pilote Thread. Il est réutilisé aux démarrages suivants et effacé par
`docker compose down -v`.

Pour imposer son propre mot de passe (facultatif), le fichier `.env` reste
**local** : il est ignoré par Git et n'est jamais envoyé sur le dépôt.

```bash
cp .env.example .env
# remplir MQTT_PASS dans .env
docker compose up -d
```

Lire le mot de passe généré :

```bash
docker compose exec mosquitto cat /secrets/mqtt_pass
```

## Vérifications

```bash
docker compose ps                 # mosquitto et thread doivent être healthy
docker compose logs -f thread     # formation du maillage, démo CoAP, publications
docker compose exec thread cat /app/state/nodes.json

# flux MQTT en TLS (mot de passe et CA lus dans le volume du conteneur,
# donc rien à taper ni à exposer sur l'hôte)
docker compose exec mosquitto sh -c 'mosquitto_sub -h localhost -p 8883 --cafile /secrets/ca.crt -u "$MQTT_USER" -P "$(cat /secrets/mqtt_pass)" -t "tpiot/#" -v'
```

On doit voir 4 topics `tpiot/site/thread/up/<ML-EID>` toutes les 4 s, 4 topics
`tpiot/site/node/<ML-EID>/status` à `online`, et `tpiot/site/thread/driver/status`
à `online`.

## Topics MQTT

| Topic | QoS | Retenu | Rôle |
|---|---|---|---|
| `tpiot/site/thread/up/<ML-EID>` | 1 | non | mesures au format commun |
| `tpiot/site/thread/stats` | 1 | oui | compteurs received / rejected / duplicates |
| `tpiot/site/node/<ML-EID>/status` | 1 | oui | état du nœud (`online`/`offline`, publié explicitement) |
| `tpiot/site/thread/driver/status` | 1 | oui | état du pilote, LWT `offline` si le conteneur meurt |
| `tpiot/site/internal/#` | 1 | non | journal interne / healthcheck |

L'ACL n'autorise le compte `tpiot` qu'à **écrire** sur les topics du pilote
Thread ; la lecture de `tpiot/#` reste ouverte pour le diagnostic local.

## Structure du dépôt

```
docker-compose.yml          broker + réseau Thread
.env.example                modèle de configuration (sans secret)
thread/
  thread_driver.py          point d'entrée du pilote
  threadnet/                réseau, nœuds, CoAP, capteurs, MQTT, scénarios
  Dockerfile                build OpenThread (simulation) + runtime minimal
docker/mosquitto/           mosquitto.conf, ACL, entrypoint (mot de passe)
docs/                       architecture, tutoriels, mesures
rapport/                    rapport de TP
```

Le clone OpenThread n'est **pas** versionné : l'image le récupère depuis GitHub
au build, à un commit épinglé.

## Arrêt et remise à zéro

```bash
docker compose down        # arrêt, état conservé (mêmes ML-EID)
docker compose down -v     # efface volumes : nouveau dataset, nouveaux ML-EID
```

## Sécurité

- Aucun secret dans le dépôt : `.env` est ignoré, `.env.example` sert de modèle.
- Aucun mot de passe par défaut : aléatoire au premier démarrage, ou fixé via `.env`.
- ACL par topic, authentification obligatoire du broker.
- MQTT en TLS : le pilote vérifie le certificat du broker avec la CA du projet
  avant d'envoyer son mot de passe. La clé de la CA reste dans le volume `mqtt-pki`,
  monté par le broker seul.
- Maillage chiffré par Thread (clé réseau du dataset, AES-CCM au niveau MAC).
- Non protégé : pas de DTLS sur CoAP (la couche MAC Thread chiffre déjà chaque
  trame), pas de certificat client MQTT, images Docker non durcies.

## Limites

Non intégré à ce stade : LoRaWAN (ChirpStack) et Zigbee, collecteur, stockage
historique, dédoublonnage applicatif, API d'interrogation unifiée et tableau de
bord. Détail de l'architecture cible et des choix : `docs/architecture.md` et
`rapport/rapport-tp-iot.md`.

## Documentation

- `docs/architecture.md` — architecture et justifications
- `docs/thread-reseau.md` — maillage, Docker, MQTT, mesures
- `docs/thread-coap.md` — ressource CoAP, interrogation, expiration
- `docs/tutoriel-thread.md` — tutoriel pas à pas
- `docs/environnement-wsl.md` — environnement de développement
