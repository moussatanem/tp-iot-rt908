# Vérification de l'environnement WSL — TP IoT RT908

Dossier : `C:\Users\rausc\School\RT908` (accessible depuis WSL via `/mnt/c/Users/rausc/School/RT908`)

## 1. Ce que demandent le sujet et le cours

Le TP impose une exécution **100 % locale dans Docker**, démarrage en une seule commande (`docker compose up`), sans matériel ni service externe. Le cours (page 81, « Outils pour le TP ») liste les outils attendus :

| Besoin | Outils indiqués par le cours |
|---|---|
| Orchestration | Docker Compose |
| Broker MQTT | Mosquitto |
| LoRaWAN | ChirpStack, Gateway Bridge, protocole UDP Semtech |
| Thread | OpenThread en simulation, OTNS |
| CoAP | aiocoap, libcoap |
| MQTT (clients) | paho-mqtt, mosquitto_sub |
| Analyse | Wireshark, tcpdump, journaux des conteneurs |

La liste est indicative : tout ce qui tourne dans les conteneurs (Mosquitto, ChirpStack, PostgreSQL, Redis) **n'a pas besoin d'être installé nativement** dans WSL. Ce qui doit être présent côté hôte (WSL) : Docker + Compose, Git, une chaîne de build (OpenThread, OTNS), Python avec les bibliothèques de développement/test, et éventuellement tcpdump/mosquitto-clients pour le debug.

## 2. État constaté dans WSL (Ubuntu 24.04, WSL2, noyau 6.6.87)

### 2.1 Correct et vérifié

| Élément | État |
|---|---|
| WSL2 Ubuntu 24.04 | OK, 12 CPU, 952 Go libres sur `/` |
| Docker Engine | **OK** : intégration WSL Docker Desktop activée (`/usr/bin/docker` → docker-desktop), `docker.sock` monté, Engine 29.9.3 |
| Docker Compose | **OK** : plugin v5.7.0 ; `docker run --rm hello-world` exécuté avec succès |
| Git | OK (`/usr/bin/git`) |
| Toolchain C/C++ | `gcc`, `g++`, `make`, `cmake`, `autoconf`, `automake`, `libtoolize`, `ninja`, `patch` présents. (Le binaire `libtool` lui-même est absent — paquet `libtool-bin` — mais le build CMake/ninja d'OpenThread n'en a pas besoin.) |
| Go | OK, Go 1.23 (requis pour compiler OTNS) |
| Python venv | OK : venv `tp-iot` (auto-activée), **aiocoap 0.4.17** et **paho-mqtt 2.2.0** |
| libcoap | **OK** : paquet `libcoap3-bin` 4.3.4 installé (voir §2.3) |
| OpenThread | OK (clone de référence sur `/mnt/c`, et sous-module d'OTNS initialisé dans `~/src/ot-ns`) |
| OTNS | OK : dépôt conforme (`github.com/EskoDijk/ot-ns`, celui du sujet), cloné dans `~/src/ot-ns`, compilé — **non utilisé** pour le TP (CLI seule, voir §2.4) |
| mosquitto-clients, tcpdump, jq, socat | Absents — confort de debug uniquement (voir §2.4) |

Point important sur Docker : l'intégration WSL **est bien activée** dans Docker Desktop. Le seul piège constaté est que Docker Desktop doit être **démarré** (distro `docker-desktop` à l'état « Running »), sinon la commande `docker` échoue dans WSL avec un message trompeur qui suggère d'activer l'intégration. Docker Desktop se lance normalement à l'ouverture de session Windows ; en cas de doute :

```powershell
wsl -l -v          # la distro docker-desktop doit être Running
Docker Desktop --version   # ouvrir l'application si elle est arrêtée
```

### 2.2 libcoap : réponse au point en suspens

`libcoap3-bin` est installé (4.3.4). Debian ne fournit **pas** de binaire `coap-client` nu : les exécutables sont suffixés par le backend TLS :

```
/usr/bin/coap-client-gnutls    # GnuTLS
/usr/bin/coap-client-notls      # sans TLS — c'est celui-ci pour nos tests locaux
/usr/bin/coap-client-openssl    # OpenSSL
```

(Plus les variantes `coap-rd-*` et `coap-server-*`.) Pour tester manuellement :

```bash
coap-client-notls -m get "coap://[::1]/sensor"
```

Le service d'interrogation Thread utilisera **aiocoap** (déjà fonctionnel dans le venv) ; `coap-client-notls` servira uniquement aux vérifications manuelles.

### 2.3 Manques mineurs (confort de debug, non bloquants)

`mosquitto-clients` (`mosquitto_sub`/`mosquitto_pub`), `tcpdump`, `jq`, `socat`, `unzip` :

```bash
sudo apt-get update
sudo apt-get install -y mosquitto-clients tcpdump jq socat unzip
```

À installer quand le besoin arrive, pas avant les vraies étapes.

### 2.4 OTNS : état de l'installation (dans `~/src/ot-ns`, système de fichiers natif)

Le premier clone était sur `/mnt/c` (système de fichiers Windows) : I/O très lentes pour les builds et `inotify` inopérant pour le dashboard. Le dépôt a été re-cloné dans `~/src/ot-ns` (natif WSL). Le clone d'origine reste sur `/mnt/c` comme référence en lecture.

État vérifié :

1. Sous-module `openthread/` initialisé (`git submodule update --init --recursive`) — piné sur `thread-reference-20250612-1499-g22cc9c363` avec mbedtls inclus. **Sans cette étape, le build échoue avec une erreur peu parlante.**
2. `go mod tidy` puis build : **OK**. Seule exception connue : `otnstester/tests` est un paquet `main` sans fonction `main` — erreur bénigne propre au dépôt, ignorable (le build officiel l'exclut).
3. Binaire principal : `go build -o otns ./cmd/otns` → **OK**, `./otns --help` fonctionne (port web-GUI/RPC par défaut `localhost:9000`, exécutable de nœuds attendu : `ot-cli-ftd`).
4. Exécutables de nœuds : `./script/install-nodes` — **build terminé (exit 0, ~15 min)**. Produits dans `ot-rfsim/ot-versions/` : `ot-cli-ftd`, `ot-cli-mtd`, variantes `_v11`/`_v12`/`_v13` (versions du protocole Thread), `ot-cli-ftd_br` (Border Router), `ot-rcp`, `ot-cli`, `ot-br.sh`.
5. Test de fumée : `./otns -log-stderr` démarre sans erreur (11 threads, pas de crash au lancement).

**Décision (17/11) : OTNS et sa visualisation web sont écartés.** La partie Thread est validée sur la **CLI OpenThread** seule — plateforme `simulation` (`ot-cli-ftd`/`ot-cli-mtd`, radio virtuelle UDP), pilotée par `~/src/thread/thread_driver.py`. OTNS exige un dispatcher à socket Unix et un `grpcwebproxy` pour un rendu visuel qui n'apporte rien aux exigences du sujet. Le dépôt `~/src/ot-ns` reste utile pour **une seule chose** : il porte les sources d'OpenThread et le build `simulation` (`build/simulation/examples/apps/cli/`). `start-otns.sh`, `otns-topology.txt` et les binaires `ot-rfsim/ot-versions/` ne sont plus utilisés.

### 2.5 RAM : `.wslconfig` créé

Machine hôte : **7,2 Go physiques** → plafond WSL2 par défaut ≈ 3,6 Go (50 %), trop juste pour
ChirpStack + PostgreSQL + Redis + Mosquitto + maillage Thread + dashboard. **Attention : les conteneurs Docker Desktop tournent dans la VM WSL2, ils comptent donc dans ce même budget.**

`C:\Users\rausc\.wslconfig` a été créé :

```ini
[wsl2]
memory=6GB
swap=4GB
```

C'est un **plafond**, pas une réservation : la mémoire non utilisée reste disponible pour Windows. Le réglage s'applique au prochain redémarrage de WSL ('à faire quand c'est opportun, car cela coupe la session) :

```powershell
wsl --shutdown
```

## 3. Checklist de validation de l'environnement

```bash
docker version && docker compose version      # daemon joignable
docker run --rm hello-world                   # exécution d'un conteneur
git --version && go version                   # pour OTNS
python3 -c "import aiocoap, paho.mqtt; print('bibliothèques OK')"
coap-client-notls --help                      # tests CoAP manuels
cd ~/src/ot-ns && ./otns --help               # simulateur Thread
ls ~/src/ot-ns/ot-rfsim/ot-versions/          # exécutables de nœuds installés
cd ~/src/ot-ns && ./otns -log-stderr           # test de fumée
```

## 4. Ce qui n'a volontairement PAS été installé

- **Mosquitto natif** : le broker tournera dans un conteneur (`eclipse-mosquitto`), conformément au sujet (« machine disposant uniquement de Docker »). Seuls les clients en ligne de commande sont utiles côté hôte.
- **ChirpStack, PostgreSQL, Redis natifs** : fournis par les images Docker officielles (`chirpstack/chirpstack`, `postgres`, `redis`).
- **Wireshark natif dans WSL** : l'interface graphique sera utilisée côté Windows ; dans WSL, `tcpdump` suffit.

## 5. Ordre d'action (état au 17 novembre)

| Étape | État |
|---|---|
| 1. Docker Desktop + intégration WSL + `hello-world` | **Fait** (l'intégration était déjà activée ; Docker Desktop doit simplement être lancé — il était **arrêté** lors de la dernière vérification) |
| 2. Sous-module OTNS + `go build` | **Fait** — mais OTNS n'est plus utilisé (CLI seule, §2.4) |
| 3. Builds sur `~/src` + RAM 6 Go | **Fait** (clone natif + `.wslconfig` créé, actif après `wsl --shutdown`) |
| 4. Build OpenThread plateforme `simulation` (`ot-cli-ftd`, `ot-cli-mtd`) | **Fait** (`~/src/ot-ns/openthread/build/simulation/examples/apps/cli/`) |
| 5. Patch CLI `kMaxBufferSize` 16 → 256 (JSON CoAP de 69 octets) | **Fait** dans `~/src/ot-ns/openthread/src/cli/cli_coap.hpp` — **pas** dans le clone livré `RT908/openthread` |
| 6. Réseau Thread CLI : 4 nœuds, dataset persistant, ML-EID stables, CoAP `/sensor` | **Fait** (`~/src/thread`, hors Docker) |
| 7. Paquets secondaires (mosquitto-clients, tcpdump…) | À la demande |
| 8. Checklist complète | À rejouer après `wsl --shutdown` et la fin du build des nœuds |
