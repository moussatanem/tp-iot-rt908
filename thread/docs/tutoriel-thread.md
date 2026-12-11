# Tutoriel — construire la partie Thread de zéro

> **Document personnel, à ne pas rendre.** Il explique la démarche complète :
> chaque commande, chaque ligne de code, ce qu'elle fait et pourquoi elle est
> là. Les documents pour le prof sont `docs/architecture.md`,
> `docs/thread-reseau.md`, `docs/thread-coap.md` et `rapport/rapport-tp-iot.md`.

---

## 0. Ce que tu vas obtenir

À la fin, une seule commande monte ceci :

```
4 processus OpenThread (1 Leader, 1 routeur, 2 enfants)
        │  radio simulée = paquets UDP sur localhost
        ▼
chaque nœud expose /sensor en CoAP sur son adresse IPv6 stable (ML-EID)
        │  le pilote interroge (GET CoAP) et rafraîchit les mesures
        ▼
publication MQTT  tpiot/site/thread/up/<ML-EID>   (QoS 1)
                  tpiot/site/node/<ML-EID>/status (retenu)
```

Le tout sans matériel, sans service externe, et sans que le réseau dépende du
broker.

Les sections 2 à 10 construisent ça **à la main**, sur l'hôte : c'est comme ça
qu'on comprend ce qui se passe. La section 11 rejoue le tout dans Docker, qui
est le mode de rendu. Ne saute pas la partie manuelle : dans un conteneur, une
erreur de configuration se manifeste par un healthcheck rouge, sans aucun
message utile.

---

## 1. Comprendre avant de taper

Trois idées à avoir en tête, sinon les commandes sont du bruit :

1. **Thread est un réseau maillé IPv6 basse consommation.** Chaque nœud a une
   adresse IPv6. Donc « interroger un nœud » = faire une requête IP vers lui.
   Le protocole applicatif adapté à l'objet, c'est **CoAP** (requête/réponse sur
   UDP, RFC 7252) — pas HTTP, trop lourd pour un capteur.
2. **Ce qui est simulé, c'est la radio, pas le protocole.** OpenThread est la
   vraie pile. La plateforme `simulation` remplace l'émission radio par des
   paquets UDP sur localhost. Tout le reste (MLE, 6LoWPAN, CoAP, IPv6) est réel.
3. **Un nœud = un processus.** Donc 4 nœuds = 4 processus `ot-cli-*` pilotés par
   leur entrée/sortie standard. C'est ce qui rend le pilotage scriptable.

---

## 2. Préparer la machine

### 2.1 Vérifier qu'on est bien dans WSL2

```bash
uname -r          # doit contenir "microsoft" (noyau WSL)
nproc             # nombre de CPU
df -h /           # espace libre
```

**Pourquoi** : tout le projet tourne dans WSL, pas dans Windows. Les builds sur
`/mnt/c` (système de fichiers Windows) sont très lents et `inotify` n'y
fonctionne pas. D'où la règle : **sources et builds dans `~/src`, jamais sur
`/mnt/c`**.

### 2.2 Installer la chaîne de compilation

```bash
sudo apt-get update
sudo apt-get install -y build-essential cmake ninja-build \
                        autoconf automake libtool patch git
```

| Paquet | À quoi il sert |
|---|---|
| `build-essential` | `gcc`, `g++`, `make` : OpenThread est du C++ |
| `cmake` | génère le build (OpenThread n'a pas de Makefile écrit à la main) |
| `ninja-build` | exécute le build, beaucoup plus rapide que `make` |
| `autoconf`, `automake`, `libtool`, `patch` | utilisés par les scripts d'OpenThread et ses dépendances |
| `git` | récupérer les sources |

**Pourquoi pas `apt install openthread`** : il n'existe pas de paquet Debian
d'OpenThread en mode simulation. On compile depuis les sources, c'est aussi ce
que fait la doc officielle.

### 2.3 Créer le venv Python

```bash
python3 -m venv ~/venvs/tp-iot
~/venvs/tp-iot/bin/pip install aiocoap paho-mqtt
```

| Bibliothèque | Rôle |
|---|---|
| `aiocoap` | client/serveur CoAP en Python — servira au service d'interrogation de la plateforme |
| `paho-mqtt` | client MQTT — c'est lui qui publie les mesures |

**Pourquoi un venv** : le Python système d'Ubuntu refuse `pip install` (PEP 668).
Un venv isole aussi les versions : le TP ne cassera pas si tu installes autre
chose plus tard.

**Conséquence pratique** : `paho-mqtt` n'est **pas** dans le Python système.
D'où la ligne dans `start-thread.sh` qui préfère `~/venvs/tp-iot/bin/python`.

### 2.4 Plafonner la mémoire de WSL2

Créer `C:\Users\<toi>\.wslconfig` :

```ini
[wsl2]
memory=6GB
swap=4GB
```

**Pourquoi** : par défaut WSL2 prend 50 % de la RAM physique. Avec 7,2 Go, ça
fait 3,6 Go — insuffisant pour ChirpStack + PostgreSQL + Redis + le maillage
Thread + le dashboard. Attention : les conteneurs Docker Desktop tournent
**dans** cette même VM, ils comptent dans ce budget.

Appliquer : `wsl --shutdown` depuis PowerShell (ça coupe la session).

---

## 3. Récupérer les sources

```bash
git clone https://github.com/EskoDijk/ot-ns.git ~/src/ot-ns
cd ~/src/ot-ns
git submodule update --init --recursive
```

**Pourquoi ce dépôt** : c'est celui que cite le sujet. Il contient OTNS (le
simulateur graphique) **et** un sous-module `openthread/` — c'est-à-dire les
sources de la pile. Même si on n'utilise pas OTNS, ce dépôt est le moyen le plus
simple d'avoir les bonnes sources au bon endroit.

**Pourquoi `git submodule`** : le sous-module n'est pas cloné par défaut. Sans
cette commande, `openthread/` est vide et le build échoue avec une erreur peu
parlante.

---

## 4. Compiler la pile

### 4.1 Deux plateformes, ne pas se tromper

| Plateforme | Binaires | Utilisable seule ? |
|---|---|---|
| `external` / rfsim | `ot-rfsim/ot-versions/ot-cli-ftd` | **non** : exige un socket Unix fourni par le dispatcher OTNS |
| `simulation` | `build/simulation/examples/apps/cli/ot-cli-ftd` | **oui** : radio virtuelle UDP autonome |

C'est le piège n°1 du projet. `./script/install-nodes` (le script OTNS) ne
produit que la première famille. Si tu lances ces binaires à la main, tu obtiens :

```
Usage: ot-cli-ftd <NodeId> <OTNS-Unix-socket-file> [seed]
```

### 4.2 La commande de build

```bash
cd ~/src/ot-ns/openthread
OT_CMAKE_NINJA_TARGET="ot-cli-ftd ot-cli-mtd" ./script/cmake-build simulation
```

Découpage :

| Élément | Ce que ça fait |
|---|---|
| `OT_CMAKE_NINJA_TARGET="ot-cli-ftd ot-cli-mtd"` | ne compile **que** ces deux exécutables (sinon on compile tout OpenThread, inutile ici) |
| `./script/cmake-build` | script d'OpenThread : configure CMake puis lance ninja |
| `simulation` | nom du preset : active la plateforme simulation (radio UDP) |

Durée : ~10-15 min la première fois, quelques secondes en incrémental.

### 4.3 Vérifier

```bash
ls -la ~/src/ot-ns/openthread/build/simulation/examples/apps/cli/ot-cli-*
```

Tu dois voir `ot-cli-ftd` (~82 Mo) et `ot-cli-mtd` (~64 Mo). **FTD** = Full
Thread Device (peut être Leader ou routeur), **MTD** = Minimal Thread Device
(reste enfant).

---

## 5. Premier nœud à la main

C'est l'étape la plus importante : tout le reste n'est que l'automatisation de
ce que tu fais ici.

```bash
mkdir -p /tmp/essai && cd /tmp/essai
~/src/ot-ns/openthread/build/simulation/examples/apps/cli/ot-cli-ftd 1
```

Tu obtiens une invite `>`. Le `1` est l'identifiant du nœud : il détermine le
port UDP de la radio virtuelle (`base + 1`). Deux nœuds ne doivent jamais avoir
le même identifiant.

### 5.1 Créer le réseau (le dataset)

```
> dataset init new
Done
> dataset commit active
Done
> dataset active -x
0e08000000000001000000030000104a0300001a35060004001fffe002085616546dbdb73ad1...
```

| Commande | Ce qu'elle fait | Pourquoi |
|---|---|---|
| `dataset init new` | génère des paramètres de réseau aléatoires | c'est la « carte d'identité » du réseau : canal, PAN ID, clé réseau, nom, PSKc |
| `dataset commit active` | applique ce dataset comme dataset actif | sans ça, les paramètres restent en brouillon |
| `dataset active -x` | affiche le dataset en hexadécimal (TLV) | c'est ce qu'on va copier dans les autres nœuds |

Le dataset est encodé en **TLV** (Type-Length-Value). Les champs qui comptent :

| Champ | Exemple | Rôle |
|---|---|---|
| Channel | 16 | canal radio |
| Ext PAN ID | `5616546dbdb73ad1` | identifiant du réseau |
| Mesh Local Prefix | `fd2a:27c:24f6:7000::/64` | préfixe IPv6 du maillage |
| Network Key | `6e817bd3…` | clé de chiffrement de la couche réseau |
| Network Name | `OpenThread-5ac0` | nom lisible |
| PAN ID | `0x5ac0` | identifiant court |

**Point clé** : tous les nœuds doivent avoir **exactement** le même dataset,
sinon ils forment des réseaux séparés.

### 5.2 Démarrer la pile

```
> ifconfig up
Done
> thread start
Done
> state
leader
```

| Commande | Ce qu'elle fait |
|---|---|
| `ifconfig up` | active l'interface réseau (comme `ip link set up`) |
| `thread start` | démarre la pile Thread : le nœud cherche un réseau, sinon il en crée un |
| `state` | état courant : `disabled`, `detached`, `child`, `router`, `leader` |

Un nœud seul devient `leader` : il crée la partition. Ce n'est pas un « chef »,
c'est celui qui détient le dataset et attribue les adresses de routage.

### 5.3 Lire les adresses — la distinction qui compte

```
> rloc16
c800
> ipaddr
fd2a:27c:24f6:7000:0:ff:fe00:c800
fd2a:27c:24f6:7000:e0ae:61ad:2fee:c2a7
fe80:0:0:0:...
```

| Adresse | Ce que c'est | Change quand ? |
|---|---|---|
| `…:0:ff:fe00:c800` | **RLOC16** : adresse de routage, dérivée du RLOC16 | à chaque changement de topologie |
| `…:e0ae:61ad:2fee:c2a7` | **ML-EID** : adresse stable du nœud | jamais |
| `fe80:…` | adresse lien-local | jamais, mais non routable |

**Règle** : on interroge **toujours** le ML-EID. Le RLOC16 sert seulement à
lire la topologie (un enfant porte l'identifiant de son parent + 1).

Comment les reconnaître dans `ipaddr` : le ML-EID est l'adresse qui commence par
le préfixe mesh-local (`fd…`) et qui **ne contient pas** `0:ff:fe00:` (ce motif
marque les RLOC/ALOC).

### 5.4 Sortir

```
> exit
```

Le processus se termine. Le flash est écrit dans le répertoire courant
(`tmp/0_1.flash`) : c'est ce qui fait que le ML-EID sera identique au prochain
lancement. **Si tu supprimes ce répertoire, tu changes d'identité.**

---

## 6. Deuxième nœud : la formation du réseau

Lance un second nœud **dans un autre répertoire** (sinon les deux écrivent le
même flash) :

```bash
mkdir -p /tmp/essai2 && cd /tmp/essai2
~/src/ot-ns/openthread/build/simulation/examples/apps/cli/ot-cli-ftd 2
```

```
> dataset set active 0e08000000000001000000030000104a0300001a35060004001fffe0...
Done
> dataset active -x
0e08000000000001000000030000104a0300001a35060004001fffe0...   ← identique ?
> ifconfig up
Done
> thread start
Done
> state
child
```

| Commande | Pourquoi |
|---|---|
| `dataset set active <hex>` | injecte le dataset du premier nœud (sans `-x` : la forme `-x` renvoie `Error 7: InvalidArgs`) |
| `dataset active -x` | **relit** pour vérifier l'égalité octet par octet — ne saute pas cette étape |
| `ifconfig up` + `thread start` | comme pour le premier |

Ce qui se passe ensuite, en une vingtaine de secondes :

1. le nœud 2 émet des **MLE Parent Requests** ;
2. le leader répond, le nœud s'attache → `child` ;
3. après un moment, OpenThread le **promeut routeur** (il a les capacités d'un
   FTD) → `router`.

C'est pour ça qu'un FTD peut être brièvement `child` puis `router`. Un MTD, lui,
reste `child` : il n'a pas la capacité de router.

### 6.1 Vérifier la connectivité

Depuis le nœud 2 :

```
> ping fd2a:27c:24f6:7000:e0ae:61ad:2fee:c2a7 32 4 1
40 bytes from fd2a:...:c2a7: icmp_seq=1 hlim=64 time=6ms
4 packets transmitted, 4 packets received. Packet loss = 0.0%.
```

Syntaxe : `ping <adresse> [taille] [nombre] [intervalle]`. L'argument 2 est la
**taille**, pas le nombre — erreur classique.

---

## 7. CoAP à la main

### 7.1 Démarrer le serveur CoAP d'un nœud

```
> coap start
Done
> coap resource sensor
Done
> coap set {"temperature":21.5}
Done
```

| Commande | Ce qu'elle fait |
|---|---|
| `coap start` | démarre le serveur CoAP sur le port UDP 5683 |
| `coap resource sensor` | déclare la ressource `/sensor` |
| `coap set <contenu>` | définit le contenu **servi** par cette ressource |

### 7.2 Le comportement qui surprend

Il n'existe **pas** de commande `coap response` dans cette CLI. La réponse à une
requête reçue est **automatique** : elle renvoie le dernier contenu passé à
`coap set`. Vérifiable dans les sources (`src/cli/cli_coap.cpp`,
`HandleRequest`).

Conséquence de conception : le contenu est **rafraîchi périodiquement** par le
pilote, au lieu d'être composé à la volée à chaque requête. C'est assumé et
documenté — en production, ce serait le firmware du capteur.

### 7.3 Interroger depuis un autre nœud

```
> coap get fd2a:27c:24f6:7000:e0ae:61ad:2fee:c2a7 sensor con
Done
coap response from fd2a:...:c2a7 with payload: 7b2274656d7065726174757265223a32312e357d
```

| Élément | Ce que ça veut dire |
|---|---|
| `con` | message **confirmable** : retransmis tant qu'il n'y a pas d'ACK |
| `with payload: 7b22…` | le payload est affiché en **hexadécimal** (`OutputBytes` imprime `%02x` par octet) |

Décoder à la main :

```bash
python3 -c "print(bytes.fromhex('7b2274656d7065726174757265223a32312e357d').decode())"
# {"temperature":21.5}
```

### 7.4 Le patch obligatoire

`coap set` avec un JSON de 4 mesures (~69 octets) échoue :

```
> coap set {"node_id":3,"temperature":23.8,"humidity":53.2,"pressure":1014.7,"battery":88.4}
Error 7: InvalidArgs
```

**Pourquoi** : la CLI limite le contenu d'une ressource à 15 octets
(`kMaxBufferSize = 16` dans `src/cli/cli_coap.hpp`). C'est un tampon de
débogage, pas un serveur applicatif.

Le patch, une ligne :

```diff
- static constexpr uint16_t kMaxBufferSize = 16;
+ static constexpr uint16_t kMaxBufferSize = 256; // [TP-RT908] tampon de debug trop court pour le JSON capteur
```

Puis rebuild incrémental :

```bash
cd ~/src/ot-ns/openthread
OT_CMAKE_NINJA_TARGET="ot-cli-ftd ot-cli-mtd" ./script/cmake-build simulation
```

**À ne pas oublier** : ce patch est dans `~/src/ot-ns`, pas dans le clone livré
`RT908/openthread`. Un rebuild depuis le dépôt livré casse `coap set`.

### 7.5 L'expiration sur un nœud mort

Arrête un nœud, puis fais un GET vers son ML-EID :

```
> coap get fd2a:...:4e8c sensor con
Done
(rien pendant ~40 s)
coap receive response error 28: ResponseTimeout
```

Deux choses à retenir :

1. **Le silence d'abord** : la pile retransmet (ACK_TIMEOUT 2 s, facteur 1.5,
   4 retransmissions) sans rien imprimer. Le service d'interrogation doit donc
   avoir **son propre** délai d'expiration, indépendant de la pile.
2. **L'erreur arrive après** : ~85 s dans nos mesures, alors que le service
   déclare l'échec à 30-40 s. C'est exactement pour ça que l'API du TP a des
   états `envoyée / en attente / réussie / expirée` gérés côté service.

---

## 8. Automatiser : le pilote

### 8.1 Pourquoi un pilote

À la main, monter 4 nœuds = 4 terminaux, ~20 commandes, et aucune traçabilité.
Le pilote fait la même chose en pilotant `stdin`/`stdout` de chaque processus,
journalise tout, et reste en avant-plan.

### 8.2 La structure du fichier

```
thread_driver.py
├── constantes (chemins, périodes, MQTT)
├── log() / iso_now()
├── MqttPublisher        ← publication des mesures
├── SensorModel          ← génération des mesures
├── Node                 ← pilotage d'un processus CLI
├── parse_coap_response  ← décodage du payload hex
├── validate_measure     ← contrôle des plages
├── boot_node / wait_states / parse_ipaddr
├── coap_setup / start_sensor_updater / coap_get / demo_coap
└── main()               ← le scénario complet
```

### 8.3 Le piège central : l'invite sans retour à la ligne

La CLI écrit `> ` **sans `\n`**. Donc :

```python
line = proc.stdout.readline()   # ❌ bloque pour toujours
```

La solution : lire par blocs, dans un thread dédié.

```python
def _reader(self):
    fd = self.proc.stdout.fileno()
    while not self.stop_flag.is_set():
        ready, _, _ = _select.select([fd], [], [], 0.2)   # ①
        if not ready:
            continue
        data = os.read(fd, 65536)                          # ②
        if data == b"":
            self.q.put(("eof", ""))                        # ③
            return
        self._journal(data)                                # ④
        self.buf += data                                   # ⑤
        self._dispatch_lines()                             # ⑥
```

| # | Ligne | Ce qu'elle fait | Pourquoi |
|---|---|---|---|
| ① | `select([fd], [], [], 0.2)` | attend qu'il y ait des octets, max 0,2 s | permet de vérifier `stop_flag` régulièrement sans bloquer |
| ② | `os.read(fd, 65536)` | lit ce qui est disponible | `readline()` attendrait un `\n` qui ne vient jamais |
| ③ | `data == b""` | EOF = processus mort | sinon on boucle à l'infini sur un fd fermé |
| ④ | `_journal(data)` | écrit brut dans `logs/nodeN.log` | trace complète, indispensable pour déboguer |
| ⑤ | `self.buf += data` | accumule | un bloc peut couper une ligne en deux |
| ⑥ | `_dispatch_lines()` | découpe et classe les lignes complètes | c'est là que le sens apparaît |

Le découpage :

```python
while b"\n" in self.buf:
    raw, self.buf = self.buf.split(b"\n", 1)      # une ligne complète
    line = raw.rstrip(b"\r").decode("utf-8", errors="replace")
    while line.startswith(">"):
        line = line[1:].lstrip()                  # enlève l'invite collée
    if line == "Done":
        self.q.put(("status", "Done"))            # fin de commande
    elif line.startswith("Error "):
        self.q.put(("status", line))              # échec de commande
    elif line.startswith("coap request from"):
        self.events.append(("request", line, time.time()))   # événement async
    elif line.startswith("coap response from"):
        self.events.append(("response", line, time.time()))
    else:
        self.q.put(("line", line))                # sortie normale
```

**Pourquoi séparer `status` / `event` / `line`** : une commande se termine par
`Done` ou `Error …`. Les lignes `coap request/response` arrivent **sans qu'on
ait demandé quoi que ce soit** (c'est de l'asynchrone). Si on les mélangeait, une
réponse CoAP pourrait être prise pour la sortie de la commande suivante.

### 8.4 Envoyer une commande et attendre sa fin

```python
def cmd(self, command, timeout_s=10.0):
    with self.cmd_lock:                                  # ①
        self.proc.stdin.write((command + "\n").encode())
        self.proc.stdin.flush()                          # ②
        lines, status = [], "Timeout"
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            kind, payload = self.q.get(timeout=0.4)      # ③
            if kind == "status":
                status = payload                         # ④
                break
            if kind == "event":
                continue                                 # ⑤
            if kind == "line":
                if payload == command:
                    continue                             # ⑥
                lines.append(payload)
        return lines, status
```

| # | Pourquoi |
|---|---|
| ① | un seul émetteur à la fois : deux threads qui écrivent dans le même stdin mélangent les commandes |
| ② | sans `flush`, la commande reste dans le tampon et rien ne se passe |
| ③ | on consomme la file remplie par le thread lecteur |
| ④ | `Done` ou `Error …` = la commande est finie |
| ⑤ | les événements CoAP sont déjà stockés dans `self.events`, on ne les mélange pas |
| ⑥ | la CLI réaffiche la commande envoyée : on l'ignore |

### 8.5 Le modèle capteur

```python
def next_measure(self) -> dict:
    elapsed = time.time() - self.t0
    self.t = self._walk(self.t + 0.15 * math.sin(elapsed / 37.0),
                        0.35, *self.RANGES["temperature"])     # ①
    self.h = self._walk(self.h + 0.3 * math.cos(elapsed / 53.0),
                        0.8, *self.RANGES["humidity"])
    self.p = self._walk(self.p + 0.4 * math.sin(elapsed / 91.0),
                        0.5, *self.RANGES["pressure"])
    self.b = max(0.0, self.b - 0.008)                          # ②
    return {"node_id": self.node_id, "temperature": round(self.t, 1), ...}
```

| # | Ce que ça fait | Pourquoi |
|---|---|---|
| ① | tendance sinusoïdale + marche aléatoire bornée | une valeur purement aléatoire à chaque lecture n'a aucune crédibilité physique ; une sinusoïde seule est trop régulière |
| ② | décroissance lente de la batterie | une batterie qui remonte n'a pas de sens |

`_walk()` borne le résultat dans les plages du sujet :

```python
def _walk(self, value, step, lo, hi):
    value += self.rng.uniform(-step, step)
    return max(lo, min(hi, value))
```

**Pourquoi borner ici et pas seulement à la validation** : le sujet exige que
les mesures hors plage soient rejetées **et comptabilisées**. Pour la démo, on
veut un flux valide ; les rejets se démontrent en injectant volontairement une
valeur aberrante.

### 8.6 Décoder une réponse CoAP

```python
def parse_coap_response(line):
    m = line.split("with payload:")            # ①
    addr = m[0].replace("coap response from", "").strip().split()[0]   # ②
    hx = m[1].strip().split()[0]               # ③
    return addr, bytes.fromhex(hx)             # ④
```

| # | Pourquoi |
|---|---|
| ① | la ligne a la forme `coap response from <addr> with payload: <hex>` |
| ② | `.split()[0]` : l'adresse peut être suivie d'options (`OBS=…`) |
| ③ | idem côté payload : on ne garde que le premier token |
| ④ | `bytes.fromhex` transforme l'hex en octets, puis `json.loads` en dict |

### 8.7 Le déroulé de `main()`

| Étape | Code | Ce que ça fait |
|---|---|---|
| 1 | `dataset_from_file()` | recharge `dataset.txt` s'il existe → relance à l'identique |
| 2 | `Node(1, "ot-cli-ftd")` + `dataset init new` | crée le réseau au premier lancement |
| 3 | `boot_node()` ×3 | injecte le dataset, `ifconfig up`, `thread start` |
| 4 | `wait_states()` | poll `state` jusqu'à `leader/router/child/child` |
| 5 | `parse_ipaddr()` | extrait le ML-EID (adresse `fd…` sans `0:ff:fe00:`) |
| 6 | `MqttPublisher()` | ouvre la connexion MQTT (non bloquante) |
| 7 | `coap_setup()` | `coap start` + `coap resource sensor` sur les 4 |
| 8 | `start_sensor_updater()` | thread qui fait `coap set` + publication MQTT toutes les 4 s |
| 9 | `demo_coap()` | les scénarios de démonstration |
| 10 | `signal.pause()` | le réseau reste en fonction jusqu'à Ctrl-C |

---

## 9. Publier sur MQTT

### 9.1 Pourquoi

Sans MQTT, le réseau Thread est une démonstration isolée : personne ne voit ses
mesures. La publication est le **point de raccordement** au reste de la
plateforme (collecteur → stockage → dashboard).

### 9.2 Le code, commenté

```python
class MqttPublisher:
    def __init__(self):
        self.client = None
        self.seq = {}
        try:
            import paho.mqtt.client as mqtt
        except ImportError:
            log("MQTT indisponible: paho-mqtt absent")
            return                                   # ①
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id="thread-driver")   # ②
        self.client.reconnect_delay_set(min_delay=1, max_delay=30)  # ③
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.connect_async(MQTT_HOST, MQTT_PORT, keepalive=30)  # ④
        self.client.loop_start()                     # ⑤
```

| # | Ce que ça fait | Pourquoi |
|---|---|---|
| ① | sort proprement si paho manque | le réseau Thread doit rester démontrable sans la plateforme |
| ② | `CallbackAPIVersion.VERSION2` | paho 2.x a changé l'API ; sans ça, `TypeError` |
| ③ | reconnexion 1 s → 30 s | ne pas marteler le broker s'il est absent |
| ④ | `connect_async` au lieu de `connect` | **ne bloque pas** : `connect` lèverait une exception si le broker est absent |
| ⑤ | `loop_start()` | thread interne qui gère réseau + reconnexions |

La publication :

```python
def publish_measure(self, ml_eid, measure):
    seq = self.seq.get(ml_eid, 0) + 1
    self.seq[ml_eid] = seq
    self._publish(f"{MQTT_PREFIX}/thread/up/{ml_eid}", {
        "network": "thread",
        "node_id": ml_eid,
        "timestamp": iso_now(),
        "metrics": {k: measure[k] for k in
                    ("temperature", "humidity", "pressure", "battery")},
        "seq": seq,
    })
```

| Champ | Pourquoi |
|---|---|
| `network` | le collecteur traite 3 réseaux : il doit savoir d'où vient la mesure |
| `node_id` = ML-EID | adresse stable : l'identifiant ne change pas quand la topologie bouge |
| `timestamp` | horodatage de la plateforme (le nœud n'a pas d'horloge fiable) |
| `metrics` | uniquement les 4 mesures, au format du modèle commun |
| `seq` | compteur par nœud : permet de détecter doublons et trous |

### 9.3 Les topics

| Topic | QoS | Retenu | Pourquoi |
|---|---|---|---|
| `tpiot/site/thread/up/<ML-EID>` | 1 | non | une mesure perdue troue l'historique ; QoS 2 quadruple les échanges pour rien |
| `tpiot/site/node/<ML-EID>/status` | 1 | **oui** | un dashboard qui arrive après coup voit l'état immédiatement |
| `tpiot/site/thread/driver/status` | 1 | **oui** | LWT du pilote : `online` à la connexion, `offline` si le conteneur meurt brutalement |

### 9.4 Tester

```bash
# broker jetable (le vrai sera le conteneur eclipse-mosquitto)
/tmp/mqttbroker/bin/amqtt &

# espionner
mosquitto_sub -h 127.0.0.1 -t 'tpiot/#' -v

# lancer le réseau
~/src/thread/start-thread.sh
```

Attendu : 4 topics `.../thread/up/...` toutes les 4 s, et 4 `.../status` à
`online`.

Test de robustesse : coupe le broker → `MQTT: deconnecte` ; relance-le →
`MQTT: connecte` et la publication reprend seule.

---

## 10. Déboguer

| Besoin | Commande |
|---|---|
| ce que fait le pilote | `tail -f ~/src/thread/logs/driver.log` |
| ce que dit un nœud | `tail -f ~/src/thread/logs/node3.log` |
| les adresses | `cat ~/src/thread/nodes.json` |
| le réseau est-il monté | `pgrep -af "apps/cli/ot-cli-[fm]"` |
| le broker reçoit-il | `mosquitto_sub -h 127.0.0.1 -t 'tpiot/#' -v` |
| la GUI OTNS | `http://localhost:8997/visualize?addr=localhost:8998` |

**Règle** : quand quelque chose ne marche pas, lis `logs/nodeN.log` en brut. La
CLI y écrit tout, y compris ce qu'elle refuse.

---

## 11. Passer à Docker

Objectif : `docker compose up -d` et le réseau tourne, sans rien installer sur
la machine. On y va dans l'ordre, chaque étape est vérifiable seule.

### 11.1 Décider ce qui entre dans l'image

Trois options pour les binaires `ot-cli-*` :

| Option | Avantage | Inconvénient |
|---|---|---|
| Copier les binaires compilés sur l'hôte | rapide | l'image dépend de ta machine ; build non reproductible |
| Recompiler à chaque `up` | simple | ~15 min à chaque démarrage, inacceptable |
| **Build multi-étapes** | reproductible, image finale légère | un `Dockerfile` un peu plus long |

On prend la troisième. Le principe : deux `FROM` dans le même fichier. Le
premier compile, le second exécute, et **seul le second devient l'image**. La
chaîne de compilation ne part jamais chez le correcteur.

### 11.2 Épingler les versions

Avant d'écrire une ligne, récupère le commit exact d'OpenThread que tu as
testé :

```bash
cd ~/src/ot-ns/openthread && git rev-parse HEAD
# 22cc9c363224b0fa6fe4dcc9befe732aacae27d0
```

C'est ce SHA que tu mets dans le `Dockerfile`. Épingler une branche (`main`)
serait une faute : ton image changerait sans que tu aies rien modifié, et un
jour le build casserait sans cause visible.

### 11.3 Écrire le `Dockerfile`

```dockerfile
# syntax=docker/dockerfile:1
ARG OT_REPO=https://github.com/openthread/openthread.git
ARG OT_SHA=22cc9c363224b0fa6fe4dcc9befe732aacae27d0

FROM ubuntu:24.04 AS build
ARG OT_REPO
ARG OT_SHA

RUN apt-get update && apt-get install -y --no-install-recommends \
        git ca-certificates build-essential cmake ninja-build \
        autoconf automake libtool pkg-config python3 \
    && rm -rf /var/lib/apt/lists/*
```

`--no-install-recommends` évite d'embarquer des centaines de Mo inutiles ;
`rm -rf /var/lib/apt/lists/*` supprime le cache APT dans la même couche, sinon
il reste dans l'image pour toujours.

```dockerfile
WORKDIR /src
RUN git init -q openthread \
    && cd openthread \
    && git remote add origin "${OT_REPO}" \
    && git fetch -q --depth 1 origin "${OT_SHA}" \
    && git checkout -q FETCH_HEAD \
    && git submodule update -q --init --recursive --depth 1
```

`git fetch --depth 1 origin <SHA>` récupère **un seul commit**, pas
l'historique. GitHub accepte un SHA en `fetch` (vérifié). `FETCH_HEAD` est ce
qu'on vient de récupérer : on le checkout sans connaître de nom de branche.

```dockerfile
RUN sed -i \
        's/static constexpr uint16_t kMaxBufferSize = 16;/static constexpr uint16_t kMaxBufferSize = 256; \/\/ [TP-RT908] JSON capteur (69 octets)/' \
        /src/openthread/src/cli/cli_coap.hpp \
    && grep -q "kMaxBufferSize = 256" /src/openthread/src/cli/cli_coap.hpp
```

Le patch du §7.4, appliqué au build. Le `grep` derrière est essentiel : si
OpenThread déplace la ligne, le `sed` ne remplace rien, le `grep` échoue et
**le build s'arrête**. Un build rouge vaut mieux qu'une image qui a l'air
bonne et qui casse `coap set` trois semaines plus tard.

```dockerfile
WORKDIR /src/openthread
RUN OT_CMAKE_NINJA_TARGET="ot-cli-ftd ot-cli-mtd" ./script/cmake-build simulation
```

`OT_CMAKE_NINJA_TARGET` limite la compilation aux deux exécutables utiles.
Compiler tout OpenThread prendrait beaucoup plus longtemps pour rien.

```dockerfile
FROM ubuntu:24.04

RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-venv \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir paho-mqtt==2.2.0

COPY --from=build \
     /src/openthread/build/simulation/examples/apps/cli/ot-cli-ftd \
     /opt/ot/bin/ot-cli-ftd
COPY --from=build \
     /src/openthread/build/simulation/examples/apps/cli/ot-cli-mtd \
     /opt/ot/bin/ot-cli-mtd

COPY thread_driver.py /app/thread_driver.py

ENV OT_BIN_DIR=/opt/ot/bin \
    THREAD_STATE_DIR=/app/state \
    PYTHONUNBUFFERED=1

WORKDIR /app
CMD ["/opt/venv/bin/python", "/app/thread_driver.py"]
```

`COPY --from=build` : deux fichiers traversent d'un étage à l'autre, rien
d'autre. `paho-mqtt==2.2.0` est épinglé parce que la 2.x a changé la signature
des callbacks — une montée de version silencieuse casserait la connexion.
`PYTHONUNBUFFERED=1` : sans ça, `docker compose logs` reste muet pendant des
minutes, Python bufferisant ses `print`.

### 11.4 Adapter le pilote

Trois changements, aucun ne touche au comportement réseau :

```python
BIN_DIR = os.environ.get("OT_BIN_DIR", os.path.expanduser("~/src/ot-ns/openthread/build/simulation/examples/apps/cli"))
STATE_DIR = os.environ.get("THREAD_STATE_DIR", os.path.expanduser("~/src/thread"))
```

Le défaut reste le chemin de l'hôte : le même fichier tourne dans les deux
modes, pas de fork à maintenir.

```python
def _sigterm(signum, frame):
    raise KeyboardInterrupt
signal.signal(signal.SIGTERM, _sigterm)
```

`docker compose down` envoie `SIGTERM`. Sans handler, Python meurt sans passer
par son `finally` : les nœuds ne sont pas arrêtés et les statuts `offline` ne
sont jamais publiés. Avec, le pilote se comporte comme sur un `Ctrl-C`.

Et `MQTT_HOST` par défaut à `127.0.0.1`, surchargé à `mosquitto` par le
compose.

### 11.5 Écrire le compose

```yaml
name: tpiot

services:
  mosquitto:
    image: eclipse-mosquitto:2
    restart: unless-stopped
    environment:
      MQTT_USER: ${MQTT_USER:-tpiot}
      MQTT_PASS: ${MQTT_PASS:?definir MQTT_PASS dans .env}
    volumes:
      - ./docker/mosquitto/mosquitto.conf:/mosquitto/config/mosquitto.conf:ro
      - ./docker/mosquitto/acl:/mosquitto/config/acl:ro
      - ./docker/mosquitto/entrypoint.sh:/entrypoint.sh:ro
      - mosquitto-data:/mosquitto/data
    entrypoint: ["/bin/sh", "/entrypoint.sh"]
    ports:
      - "1883:1883"
    healthcheck:
      test: ["CMD-SHELL", "mosquitto_pub -h 127.0.0.1 -u \"$$MQTT_USER\" -P \"$$MQTT_PASS\" -t 'tpiot/site/internal/health' -n"]
      interval: 10s
      timeout: 5s
      retries: 6
      start_period: 5s
    networks: [iot-backbone]

  thread:
    build:
      context: ./thread
    restart: unless-stopped
    depends_on:
      mosquitto:
        condition: service_healthy
    environment:
      MQTT_HOST: mosquitto
      MQTT_PORT: "1883"
      MQTT_USER: ${MQTT_USER:-tpiot}
      MQTT_PASS: ${MQTT_PASS:?definir MQTT_PASS dans .env}
      MQTT_PREFIX: tpiot/site
    volumes:
      - thread-state:/app/state
    networks: [iot-thread, iot-backbone]
    healthcheck:
      test: ["CMD-SHELL", "test -s /app/state/nodes.json || exit 1"]
      interval: 15s
      timeout: 5s
      retries: 20
      start_period: 90s

volumes:
  mosquitto-data:
  thread-state:

networks:
  iot-thread:
    name: iot-thread
  iot-backbone:
    name: iot-backbone
```

Les points qui comptent :

- `${MQTT_PASS:?...}` : **erreur bloquante** si la variable manque. Mieux vaut
  un compose qui refuse de démarrer qu'un broker sans mot de passe.
- `$$MQTT_USER` dans le healthcheck : `$$` est un `$` échappé, c'est Docker qui
  substitue, pas Compose.
- `condition: service_healthy` : le pilote ne démarre pas avant que le broker
  réponde vraiment.
- `thread-state:/app/state` : dataset + flash + logs. C'est ce qui garde les
  ML-EID (donc les topics MQTT) stables d'un `down`/`up` à l'autre.
- `test -s nodes.json` : ce fichier n'est écrit qu'après la formation du
  maillage et la démo CoAP. Le healthcheck valide donc toute la chaîne, pas
  juste « le processus tourne ». Le pilote supprime le fichier du run précédent
  au démarrage, sinon un conteneur redémarré serait `healthy` trop tôt.

### 11.6 Le broker : authentification et ACL

`docker/mosquitto/mosquitto.conf` :

```
listener 1883
allow_anonymous false
password_file /mosquitto/data/passwd
acl_file /mosquitto/config/acl
persistence true
persistence_location /mosquitto/data/
log_dest stdout
log_type error
log_type warning
log_type notice
```

`docker/mosquitto/acl` :

```
user tpiot
topic readwrite tpiot/#
```

`docker/mosquitto/entrypoint.sh` :

```sh
#!/bin/sh
set -eu

: "${MQTT_USER:=tpiot}"
: "${MQTT_PASS:?MQTT_PASS doit etre defini (voir .env.example)}"

mkdir -p /mosquitto/data
rm -f /mosquitto/data/passwd
mosquitto_passwd -b -c /mosquitto/data/passwd "$MQTT_USER" "$MQTT_PASS"
chown -R mosquitto:mosquitto /mosquitto/data 2>/dev/null || true

exec mosquitto -c /mosquitto/config/mosquitto.conf
```

Le `rm -f` n'est pas une précaution : `mosquitto_passwd -c` **refuse**
d'écraser un fichier existant, et au deuxième démarrage le volume en contient
déjà un. Sans lui, le conteneur boucle. Le `chown` est nécessaire parce que
Mosquitto abandonne ses privilèges après le démarrage et doit pouvoir écrire
dans `/mosquitto/data`. Le `exec` fait de Mosquitto le PID 1, donc il reçoit
les signaux d'arrêt de Docker.

### 11.7 Construire et lancer

```bash
cd /mnt/c/Users/rausc/School/RT908
cp .env.example .env && $EDITOR .env     # changer MQTT_PASS
docker compose config                    # valide la syntaxe, sans rien lancer
docker compose up -d --build             # ~4 min la première fois
docker compose ps                        # les deux doivent être "healthy"
```

`docker compose config` est le premier réflexe : il résout les variables et
affiche le compose final. Une erreur de syntaxe ou une variable manquante se
voit là, pas au milieu d'un build de 4 minutes.

### 11.8 Vérifier

```bash
# le pilote a formé le maillage et publié
docker compose logs thread | tail -30

# les fichiers d'état sont bien dans le volume
docker compose exec thread ls -l /app/state/logs/
docker compose exec thread cat /app/state/nodes.json

# le flux MQTT, sans rien installer sur l'hôte
docker compose exec mosquitto mosquitto_sub -h 127.0.0.1 \
    -u tpiot -P "$MQTT_PASS" -t 'tpiot/#' -v
```

Tu dois voir 4 topics `tpiot/site/thread/up/<ML-EID>` toutes les 4 s, 4 topics
`.../status` à `online` et un topic `tpiot/site/thread/driver/status` à
`online`.

### 11.9 Rejouer les scénarios de robustesse

```bash
# redémarrage du broker : le pilote se reconnecte seul
docker compose restart mosquitto
docker compose logs thread | tail -5      # deconnecte -> connecte en ~7 s

# arrêt propre : les statuts passent à offline
docker compose down

# réseau neuf (nouveaux ML-EID)
docker compose down -v && docker compose up -d
```

### 11.10 Les pièges de cette étape

| Symptôme | Cause | Correctif |
|---|---|---|
| conteneur mosquitto en boucle | `mosquitto_passwd -c` sur un fichier existant | `rm -f` avant régénération |
| healthcheck broker jamais vert | `mosquitto_sub -C 1` attend un message qui n'arrive pas avant `thread` | tester `mosquitto_pub -n` |
| `down` prend 10 s puis tue | `SIGTERM` ignoré | handler `SIGTERM` → `KeyboardInterrupt` |
| logs vides | Python bufferise | `PYTHONUNBUFFERED=1` |
| build cassé après mise à jour d'OpenThread | le `sed` ne trouve plus la ligne | c'est voulu : le `grep` fait échouer le build |
| ML-EID qui changent | volume effacé (`down -v`) | garder `thread-state` |
| ping-pong `connecte`/`deconnecte` | deux pilotes, même `client_id` | n'en lancer qu'un (natif **ou** conteneur) |

### 11.11 Le Border Router (non fait, et pourquoi)

Sans Border Router, l'hôte ne peut pas faire un `GET coap://[<ML-EID>]/sensor` :
le préfixe mesh-local est interne au maillage. Ce n'est **pas** un problème ici,
puisque c'est le pilote — à l'intérieur du conteneur — qui interroge les nœuds
et publie. À ajouter seulement si un service extérieur devait adresser les
nœuds directement.

---

## 12. Transposer aux deux autres réseaux

La méthode est la même, seuls les outils changent :

| Étape | Thread | LoRaWAN | Zigbee |
|---|---|---|---|
| Simuler la radio | plateforme `simulation` (UDP) | trames Semtech UDP 1700 | simulateur Python maison |
| Vraie pile ? | oui (OpenThread) | oui (ChirpStack) | non (aucune pile Docker sans matériel) |
| Identifiant stable | ML-EID | DevEUI | adresse IEEE 64 bits |
| Interrogation | GET CoAP | downlink en file (classe A) | lecture d'attribut |
| Point dur | invite CLI sans `\n` | chiffrement AES + MIC à générer | modèle clusters/attributs à documenter |

Ce qui se transpose directement : la structure du pilote (un processus par
nœud, lecture par blocs, machine à états `Done`/`Error`), le modèle de données
commun, et la publication MQTT.

---

## 13. Récapitulatif des commandes

```bash
# --- installation (une fois) ---
sudo apt-get install -y build-essential cmake ninja-build autoconf automake libtool patch git
python3 -m venv ~/venvs/tp-iot && ~/venvs/tp-iot/bin/pip install aiocoap paho-mqtt
git clone https://github.com/EskoDijk/ot-ns.git ~/src/ot-ns
cd ~/src/ot-ns && git submodule update --init --recursive

# --- build de la pile (une fois, ~15 min) ---
cd ~/src/ot-ns/openthread
OT_CMAKE_NINJA_TARGET="ot-cli-ftd ot-cli-mtd" ./script/cmake-build simulation

# --- mode natif : lancer le réseau sur l'hôte ---
~/src/thread/start-thread.sh

# --- vérifier ---
tail -f ~/src/thread/logs/driver.log
cat ~/src/thread/nodes.json
mosquitto_sub -h 127.0.0.1 -t 'tpiot/#' -v

# --- repartir de zéro (nouveaux ML-EID) ---
pkill -f "apps/cli/ot-cli-[fm]"
rm -rf ~/src/thread/dataset.txt ~/src/thread/run ~/src/thread/logs
~/src/thread/start-thread.sh

# --- mode conteneur : le mode de rendu ---
cd /mnt/c/Users/rausc/School/RT908
cp .env.example .env && $EDITOR .env     # changer MQTT_PASS
docker compose config                    # valider sans lancer
docker compose up -d --build             # ~4 min la première fois
docker compose ps                        # les deux services "healthy"
docker compose logs -f thread            # suivre le pilote
docker compose exec thread cat /app/state/nodes.json
docker compose exec mosquitto mosquitto_sub -h 127.0.0.1 \
    -u tpiot -P "$MQTT_PASS" -t 'tpiot/#' -v
docker compose restart mosquitto         # scénario : reprise du broker
docker compose down                      # arrêter, état conservé
docker compose down -v                   # tout effacer (nouveaux ML-EID)
```

---

## 14. Les erreurs que tu vas rencontrer

| Message | Cause | Solution |
|---|---|---|
| `Usage: ot-cli-ftd <NodeId> <OTNS-socket>` | binaires rfsim (OTNS) | build plateforme `simulation` |
| `Error 7: InvalidArgs` sur `dataset set active -x` | syntaxe | `dataset set active <hex>` sans `-x` |
| `Error 7: InvalidArgs` sur `coap set` | tampon 15 octets | patch `kMaxBufferSize` |
| le pilote se fige | `readline()` sur l'invite `> ` | lecture par blocs `os.read` + `select` |
| `Network is unreachable` depuis l'hôte | préfixe mesh-local interne | normal : il faut un Border Router |
| `ModuleNotFoundError: paho` | Python système au lieu du venv | `~/venvs/tp-iot/bin/python` |
| `MQTT: deconnecte` en boucle | broker absent | normal, le réseau continue |
| timestamps qui reculent | horloge WSL2 | cosmétique ; le code utilise `time.monotonic()` |
| `pkill` qui tue ton shell | le motif matche la ligne de commande | `pkill -f "apps/cli/ot-cli-[fm]"` |
| `docker compose up` : `definir MQTT_PASS dans .env` | `.env` absent ou incomplet | `cp .env.example .env` puis éditer |
| conteneur mosquitto en boucle | `mosquitto_passwd -c` sur un fichier existant | `rm -f` avant régénération dans l'entrypoint |
| healthcheck broker jamais vert | `mosquitto_sub -C 1` attend un message | tester `mosquitto_pub -n` |
| `down` prend 10 s puis tue le conteneur | `SIGTERM` ignoré par le pilote | handler `SIGTERM` → `KeyboardInterrupt` |
| `docker compose logs` vide | Python bufferise ses `print` | `PYTHONUNBUFFERED=1` |
| build cassé après mise à jour d'OpenThread | le `sed` du patch ne trouve plus la ligne | c'est voulu : le `grep` de contrôle fait échouer le build |
| ping-pong `connecte`/`deconnecte` | deux pilotes avec le même `client_id` | n'en lancer qu'un (natif **ou** conteneur) |
