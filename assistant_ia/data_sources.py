# assistant_ia/data_sources.py
# Sources de donnees de l'assistant IA : TOUJOURS les fichiers reellement
# PUBLIES du site (jamais un checkout VPS local, qui pourrait etre sur
# un autre commit que ce qui est en ligne — voir spec §3), et TOUJOURS
# les API protegees existantes de gold_bot/ibkr_bot pour leurs statuts/
# positions (jamais une deuxieme lecture directe de leurs fichiers, pour
# ne jamais faire diverger deux chemins de lecture de la meme donnee).
import os
import time
from datetime import datetime

import requests

SITE_BASE_URL = "https://alexandreauq.github.io/analyse-or/"
INDICES_JSON_URL = SITE_BASE_URL + "indices.json"
CACHE_TTL_SECONDS = 600
REQUEST_TIMEOUT_SECONDS = 15

BOT_DASHBOARDS = {
    "or": {"url": "https://goldbot.fr:8443/dashboard", "token_env": "BOT_API_TOKEN"},
    "actions": {"url": "https://goldbot.fr:8444/dashboard", "token_env": "IBKR_BOT_API_TOKEN"},
}

# Cache module-level par defaut : partage entre toutes les requetes de ce
# processus (le service tourne en un seul process uvicorn), jamais
# recree par appel. Les tests passent leur propre `cache={}` pour rester
# isoles les uns des autres.
_default_cache: dict = {}


def fetch_indices_data(
    http_get=requests.get, now_fn=time.time, cache: dict | None = None,
) -> dict:
    """Contenu de indices.json tel que PUBLIE (pas un checkout local),
    mis en cache en memoire 10 minutes — la donnee ne change qu'une fois
    par jour (run quotidien du workflow indices.yml), un cache court
    evite juste de re-fetcher a chaque question sans jamais servir une
    donnee vraiment perimee."""
    if cache is None:
        cache = _default_cache
    maintenant = now_fn()
    entree = cache.get("indices")
    if entree is not None and (maintenant - entree[0]) < CACHE_TTL_SECONDS:
        return entree[1]
    reponse = http_get(INDICES_JSON_URL, timeout=REQUEST_TIMEOUT_SECONDS)
    reponse.raise_for_status()
    donnees = reponse.json()
    cache["indices"] = (maintenant, donnees)
    return donnees


def fetch_bot_dashboard(nom: str, http_get=requests.get) -> dict:
    """Appelle /dashboard du bot Or ("or") ou Bot Actions ("actions")
    avec son jeton dedie (configure dans le .env de CE service, copie du
    jeton que le bot cible valide lui-meme). Degrade vers
    {"erreur": "..."} sur toute panne reseau/HTTP plutot que de lever —
    c'est a l'outil appelant (Task 3) de decider quoi en dire a Claude."""
    import os

    if nom not in BOT_DASHBOARDS:
        raise ValueError(f"nom de bot inconnu : {nom!r} (attendu : 'or' ou 'actions')")
    config = BOT_DASHBOARDS[nom]
    token = os.environ.get(config["token_env"], "")
    try:
        reponse = http_get(
            config["url"], headers={"X-Bot-Token": token}, timeout=REQUEST_TIMEOUT_SECONDS)
        reponse.raise_for_status()
        return reponse.json()
    except Exception as e:
        return {"erreur": f"impossible de contacter le bot {nom} : {e}"}


FINNHUB_COMPANY_NEWS_URL = "https://finnhub.io/api/v1/company-news"
GDELT_DOC_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
FINNHUB_TTL_SECONDS = 2 * 3600
# GDELT met souvent 10 a 15 s a repondre : le delai general (15 s) coupe trop tot.
NEWS_TIMEOUT_SECONDS = 25
_news_cache: dict = {}


def _appel_actualites(
    url, params, headers, ttl_seconds, cache_key, *, http_get, now_fn, cache,
    sleep_fn=time.sleep, tentatives=2,
):
    """Appel GET mis en cache, commun aux deux sources d'actualites. Ne leve
    jamais. Seul le nom de la classe d'exception remonte : le texte d'une
    exception peut contenir l'URL, et un token dans l'URL ne doit jamais
    atteindre Claude. Une erreur n'est jamais mise en cache.

    `tentatives=2` (une reprise apres un court delai) : constate en
    production, `assistant-ia-api.service` partage l'IP du VPS avec
    gold_bot/ibkr_bot/la reconstruction quotidienne des indices, qui
    interrogent tous GDELT independamment -- une seule requete tombant
    dans la fenetre de 5 secondes documentee par GDELT (voir
    fetch_gdelt_articles) suffit a faire echouer actualites_marche cote
    assistant, sans aucune coordination entre ces processus. Une reprise
    apres `sleep_fn` absorbe cette collision transitoire sans rien
    changer au comportement en cas de panne reelle (la 2e tentative
    echoue alors aussi, meme message d'erreur qu'avant)."""
    if cache is None:
        cache = _news_cache
    maintenant = now_fn()
    entree = cache.get(cache_key)
    if entree is not None and (maintenant - entree[0]) < ttl_seconds:
        return entree[1]
    derniere_erreur: Exception | None = None
    for tentative in range(tentatives):
        try:
            reponse = http_get(url, params=params, headers=headers, timeout=NEWS_TIMEOUT_SECONDS)
            reponse.raise_for_status()
            donnees = reponse.json()
        except Exception as e:
            derniere_erreur = e
            if tentative < tentatives - 1:
                sleep_fn(5)
            continue
        cache[cache_key] = (maintenant, donnees)
        return donnees
    return {"erreur": f"actualites indisponibles ({type(derniere_erreur).__name__})"}


def fetch_finnhub_company_news(
    symbole: str, debut_iso: str, fin_iso: str,
    *, http_get=requests.get, now_fn=time.time, cache: dict | None = None,
    sleep_fn=time.sleep,
) -> dict | list:
    """Actualites Finnhub rattachees au symbole (liste) ou {"erreur": str}.
    Le jeton part dans l'en-tete X-Finnhub-Token, jamais dans l'URL."""
    token = os.environ.get("FINNHUB_API_TOKEN", "")
    if not token:
        return {"erreur": "FINNHUB_API_TOKEN absent de l'environnement"}
    return _appel_actualites(
        FINNHUB_COMPANY_NEWS_URL, {"symbol": symbole, "from": debut_iso, "to": fin_iso},
        {"X-Finnhub-Token": token}, FINNHUB_TTL_SECONDS, f"finnhub:{symbole}:{debut_iso}",
        http_get=http_get, now_fn=now_fn, cache=cache, sleep_fn=sleep_fn)


GDELT_MIN_INTERVAL_SECONDS = 5.0
# Horodatage (now_fn()) du dernier appel GDELT reellement envoye sur le
# reseau par CE process -- partage entre toutes les requetes /ask tant que
# assistant-ia-api tourne (meme principe que _news_cache). PROACTIF plutot
# que reactif : le retry de _appel_actualites() (revue 2026-10-25) n'agit
# qu'APRES avoir deja essuye un refus, ce qui ne suffit plus des qu'une
# meme conversation enchaine 2-3 appels GDELT (une entreprise comparee a
# une autre + le contexte marche) a quelques centaines de ms d'intervalle
# -- bien en-deca de la fenetre de 5s documentee par GDELT. Constate le
# 2026-12-03 : l'assistant ne trouve "jamais" d'actus pour une entreprise
# non americaine (la seule source possible pour elles est GDELT, Finnhub
# ne couvrant que les tickers US -- voir _est_symbole_americain cote
# news.py), cas justement le plus probable de declencher plusieurs appels
# GDELT rapproches dans une meme reponse.
_dernier_appel_gdelt = 0.0


def fetch_gdelt_articles(
    requete: str, debut: datetime, ttl_seconds: int, cache_key: str,
    *, fin: datetime | None = None, http_get=requests.get, now_fn=time.time,
    cache: dict | None = None, sleep_fn=time.sleep,
) -> dict:
    """Articles GDELT (`{"articles": [...]}`) ou {"erreur": str}. Source sans
    cle. GDELT limite a une requete toutes les 5 secondes : un refus arrive
    en texte brut, non JSON, donc renvoye comme erreur et non mis en cache.
    Avant tout appel reseau (jamais avant un hit de cache), attend que
    GDELT_MIN_INTERVAL_SECONDS se soit ecoule depuis le dernier appel de
    ce process -- voir _dernier_appel_gdelt ci-dessus.

    `fin` (optionnel, borne haute) : ajoute `enddatetime` a la requete GDELT
    quand il est fourni -- sans lui, GDELT renvoie les articles les plus
    RECENTS correspondant a la requete (tries datetimedesc), ce qui
    inclurait des articles posterieurs a `debut` sans aucune limite --
    necessaire pour une recherche point-in-temps (voir analyste_backtest.py),
    jamais utilise par les appelants de fraicheur existants (assistant_ia/
    news.py), qui ne le passent pas et conservent le comportement actuel."""
    global _dernier_appel_gdelt
    if cache is None:
        cache = _news_cache
    entree = cache.get(cache_key)
    deja_en_cache = entree is not None and (now_fn() - entree[0]) < ttl_seconds
    if not deja_en_cache:
        attente = GDELT_MIN_INTERVAL_SECONDS - (now_fn() - _dernier_appel_gdelt)
        if attente > 0:
            sleep_fn(attente)
        _dernier_appel_gdelt = now_fn()
    params = {
        "query": requete, "mode": "artlist", "format": "json", "maxrecords": 25,
        "sort": "datetimedesc", "startdatetime": debut.strftime("%Y%m%d%H%M%S"),
    }
    if fin is not None:
        params["enddatetime"] = fin.strftime("%Y%m%d%H%M%S")
    return _appel_actualites(
        GDELT_DOC_URL, params, None, ttl_seconds, cache_key,
        http_get=http_get, now_fn=now_fn, cache=cache, sleep_fn=sleep_fn)
