# Réseau Thread simulé — montage et exploitation

TP IoT RT908 — partie Thread. Réseau simulant les 4 nœuds exigés par le
sujet : 1 Leader, 1 routeur, 2 objets terminaux (enfants), pile OpenThread
réelle, radio virtuelle échangée en UDP sur l'hôte WSL.

Dossier de travail : `~/src/thread/` (tout reste dans `~/src`, rien sur `/mnt/c`).

> **Deux modes d'exécution.** Le réseau tourne soit **en conteneur** (mode
> retenu pour le rendu : `docker compose up -d` à la racine du dépôt, voir §9),
> soit **nativement** sur l'hôte WSL (`~/src/thread/start-thread.sh`). Les
> sections 1 à 8 décrivent le fonctionnement interne, identique dans les deux
> cas ; les chemins cités sont ceux de l'hôte, le conteneur utilise
> `/opt/ot/bin` et `/app/state` (§9.4).

## 1. Où sont les binaires

Deux familles d'exécutables existent sur la machine ; seule la deuxième
permet un réseau standalone :

| Binaires | Emplacement | Usage |
|---|---|---|
| `ot-cli-ftd/mtd` (plateforme **rfsim**) | `~/src/ot-ns/ot-rfsim/ot-versions/` | Nœuds **OTNS uniquement** : ils exigent un socket Unix OTNS en argument (`Usage: ot-cli-ftd <NodeId> <OTNS-socket> [seed]`). Inutilisables standalone — écartés, voir §7 |
| `ot-cli-ftd`, `ot-cli-mtd` (plateforme **simulation**) | `~/src/ot-ns/openthread/build/simulation/examples/apps/cli/` | **Ceux utilisés ici** : chaque nœud écoute/émet sa radio virtuelle en UDP sur `port = base + NodeId` ; réseau standalone multi-processus sur l'hôte, pilotage par stdin/stdout |

### 1.1 Pourquoi un second build

`script/install-nodes` (OTNS) ne produit que la plateforme `external`/rfsim,
qui ne peut pas former un réseau sans le dispatcher OTNS. La plateforme
`simulation` d'OpenThread intègre une radio virtuelle UDP autonome — c'est le
mode documenté par OpenThread pour les réseaux simulés sans simulateur
central. Build (aucun paquet supplémentaire requis, outil déjà présents) :

```bash
cd ~/src/ot-ns/openthread
OT_CMAKE_NINJA_TARGET="ot-cli-ftd ot-cli-mtd" ./script/cmake-build simulation
```

Résultat : `build/simulation/examples/apps/cli/ot-cli-ftd` et `ot-cli-mtd`.
(La variante `-DOT_PLATFORM=posix` écartée : le nœud posix attend un RCP
spinel externe ; `simulation` est le preset standalone officiel.)

## 2. Comment le réseau est monté

Fichiers du dossier `~/src/thread/` :

| Fichier | Rôle |
|---|---|
| `start-thread.sh` | Point d'entrée : tue d'éventuels nœuds orphelins puis lance le pilote |
| `thread_driver.py` | Pilote les 4 nœuds par stdin/stdout (aucune saisie manuelle) : dataset, démarrage, états, ML-EID, ping ; logge tout ; reste en avant-plan ; Ctrl-C arrête proprement |
| `dataset.txt` | Dataset actif partagé (TLV hex, généré au premier lancement) |
| `nodes.json` | Rôles, ML-EID, RLOC16, RLOC de chaque nœud + contrôle ping |
| `run/node<N>/` | Répertoire de travail du nœud N : le flash (`tmp/0_<N>.flash`) y persiste entre les lancements — les ML-EID sont donc **identiques d'une relance à l'autre** |
| `logs/driver.log`, `logs/node<N>.log` | Journal du pilote et retranscription brute de chaque CLI |

Séquence du pilote (`thread_driver.py`) :

1. **Leader** (nœud 1, `ot-cli-ftd`) démarre. Si `dataset.txt` existe il est
   rechargé (relance à l'identique) ; sinon `dataset init new` +
   `dataset commit active` + `dataset active -x` → sauvegarde dans
   `dataset.txt`.
2. Le dataset est injecté au leader et aux 3 autres nœuds (nœud 2 `ot-cli-ftd`,
   nœuds 3-4 `ot-cli-mtd`) par `dataset set active <tlv hex>`, puis relu
   (`dataset active -x`) pour vérifier l'égalité octet par octet.
   Syntaxe retenue : `dataset set active <hex>` — la forme `dataset set active -x <hex>` revoie `Error 7: InvalidArgs`.
3. `ifconfig up` puis `thread start` sur chacun.
4. Poll de `state` toutes les 3 s jusqu'aux états attendus :
   `leader` (n1), `router` (n2), `child` (n3), `child` (n4).
5. Collecte `rloc16` + `ipaddr` par nœud ; le ML-EID est l'adresse `fd...`
   sans le motif `0:ff:fe00:` (qui marque RLOC/ALOC). Écriture de `nodes.json`.
6. `ping` IPv6 du routeur (n2) vers un enfant (n3) sur son ML-EID,
   vérifié sur « N packets received ». Le réseau **reste en fonction**.

Détail d'implémentation important : la CLI OpenThread émet l'invite `> `
**sans fin de ligne**. Le pilote lit donc la sortie par blocs (`os.read` +
select), jamais par `readline()` bloquant — un `readline()` sur l'invite
pend indéfiniment.

## 3. Dataset actif (contenu de `dataset.txt`)

TLV hex (111 octets) :

```
0e08000000000001000000030000104a0300001a35060004001fffe002085616546dbdb73ad10708fd2a027c24f6700005106e817bd3bd2d3288a3c32ab6ee9893ce030f4f70656e5468726561642d3561633001025ac00410c228d044efdd48d4c2ff0d66ceec5c680c0402a0f7f8
```

(source exacte : `cat dataset.txt`)

Décodage (`dataset active` via CLI) :

| Champ | Valeur |
|---|---|
| Channel | 16 |
| Ext PAN ID | `5616546dbdb73ad1` |
| Mesh Local Prefix | `fd2a:27c:24f6:7000::/64` |
| Network Key | `6e817bd3bd2d3288a3c32ab6ee9893ce` |
| Network Name | `OpenThread-5ac0` |
| PAN ID | `0x5ac0` |
| PSKc | `c228d044efdd48d4c2ff0d66ceec5c68` |
| Security Policy | 672 onrc 0 |

## 4. Topologie obtenue et ML-EID

```
      [n2 Router, RLOC16 9c00]~~~~[n1 Leader, RLOC16 c800]
           |                          |
      [n3 child, 9c01]           [n4 child, 9c02]
      (parent : n2)              (parent : n2)
```

Parenté lisible dans le RLOC16 : un enfant porte l'identifiant routeur de son
parent + 1 (n3 = `9c01` et n4 = `9c02` → parent routeur `9c00` = nœud 2).
Lors de cette relance, les deux enfants se sont donc rattachés au même
routeur ; la répartition dépend de la portée radio et peut changer d'une
relance à l'autre (une relance antérieure donnait un enfant par routeur).

Contenu de `nodes.json` (relance du 16/11) :

| Nœud | Binaire | Rôle | RLOC16 | ML-EID (adresse stable, interrogation CoAP) |
|---|---|---|---|---|
| 1 | ot-cli-ftd | leader | c800 | `fd2a:27c:24f6:7000:e0ae:61ad:2fee:c2a7` |
| 2 | ot-cli-ftd | router | 9c00 | `fd2a:27c:24f6:7000:b738:e6f3:ea46:1cc3` |
| 3 | ot-cli-mtd | child | 9c01 | `fd2a:27c:24f6:7000:b4f9:fdf2:5823:4e8c` |
| 4 | ot-cli-mtd | child | 9c02 | `fd2a:27c:24f6:7000:13cd:c416:791c:e14` |

Vérification de connectivité IPv6 dans le maillage (n2 → n3, ML-EID) :

```
> ping fd2a:27c:24f6:7000:b4f9:fdf2:5823:4e8c 32 4 1
40 bytes from fd2a:27c:24f6:7000:b4f9:fdf2:5823:4e8c: icmp_seq=1 hlim=64 time=6ms
...
4 packets transmitted, 4 packets received. Packet loss = 0.0%. Round-trip min/avg/max = 3/4.500/6 ms.
```

Syntaxe `ping` : `ping <adresse> [taille] [nombre] [intervalle]` (l'argument
2 est la **taille**, pas le nombre).

Chronologie observée d'une relance complète : dataset rechargé → 4 nœuds
démarrés en ~35 s ; états `detached` ~20 s ; partition formée
(`leader/router/child/child`) ~12 s plus tard ; ping 4/4 ; total < 90 s.

Observation de montage (à connaître pour la vidéo) : les deux FTD peuvent
brièvement s'auto-élire chacun `leader` (deux partitions distinctes le temps
que la fusion MLE aboutisse), puis l'un devient `router`. C'est le
comportement normal de partition merge d'OpenThread, pas une panne.

## 5. Relancer à l'identique

```bash
~/src/thread/start-thread.sh          # monte (ou remonte) le réseau
```

- `dataset.txt` et `run/` (flash) sont réutilisés → même dataset, mêmes
  ML-EID, mêmes RLOC16 attendus.
- Contrôler en cours d'exécution : `tail -f ~/src/thread/logs/driver.log`,
  ou lire `nodes.json`.
- Arrêter proprement : `Ctrl-C` sur `start-thread.sh` (envoie `exit` aux CLIs).
- Forcer une topologie **neuve** (nouveaux ML-EID) :

```bash
pkill -f "build/simulation/examples/apps/cli/ot-cli-"   # si le pilote tourne
rm -rf ~/src/thread/dataset.txt ~/src/thread/run ~/src/thread/logs
~/src/thread/start-thread.sh
```

Artefacts éphémères de la mise au point : `~/src/ot-sim-build.log`
(build simulation). Les exécutables OTNS (`ot-rfsim/ot-versions/`) ne sont
plus utilisés (voir §7).

## 6. Rebonds rencontrés (pour le rapport)

1. **Binaires OTNS non standalone** : `ot-versions/ot-cli-ftd` exige un
   socket OTNS (`Usage: ot-cli-ftd <NodeId> <OTNS-Unix-socket-file>`) →
   build séparé avec la plateforme `simulation`.
2. **`dataset set active -x <hex>` → `Error 7: InvalidArgs`** ; la syntaxe
   acceptée est `dataset set active <hex>` (TLV en argument direct).
3. **Invite CLI sans `\\n`** : pilotage stdin/stdout à base de `readline()`
   bloqué sur l'invite `> ` ; lecture par blocs `os.read`/`select`.
4. **Horloge WSL2** : sauts d'horloge observés sur les timestamps des
   journaux (~30 s en arrière dans `driver.log`) — sans effet sur le
   protocole, purement cosmétique ici ; à mentionner si des chronologies
   d'expérience paraissent incohérentes.

## 7. Visualisation : hors périmètre

La visualisation web d'OTNS (`/visualize`, `grpcwebproxy`, ports 8997/8998) a
été écartée : le TP est validé sur la **CLI OpenThread** uniquement. OTNS
exige un dispatcher à socket Unix et un proxy gRPC-Web pour un rendu visuel
qui n'apporte rien aux exigences du sujet — les états, RLOC16 et ML-EID se
lisent dans `nodes.json` et `logs/driver.log`.

Conséquence pratique : `start-otns.sh` et `otns-topology.txt` restent sur le
disque mais ne sont plus utilisés, et les binaires `ot-rfsim/ot-versions/`
(plateforme `external`) ne servent plus à rien. Seuls comptent les binaires de
la plateforme `simulation` (§1).

## 8. Publication MQTT des mesures

> **Mise à jour du 11/12.** Les mesures traversent désormais le maillage. Un 5e
> nœud (`ot-cli-ftd`, nœud 5) est le **routeur de bordure** : chaque capteur lui
> envoie sa mesure par `coap post <ML-EID du BR> measure con <json>` toutes les
> 4 s. Le pilote, hôte du routeur de bordure, lit la ligne
> `coap request from <ML-EID source> POST with payload: <hex>`, identifie le
> capteur par l'adresse source, valide, dédoublonne par `seq`, ajoute la qualité
> de liaison (`rssi` moyen et `lq` 0-3 lus dans la table des voisins du parent du
> capteur, ou du routeur de bordure pour un routeur) et publie. Le client MQTT est
> en TLS (port 8883, `MQTT_CA_FILE`), MQTT 5, session persistante, acquittement
> manuel des demandes d'interrogation. Code : `threadnet/collecte.py`,
> `threadnet/coap.py`, `threadnet/mqtt_publisher.py`, `threadnet/interrogation.py`.
> Le reste de cette section décrit la première version.

Le pilote publie lui-même les mesures sur le broker : c'est le point de
raccordement du réseau Thread au reste de la plateforme (modèle commun,
collecteur, dashboard), sans composant intermédiaire.

| Élément | Valeur |
|---|---|
| Mesures | `tpiot/site/thread/up/<ML-EID>` — QoS 1, non retenu |
| État du nœud | `tpiot/site/node/<ML-EID>/status` — QoS 1, **retenu**, publié explicitement (online/offline) |
| État du pilote | `tpiot/site/thread/driver/status` — QoS 1, **retenu** : `online` à la connexion, LWT `offline` si le conteneur meurt |
| Cadence | une publication par nœud toutes les 4 s (même cycle que `coap set`) |
| Client | `paho-mqtt` 2.2.0, dans le venv `~/venvs/tp-iot` |

Payload (modèle commun de `docs/architecture.md` §4) :

```json
{"network":"thread",
 "node_id":"fd2a:27c:24f6:7000:b4f9:fdf2:5823:4e8c",
 "timestamp":"2026-11-17T08:23:38.903Z",
 "metrics":{"temperature":23.8,"humidity":53.2,"pressure":1014.7,"battery":88.4},
 "seq":1}
```

`node_id` est le **ML-EID** (adresse stable), jamais le RLOC16 ; `seq` est un
compteur par nœud qui permet au collecteur de détecter doublons et trous.
`link_quality` est absent : la CLI n'expose pas de RSSI exploitable pour un
enfant.

Réglage par l'environnement (rien à modifier dans le code) :

| Variable | Défaut | Rôle |
|---|---|---|
| `MQTT_HOST` | `127.0.0.1` | hôte du broker (le conteneur passe `mosquitto`) |
| `MQTT_PORT` | `8883` | port (TLS) |
| `MQTT_CA_FILE` | vide | certificat de la CA du broker ; vide = connexion en clair (broker de test) |
| `MQTT_SESSION_EXPIRY` | `3600` | durée de vie de la session persistante (s) |
| `THREAD_DEMOS` | `premier` | démonstrations au démarrage : `premier`, `toujours`, `jamais` |
| `MQTT_USER` / `MQTT_PASS` | vide | authentification (exigée par le sujet) |
| `MQTT_PREFIX` | `tpiot/site` | racine des topics |
| `INJECT_INVALID_RATE` | `0` | taux d'injection de mesures hors plage (démo rejet) |

**Le pilote ne dépend pas du broker.** S'il est absent, la connexion est
retentée en arrière-plan (1 s → 30 s) et le réseau Thread continue : le
maillage et le CoAP restent démontrables sans plateforme. Vérifié : broker
coupé → `MQTT: deconnecte`, broker relancé → `MQTT: connecte` et publication
qui reprend seule, sans redémarrer le pilote.

Test de bout en bout (17/11, broker `amqtt` local — Mosquitto n'est pas
installé sur l'hôte) : 4 nœuds publiés, `seq` croissant jusqu'à 97, statuts
`online` → `offline` (arrêt du nœud 4) → `online` (reprise), 220 mesures
reçues après la reconnexion du broker.

Depuis le conteneur (17/11, Mosquitto réel, authentification + ACL actives) :
4 topics `thread/up/<ML-EID>` à 4 s d'intervalle, `seq` continu, statuts
retenus, reprise automatique après redémarrage du broker. Détail des mesures :
§9.6.

## 9. Déploiement Docker

Le pilote et le broker tournent désormais en conteneurs. Le réseau Thread ne
dépend plus de l'hôte : les quatre nœuds sont des processus **à l'intérieur**
du conteneur `thread`, et le maillage se forme là.

### 9.1 Ce que contient la tranche

| Fichier | Rôle |
|---|---|
| `docker-compose.yml` | deux services (`mosquitto`, `thread`), deux volumes, deux réseaux |
| `thread/Dockerfile` | image `tpiot-thread` : build multi-étapes (compilation puis runtime) |
| `thread/thread_driver.py` | copie du pilote, identique à `~/src/thread/thread_driver.py` |
| `thread/.dockerignore` | exclut `state/`, `__pycache__`, les logs du contexte de build |
| `docker/mosquitto/mosquitto.conf` | authentification obligatoire, ACL, persistance |
| `docker/mosquitto/acl` | `user tpiot` → écriture `thread/up/#`, `thread/stats`, `node/+/status`, `thread/driver/status`, `internal/#` ; lecture `tpiot/#` |
| `docker/mosquitto/entrypoint.sh` | génère le fichier de mots de passe depuis `.env` |
| `.env.example` | patron à copier en `.env` (git-ignoré) |

### 9.2 Le Dockerfile, étape par étape

**Étage 1 — `build`** (jeté à la fin, n'apparaît pas dans l'image finale) :

1. `ubuntu:24.04` + `build-essential cmake ninja-build autoconf automake libtool pkg-config git` : la chaîne de compilation d'OpenThread.
2. `git init` + `git fetch --depth 1 origin <SHA>` : on récupère **un seul commit**, épinglé à `22cc9c363224b0fa6fe4dcc9befe732aacae27d0` (celui testé sur l'hôte, `v2026.09.0-35-g22cc9c363`). Pas d'historique, pas de dérive de version : le build est reproductible.
3. `git submodule update --init --recursive --depth 1` : mbedtls et les autres dépendances, à leur propre commit épinglé.
4. `sed` sur `src/cli/cli_coap.hpp` : `kMaxBufferSize` passe de 16 à 256. Sans ce patch, la CLI tronque le contenu d'une ressource CoAP à 15 octets et le JSON du capteur (69 octets) est illisible. Le `grep -q` qui suit fait **échouer le build** si le patch n'a pas pris — on ne veut pas d'une image silencieusement fausse.
5. `OT_CMAKE_NINJA_TARGET="ot-cli-ftd ot-cli-mtd" ./script/cmake-build simulation` : seuls les deux exécutables utiles sont compilés (compiler tout OpenThread prendrait beaucoup plus longtemps).

**Étage 2 — runtime** : `ubuntu:24.04` + `python3-venv`, un venv `/opt/venv` avec `paho-mqtt==2.2.0`, et **uniquement** les deux binaires copiés depuis l'étage 1. Ni sources, ni compilateur dans l'image finale.

Variables d'environnement posées par l'image :

| Variable | Valeur | Pourquoi |
|---|---|---|
| `OT_BIN_DIR` | `/opt/ot/bin` | le pilote ne suppose plus `~/src/openthread/build/...` |
| `THREAD_STATE_DIR` | `/app/state` | dataset, flash des nœuds, logs, `nodes.json` → volume |
| `PYTHONUNBUFFERED` | `1` | les logs sortent en direct dans `docker compose logs` |

Résultat mesuré : image `tpiot-thread:latest`, **427 Mo**, build **231 s** à froid (quelques secondes ensuite, les couches sont en cache).

### 9.3 Le compose

```
mosquitto   eclipse-mosquitto:2   port 1883 exposé   réseau iot-backbone
thread      build ./thread        aucun port exposé   réseaux iot-thread + iot-backbone
```

- `thread` est sur **deux** réseaux : `iot-backbone` pour joindre le broker par son nom (`MQTT_HOST=mosquitto`), `iot-thread` pour matérialiser le domaine du maillage. Aucun port publié : rien n'a besoin d'entrer.
- `depends_on: condition: service_healthy` : le pilote ne démarre pas avant que le broker réponde.
- `restart: unless-stopped` sur les deux : un plantage se répare seul.
- Volume `thread-state` → `/app/state` : le dataset et le flash des nœuds survivent à un `down`. **C'est ce qui garde les ML-EID stables**, donc les topics MQTT stables. `docker compose down -v` les efface et crée un réseau neuf (nouveaux ML-EID).
- Volume `mosquitto-data` : les messages retenus (statuts `online`, état du pilote) survivent au redémarrage du broker.

**Healthchecks.** Deux pièges évités :

- `mosquitto` : un `mosquitto_sub -C 1` se bloquerait, puisque rien ne publie avant que le service `thread` démarre — deadlock au premier lancement. On teste donc `mosquitto_pub -n` sur `tpiot/site/internal/health` : la connexion **et** l'authentification **et** l'ACL sont vérifiées, sans attendre de message.
- `thread` : `test -s /app/state/nodes.json`. Ce fichier n'est écrit qu'une fois le maillage formé et la démo CoAP passée : le healthcheck valide donc la chaîne complète, pas seulement « le processus tourne ». Comme il persiste dans le volume, le pilote **supprime le `nodes.json` du run précédent au démarrage** : sans cela, un conteneur redémarré serait déclaré `healthy` avant d'avoir reformé le maillage. `start_period: 90s` couvre la formation du réseau.

**Entrypoint Mosquitto.** `mosquitto_passwd -c` refuse d'écraser un fichier existant ; au deuxième démarrage le volume en contient déjà un et le conteneur bouclait. L'entrypoint fait `rm -f /mosquitto/data/passwd` avant de le régénérer depuis `MQTT_USER`/`MQTT_PASS`, puis `exec mosquitto` (le `exec` est important : Mosquitto devient PID 1 et reçoit les signaux d'arrêt).

### 9.4 Le pilote, rendu « container-friendly »

Trois changements, aucun impact sur le comportement réseau :

1. `OT_BIN_DIR` et `THREAD_STATE_DIR` lus depuis l'environnement, avec les chemins de l'hôte en défaut. Le même fichier tourne donc sur l'hôte et dans le conteneur.
2. Un handler `SIGTERM` qui lève `KeyboardInterrupt` : `docker compose down` envoie `SIGTERM`, le pilote passe par son `finally`, arrête proprement les quatre nœuds et publie les statuts `offline`. Sans ça, Docker attend 10 s puis tue le processus.
3. `MQTT_HOST` par défaut à `127.0.0.1` (hôte) et forcé à `mosquitto` par le compose.

### 9.5 Exploitation

```bash
# optionnel : changer le mot de passe par defaut du broker
cp .env.example .env          # puis changer MQTT_PASS
docker compose up -d --build  # premier lancement : ~4 min de compilation
docker compose ps             # les deux services doivent être "healthy"
docker compose logs -f thread # suivi du pilote
```

Vérifier le flux depuis l'hôte (le port 1883 est publié pour ça) :

```bash
mosquitto_sub -h 127.0.0.1 -u tpiot -P "$MQTT_PASS" -t 'tpiot/#' -v
```

Ou depuis le conteneur, sans rien installer sur l'hôte :

```bash
docker compose exec mosquitto mosquitto_sub -h 127.0.0.1 \
    -u tpiot -P "$MQTT_PASS" -t 'tpiot/site/thread/up/#' -v -W 10
```

Arrêt : `docker compose down` (état conservé) ou `docker compose down -v` (réseau neuf).

### 9.6 Ce qui a été vérifié

| Test | Résultat |
|---|---|
| Build de l'image | OK, 427 Mo, 231 s |
| Formation du maillage dans le conteneur | 1 Leader, 1 routeur, 2 enfants ; `nodes.json` écrit |
| Démo CoAP complète | 3 GET successifs, GET vers chaque nœud, expiration **41,0 s** sur le nœud 4 arrêté, reprise en ~2 s |
| Publication MQTT | 4 topics `thread/up/<ML-EID>`, `seq` croissant, cadence 4 s |
| Statuts retenus | 4 topics `node/<ML-EID>/status` à `online` |
| Redémarrage du broker | pilote reconnecté en **7 s**, publication reprise seule, `seq` 961 → 967 sans remise à zéro |
| Persistance des retenus | statuts toujours présents après redémarrage du broker |
| Arrêt propre | `docker compose down` → statuts `offline`, nœuds terminés |

Les ML-EID du réseau conteneurisé (dataset neuf, volume `thread-state`) :

```
fdb7:5541:d4b5:665b:c47a:5b03:b8ee:6547   nœud 1 (Leader)
fdb7:5541:d4b5:665b:b15d:fed9:c081:8107   nœud 2 (routeur)
fdb7:5541:d4b5:665b:5da7:a55d:9f1d:2654   nœud 3 (enfant)
fdb7:5541:d4b5:665b:1ff:7b61:121c:7cac   nœud 4 (enfant, SED)
```

Ils diffèrent de ceux du prototype natif (`fd2a:27c:24f6:7000:…`) : le dataset
a été régénéré. C'est normal et sans conséquence — le ML-EID est stable *par
réseau*, pas globalement.

Le ML-EID du nœud 4 a changé une fois en cours de mise au point : son flash
(`run/node4/tmp/0_4.flash`) a dû être effacé pour effacer un `mode -` laissé
par une démo SED interrompue. L'adresse étendue du nœud est stockée dans ce
flash, donc l'effacer en régénère une. Depuis, elle est stable : `down`/`up`
la conserve. À retenir si un ML-EID « change tout seul » : c'est le flash, pas
le dataset.

### 9.7 Ce qui n'est pas fait

- **Border Router** : le maillage est enfermé dans le conteneur. Aucun service extérieur ne peut faire un GET CoAP vers un nœud. Sans objet ici, puisque c'est le pilote qui interroge et publie ; à ajouter seulement si la plateforme devait adresser les nœuds directement.
- **TLS** : le broker est en clair sur un réseau Docker local. Assumé dans le rapport (§5 Sécurité).
- **`iot-lora` / `iot-zigbee`** : ces deux réseaux n'ont pas encore de services, donc pas de réseau Docker dédié.

## 10. Suite prévue (partie Thread du TP)

- **Fait (16/11, v2)** : ressource CoAP `sensor` sur chaque nœud, JSON à 4
  mesures généré côté driver, séquence de test (3 GET successifs, GET vers
  chacun, expiration sur nœud arrêté + reprise). Détail complet :
  `docs/thread-coap.md` (dont le patch local d'une constante du CLI et le
  flux requête/réponse).
- **Fait (17/11, v3)** : publication MQTT au format du modèle commun + topic
  d'état retenu (§8).
- **Fait (17/11, v4)** : conteneurisation de la tranche `mosquitto` + `thread`
  (§9), build reproductible, état persistant, healthchecks.
- **Fait (17/11, v5)** : scénario « nœud endormi » (SED) — nœud 4 en
  `mode -` + `pollperiod 5000`, expiration mesurée à 29,1 s pendant le
  sommeil profond, trame bufferisée délivrée au réveil, GET de nouveau PASS.
  Chronologie complète et comparaison avec le nœud arrêté :
  `docs/thread-coap.md` §7.
- **Reste** : intégration à la plateforme (collecteur sur
  `tpiot/site/thread/up/#`, API d'interrogation, dashboard).

