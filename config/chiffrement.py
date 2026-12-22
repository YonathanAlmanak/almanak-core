"""Chiffrement symétrique Fernet pour les jetons sensibles (nc_externe_token).

Clé dérivée de SECRET_KEY via HKDF — aucun secret supplémentaire à gérer.
"""
import base64

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings


def _cle_fernet():
    kdf = HKDF(algorithm=SHA256(), length=32, salt=b"almanak-nc-token", info=b"fernet")
    raw = kdf.derive(settings.SECRET_KEY.encode())
    return base64.urlsafe_b64encode(raw)


def chiffrer(valeur: str) -> str:
    if not valeur:
        return ""
    return Fernet(_cle_fernet()).encrypt(valeur.encode()).decode()


def dechiffrer(valeur: str) -> str:
    if not valeur:
        return ""
    try:
        return Fernet(_cle_fernet()).decrypt(valeur.encode()).decode()
    except (InvalidToken, Exception):
        return valeur
