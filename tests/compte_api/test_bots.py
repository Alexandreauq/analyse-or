# tests/compte_api/test_bots.py
# Routes GET /bots/{bot}/dashboard, POST /bots/{bot}/kill|resume --
# reservees a l'admin (current_admin), jamais une donnee ni une action par
# membre. Le relais vers chaque bot est injecte (voir get_relais_bot),
# jamais de vrai reseau dans ces tests.
from dataclasses import replace

from compte_api.deps import get_settings
from compte_api.relais_bots import ErreurRelaisBot
from compte_api.routers.bots import get_relais_bot


# --- Accès ---------------------------------------------------------------

def test_dashboard_sans_session_401(client):
    r = client.get("/bots/or/dashboard")
    assert r.status_code == 401


def test_dashboard_non_admin_403(client_membre):
    r = client_membre.get("/bots/or/dashboard")
    assert r.status_code == 403


def test_kill_non_admin_403(client_membre):
    r = client_membre.post("/bots/or/kill")
    assert r.status_code == 403


def test_bot_inconnu_404(creer_membre, connecter):
    admin = creer_membre(role="admin")
    r = connecter(admin).get("/bots/inconnu/dashboard")
    assert r.status_code == 404


def test_ibkr_n_a_pas_de_kill_404(creer_membre, connecter):
    """IBKR n'a aucun interrupteur via API (choix de securite deliberé,
    voir ibkr_bot/api.py) -- la route doit refuser, pas relayer vers un
    /kill qui n'existe pas cote bot."""
    admin = creer_membre(role="admin")
    r = connecter(admin).post("/bots/ibkr/kill")
    assert r.status_code == 404


# --- /bots/{bot}/dashboard -------------------------------------------------

def test_dashboard_relaie_au_bot_avec_son_jeton(app, creer_membre, connecter, settings):
    admin = creer_membre(role="admin")
    appels = []

    async def faux_relais(methode, chemin, url, jeton, payload=None):
        appels.append((methode, chemin, url, jeton))
        return {"balance": 10000.0, "positions": []}

    app.dependency_overrides[get_relais_bot] = lambda: faux_relais
    app.dependency_overrides[get_settings] = lambda: replace(
        settings, bot_or_url="https://bot-or.test", bot_or_token="jeton-or")
    try:
        r = connecter(admin).get("/bots/or/dashboard")
    finally:
        app.dependency_overrides.pop(get_relais_bot, None)
        app.dependency_overrides.pop(get_settings, None)

    assert r.status_code == 200
    assert r.json() == {"balance": 10000.0, "positions": []}
    assert appels == [("GET", "/dashboard", "https://bot-or.test", "jeton-or")]


def test_dashboard_bot_non_configure_503(creer_membre, connecter):
    admin = creer_membre(role="admin")
    r = connecter(admin).get("/bots/ftmo/dashboard")  # bot_ftmo_url="" par defaut
    assert r.status_code == 503


def test_dashboard_jeton_mal_configure_transmet_502(app, creer_membre, connecter, settings):
    admin = creer_membre(role="admin")

    async def faux_relais(methode, chemin, url, jeton, payload=None):
        raise ErreurRelaisBot(502, "Jeton bot mal configuré côté serveur (vérifier le .env de compte_api).")

    app.dependency_overrides[get_relais_bot] = lambda: faux_relais
    app.dependency_overrides[get_settings] = lambda: replace(
        settings, bot_or_url="https://bot-or.test", bot_or_token="mauvais")
    try:
        r = connecter(admin).get("/bots/or/dashboard")
    finally:
        app.dependency_overrides.pop(get_relais_bot, None)
        app.dependency_overrides.pop(get_settings, None)

    assert r.status_code == 502
    assert "mal configuré" in r.json()["detail"]


def test_dashboard_bot_injoignable_503(app, creer_membre, connecter, settings):
    admin = creer_membre(role="admin")

    async def faux_relais(methode, chemin, url, jeton, payload=None):
        raise ErreurRelaisBot(503, "Impossible de contacter le bot pour le moment, réessaie dans un instant.")

    app.dependency_overrides[get_relais_bot] = lambda: faux_relais
    app.dependency_overrides[get_settings] = lambda: replace(
        settings, bot_ibkr_url="https://bot-ibkr.test", bot_ibkr_token="jeton")
    try:
        r = connecter(admin).get("/bots/ibkr/dashboard")
    finally:
        app.dependency_overrides.pop(get_relais_bot, None)
        app.dependency_overrides.pop(get_settings, None)

    assert r.status_code == 503


# --- /bots/{bot}/kill et /resume -------------------------------------------

def test_kill_relaie_au_bon_bot(app, creer_membre, connecter, settings):
    admin = creer_membre(role="admin")
    appels = []

    async def faux_relais(methode, chemin, url, jeton, payload=None):
        appels.append((methode, chemin, url, jeton))
        return {"kill_switch": True}

    app.dependency_overrides[get_relais_bot] = lambda: faux_relais
    app.dependency_overrides[get_settings] = lambda: replace(
        settings, bot_ftmo_url="https://bot-ftmo.test", bot_ftmo_token="jeton-ftmo")
    try:
        r = connecter(admin).post("/bots/ftmo/kill")
    finally:
        app.dependency_overrides.pop(get_relais_bot, None)
        app.dependency_overrides.pop(get_settings, None)

    assert r.status_code == 200
    assert r.json() == {"kill_switch": True}
    assert appels == [("POST", "/kill", "https://bot-ftmo.test", "jeton-ftmo")]


def test_resume_relaie_au_bon_bot(app, creer_membre, connecter, settings):
    admin = creer_membre(role="admin")

    async def faux_relais(methode, chemin, url, jeton, payload=None):
        return {"kill_switch": False}

    app.dependency_overrides[get_relais_bot] = lambda: faux_relais
    app.dependency_overrides[get_settings] = lambda: replace(
        settings, bot_or_url="https://bot-or.test", bot_or_token="jeton-or")
    try:
        r = connecter(admin).post("/bots/or/resume")
    finally:
        app.dependency_overrides.pop(get_relais_bot, None)
        app.dependency_overrides.pop(get_settings, None)

    assert r.status_code == 200
    assert r.json() == {"kill_switch": False}
