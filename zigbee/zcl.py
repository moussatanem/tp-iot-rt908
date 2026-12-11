"""
Couche ZCL (Zigbee Cluster Library) : encodage via zigpy.
"""

import zigpy.types as t
from zigpy.zcl import foundation

CMD = foundation.GeneralCommand
STATUS = foundation.Status

ATTRIBUTS = {
    (0x0402, 0x0000): {"nom": "temperature", "type": foundation.DataTypeId.int16,  "ztype": t.int16s,   "echelle": 0.01, "unite": "°C",  "min": -40, "max": 60},
    (0x0403, 0x0000): {"nom": "pression",    "type": foundation.DataTypeId.int16,  "ztype": t.int16s,   "echelle": 1,    "unite": "hPa", "min": 900, "max": 1100},
    (0x0405, 0x0000): {"nom": "humidite",    "type": foundation.DataTypeId.uint16, "ztype": t.uint16_t, "echelle": 0.01, "unite": "%",   "min": 0,   "max": 100},
    (0x0001, 0x0021): {"nom": "batterie",    "type": foundation.DataTypeId.uint8,  "ztype": t.uint8_t,  "echelle": 0.5,  "unite": "%",   "min": 0,   "max": 100},
}

PAR_NOM = {info["nom"]: cle for cle, info in ATTRIBUTS.items()}


def _schema(cmd):
    return foundation.GENERAL_COMMANDS[cmd].schema


def _type_value(cluster, attr, valeur):
    info = ATTRIBUTS[(cluster, attr)]
    entier = round(valeur / info["echelle"])
    return foundation.TypeValue(info["type"], info["ztype"](entier))


def _physique(cluster, attr, entier):
    return round(entier * ATTRIBUTS[(cluster, attr)]["echelle"], 2)


def report(tsn, cluster, valeurs):
    """valeurs = {attr_id: valeur_physique}"""
    hdr = foundation.ZCLHeader.general(tsn, CMD.Report_Attributes)
    recs = [foundation.Attribute(a, _type_value(cluster, a, v)) for a, v in valeurs.items()]
    return hdr.serialize() + _schema(CMD.Report_Attributes)(attribute_reports=recs).serialize()


def read_req(tsn, attr_ids):
    hdr = foundation.ZCLHeader.general(tsn, CMD.Read_Attributes)
    return hdr.serialize() + _schema(CMD.Read_Attributes)(attribute_ids=attr_ids).serialize()


def read_rsp(tsn, cluster, attr_ids, valeurs):
    """valeurs = {attr_id: valeur_physique} de ce que le nœud connaît."""
    recs = []
    for a in attr_ids:
        rec = foundation.ReadAttributeRecord(attrid=a)
        if (cluster, a) in ATTRIBUTS and a in valeurs:
            rec.status = STATUS.SUCCESS
            rec.value = _type_value(cluster, a, valeurs[a])
        else:
            rec.status = STATUS.UNSUPPORTED_ATTRIBUTE
        recs.append(rec)
    hdr = foundation.ZCLHeader.general(tsn, CMD.Read_Attributes_rsp)
    return hdr.serialize() + _schema(CMD.Read_Attributes_rsp)(status_records=recs).serialize()


def lire(cluster, payload):
    """Décode un payload ZCL -> (commande, tsn, contenu).
    contenu : {nom: valeur} pour un report, {nom: valeur ou statut} pour une réponse,
              [attr_id] pour une demande de lecture."""
    hdr, reste = foundation.ZCLHeader.deserialize(payload)
    cmd = hdr.command_id
    corps, _ = _schema(cmd).deserialize(reste)

    if cmd == CMD.Report_Attributes:
        contenu = {}
        for r in corps.attribute_reports:
            if (cluster, r.attrid) in ATTRIBUTS:
                contenu[ATTRIBUTS[(cluster, r.attrid)]["nom"]] = _physique(cluster, r.attrid, r.value.value)
    elif cmd == CMD.Read_Attributes_rsp:
        contenu = {}
        for r in corps.status_records:
            if r.status == STATUS.SUCCESS:
                contenu[ATTRIBUTS[(cluster, r.attrid)]["nom"]] = _physique(cluster, r.attrid, r.value.value)
            else:
                contenu[f"0x{r.attrid:04X}"] = r.status.name
    elif cmd == CMD.Read_Attributes:
        contenu = list(corps.attribute_ids)
    else:
        raise ValueError(f"commande ZCL non gérée : {cmd}")
    return cmd, hdr.tsn, contenu