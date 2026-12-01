"""Client HTTP verrouillé en LECTURE SEULE pour les API du laboratoire.

Garde-fous (indépendants des droits du compte côté VM, qui doivent AUSSI être en lecture seule) :
  - liste blanche explicite (méthode, chemin) : toute autre requête lève ReadOnlyViolation
    AVANT tout envoi réseau ; aucune méthode d'écriture n'est exposée par l'API de la classe ;
  - secrets lus dans l'environnement au moment de l'appel, jamais journalisés ni renvoyés ;
  - délais courts, taille de réponse bornée, erreurs résumées sans corps de réponse.
"""
from __future__ import annotations

import logging
import os
import re
from typing import Any

import httpx2 as httpx

log = logging.getLogger("aiorg.lab")

MAX_BODY = 2_000_000  # octets


class ReadOnlyViolation(PermissionError):
    """Requête hors de la liste blanche de lecture."""


class LabAPIError(RuntimeError):
    """Échec d'un appel (réseau, authentification, droits) — message sans secret ni corps de réponse."""


def env_secret(name: str) -> str:
    """Valeur d'une variable d'environnement, guillemets englobants retirés (convention .env)."""
    v = (os.environ.get(name or "", "") or "").strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    return v


class ReadOnlyClient:
    #: (méthode, motif de chemin) autorisés ; les classes filles les déclarent.
    ALLOWED: tuple[tuple[str, str], ...] = ()
    name = "api"

    def __init__(self, url: str, verify_tls: bool | str = True, timeout: float = 8.0,
                 transport: httpx.BaseTransport | None = None):
        self.url = (url or "").rstrip("/")
        self.verify = verify_tls
        self.timeout = float(timeout)
        self._transport = transport
        self._allowed = [(m.upper(), re.compile(p)) for m, p in self.ALLOWED]

    @property
    def configured(self) -> bool:
        return bool(self.url)

    def check_allowed(self, method: str, path: str) -> None:
        bare = path.split("?", 1)[0]
        if not any(method.upper() == m and rx.fullmatch(bare) for m, rx in self._allowed):
            raise ReadOnlyViolation(f"{self.name} : {method.upper()} {bare} hors liste blanche de lecture")

    def _client(self) -> httpx.Client:
        return httpx.Client(base_url=self.url, verify=self.verify, timeout=self.timeout,
                            transport=self._transport, follow_redirects=False)

    def _request(self, method: str, path: str, *, params: dict[str, Any] | None = None,
                 auth: tuple[str, str] | None = None, headers: dict[str, str] | None = None) -> Any:
        self.check_allowed(method, path)  # AVANT tout envoi
        if not self.configured:
            raise LabAPIError(f"{self.name} : URL d'API non configurée (config/local/lab.yaml)")
        try:
            with self._client() as c:
                r = c.request(method.upper(), path, params=params, auth=auth, headers=headers)
        except httpx.HTTPError as exc:
            raise LabAPIError(f"{self.name} : {type(exc).__name__} sur {path.split('?', 1)[0]}") from None
        if r.status_code in (401, 403):
            raise LabAPIError(f"{self.name} : accès refusé ({r.status_code}) sur {path.split('?', 1)[0]}")
        if r.status_code >= 300:
            raise LabAPIError(f"{self.name} : HTTP {r.status_code} sur {path.split('?', 1)[0]}")
        if len(r.content) > MAX_BODY:
            raise LabAPIError(f"{self.name} : réponse trop volumineuse sur {path.split('?', 1)[0]}")
        try:
            return r.json()
        except ValueError:
            raise LabAPIError(f"{self.name} : réponse non JSON sur {path.split('?', 1)[0]}") from None


_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean(value: Any, limit: int = 80) -> str:
    """Valeur provenant d'une VM : DONNÉE non fiable (peut être contrôlée par un attaquant du lab).
    Caractères de contrôle retirés, longueur bornée, sur une seule ligne."""
    s = _CTRL.sub(" ", str(value if value is not None else "")).replace("\n", " ").strip()
    return s if len(s) <= limit else s[: limit - 1] + "…"
