# compte_api/routers/bots.py
# Tableaux de bord et interrupteurs des bots de trading reels (Bot Or,
# FTMO, Bot Actions IBKR) -- reserve a l'admin (current_admin), jamais une
# donnee ni une action par membre (ce sont les comptes de trading reels du
# site, pas quelque chose de lie a un membre). Le jeton de chaque bot vit
# uniquement dans l'environnement de compte_api (voir relais_bots.py) :
# plus aucun jeton cote navigateur depuis le 2026-12-02 (demande
# utilisateur -- "nous ne sommes plus sur github actions... l'admin aura
# acces a tout sans token").
#
# IBKR n'a ni /kill ni /resume (choix de securite deliberé, voir
# ibkr_bot/api.py et deploy/README-ibkr.md : l'interrupteur d'urgence
# reste exclusivement un fichier modifie en SSH) -- _BOTS_AVEC_INTERRUPTEUR
# ne liste donc que "or"/"ftmo".
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

import compte_api.models as models
from compte_api.config import Settings
from compte_api.deps import current_admin, get_settings
from compte_api.relais_bots import ErreurRelaisBot, RelaisBot, relais_bot_httpx

router = APIRouter(prefix="/bots", tags=["bots"])

_BOTS = {
    "or": ("bot_or_url", "bot_or_token"),
    "ftmo": ("bot_ftmo_url", "bot_ftmo_token"),
    "ibkr": ("bot_ibkr_url", "bot_ibkr_token"),
}
_BOTS_AVEC_INTERRUPTEUR = {"or", "ftmo"}


def get_relais_bot() -> RelaisBot:
    """Relais HTTP vers les bots ; remplacé par un faux dans les tests."""
    return relais_bot_httpx


async def _relayer(bot: str, methode: str, chemin: str, settings: Settings,
                   relais: RelaisBot, payload: dict | None = None) -> JSONResponse:
    url_attr, token_attr = _BOTS[bot]
    url, jeton = getattr(settings, url_attr), getattr(settings, token_attr)
    if not url:
        return JSONResponse({"detail": "Bot non configuré côté serveur."}, status_code=503)
    try:
        resultat = await relais(methode, chemin, url, jeton, payload)
    except ErreurRelaisBot as e:
        return JSONResponse({"detail": e.detail}, status_code=e.statut)
    return JSONResponse(resultat)


@router.get("/{bot}/dashboard")
async def dashboard(bot: str, admin: models.User = Depends(current_admin),
                    settings: Settings = Depends(get_settings),
                    relais: RelaisBot = Depends(get_relais_bot)):
    if bot not in _BOTS:
        return JSONResponse({"detail": "Bot inconnu."}, status_code=404)
    return await _relayer(bot, "GET", "/dashboard", settings, relais)


@router.post("/{bot}/kill")
async def kill(bot: str, admin: models.User = Depends(current_admin),
              settings: Settings = Depends(get_settings),
              relais: RelaisBot = Depends(get_relais_bot)):
    if bot not in _BOTS_AVEC_INTERRUPTEUR:
        return JSONResponse({"detail": "Bot inconnu ou sans interrupteur."}, status_code=404)
    return await _relayer(bot, "POST", "/kill", settings, relais)


@router.post("/{bot}/resume")
async def resume(bot: str, admin: models.User = Depends(current_admin),
                 settings: Settings = Depends(get_settings),
                 relais: RelaisBot = Depends(get_relais_bot)):
    if bot not in _BOTS_AVEC_INTERRUPTEUR:
        return JSONResponse({"detail": "Bot inconnu ou sans interrupteur."}, status_code=404)
    return await _relayer(bot, "POST", "/resume", settings, relais)
