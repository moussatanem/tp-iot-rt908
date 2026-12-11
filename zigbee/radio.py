# ce fichier contient les fonctions de communication via udp pour simuler la radio
# la spécification de ce fichier c'est que pour la simulation, un processus doit garder un port
# au lieu d'utiliser un port temporairement



import socket


TAILLE_MAX = 1024


class Radio:
    def __init__(self, port=0):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("", port))

    def envoyer(self, data, addr):
        self.sock.sendto(data, addr)

    def recevoir(self, timeout):
        self.sock.settimeout(timeout)
        try:
            return self.sock.recvfrom(TAILLE_MAX)
        except TimeoutError:
            return None

    def fermer(self):
        self.sock.close()