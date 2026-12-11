# Notes perso — partie Thread du TP IoT

> **Document personnel, à ne pas rendre.** Il explique ce qui est installé sur
> la machine, pourquoi, et comment tout s'emboîte. Les documents destinés au
> prof sont `docs/architecture.md`, `docs/environnement-wsl.md` et
> `rapport/rapport-tp-iot.md`.
>
> Pour la **construction pas à pas** (chaque commande et chaque ligne de code
> expliquées), voir `docs/tutoriel-thread.md`.

---

## 1. Le TP en une page

Le sujet demande une plateforme qui supervise des capteurs sur **trois réseaux
simulés** (LoRaWAN, Zigbee, Thread), démarrée par `docker compose up`, sans
matériel et sans service externe. Pour chaque réseau : au moins 3 nœuds qui
émettent des mesures périodiques, un broker MQTT qui distribue, un modèle de
données commun, une API d'interrogation d'un nœud, un dashboard, et des
scénarios de robustesse démontrés en vidéo.

Ta part, c'est **Thread**. Ce que le sujet impose précisément pour Thread :

| Exigence | Où c'est traité |
|---|---|
| Pile OpenThread en mode simulation (ou OTNS) | §3 — pile `simulation`, CLI |
| ≥ 1 Leader, 1 routeur, 2 objets terminaux | §3 — 4 nœuds, rôles vérifiés |
| Ressource CoAP sur IPv6 par nœud | §3 — `/sensor` sur chaque nœud |
| Interrogation = GET CoAP | §4 — `coap get ... con` |
| Adresse **stable** pour interroger | §3 — ML-EID, jamais le RLOC16 |
| Mesures périodiques, horodatées, conservées | §5 — publication MQTT |
| Repli autorisé si la pile ne s'intègre pas | pas nécessaire : la pile tourne |

---

## 2. Ce qui est installé, et pourquoi

### 2.1 Sur la machine (WSL2 Ubuntu 24.04)

| Outil | Version | À quoi ça sert | Pourquoi celui-là |
|---|---|---|---|
| Docker Engine + Compose | Compose v5.7.0 | faire tourner la plateforme finale | imposé par le sujet (« machine avec Docker uniquement ») |
| `gcc` / `g++` / `make` | GCC 13.3 | compiler OpenThread | OpenThread est du C++ ; sans compilateur, pas de nœuds |
| `cmake` + `ninja` | 3.28.3 / 1.11.1 | système de build d'OpenThread | `script/cmake-build` s'appuie dessus |
| `autoconf`, `automake`, `libtoolize`, `patch` | — | dépendances du build | utilisés par les scripts d'OpenThread |
| Go | 1.22.2 | compiler OTNS | OTNS est écrit en Go — **plus utilisé** (voir §3.4) |
| venv `~/venvs/tp-iot` | — | isoler les bibliothèques Python du TP | évite de polluer le Python système |
| ↳ `aiocoap` | 0.4.17 | client/serveur CoAP en Python | prévu pour le service d'interrogation de la plateforme |
| ↳ `paho-mqtt` | 2.2.0 | client MQTT | c'est lui qui publie les mesures (§5) |
| `libcoap3-bin` | 4.3.4 | `coap-client-notls` pour tester CoAP à la main | Debian ne fournit pas de `coap-client` nu : les binaires sont suffixés par le backend TLS |
| `mosquitto-clients` | — | `mosquitto_sub` / `mosquitto_pub` pour espionner le broker | debug uniquement |
| `tcpdump`, `jq`, `socat` | — | captures et confort | debug uniquement |
| `.wslconfig` | `memory=6GB`, `swap=4GB` | plafond mémoire de la VM WSL2 | la machine a 7,2 Go : le défaut (50 %) ne suffira pas pour ChirpStack + Postgres + Redis + maillage |

### 2.2 Ce qui n'est **pas** installé, volontairement

- **Mosquitto (le broker)** : il tourne dans un conteneur (§6). L'installer
  nativement créerait deux sources de vérité et deux configurations à maintenir.
- **ChirpStack, PostgreSQL, Redis** : fournis par les images Docker officielles.
- **Wireshark** : l'interface graphique s'utilise côté Windows ; dans WSL,
  `tcpdump` suffit.

### 2.3 Ce qui a été installé pendant cette session

- **`amqtt` dans `/tmp/mqttbroker`** : un broker MQTT jetable, uniquement pour
  tester la publication de bout en bout avant que Mosquitto ne soit
  conteneurisé. Ce n'est **pas** une dépendance du projet : `rm -rf
  /tmp/mqttbroker` quand tu veux. Le vrai broker est le conteneur
  `eclipse-mosquitto` (§6).
- **Rien sur l'hôte pour Docker** : l'image `tpiot-thread` embarque son propre
  Python, son venv et `paho-mqtt`. C'est justement l'intérêt : la machine hôte
  n'a plus besoin de `~/venvs/tp-iot` ni des binaires compilés pour lancer le
  réseau.
- Rien d'autre : `paho-mqtt` était déjà dans le venv.

### 2.4 Les sources et les binaires

| Chemin | Contenu | Rôle |
|---|---|---|
| `~/src/ot-ns/` | dépôt OTNS + sous-module `openthread/` | **sert maintenant uniquement de dépôt de sources** pour compiler OpenThread |
| `~/src/ot-ns/openthread/build/simulation/examples/apps/cli/ot-cli-ftd` | 82 Mo | nœud « Full Thread Device » (peut être Leader/routeur) |
| `.../ot-cli-mtd` | 64 Mo | nœud « Minimal Thread Device » (reste enfant) |
| `~/src/thread/` | pilote + docs + logs | ton dossier de travail Thread |
| `/mnt/c/.../RT908/openthread/` | clone de référence d'OpenThread | lecture seule, **sans le patch** (voir §9) |

---

## 3. Comment le réseau Thread fonctionne

### 3.1 Les quatre nœuds

```
      [n2 Router, RLOC16 9c00]~~~~[n1 Leader, RLOC16 c800]
           |                          |
      [n3 child, 9c01]           [n4 child, 9c02]
```

- **Leader** : celui qui a créé la partition. Il distribue le dataset et
  attribue les adresses de routage. Il n'est pas « maître » : si on l'éteint,
  un routeur prend le relais.
- **Router** : relaie le trafic des autres nœuds.
- **Child** (MTD) : rattaché à un parent, ne route pas. C'est le rôle des
  « objets terminaux » du sujet.

Les deux FTD peuvent brièvement s'élire chacun Leader au démarrage : c'est la
fusion de partitions MLE, pas une panne.

### 3.2 Radio simulée : comment 4 processus forment un réseau

La plateforme `simulation` d'OpenThread remplace la radio par des **paquets UDP
sur localhost** : chaque nœud écoute sur `port = base + NodeId`. Aucun matériel,
aucun simulateur central, aucun socket spécial. C'est pour ça que 4 processus
suffisent à faire un vrai maillage 6LoWPAN.

C'est aussi pourquoi on n'utilise **pas** les binaires `ot-rfsim` (ceux d'OTNS) :
ils exigent un socket Unix fourni par le dispatcher OTNS et ne savent pas
former un réseau seuls.

### 3.3 Dataset, ML-EID, RLOC16 : les trois notions à ne pas confondre

| Notion | Ce que c'est | Change quand ? |
|---|---|---|
| **Dataset** | les paramètres du réseau : canal, PAN ID, clé réseau, nom, PSKc | jamais, une fois figé dans `dataset.txt` |
| **RLOC16** | adresse de **routage** sur 16 bits (`c800`, `9c01`…) | à chaque changement de topologie |
| **ML-EID** | adresse IPv6 **stable** dérivée de l'interface (`fd2a:…:4e8c`) | jamais pour un même nœud |

Conséquence pratique : on interroge **toujours** le ML-EID. Le RLOC16 sert
seulement à lire la topologie (un enfant porte l'identifiant de son parent + 1).

Le flash de chaque nœud est conservé dans `run/nodeN/tmp/0_N.flash` : c'est ce
qui rend le ML-EID identique d'une relance à l'autre. Si tu supprimes `run/`,
tu obtiens de nouveaux ML-EID.

### 3.4 Pourquoi OTNS a été abandonné

OTNS est un simulateur graphique (interface web sur `localhost:8997`). Il
demande un dispatcher à socket Unix **et** un `grpcwebproxy` pour afficher la
page. Il ne montre pas les processus du pilote (domaine radio différent) : il
montre « la même pile », pas « ton réseau ». Pour le sujet, il n'apporte rien
que `nodes.json` et `logs/driver.log` ne donnent pas déjà. Décision : CLI seule.

### 3.5 CoAP : la ressource `/sensor`

Chaque nœud lance `coap start` puis `coap resource sensor`. La ressource répond
**automatiquement** avec le contenu du dernier `coap set` — il n'existe pas de
commande `coap response` dans cette CLI. Le driver rafraîchit donc ce contenu
toutes les 4 s.

Deux comportements à connaître :

1. **Le payload s'affiche en hexadécimal côté client** (`with payload: 7b22…`) :
   le driver décode l'hex en UTF-8 pour relire le JSON.
2. **La CLI limite le contenu à 15 octets** (`kMaxBufferSize = 16`) : le JSON
   du capteur fait ~69 octets, d'où le patch à 256 (§9).

---

## 4. Comment le pilote fonctionne (`thread_driver.py`)

Il fait tout sans intervention, dans cet ordre :

1. **Leader** : démarre le nœud 1. Si `dataset.txt` existe, il le recharge ;
   sinon il en crée un (`dataset init new` + `commit active`) et le sauvegarde.
2. **Injection du dataset** dans les 4 nœuds (`dataset set active <hex>`), puis
   relecture (`dataset active -x`) pour vérifier l'égalité octet par octet.
3. **`ifconfig up` + `thread start`** sur chacun.
4. **Attente des états** (`leader`, `router`, `child`, `child`), poll toutes les
   3 s, jusqu'à 240 s.
5. **Inventaire** : `rloc16` + `ipaddr` → ML-EID (l'adresse `fd…` qui ne
   contient pas `0:ff:fe00:`, motif des RLOC/ALOC). Écrit `nodes.json`.
6. **CoAP** : `coap start` + `coap resource sensor` sur les 4 nœuds, puis
   publication MQTT (§5) et rafraîchissement du JSON toutes les 4 s.
7. **Démo** : 3 GET successifs, un GET vers chaque nœud, puis arrêt du nœud 4 →
   GET → expiration → recréation → GET OK.
8. **`signal.pause()`** : le réseau reste en fonction jusqu'à Ctrl-C.

### 4.1 Le détail qui coûte une heure si on l'ignore

La CLI OpenThread écrit son invite `> ` **sans retour à la ligne**. Un
`readline()` dessus bloque indéfiniment. Le pilote lit donc par blocs
(`os.read` + `select`) dans un thread lecteur par nœud, et découpe lui-même les
lignes. Toute commande est ensuite une attente de `Done` ou `Error …` dans une
file.

### 4.2 Le modèle capteur

Marche aléatoire bornée + sinus lent, plages du sujet (temp −40..60 °C,
humidité 0..100 %, pression 900..1100 hPa, batterie 0..100 %). Il est généré
**côté driver**, pas dans le nœud : la CLI ne sait pas faire de capteur. C'est
assumé et documenté — en production, ce serait le firmware du capteur.

---

## 5. Le MQTT (ce qui a été ajouté)

### 5.1 À quoi ça sert

Sans MQTT, le réseau Thread est une démonstration isolée : personne ne voit ses
mesures. La publication MQTT est le **point de raccordement** au reste de la
plateforme : le collecteur s'abonne, valide, stocke, et le dashboard affiche.
C'est aussi ce qui rend le scénario « arrêt d'un nœud » démontrable côté
plateforme (topic d'état).

### 5.2 Les deux topics

| Topic | Contenu | QoS | Retenu |
|---|---|---|---|
| `tpiot/site/thread/up/<ML-EID>` | une mesure au format du modèle commun | 1 | non |
| `tpiot/site/node/<ML-EID>/status` | `online` / `offline` | 1 | **oui** |

Payload d'une mesure :

```json
{"network":"thread",
 "node_id":"fd2a:27c:24f6:7000:b4f9:fdf2:5823:4e8c",
 "timestamp":"2026-11-17T08:23:38.903Z",
 "metrics":{"temperature":23.8,"humidity":53.2,"pressure":1014.7,"battery":88.4},
 "seq":1}
```

Pourquoi ces choix :

- **QoS 1** (« au moins une fois ») : une mesure perdue troue l'historique ;
  QoS 2 quadruple les échanges pour un gain nul puisque le dédoublonnage est de
  toute façon exigé par le sujet.
- **`seq` par nœud** : c'est la clé qui permet au collecteur de repérer les
  doublons (QoS 1 en tolère) et les trous.
- **`node_id` = ML-EID** : adresse stable, donc l'identifiant ne change pas
  quand la topologie bouge.
- **Statut retenu** : un dashboard qui se connecte après coup voit l'état
  immédiatement, sans attendre le prochain message.
- **Pas de `link_quality`** : la CLI n'expose pas de RSSI exploitable pour un
  enfant. Le champ est optionnel dans le modèle commun.

### 5.3 Le pilote ne dépend pas du broker

C'est le point important pour la démo : si Mosquitto est absent, la connexion
est retentée en arrière-plan (1 s → 30 s) et **le réseau Thread continue**. Le
maillage et le CoAP restent démontrables sans plateforme.

Vérifié en conditions réelles : broker coupé → `MQTT: deconnecte`, broker
relancé → `MQTT: connecte`, et la publication reprend seule (220 mesures
reçues après la reprise, sans redémarrer le pilote). C'est exactement le
scénario « redémarrage du broker » du sujet.

### 5.4 Réglage sans toucher au code

| Variable | Défaut | Rôle |
|---|---|---|
| `MQTT_HOST` | `127.0.0.1` | hôte du broker (le conteneur passe `mosquitto`) |
| `MQTT_PORT` | `1883` | port |
| `MQTT_USER` / `MQTT_PASS` | vide | authentification (exigée par le sujet) |
| `MQTT_PREFIX` | `tpiot/site` | racine des topics |
| `MQTT_ENABLED` | `1` | `0` coupe la publication |

### 5.5 Vérifier à la main

```bash
# 1. un broker (le vrai sera le conteneur ; ici un jetable)
/tmp/mqttbroker/bin/amqtt &

# 2. espionner
mosquitto_sub -h 127.0.0.1 -t 'tpiot/#' -v

# 3. lancer le réseau
~/src/thread/start-thread.sh
```

Tu dois voir 4 topics `.../thread/up/...` toutes les 4 s et 4 topics
`.../status` avec `online`.

---

## 6. Docker, expliqué en détail

C'est la partie qui change le plus ta façon de travailler : avant, tu lançais
un script sur ta machine et les nœuds étaient des processus visibles dans
`ps`. Maintenant, tout tourne dans deux conteneurs et tu pilotes avec
`docker compose`.

### 6.1 Pourquoi Docker, concrètement

Trois raisons, dans l'ordre d'importance pour le TP :

1. **Le sujet l'impose** (« machine avec Docker uniquement »). Le prof doit
   pouvoir faire `docker compose up` et voir la plateforme tourner, sans
   installer GCC, CMake, un venv Python ni compiler OpenThread pendant 15 min.
2. **La reproductibilité.** Ton build OpenThread dépend de ton commit, de ta
   version de GCC, de tes sous-modules. L'image fige tout ça : le même
   `Dockerfile` produit le même binaire ailleurs.
3. **Les scénarios de robustesse deviennent démontrables.** « Redémarrage du
   broker », « arrêt d'un nœud » : ce sont des `docker compose restart` et
   `docker compose stop`, pas des manipulations fragiles.

Ce que ça t'enlève : plus besoin de `~/venvs/tp-iot` ni des binaires compilés
dans `~/src/ot-ns/openthread/build/` pour lancer le réseau. Le conteneur a son
propre Python et ses propres binaires. Ces fichiers restent utiles pour
comprendre et bricoler, pas pour exécuter.

### 6.2 Les quatre notions, appliquées à ton TP

| Notion | Définition | Dans ton TP |
|---|---|---|
| **Image** | un disque figé, en lecture seule : système + programmes | `tpiot-thread:latest` (427 Mo) et `eclipse-mosquitto:2` |
| **Conteneur** | un processus lancé depuis une image, avec une couche inscriptible par-dessus | `tpiot-thread-1` (les 4 nœuds) et `tpiot-mosquitto-1` (le broker) |
| **Volume** | un dossier géré par Docker, qui survit à la suppression du conteneur | `thread-state` (dataset + flash + logs) et `mosquitto-data` (messages retenus) |
| **Réseau** | un réseau virtuel où les conteneurs se joignent **par leur nom** | `iot-thread` et `iot-backbone` ; `thread` joint le broker par `mosquitto` |

Le point qui surprend : **un conteneur ne voit pas le système de fichiers de
l'hôte**. Ton `~/src/thread/dataset.txt` n'existe pas dans le conteneur. C'est
pour ça que l'état vit dans un volume, et que le pilote lit ses chemins dans
des variables d'environnement (`OT_BIN_DIR`, `THREAD_STATE_DIR`).

Deuxième point : **un conteneur n'a pas d'adresse stable**. On ne dit jamais
`192.168.x.y`, on dit `mosquitto` — Docker résout le nom vers l'IP du
conteneur, quelle qu'elle soit.

### 6.3 Les fichiers, et qui fait quoi

```
RT908/
├── docker-compose.yml              ← la description des 2 services
├── .env                            ← tes mots de passe (git-ignoré)
├── .env.example                    ← le patron à copier
├── thread/
│   ├── Dockerfile                  ← comment construire l'image du réseau
│   ├── thread_driver.py            ← le pilote (copie de ~/src/thread)
│   └── .dockerignore               ← ce qu'on n'envoie pas au build
└── docker/mosquitto/
    ├── mosquitto.conf              ← auth obligatoire, ACL, persistance
    ├── acl                         ← qui a le droit de lire/écrire quoi
    └── entrypoint.sh               ← crée le fichier de mots de passe au démarrage
```

### 6.4 Le Dockerfile, ligne par ligne

Un **build multi-étapes**, c'est-à-dire deux `FROM` dans le même fichier. Le
premier étage sert à compiler, le second à exécuter, et **seul le second
devient l'image**. C'est le point clé : la chaîne de compilation (GCC, CMake,
les sources, ~2 Go) est jetée à la fin.

**Étage 1 — `FROM ubuntu:24.04 AS build`**

```dockerfile
RUN apt-get update && apt-get install -y --no-install-recommends \
        git ca-certificates build-essential cmake ninja-build \
        autoconf automake libtool pkg-config python3
```
Les outils que `script/cmake-build` d'OpenThread appelle. `--no-install-recommends`
évite d'embarquer 500 Mo de paquets inutiles.

```dockerfile
RUN git init -q openthread \
    && git remote add origin "${OT_REPO}" \
    && git fetch -q --depth 1 origin "${OT_SHA}" \
    && git checkout -q FETCH_HEAD \
    && git submodule update -q --init --recursive --depth 1
```
On ne clone pas le dépôt : on récupère **un seul commit**, désigné par son
SHA (`22cc9c363224b0fa6fe4dcc9befe732aacae27d0`). C'est celui qui a été testé
sur l'hôte. `--depth 1` = pas d'historique = build plus court. Les sous-modules
(mbedtls, etc.) sont récupérés à leur propre commit épinglé.

Pourquoi épingler un SHA et pas une branche : une branche bouge. Si tu écris
`main`, ton image change sans que tu aies touché à une ligne, et un jour le
build casse sans raison visible. Le SHA est immuable.

```dockerfile
RUN sed -i \
        's/static constexpr uint16_t kMaxBufferSize = 16;/static constexpr uint16_t kMaxBufferSize = 256; .../' \
        /src/openthread/src/cli/cli_coap.hpp \
    && grep -q "kMaxBufferSize = 256" /src/openthread/src/cli/cli_coap.hpp
```
Le patch obligatoire : la CLI tronque le contenu d'une ressource CoAP à 15
octets, ton JSON en fait 69. Le `grep` derrière n'est pas décoratif : si le
`sed` n'a rien remplacé (parce qu'OpenThread a bougé la ligne), le `grep`
échoue et **le build s'arrête**. Mieux vaut un build rouge qu'une image qui a
l'air bonne et qui casse `coap set` à l'exécution.

```dockerfile
RUN OT_CMAKE_NINJA_TARGET="ot-cli-ftd ot-cli-mtd" ./script/cmake-build simulation
```
`simulation` = la plateforme où la radio est remplacée par de l'UDP (c'est ce
qui permet à 4 processus de former un vrai maillage). `OT_CMAKE_NINJA_TARGET`
limite la compilation aux deux exécutables utiles : compiler tout OpenThread
prendrait beaucoup plus longtemps pour rien.

**Étage 2 — `FROM ubuntu:24.04`** (l'image finale)

```dockerfile
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-venv \
    && python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir paho-mqtt==2.2.0
```
Python + un venv + la seule bibliothèque nécessaire. `paho-mqtt` est épinglé
aussi : la 2.x a changé la signature des callbacks, une montée de version
silencieuse casserait la connexion.

```dockerfile
COPY --from=build /src/openthread/build/simulation/examples/apps/cli/ot-cli-ftd /opt/ot/bin/ot-cli-ftd
COPY --from=build /src/openthread/build/simulation/examples/apps/cli/ot-cli-mtd /opt/ot/bin/ot-cli-mtd
```
`--from=build` = on prend deux fichiers dans l'étage 1 et on les pose dans
l'étage 2. Rien d'autre ne traverse.

```dockerfile
ENV OT_BIN_DIR=/opt/ot/bin \
    THREAD_STATE_DIR=/app/state \
    PYTHONUNBUFFERED=1
```
Les deux premières : le pilote ne suppose plus de chemins d'hôte. La
troisième : sans elle, Python bufferise ses `print` et `docker compose logs`
n'affiche rien pendant des minutes — très déroutant.

```dockerfile
CMD ["/opt/venv/bin/python", "/app/thread_driver.py"]
```
Le pilote **est** le programme du conteneur. Quand il s'arrête, le conteneur
s'arrête.

### 6.5 Le compose, ligne par ligne

```yaml
mosquitto:
  image: eclipse-mosquitto:2
  restart: unless-stopped
```
`restart: unless-stopped` = si le processus meurt, Docker le relance ; mais si
**toi** tu l'arrêtes, Docker respecte ton choix. C'est ce qui rend le scénario
« redémarrage du broker » démontrable sans que tout reparte tout seul.

```yaml
  environment:
    MQTT_USER: ${MQTT_USER:-tpiot}
    MQTT_PASS: ${MQTT_PASS:?definir MQTT_PASS dans .env}
```
`${VAR:-défaut}` = valeur par défaut. `${VAR:?message}` = **erreur bloquante**
si la variable manque. Le `:?` sur le mot de passe est volontaire : mieux vaut
un compose qui refuse de démarrer qu'un broker avec un mot de passe vide.

```yaml
  volumes:
    - ./docker/mosquitto/mosquitto.conf:/mosquitto/config/mosquitto.conf:ro
    - ./docker/mosquitto/acl:/mosquitto/config/acl:ro
    - ./docker/mosquitto/entrypoint.sh:/entrypoint.sh:ro
    - mosquitto-data:/mosquitto/data
```
Les trois premiers sont des **montages de fichier** (`./…` = depuis ton dépôt,
`:ro` = lecture seule) : tu modifies la config sur ta machine, tu redémarres,
c'est pris en compte. Le quatrième est un **volume nommé** : les messages
retenus et le fichier de mots de passe survivent au redémarrage.

```yaml
  healthcheck:
    test: ["CMD-SHELL", "mosquitto_pub -h 127.0.0.1 -u \"$$MQTT_USER\" -P \"$$MQTT_PASS\" -t 'tpiot/site/internal/health' -n"]
```
Un healthcheck, c'est une commande que Docker lance périodiquement ; si elle
renvoie 0, le conteneur est `healthy`. Ici on **publie un message vide** : ça
vérifie d'un coup que le broker écoute, que l'authentification passe et que
l'ACL autorise l'écriture. Le `$$` est un `$` échappé : c'est Docker qui
substitue, pas Compose.

Pourquoi pas un `mosquitto_sub -C 1` (attendre un message) ? Parce qu'au
premier démarrage personne ne publie encore : le healthcheck attendrait
indéfiniment, et le service `thread` qui en dépend ne démarrerait jamais.
Blocage mutuel. C'est un piège classique.

```yaml
thread:
  build:
    context: ./thread
  depends_on:
    mosquitto:
      condition: service_healthy
```
`condition: service_healthy` = ne démarre pas avant que le broker soit
réellement prêt (pas juste « lancé »). Sans ça, le pilote se connecte trop tôt,
échoue, et doit attendre sa première reconnexion.

```yaml
  volumes:
    - thread-state:/app/state
```
**Le volume le plus important.** Il contient `dataset.txt` (les clés du
réseau), le flash de chaque nœud (donc les ML-EID), les logs et `nodes.json`.
Conséquence directe : après un `docker compose down` puis `up`, tu retrouves
**les mêmes ML-EID**, donc les mêmes topics MQTT. Si tu fais `down -v`, le
volume est effacé : nouveau dataset, nouveaux ML-EID. C'est le
`rm -rf dataset.txt` de la version native, en version Docker.

```yaml
  networks:
    - iot-thread
    - iot-backbone
```
Deux réseaux : `iot-backbone` pour joindre le broker (nom d'hôte `mosquitto`),
`iot-thread` pour matérialiser le domaine du maillage. Aucun `ports:` sur ce
service : rien n'a besoin d'entrer. Le maillage est **interne au conteneur**
(les 4 nœuds sont 4 processus dedans), donc le réseau Docker ne transporte que
le MQTT.

```yaml
  healthcheck:
    test: ["CMD-SHELL", "test -s /app/state/nodes.json || exit 1"]
    start_period: 90s
```
`test -s` = « le fichier existe et n'est pas vide ». `nodes.json` n'est écrit
qu'**après** la formation du maillage et la démo CoAP : ce healthcheck valide
donc toute la chaîne, pas juste « le processus tourne ». `start_period: 90s`
laisse le temps au réseau de se former avant de commencer à compter les échecs.

### 6.6 Ce qu'il a fallu changer dans le pilote

Trois modifications, aucune ne change le comportement réseau :

1. **Chemins par variables d'environnement.** `OT_BIN_DIR` et
   `THREAD_STATE_DIR`, avec les chemins de l'hôte en valeur par défaut. Le
   même fichier tourne donc sur l'hôte *et* dans le conteneur — pas deux
   versions à maintenir.
2. **Handler `SIGTERM` → `KeyboardInterrupt`.** `docker compose down` envoie
   `SIGTERM`. Sans handler, Python meurt sans passer par son `finally` : les
   nœuds ne sont pas arrêtés proprement et les statuts `offline` ne sont jamais
   publiés. Avec, le pilote se comporte exactement comme sur un `Ctrl-C`.
3. **`MQTT_HOST` par défaut à `127.0.0.1`**, forcé à `mosquitto` par le
   compose. Le défaut sert au mode natif, la surcharge au mode conteneur.

### 6.7 Les commandes du quotidien

```bash
# Premier lancement (ou après modification du Dockerfile / du pilote)
docker compose up -d --build      # -d = en arrière-plan, --build = reconstruit l'image

# Voir l'état : les deux doivent être "healthy"
docker compose ps

# Suivre le pilote en direct (formation du maillage, démo CoAP, publication)
docker compose logs -f thread

# Entrer dans le conteneur pour regarder les fichiers d'état
docker compose exec thread sh
ls -l /app/state/logs/            # driver.log + node1..4.log
cat /app/state/nodes.json         # ML-EID et rôles

# Espionner le broker sans rien installer sur l'hôte
docker compose exec mosquitto mosquitto_sub -h 127.0.0.1 \
    -u tpiot -P "$MQTT_PASS" -t 'tpiot/#' -v

# Arrêter en gardant l'état (mêmes ML-EID au prochain up)
docker compose down

# Tout effacer, y compris dataset et flash (nouveaux ML-EID)
docker compose down -v

# Rejouer un scénario de robustesse
docker compose restart mosquitto  # le pilote se reconnecte seul en ~7 s
```

`docker compose exec` = lancer une commande **dans** un conteneur qui tourne.
`docker compose run` = lancer un conteneur jetable. Ne confonds pas : pour
regarder l'état du réseau en marche, c'est `exec`.

### 6.8 Ce qui a coincé, et pourquoi

| Symptôme | Cause | Correctif |
|---|---|---|
| Le conteneur mosquitto redémarre en boucle | `mosquitto_passwd -c` refuse d'écraser un fichier existant ; au 2ᵉ démarrage le volume en contient déjà un | `rm -f /mosquitto/data/passwd` avant de le régénérer, dans `entrypoint.sh` |
| Le healthcheck du broker ne passe jamais | `mosquitto_sub -C 1` attend un message qui n'arrivera pas avant le démarrage du service `thread` | tester `mosquitto_pub -n` (connexion + auth + ACL) au lieu d'attendre un message |
| `docker compose down` met 10 s puis tue le conteneur | le pilote ignore `SIGTERM` | handler `SIGTERM` → `KeyboardInterrupt` |
| Rien dans `docker compose logs` | Python bufferise ses `print` | `PYTHONUNBUFFERED=1` |
| Le build casse après un `git pull` d'OpenThread | le `sed` ne trouve plus la ligne | c'est voulu : le `grep` de contrôle fait échouer le build au lieu de produire une image fausse |
| Les ML-EID changent à chaque `up` | volume effacé (`down -v`) ou `THREAD_STATE_DIR` mal réglé | garder le volume `thread-state` |

### 6.9 Ce que tu peux dire au prof

- Build **reproductible** : OpenThread épinglé à un commit, `paho-mqtt`
  épinglé à une version, patch vérifié par un `grep` bloquant.
- Build **multi-étapes** : l'image finale ne contient ni sources ni
  compilateur (427 Mo au lieu de plusieurs Go).
- **Aucune action manuelle** : dataset créé au premier démarrage, maillage
  formé seul, healthchecks qui valident la chaîne complète.
- **État persistant** : volume `thread-state`, donc ML-EID et topics MQTT
  stables d'un redémarrage à l'autre.
- **Robustesse mesurée** : broker redémarré → reconnexion en 7 s, publication
  reprise seule, `seq` 961 → 967 sans remise à zéro ; messages retenus
  conservés par la persistance Mosquitto.
- **Sécurité** : authentification obligatoire, ACL par topic, aucun secret
  dans le dépôt (`.env` git-ignoré, `${VAR:?}` bloquant).

---

## 7. Commandes utiles

```bash
# --- mode conteneur (le mode de rendu) ---
cd /mnt/c/Users/rausc/School/RT908
docker compose up -d --build      # monter / reconstruire
docker compose ps                 # les deux services doivent être "healthy"
docker compose logs -f thread     # suivre le pilote
docker compose down               # arrêter, état conservé (mêmes ML-EID)
docker compose down -v            # tout effacer (nouveaux ML-EID)

# --- mode natif (pour bricoler, hors conteneur) ---
~/src/thread/start-thread.sh      # monter le réseau sur l'hôte
tail -f ~/src/thread/logs/driver.log
cat ~/src/thread/nodes.json
Ctrl-C                            # arrêter proprement

# Repartir d'une topologie neuve en natif
pkill -f "apps/cli/ot-cli-[fm]"
rm -rf ~/src/thread/dataset.txt ~/src/thread/run ~/src/thread/logs
~/src/thread/start-thread.sh

# Tester CoAP à la main depuis un nœud (via la console du driver)
coap get fd2a:27c:24f6:7000:b4f9:fdf2:5823:4e8c sensor con
```

Note : `start-thread.sh` utilise le Python du venv
(`~/venvs/tp-iot/bin/python`) quand il existe, parce que `paho-mqtt` n'est pas
dans le Python système. En mode conteneur, ce détail disparaît : l'image a son
propre venv.

**Ne fais pas tourner les deux modes en même temps.** Les deux publient sur le
même broker avec le même `client_id` (`thread-driver`) : le broker éjecte
l'ancien client à chaque connexion du nouveau, et tu vois un ping-pong
`connecte` / `deconnecte` dans les logs. C'est exactement ce qui s'est produit
pendant la mise au point.

---

## 8. Ce qui reste à faire, dans l'ordre

1. **Sommeil (SED)** — scénario « interrogation d'un nœud endormi ». Sur les
   MTD : `rx-on-when-idle false` + `pollperiod <ms>`. La lecture reste en
   attente puis expire. C'est le seul scénario du sujet que Thread ne couvre
   pas encore (aujourd'hui on démontre l'expiration sur un nœud *arrêté*).
2. **Border Router** (optionnel) — sans lui, l'hôte ne peut pas atteindre le
   maillage (`Network is unreachable`). Nécessaire seulement si le service
   d'interrogation doit tourner hors du conteneur `thread`. Aujourd'hui sans
   objet : c'est le pilote qui interroge, et il est dans le conteneur.
3. **Intégration à la plateforme** — brancher le collecteur sur
   `tpiot/site/thread/up/#`, puis l'API d'interrogation et le dashboard.

*Fait : conteneurisation (§6), publication MQTT (§5), CoAP (§4).*

---

## 9. Les pièges déjà payés

| Piège | Symptôme | Solution |
|---|---|---|
| Binaires OTNS non standalone | `Usage: ot-cli-ftd <NodeId> <OTNS-socket>` | build plateforme `simulation` |
| `dataset set active -x <hex>` | `Error 7: InvalidArgs` | `dataset set active <hex>` (sans `-x`) |
| Invite `> ` sans `\n` | `readline()` bloque pour toujours | lecture par blocs `os.read` + `select` |
| `coap set` d'un JSON de 69 octets | `Error 7: InvalidArgs` | patch `kMaxBufferSize` 16 → 256 |
| Pas de commande `coap response` | — | la réponse est automatique avec le dernier `coap set` |
| Payload CoAP en hex côté client | JSON illisible | décoder l'hex en UTF-8 |
| `coap-client-notls` depuis l'hôte | `Network is unreachable` | normal : préfixe mesh-local interne au maillage, il faut un Border Router |
| Horloge WSL2 | timestamps qui reculent dans les logs | cosmétique ; les délais du driver utilisent `time.monotonic()` |
| `pkill -f "…ot-cli-"` | le shell se tue lui-même | motif avec crochets : `ot-cli-[fm]` |
| Patch absent du clone livré | rebuild → `coap set` cassé | appliquer le patch dans `RT908/openthread` aussi |
| `mosquitto_passwd -c` sur un volume existant | conteneur en boucle de redémarrage | `rm -f` du fichier avant régénération (`entrypoint.sh`) |
| Healthcheck `mosquitto_sub -C 1` | ne passe jamais au premier démarrage | tester `mosquitto_pub -n` (connexion + auth + ACL) |
| Pilote tué par Docker après 10 s | `SIGTERM` ignoré, nœuds non arrêtés | handler `SIGTERM` → `KeyboardInterrupt` |
| Logs du conteneur vides | Python bufferise ses `print` | `PYTHONUNBUFFERED=1` |
| Deux pilotes en même temps | ping-pong `connecte`/`deconnecte` sur le broker | même `client_id` : n'en lancer qu'un (natif **ou** conteneur) |
| ML-EID différents du prototype natif | topics MQTT qui changent | normal : dataset régénéré ; le ML-EID est stable *par réseau* |

---

## 10. Lexique

| Terme | Définition courte |
|---|---|
| **6LoWPAN** | adaptation d'IPv6 aux trames radio courtes (802.15.4) |
| **CoAP** | protocole requête/réponse sur UDP, pensé pour l'objet (RFC 7252) |
| **CON** | message CoAP *confirmable* : retransmis tant qu'il n'y a pas d'ACK |
| **Dataset** | paramètres du réseau Thread (canal, PAN ID, clé, nom, PSKc) |
| **Leader / Router / Child** | rôles dans le maillage |
| **LWT** | *Last Will and Testament* MQTT : message publié par le broker si le client disparaît |
| **ML-EID** | adresse IPv6 stable d'un nœud Thread |
| **MTD / FTD** | Minimal / Full Thread Device (enfant seul / peut router) |
| **OTNS** | simulateur graphique d'OpenThread (écarté ici) |
| **QoS 0/1/2** | au plus une fois / au moins une fois / exactement une fois |
| **RLOC16** | adresse de routage 16 bits, change avec la topologie |
| **SED** | *Sleepy End Device* : enfant qui dort et ne se réveille que pour poller |
| **Image** | disque figé en lecture seule (système + programmes), d'où l'on lance des conteneurs |
| **Conteneur** | processus isolé lancé depuis une image, avec une couche inscriptible jetable |
| **Volume** | dossier géré par Docker qui survit à la suppression du conteneur |
| **Réseau Docker** | réseau virtuel où les conteneurs se joignent par leur nom de service |
| **Healthcheck** | commande périodique dont le code de retour décide de l'état `healthy` |
| **Build multi-étapes** | plusieurs `FROM` dans un `Dockerfile` ; seul le dernier devient l'image |
| **Entrypoint** | programme lancé au démarrage du conteneur (ici le pilote, ou le script Mosquitto) |
