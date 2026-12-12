"""Hote Linux du routeur de bordure : client et serveur CoAP (aiocoap).

Le noeud 5 est un vrai routeur de bordure : ot-cli en version POSIX, relie a
un RCP simule (ot-rcp). OpenThread cree alors l'interface wpan0 dans le Linux
du conteneur et y pose les adresses du noeud, dont son adresse OMR. Les paquets
IPv6 passent entre le maillage et la pile IP de Linux : le CoAP de la
plateforme est un programme Linux ordinaire qui ecoute sur [::]:5683, et non
plus le CoAP de la CLI du noeud.

* serveur : ressource /measure, ou les capteurs envoient leurs mesures (POST
  confirmable). aiocoap acquitte, et ecarte les retransmissions grace au
  Message ID ;
* client : GET confirmable vers /sensor d'un capteur, a son adresse OMR. Les
  retransmissions (ACK_TIMEOUT 2 s, doublement a chaque essai) sont faites par
  aiocoap, comme le decrit la RFC 7252.

aiocoap est asynchrone : il tourne dans sa propre boucle, dans un thread a part.
Le reste du pilote, en threads, l'appelle par `get` et `get_futur`.
"""

import asyncio
import concurrent.futures
import ipaddress
import threading

from .config import COAP_PORT, MEASURE_RESOURCE, SENSOR_RESOURCE, log


def normaliser(adresse: str) -> str:
    """Forme canonique d'une adresse IPv6 : la CLI ne compresse pas les zeros."""
    return str(ipaddress.ip_address(adresse.split("%")[0]))


class HoteCoap:
    def __init__(self):
        # rappel des mesures recues : fn(adresse source, octets)
        self.on_measure = None
        self.boucle = asyncio.new_event_loop()
        self.contexte = None
        pret = threading.Event()
        threading.Thread(target=self._tourner, args=(pret,), daemon=True,
                         name="hote-coap").start()
        if not pret.wait(15) or self.contexte is None:
            raise RuntimeError("serveur CoAP de l'hote non demarre")

    def _tourner(self, pret: threading.Event) -> None:
        asyncio.set_event_loop(self.boucle)
        try:
            self.boucle.run_until_complete(self._demarrer())
        except Exception as exc:
            log(f"hote CoAP: demarrage impossible ({exc})")
            pret.set()
            return
        pret.set()
        self.boucle.run_forever()

    async def _demarrer(self) -> None:
        import aiocoap
        import aiocoap.resource as resource

        hote = self

        class Mesure(resource.Resource):
            async def render_post(self, request):
                source = normaliser(request.remote.sockaddr[0])
                if hote.on_measure is not None:
                    hote.on_measure(source, request.payload)
                return aiocoap.Message(code=aiocoap.CHANGED)

        site = resource.Site()
        site.add_resource([MEASURE_RESOURCE], Mesure())
        self.contexte = await aiocoap.Context.create_server_context(
            site, bind=("::", COAP_PORT))
        log(f"hote CoAP du routeur de bordure: serveur aiocoap sur [::]:{COAP_PORT}, "
            f"ressource /{MEASURE_RESOURCE}")

    # --- client ------------------------------------------------------------
    async def _get(self, adresse: str):
        import aiocoap
        message = aiocoap.Message(code=aiocoap.GET, mtype=aiocoap.CON,
                                  uri=f"coap://[{adresse}]/{SENSOR_RESOURCE}")
        try:
            reponse = await self.contexte.request(message).response
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # ICMPv6 « destination injoignable », fin des retransmissions...
            return "error", f"{type(exc).__name__}: {exc}"
        if not reponse.code.is_successful():
            return "error", f"code CoAP {reponse.code}"
        return "response", reponse.payload

    def get_futur(self, adresse: str) -> concurrent.futures.Future:
        """Lance un GET sans l'attendre ; le futur rend (type, donnees).

        type = "response" (donnees = octets) ou "error" (donnees = motif).
        Tant qu'il n'est pas annule, aiocoap continue de retransmettre : une
        reponse tardive (objet endormi qui se reveille) arrive donc encore.
        """
        return asyncio.run_coroutine_threadsafe(self._get(adresse), self.boucle)

    def get(self, adresse: str, timeout_s: float) -> tuple[str, object]:
        """GET confirmable ; ("timeout", motif) si rien avant timeout_s.

        Annuler le futur n'arrete pas l'echange CoAP : aiocoap le retransmet
        jusqu'a son expiration, et n'en ouvre qu'un a la fois par destinataire
        (NSTART = 1, RFC 7252). Un GET suivant vers le meme noeud attend donc
        la fin du precedent ; d'ou un seul GET a la fois par noeud.
        """
        futur = self.get_futur(adresse)
        try:
            return futur.result(timeout=timeout_s)
        except concurrent.futures.TimeoutError:
            futur.cancel()
            return "timeout", f"pas de reponse en {timeout_s:.0f}s"


# instance unique, creee par le pilote au demarrage
HOTE: HoteCoap | None = None


def demarrer_hote() -> HoteCoap:
    global HOTE
    if HOTE is None:
        HOTE = HoteCoap()
    return HOTE
