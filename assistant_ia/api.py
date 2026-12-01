# assistant_ia/api.py
# Point d'acces HTTPS de l'assistant IA : une seule route, POST /ask,
# protegee par jeton, en streaming SSE. Lecture seule — ce module
# n'ecrit jamais dans positions.json/state.json/aucun fichier d'un
# autre module (voir Global Constraints du plan). Structure calquee sur
# gold_bot/api.py/ibkr_bot/api.py.
import hmac
import json
import os
import subprocess
import sys

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

import assistant_ia.assistant as assistant
import assistant_ia.limits as limits
import assistant_ia.usage as usage
import assistant_ia.portfolio_analysis as portfolio_analysis

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://alexandreauq.github.io"],
    allow_methods=["POST", "GET"],
    allow_headers=["X-Bot-Token", "Content-Type"],
)


def _jeton_de_service(x_bot_token: str | None) -> bool:
    """Jeton dedie au relais du service compte (compte_api) : echec ferme si
    AI_ASSISTANT_SERVICE_TOKEN est absente ou vide, temps constant."""
    attendu = os.environ.get("AI_ASSISTANT_SERVICE_TOKEN")
    return bool(attendu) and hmac.compare_digest(
        (x_bot_token or "").encode("utf-8", "surrogateescape"), attendu.encode("utf-8"))


def _check_token(x_bot_token: str | None) -> None:
    """Identique a gold_bot.api._check_token : echec ferme, comparaison
    a temps constant sur les octets UTF-8. Le jeton de service du compte
    est aussi accepte."""
    if _jeton_de_service(x_bot_token):
        return
    expected = os.environ.get("AI_ASSISTANT_API_TOKEN")
    if not expected or not hmac.compare_digest(
        (x_bot_token or "").encode("utf-8", "surrogateescape"), expected.encode("utf-8")
    ):
        raise HTTPException(status_code=401, detail="Jeton invalide ou absent")


# Garde-fous de charge (voir assistant_ia/limits.py). Réglables par variables
# d'environnement sans modifier le code.
MAX_CONCURRENT = int(os.environ.get("AI_ASSISTANT_MAX_CONCURRENT", "4"))
RATE_MAX_PAR_MINUTE = int(os.environ.get("AI_ASSISTANT_RATE_PAR_MINUTE", "10"))
MAX_QUESTION_CHARS = 500
MAX_HISTORY_MESSAGES = 12

_concurrence = limits.ConcurrencyLimiter(MAX_CONCURRENT)
_frequence = limits.RateLimiter(RATE_MAX_PAR_MINUTE, 60)

# Garde-fous dédiés à /financial-analysis -- séparés de ceux de /ask
# (une conversation ouverte et un ticker ponctuel n'ont pas le même
# profil d'abus). Concurrence à 1 : évite toute course entre deux
# sous-processus qui committeraient en même temps (voir
# indices_score.py::_git_commit_and_push, qui fait déjà un pull --rebase
# avant de pousser, mais une seule génération à la fois reste plus sûr
# et plus simple qu'un retry).
ANALYSE_MAX_CONCURRENT = int(os.environ.get("AI_FINANCIAL_ANALYSIS_MAX_CONCURRENT", "1"))
ANALYSE_RATE_MAX_PAR_MINUTE = int(os.environ.get("AI_FINANCIAL_ANALYSIS_RATE_PAR_MINUTE", "10"))
ANALYSE_SUBPROCESS_TIMEOUT_S = 150  # generate_financial_analysis a son propre timeout HTTP a 120s

_concurrence_analyse = limits.ConcurrencyLimiter(ANALYSE_MAX_CONCURRENT)
_frequence_analyse = limits.RateLimiter(ANALYSE_RATE_MAX_PAR_MINUTE, 60)

# Garde-fous dedies a /portfolio-analysis -- separes de /ask et
# /financial-analysis (profil d'abus different : un seul utilisateur
# legitime derriere le jeton, mais un appel plus lourd -- plusieurs
# tickers, recherche web multiple -- qu'une question simple de /ask).
PORTFOLIO_MAX_CONCURRENT = int(os.environ.get("AI_PORTFOLIO_ANALYSIS_MAX_CONCURRENT", "1"))
PORTFOLIO_RATE_MAX_PAR_MINUTE = int(os.environ.get("AI_PORTFOLIO_ANALYSIS_RATE_PAR_MINUTE", "5"))

_concurrence_portefeuille = limits.ConcurrencyLimiter(PORTFOLIO_MAX_CONCURRENT)
_frequence_portefeuille = limits.RateLimiter(PORTFOLIO_RATE_MAX_PAR_MINUTE, 60)


def _identifiant_portefeuille(x_bot_token: str | None, x_compte_user: str | None) -> str:
    """Isole le journal d'analyse de portefeuille (positions, score,
    historique) d'un membre de celui des autres -- avant ce correctif
    (2026-12-01), les trois routes ci-dessous partageaient un seul fichier
    pour tout le monde (voir portfolio_analysis.HISTORY_PATH), si bien que
    le dernier membre a avoir lance une analyse "fuitait" vers n'importe
    quel autre membre ouvrant l'onglet Analyse. Le relais du service
    compte (compte_api/relais_ia.py) porte toujours X-Compte-User depuis ce
    correctif ; le jeton personnel direct (acces d'origine, site sans
    relais) n'a pas de notion de membre et reste sur son propre fichier
    "direct". Leve HTTPException si le jeton de service est utilise sans
    cet en-tete : ca ne doit jamais arriver depuis compte_api, un silence
    ici reintroduirait exactement le meme bug."""
    if _jeton_de_service(x_bot_token):
        if not x_compte_user or not x_compte_user.isdigit():
            raise HTTPException(status_code=400, detail="X-Compte-User manquant ou invalide.")
        return f"membre-{x_compte_user}"
    return "direct"

_REPO_ROOT = os.path.dirname(os.path.abspath(os.path.dirname(__file__)))


def _generate_one_subprocess(ticker: str) -> dict:
    """Délègue toute la génération + écriture + commit git à
    indices_score.py --generate-one, en sous-processus -- ce module
    reste ainsi "lecture seule" (voir Global Constraints du plan). Lève
    (jamais n'avale) sur sortie invalide/timeout : l'appelant (la route)
    décide du repli visiteur."""
    resultat = subprocess.run(
        [sys.executable, "indices_score.py", "--generate-one", ticker],
        cwd=_REPO_ROOT, capture_output=True, text=True,
        timeout=ANALYSE_SUBPROCESS_TIMEOUT_S,
    )
    return json.loads(resultat.stdout)


def _formate_evenements_sse(evenements):
    for evenement in evenements:
        yield f"data: {json.dumps(evenement, ensure_ascii=False)}\n\n"


def _flux_protege(evenements):
    """Libère la place de concurrence à la fin du flux, en erreur comme en cas
    de déconnexion du visiteur (le générateur est alors fermé)."""
    try:
        yield from _formate_evenements_sse(evenements)
    finally:
        _concurrence.libere()


@app.post("/ask")
async def ask(request: Request, x_bot_token: str | None = Header(default=None),
              x_compte_user: str | None = Header(default=None)):
    _check_token(x_bot_token)
    if usage.budget_exceeded():
        raise HTTPException(status_code=429, detail="Plafond quotidien de l'assistant atteint, reessaie demain")

    adresse = request.client.host if request.client else "inconnue"
    # Derriere le relais du service compte, tous les membres partagent son
    # IP : la limite s'applique alors par membre. En-tete ignore sans le
    # jeton de service (un visiteur ne peut pas choisir sa cle).
    if x_compte_user and _jeton_de_service(x_bot_token):
        adresse = f"compte:{x_compte_user}"
    if not _frequence.autorise(adresse):
        raise HTTPException(status_code=429, detail="Trop de questions en peu de temps : réessaie dans une minute.")

    payload = await request.json()
    question = payload.get("question", "")
    if not isinstance(question, str) or not question.strip():
        raise HTTPException(status_code=400, detail="Question vide.")
    if len(question) > MAX_QUESTION_CHARS:
        raise HTTPException(status_code=400, detail=f"Question trop longue ({MAX_QUESTION_CHARS} caractères maximum).")
    history = payload.get("history", [])
    if not isinstance(history, list):
        history = []
    history = history[-MAX_HISTORY_MESSAGES:]
    manual_positions = payload.get("manual_positions")
    niveau = payload.get("niveau", assistant.NIVEAU_DEFAUT)
    contexte = payload.get("contexte")
    if not isinstance(contexte, str):
        contexte = None

    if not _concurrence.tente():
        raise HTTPException(status_code=503, detail="L'assistant est très sollicité en ce moment : réessaie dans un instant.")
    try:
        evenements = assistant.run_assistant_loop(
            question, history, manual_positions, niveau=niveau, contexte=contexte)
    except Exception:
        _concurrence.libere()
        raise
    return StreamingResponse(_flux_protege(evenements), media_type="text/event-stream")


@app.get("/financial-analysis/{ticker}")
def financial_analysis(ticker: str, request: Request):
    adresse = request.client.host if request.client else "inconnue"
    if not _frequence_analyse.autorise(adresse):
        raise HTTPException(status_code=429, detail="Trop de demandes en peu de temps : réessaie dans une minute.")
    if not _concurrence_analyse.tente():
        raise HTTPException(status_code=503, detail="Une génération est déjà en cours : réessaie dans un instant.")
    try:
        try:
            resultat = _generate_one_subprocess(ticker)
            html = resultat.get("html")
            disponible = bool(resultat.get("html"))
        except Exception:
            html, disponible = None, False
    finally:
        _concurrence_analyse.libere()
    return {"html": html, "disponible": disponible}


@app.post("/portfolio-analysis")
async def portfolio_analysis_route(request: Request, x_bot_token: str | None = Header(default=None),
                                   x_compte_user: str | None = Header(default=None)):
    _check_token(x_bot_token)
    identifiant = _identifiant_portefeuille(x_bot_token, x_compte_user)
    if usage.budget_exceeded():
        raise HTTPException(status_code=429, detail="Plafond quotidien de l'assistant atteint, reessaie demain")
    adresse = request.client.host if request.client else "inconnue"
    if not _frequence_portefeuille.autorise(adresse):
        raise HTTPException(status_code=429, detail="Trop de demandes en peu de temps : reessaie dans une minute.")
    payload = await request.json()
    positions = payload.get("positions")
    if not isinstance(positions, list) or not positions:
        raise HTTPException(status_code=400, detail="Aucune position fournie.")
    if len(positions) > portfolio_analysis.MAX_POSITIONS:
        raise HTTPException(status_code=400, detail=f"Trop de positions ({portfolio_analysis.MAX_POSITIONS} maximum).")
    if not _concurrence_portefeuille.tente():
        raise HTTPException(status_code=503, detail="Une analyse est deja en cours : reessaie dans un instant.")
    try:
        # Appel synchrone lent (requete Anthropic jusqu'a plusieurs minutes) :
        # execute hors de la boucle d'evenements pour ne pas geler les autres
        # routes du service pendant ce temps.
        return await run_in_threadpool(portfolio_analysis.run_portfolio_analysis, payload,
                                       history_path=portfolio_analysis.history_path_for(identifiant))
    finally:
        _concurrence_portefeuille.libere()


@app.get("/portfolio-analysis/last")
def portfolio_analysis_last(x_bot_token: str | None = Header(default=None),
                            x_compte_user: str | None = Header(default=None)):
    _check_token(x_bot_token)
    identifiant = _identifiant_portefeuille(x_bot_token, x_compte_user)
    resultat = portfolio_analysis.derniere_analyse_complete(portfolio_analysis.history_path_for(identifiant))
    return {"disponible": resultat is not None, "resultat": resultat}


@app.get("/portfolio-analysis/history")
def portfolio_analysis_history(x_bot_token: str | None = Header(default=None),
                               x_compte_user: str | None = Header(default=None)):
    _check_token(x_bot_token)
    identifiant = _identifiant_portefeuille(x_bot_token, x_compte_user)
    return {"historique": portfolio_analysis.historique_sante(portfolio_analysis.history_path_for(identifiant))}
