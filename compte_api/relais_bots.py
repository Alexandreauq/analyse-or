# compte_api/relais_bots.py
# Relais HTTP admin vers les API des bots de trading reels (Bot Or, FTMO,
# Bot Actions IBKR) -- isole ici pour que les tests le remplacent par un
# faux relais, meme patron que relais_ia.py. Le jeton de chaque bot
# (BOT_OR_TOKEN, BOT_FTMO_TOKEN, BOT_IBKR_TOKEN) ne vit QUE dans
# l'environnement de compte_api (voir config.Settings) : jamais expose au
# navigateur (retire le prompt()/localStorage cote frontend, demande
# utilisateur 2026-12-02 -- "l'admin aura acces a tout sans token").
#
# Contrat : `await relais(methode, chemin, url, jeton, payload)` renvoie le
# JSON decode du bot, ou leve ErreurRelaisBot AVANT tout contenu.
from collections.abc import Awaitable, Callable

import httpx

_DELAIS = httpx.Timeout(connect=10.0, read=30.0, write=30.0, pool=10.0)

MESSAGE_INJOIGNABLE = "Impossible de contacter le bot pour le moment, réessaie dans un instant."
MESSAGE_JETON_MAL_CONFIGURE = "Jeton bot mal configuré côté serveur (vérifier le .env de compte_api)."


class ErreurRelaisBot(Exception):
    """Échec avant le moindre contenu : `statut` et `detail` sont ceux à
    renvoyer à l'admin."""

    def __init__(self, statut: int, detail: str):
        super().__init__(detail)
        self.statut = statut
        self.detail = detail


RelaisBot = Callable[[str, str, str, str, dict | None], Awaitable[dict]]


async def relais_bot_httpx(methode: str, chemin: str, url: str, jeton: str,
                           payload: dict | None = None,
                           transport: httpx.AsyncBaseTransport | None = None) -> dict:
    """Relais réel : {methode} {url}{chemin} avec le jeton du bot
    (X-Bot-Token). `transport` ne sert qu'aux tests (httpx.MockTransport)."""
    async with httpx.AsyncClient(timeout=_DELAIS, transport=transport) as client:
        try:
            reponse = await client.request(methode, url.rstrip("/") + chemin, json=payload,
                                           headers={"X-Bot-Token": jeton})
        except httpx.HTTPError:
            raise ErreurRelaisBot(503, MESSAGE_INJOIGNABLE)
        if reponse.status_code == 401:
            # Le bot a refuse le jeton -- un reglage cote compte_api, jamais
            # une question d'identite de l'admin (deja verifiee par
            # current_admin avant ce relais) : utile a l'admin de le savoir
            # tel quel, pas un 502 generique qui masquerait la vraie cause.
            raise ErreurRelaisBot(502, MESSAGE_JETON_MAL_CONFIGURE)
        if reponse.status_code != 200:
            raise ErreurRelaisBot(502, f"Le bot a répondu {reponse.status_code}.")
        return reponse.json()
