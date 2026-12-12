"""Noeud : processus CLI OpenThread pilote par stdin/stdout.

Un thread lecteur par noeud est le SEUL lecteur du fd stdout : l'invite ">"
n'a pas de fin de ligne, donc aucun readline() bloquant n'est possible. Les
lignes completes sont classees (statut, evenement CoAP, ligne ordinaire) et
poussees dans une file que `cmd()` consomme.
"""

import os
import queue
import select
import subprocess
import threading
import time

from .config import BIN_DIR, LOG_DIR, STATE_DIR, log


class Node:
    PROMPT_BYTES = b"> "
    # evenements CoAP gardes en memoire par noeud (les plus recents)
    MAX_EVENTS = 2000

    def __init__(self, node_id: int, binary: str, radio: str, rcp: str | None = None):
        """Lance le processus OpenThread du noeud.

        radio : adresse IPv4 du conteneur sur le reseau « radio Thread » ; la
        radio simulee y emet et y ecoute (option -L, multicast 224.0.0.116).
        Le dossier de travail est l'etat du noeud (volume) : la flash simulee y
        est gardee, donc le noeud retrouve son ML-EID apres un redemarrage.
        """
        self.id = node_id
        self.binary = binary
        self.running = False
        self.q: "queue.Queue[tuple[str, str]]" = queue.Queue()
        self.events: list[tuple[str, str, float]] = []  # (type, ligne, epoch)
        self.events_lock = threading.Lock()
        self.cmd_lock = threading.Lock()
        self.stop_flag = threading.Event()
        cwd = STATE_DIR
        os.makedirs(LOG_DIR, exist_ok=True)
        self.log_path = os.path.join(LOG_DIR, f"node{node_id}.log")
        self.log_file = open(self.log_path, "a")
        if rcp is None:
            # noeud simule complet : le numero du noeud fixe sa place sur la radio
            argv = [os.path.join(BIN_DIR, binary), "-L", radio, str(node_id)]
        else:
            # routeur de bordure : ot-cli POSIX (pile Thread sur Linux, interface
            # wpan0) qui pilote par Spinel un RCP simule, branche sur la meme radio
            # que les capteurs ; chaque forkpty-arg est un argument du RCP
            from .config import BR_INTERFACE
            argv = [os.path.join(BIN_DIR, binary), "-I", BR_INTERFACE,
                    "--data-path", cwd,
                    f"spinel+hdlc+forkpty://{os.path.join(BIN_DIR, rcp)}"
                    f"?forkpty-arg=-L&forkpty-arg={radio}&forkpty-arg={node_id}"]
        self.proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=cwd,
        )
        self.running = True
        self.buf = b""
        self.reader = threading.Thread(target=self._reader, daemon=True)
        self.reader.start()
        time.sleep(0.3)
        log(f"noeud {node_id}: demarre ({binary}, pid {self.proc.pid})")

    # --- thread lecteur : seul lecteur du fd stdout -----------------------
    def _reader(self):
        fd = self.proc.stdout.fileno()
        while not self.stop_flag.is_set():
            try:
                ready, _, _ = select.select([fd], [], [], 0.2)
            except (OSError, ValueError):
                return
            if not ready:
                continue
            try:
                data = os.read(fd, 65536)
            except OSError:
                return
            if data == b"":
                self.q.put(("eof", ""))
                return
            self._journal(data)
            self.buf += data
            self._dispatch_lines()

    def _journal(self, chunk: bytes) -> None:
        self.log_file.write(chunk.decode("utf-8", errors="replace"))
        self.log_file.flush()

    def _dispatch_lines(self) -> None:
        while b"\n" in self.buf:
            raw, self.buf = self.buf.split(b"\n", 1)
            line = raw.rstrip(b"\r").decode("utf-8", errors="replace")
            while line.startswith(">"):
                line = line[1:].lstrip()
            if not line:
                continue
            if line == "Done":
                self.q.put(("status", "Done"))
            elif line.startswith("Error "):
                self.q.put(("status", line))
            elif line.startswith("coap response sent"):
                # Ligne asynchrone du SERVEUR CoAP du noeud : elle tombe au
                # milieu d'une commande et serait sinon prise pour la reponse
                # de cette commande (ex. "mode" -> "coap response sent").
                self._event("sent", line)
            elif line.startswith("coap request from"):
                self._event("request", line)
            elif line.startswith("coap response from"):
                self._event("response", line)
            elif "coap receive response error" in line:
                self._event("rerror", line)
            else:
                self.q.put(("line", line))

    def _event(self, kind: str, line: str) -> None:
        with self.events_lock:
            self.events.append((kind, line, time.time()))
            if len(self.events) > self.MAX_EVENTS:
                del self.events[:len(self.events) - self.MAX_EVENTS]
        self.q.put(("event", line))

    def events_since(self, since: float) -> list[tuple[str, str, float]]:
        """Copie des evenements emis depuis `since` (epoch)."""
        with self.events_lock:
            return [e for e in self.events if e[2] >= since]

    # --- commande synchrone ----------------------------------------------
    def cmd(self, command: str, timeout_s: float = 10.0) -> tuple[list[str], str]:
        """Envoie une commande; retourne (lignes, 'Done'/'Error xx').

        Les lignes async (evenements coap) recues en cours sont mises de cote
        dans self.events, pas melangees aux lignes de reponse.
        """
        if not self.running:
            raise RuntimeError(f"noeud {self.id} arrete")
        with self.cmd_lock:
            self._journal(f"> {command}\n".encode())
            self.proc.stdin.write((command + "\n").encode())
            self.proc.stdin.flush()
            lines: list[str] = []
            status = "Timeout"
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                try:
                    kind, payload = self.q.get(timeout=0.4)
                except queue.Empty:
                    if self.proc.poll() is not None:
                        status = "EOF"
                        break
                    continue
                if kind == "status":
                    status = payload
                    break
                if kind == "eof":
                    status = "EOF"
                    break
                if kind == "event":
                    continue  # deja journalise dans self.events
                if kind == "line":
                    if payload == command:
                        continue  # echo de la commande
                    lines.append(payload)
            return lines, status

    def query(self, command: str) -> str:
        out, status = self.cmd(command)
        if status != "Done":
            raise RuntimeError(f"noeud {self.id}: {command} -> {status}")
        return out[0] if out else ""

    # --- attente d'evenement coap async -----------------------------------
    def wait_coap_event(self, kinds: tuple, since: float,
                        timeout_s: float) -> tuple[str, str]:
        """Attend un evenement coap de type donne emis apres 'since'.

        Retourne (type, ligne). Timeout -> ("timeout", "").
        """
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            for kind, line, epoch in self.events_since(since):
                if kind in kinds:
                    return kind, line
            time.sleep(0.2)
        return "timeout", ""

    # --- arret ------------------------------------------------------------
    def stop(self) -> None:
        if self.running:
            # "exit" doit partir AVANT de passer running a False : cmd() refuse
            # d'envoyer quoi que ce soit sur un noeud deja marque arrete, et le
            # processus serait alors tue au bout de 5 s au lieu de sortir seul.
            try:
                self.cmd("exit", timeout_s=3)
            except Exception:
                pass
            self.running = False
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            self.stop_flag.set()
            log(f"noeud {self.id}: arrete")
        self.log_file.close()

    def is_alive(self) -> bool:
        return self.running and self.proc.poll() is None
