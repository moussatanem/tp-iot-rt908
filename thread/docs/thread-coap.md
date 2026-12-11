# CoAP sur le réseau Thread simulé — ressource /sensor

TP IoT RT908 — partie Thread. Chaque nœud du réseau monté par
`thread_driver.py` (voir `thread-reseau.md`) expose une ressource CoAP
`sensor` sur son adresse stable (ML-EID), interrogée par GET, comme exigé
par le sujet.

## 1. Le serveur CoAP de la CLI OpenThread (version du dépôt, comportement vérifié)

Commandes pertinentes de la CLI :

| Commande | Effet |
|---|---|
| `coap start` | démarre le serveur CoAP (port UDP 5683) |
| `coap resource sensor` | déclare la ressource `/sensor` sur le serveur |
| `coap set <contenu>` | définit le contenu servi par la ressource |
| `coap get <addr> <uri> [con]` | GET depuis ce nœud ; `con` = confirmable (retransmission si silence) |

Deux comportements de **cette version** vérifiés sur les sources
(`src/cli/cli_coap.cpp`) et en exécution :

1. **Il n'existe pas de commande `coap response`** (liste réelle :
   cancel, delete, get, observe, parameters, post, put, resource, set,
   start, stop). La réponse à une requête reçue sur la ressource est
   **automatique** : `HandleRequest` imprime la requête puis envoie
   la réponse contenant `mResourceContent`, c'est-à-dire le dernier
   `coap set`. Le contenu est donc **rafraîchi périodiquement** par le
   driver au lieu d'être composé à la volée à chaque requête.
2. **Côté client, la charge utile s'affiche en hexadécimal**
   (`Utils::OutputBytes` imprime `%02x` par octet) :

```
> coap get fd2a:...:4e8c sensor con
Done
coap response from fd2a:27c:24f6:7000:b4f9:fdf2:5823:4e8c with payload: 7b226e6f64655f6964223a332c...
```

Le testeur décode l'hex vers l'UTF-8 pour relire le JSON.

### 1.1 Patch local : `kMaxBufferSize` 16 → 256

`coap set` refusait le JSON des 4 mesures avec `Error 7: InvalidArgs` :
la CLI limite le contenu de la ressource à **15 octets**
(`kMaxBufferSize = 16`, `src/cli/cli_coap.hpp:78`) — c'est un tampon
de débogage, pas un serveur applicatif. La ressource de capteur du TP
exige ~70 octets.

Patch (une ligne, dépôt vendored, documenté ici) :

```diff
- static constexpr uint16_t kMaxBufferSize = 16;
+ static constexpr uint16_t kMaxBufferSize = 256; // [TP-RT908] tampon de debug trop court pour le JSON capteur
```

Rebuild incrémental (aucun paquet nouveau) :
`OT_CMAKE_NINJA_TARGET='ot-cli-ftd ot-cli-mtd' ./script/cmake-build simulation`.

Variante sans patch (refusée) : servir un CSV ≤ 15 octets (`21.5,55,1013,87`)
et reconstruire le JSON côté collecteur. En production, la ressource serait
implémentée dans le firmware du capteur avec son propre tampon — jamais
via la CLI de débogage.

## 2. Flux requête/réponse complet

Qui fait quoi, vérifié dans `logs/nodeN.log` :

```
service d'interrogation (futur, phase Docker)
   │  GET coap://[<ML-EID du nœud N>]/sensor  (CON)
   ▼
nœud N (CLI, serveur CoAP:5683)
   │  imprime : "coap request from fd2a:...:<ML-EID émetteur> GET"
   │            (vu par le thread lecteur du driver -> journal)
   │  répond automatiquement avec le contenu "coap set" courant
   ▼
émetteur
   imprime : "coap response from <ML-EID N> with payload: <hex>"
```

Côté driver (`thread_driver.py` v2) :

- **thread lecteur par nœud** : seul lecteur du stdout de la CLI ; classifie
  chaque ligne (`coap request from` → événement requête journalisé ;
  `coap response from` → événement réponse ; `coap receive response error`
  → événement erreur) ; l'invite `>` sans fin de ligne interdit tout
  `readline()` bloquant ;
- **modèle capteur** (`SensorModel`) : marche aléatoire bornée + sinus lent,
  plages du sujet ; batterie à décharge lente. Généré **côté driver** ;
- **mise à jour périodique** : toutes les 4 s, `coap set <json frais>` sur
  chaque nœud — d'où des lectures successives rapprochées identiques
  (même contenu dans la fenêtre de 4 s) et une dérive douce sur les
  lectures espacées : c'est le comportement demandé (« varie doucement,
  pas complètement aléatoire à chaque lecture ») ;
- **séquence de démo/test** exécutée à chaque montage (journalisée dans
  `logs/driver.log`), voir §4.

## 3. Format de la réponse

JSON servi par chaque nœud (exemple réel, nœud 3) :

```json
{"node_id":3,"temperature":23.8,"humidity":53.2,"pressure":1014.7,"battery":88.4}
```

| Champs | Plage (sujet) | Génération |
|---|---|---|
| `temperature` | -40..60 °C | marche bornée ±0.35 + sinus |
| `humidity` | 0..100 % | marche bornée ±0.8 |
| `pressure` | 900..1100 hPa | marche bornée ±0.5 + sinus |
| `battery` | 0..100 % | décroissance 0.008 par mise à jour |

Le driver **valide** chaque réponse reçue (clés présentes, valeurs dans
les plages) avant de déclarer PASS.

## 4. Tests effectués (test de charge / robustesse)

Résultats de la dernière montée (`logs/driver.log`, 16/11 16:56) :

| Test | Résultat |
|---|---|
| 3 GET successifs leader → nœud 3 | 3× PASS, JSON identique (fenêtre 4 s), dérive ensuite |
| GET vers chacun des nœuds 2, 3, 4 | 3× PASS — les 4 nœuds du réseau répondent |
| Arrêt du nœud 4 puis GET | aucun octet de réponse ; **expiration déclarée par le service à 40.7 s** (silence : aucune ligne d'erreur CLI à ce moment) |
| Ligne d'erreur CoAP de la CLI | apparaît plus tard : `coap receive response error 28: ResponseTimeout` (vue entre +41 s et +170 s, estimée ~85 s — les retransmissions MAC/maille gonflent les 26.4 s théoriques de l'échange : ACK_TIMEOUT 2 s, facteur 1.5, 4 retransmissions) |
| Recréation du nœud 4 (même dataset, même flash) | rejoint en ~2 s (state=child), **même ML-EID** `fd2a:...:13cd:c416:791c:e14` — l'adresse stable survit au redémarrage ; GET final PASS |

Enseignement pour l'architecture (déjà inscrit dans l'API du TP) : le
**délai d'expiration du service** (30 s pour Thread dans notre doc
d'architecture) doit être indépendant des retransmissions internes de la
pile : au moment où le service déclare l'échec, la CLI n'a encore rien
imprimé. Le suivi d'état (envoyée / en attente / réussie / expirée) est
assuré par le driver avec sa propre horloge.

## 5. Commandes de test manuelles

Depuis un nœud du réseau (via la console du driver) :

```
coap get fd2a:27c:24f6:7000:b4f9:fdf2:5823:4e8c sensor con
```

Décodage du payload hex :

```bash
python3 -c "print(bytes.fromhex('7b226e6f64655f6964223a332c...7d').decode())"
```

Depuis la **machine hôte** :

```bash
coap-client-notls -m get "coap://[fd2a:27c:24f6:7000:b4f9:fdf2:5823:4e8c]/sensor"
```

Résultat actuel, attendu et documenté :

```
WARN coap_socket_connect_udp: connect: Network is unreachable (10)
ERR  cannot create client session
```

Cause : le préfixe mesh-local `fd2a:27c:24f6:7000::/64` n'existe que dans
le domaine radio simulé (les piles IPv6 vivent dans les processus des
nœuds). La machine atteindra les nœuds quand un Border Router (OTBR,
tun + publication du préfixe) sera instancié — prévu en phase Docker.
Dans la démo actuelle, le « service d'interrogation » est assuré par le
nœud leader piloté par le driver.

## 6. Rebonds rencontrés (trace pour le rapport)

1. `coap set <json 69 octets>` → `Error 7: InvalidArgs` : tampon 15 octets
   → patch `kMaxBufferSize` (§1.1).
2. Absence de `coap response` dans cette CLI → réponse automatique avec
   le contenu `coap set` (§1).
3. Payload en hex côte client → décodage côté driver/testeur (§1).
4. `coap-client-notls` depuis la machine : `Network is unreachable` →
   documenté, nécessite un BR (§5).
5. (driver v2, corrigé) le nœud 1 restait `disabled` : le chemin « dataset
   rechargé » ne lui envoyait pas `ifconfig up`/`thread start` — le réseau
   se formait autour du nœud 2 ; correctif : démarrage explicite du leader.
6. Horloge WSL2 : sauts observés dans les chronologies des journaux
   (l'« expiration à 40.7 s » a été mesurée sur une fenêtre demandée de
   45 s). Les délais du driver sont des délais logiciels monotones
   (`time.monotonic()`), l'horloge murale ne sert qu'à l'affichage.

## 7. Scénario « nœud endormi » (SED)

Le sujet demande l'interrogation d'un nœud **endormi**, distincte de celle
d'un nœud **arrêté** (§4). Les deux produisent une expiration côté service,
mais pas pour la même raison — et la suite n'est pas la même.

### 7.1 Les commandes, et ce que la CLI accepte

`rx-on-when-idle` **n'existe pas** dans cette version de la CLI. L'état
« radio coupée entre deux polls » s'obtient avec `mode` :

```
> mode            # etat courant : "r" = radio allumee, "-" = endormi
r
> mode -          # rx-on-when-idle false
Done
> pollperiod 5000 # releve du parent toutes les 5 s (en ms)
Done
> state
child
```

`mode` et `pollperiod` sont deux réglages **locaux** : ils ne changent ni le
dataset, ni le rôle du nœud. Le nœud reste `child` du leader.

Deux pièges vérifiés :

- **`mode` est persisté dans le flash** du nœud (`run/nodeN/tmp/0_N.flash`).
  Un nœud laissé en `mode -` redémarre endormi.
- **`pollperiod` ne l'est pas.** Un nœud recréé repart au défaut (236 000 ms),
  donc injoignable. Le pilote repose donc les deux à chaque démarrage
  (`configure_sed`) et après toute recréation du nœud 4.

### 7.2 Chronologie mesurée — endormi

Configuration : `mode -`, `pollperiod 120000` (sommeil profond, aucun poll
pendant le délai de garde), puis GET confirmable depuis le leader.

| Instant | Événement | Journal du pilote |
|---|---|---|
| t+0,0 s | GET émis vers le ML-EID du nœud 4 | `GET vers le noeud 4 endormi` |
| t+0,0 s | le parent **bufferise** la trame (transmission indirecte) | `en attente de la reponse (delai de garde 30s)...` |
| t+29,1 s | le service déclare l'expiration ; la CLI n'a **rien** imprimé | `expiration declaree par le service a 29.1s` |
| t+29,1 s | réveil : `pollperiod 5000` | `reveil: pollperiod 5000ms` |
| t+29,1 s | le nœud relève son parent, **reçoit la trame bufferisée** et répond | `trame bufferisee delivree au poll suivant : coap response from …` |
| t+34 s | GET neuf : réponse normale | `GET apres reveil: PASS` |

Le point clé : **la requête n'était pas perdue**. Elle attendait dans le
buffer du parent. Le nœud n'a jamais quitté le maillage (`state=child` du
début à la fin).

### 7.3 Chronologie mesurée — arrêté

Pour comparaison, le scénario déjà démontré (§4) : le processus du nœud 4 est
tué.

| Instant | Événement | Journal du pilote |
|---|---|---|
| t+0,0 s | GET émis vers le ML-EID du nœud 4 | `GET emis vers le noeud 4 arrete` |
| t+0,0 s | le parent n'a **plus d'enfant** : la trame est jetée | `attente de l'expiration CoAP...` |
| t+41,0 s | expiration déclarée par le service | `expiration au niveau service: 41.0s` |
| — | **aucune réponse tardive, jamais** | — |
| ensuite | recréation du nœud (même dataset, même flash) → même ML-EID | `noeud 4 rattache (state=child), GET: PASS` |

### 7.4 La différence, en une phrase

| | Nœud endormi (SED) | Nœud arrêté |
|---|---|---|
| Processus | vivant | mort |
| Rôle dans le maillage | `child` | absent de la table du parent |
| Trame CoAP reçue par le parent | **bufferisée** (transmission indirecte) | **jetée** immédiatement |
| Expiration côté service | oui (~29 s) | oui (~41 s) |
| Réponse tardive après réveil | **oui**, dès le poll suivant | **jamais** |
| Retour à la normale | immédiat (`pollperiod` réduit) | recréation du nœud |

C'est exactement ce que le sujet veut distinguer : un objet qui dort est
joignable, avec un délai ; un objet mort ne l'est plus.

### 7.5 Où le voir

Le scénario est intégré au pilote (`threadnet/scenarios.py`, `demo_sed`) et
s'exécute au démarrage, après la démo CoAP. Dans le conteneur :

```bash
docker compose logs -f thread | grep -A12 "DEMO 4/4"
```

Attendu :

```
DEMO 4/4 : interrogation du noeud 4 endormi (SED)
  noeud 4: mode=- pollperiod=5000ms state=child
  sommeil profond: pollperiod 120000ms (aucun poll avant 120s)
  GET vers le noeud 4 endormi
  requete emise, en attente de la reponse (delai de garde 30s)...
  expiration declaree par le service a 29.1s : aucune reponse, aucune erreur CLI
  reveil: pollperiod 5000ms (le noeud releve son parent toutes les 5s)
  trame bufferisee delivree au poll suivant : coap response from fdb7:...:7cac with payload: 7b22...
  GET apres reveil: PASS - {"node_id": 4, ...}
  noeud 4 laisse en SED: mode=- pollperiod=5000ms state=child
  les 3 autres noeuds sont inchanges: {1: 'leader', 2: 'router', 3: 'child'}
```

Le nœud 4 **reste** en SED après la démo (`pollperiod 5000`) : c'est la
configuration attendue pour un objet terminal. Les trois autres nœuds ne sont
pas touchés, ce que le pilote vérifie explicitement avant de conclure.

### 7.6 Reproduction à la main

Depuis la console d'un nœud (mode natif, `~/src/thread/start-thread.sh`) :

```
mode -                    # le noeud 4 s'endort (il se detache puis se rattache)
pollperiod 120000         # aucun poll avant 2 min
```

Puis, depuis le leader :

```
coap get <ML-EID du noeud 4> sensor con
```

Rien ne s'affiche pendant 30 s, puis la réponse arrive si l'on a ramené
`pollperiod` à 5 s entre-temps. Sans ce réveil, la réponse n'arrive qu'au
poll suivant, soit 2 min plus tard.

### 7.7 Rebonds rencontrés sur ce scénario

1. `mode -` **détache** le nœud : il se rattache seul en quelques secondes.
   Lire `state` immédiatement après renvoie `detached` — il faut attendre.
2. Un `mode -` laissé en place par une démo interrompue **persiste dans le
   flash** : le nœud redémarre muet et toutes les requêtes expirent. D'où le
   `finally` dans `demo_sed` et le `configure_sed` idempotent au démarrage.
3. `pollperiod` **ne persiste pas** : un nœud recréé repart à 236 s.
4. La ligne asynchrone `coap response sent` (réponse du **serveur** CoAP du
   nœud) n'était pas classée comme événement : elle tombait au milieu d'une
   commande et `mode` renvoyait `coap response sent` au lieu de `-`. Corrigé
   dans `threadnet/node.py`.
5. Une réponse CoAP d'un nœud peut arriver après le `t0` d'un GET vers un
   **autre** nœud (retransmissions) : sans filtre sur l'adresse source, un GET
   vers le nœud 3 rendait le payload du nœud 2. Corrigé dans `coap_get`.

