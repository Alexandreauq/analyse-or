# ibkr_bot/signals.py
# Lecture des nouveaux signaux "entree" du jour et rapprochement du score
# composite. Ce module NE REIMPLEMENTE PAS la detection de nouveaute : le
# paper-trading (indices_score.update_signal_tracking) l'a deja faite, et
# les positions "open" ouvertes aujourd'hui dans docs/signal_tracking.json
# sont par construction exactement les nouveaux signaux du jour, deja
# dedoublonnes (voir spec 4.6). Lecture seule : ce module n'ecrit jamais
# dans docs/.
import json
import math
import os

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDICES_PATH = os.path.join(_REPO_ROOT, "docs", "indices.json")
SIGNAL_TRACKING_PATH = os.path.join(_REPO_ROOT, "docs", "signal_tracking.json")

# Perimetre v1 : Nikkei 225 et Hang Seng sont volontairement exclus du
# passage au reel (JPY/HKD + session asiatique hors de la fenetre du
# batch) — ils continuent d'etre scores et paper-trades (voir spec 2).
INDICES_IN_SCOPE = ("CAC40", "DAX", "NASDAQ", "DOW", "FTSE", "SMI", "IBEX35", "FTSEMIB")


def _is_missing(value) -> bool:
    """True si une valeur numerique est absente ou NaN. Meme garde que
    indices_score._is_missing : un NaN qui passe silencieusement rend
    toutes les comparaisons de prix fausses sans lever d'exception."""
    try:
        return math.isnan(value)
    except TypeError:
        return value is None


def load_indices(path: str = INDICES_PATH) -> dict:
    """Contenu de docs/indices.json. {} si le fichier est absent ou
    corrompu — jamais d'exception."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def load_signal_tracking(path: str = SIGNAL_TRACKING_PATH) -> list[dict]:
    """Positions de paper-trading (ouvertes et cloturees). [] si le
    fichier est absent ou corrompu — jamais d'exception."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return []
    if not isinstance(data, dict):
        return []
    positions = data.get("positions", [])
    return positions if isinstance(positions, list) else []


def indices_are_fresh(indices: dict, today: str) -> bool:
    """Garde de fraicheur non negociable (spec 4.5) : trader sur les
    scores d'hier reviendrait a ouvrir des positions sur des signaux deja
    consommes par le paper-trading."""
    return indices.get("updated") == today


def collect_new_signals(
    indices: dict, positions: list[dict], today: str,
) -> tuple[list[dict], list[dict]]:
    """Nouveaux signaux du jour, enrichis du score composite, de la devise
    de l'indice et du prix courant. Renvoie (signaux, rejets) — chaque
    rejet porte son motif, pour que le journal du batch (Plan B) rende
    visible tout signal ecarte plutot que de le perdre silencieusement."""
    if not indices_are_fresh(indices, today):
        return [], [{"ticker": None, "raison": "donnees_perimees"}]

    currencies = indices.get("index_currency", {})
    companies_by_ticker = {c["ticker"]: c for c in indices.get("companies", [])}

    found: list[dict] = []
    rejets: list[dict] = []
    for position in positions:
        if position.get("status") != "open" or position.get("entry_date") != today:
            continue
        ticker = position["ticker"]
        if position.get("index") not in INDICES_IN_SCOPE:
            rejets.append({"ticker": ticker, "raison": "index_hors_perimetre"})
            continue
        company = companies_by_ticker.get(ticker)
        if company is None or _is_missing(company.get("score")):
            rejets.append({"ticker": ticker, "raison": "score_indisponible"})
            continue
        # Garde-fou redondant (audit 2026-10-02) : indices_score bloque deja
        # l'alerte "entree" en phase Weinstein "Declin" en amont, mais
        # collect_new_signals ne relisait jamais stage_label lui-meme --
        # un seul point de defaillance en cas de bug/regression cote
        # scoring. Ne bloque QUE "Declin" explicite, jamais une phase
        # absente/None (qui reste acceptee, meme comportement qu'avant).
        if company.get("stage_label") == "Déclin":
            rejets.append({"ticker": ticker, "raison": "phase_weinstein_declin"})
            continue
        if (_is_missing(company.get("current_price"))
                or _is_missing(position.get("target_exit_price"))
                or _is_missing(position.get("entry_price"))):
            rejets.append({"ticker": ticker, "raison": "prix_indisponible"})
            continue
        found.append({
            "id": position["id"],
            "ticker": ticker,
            "name": position.get("name", ""),
            "index": position["index"],
            "currency": currencies.get(position["index"], ""),
            "sector": company.get("sector", ""),
            "entry_date": position["entry_date"],
            "paper_entry_price": position["entry_price"],
            "target_exit_price": position["target_exit_price"],
            "score": company["score"],
            "current_price": company["current_price"],
        })
    return found, rejets


WEINSTEIN_RS_SIGNAL_PATH = os.path.join(_REPO_ROOT, "docs", "ibkr_weinstein_rs_signal.json")


def load_weinstein_rs_signal(path: str = WEINSTEIN_RS_SIGNAL_PATH) -> dict:
    """Contenu de docs/ibkr_weinstein_rs_signal.json. {} si le fichier est
    absent ou corrompu (premier deploiement, ou run indices.yml qui a
    echoue avant de l'ecrire) -- jamais d'exception."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def collect_weinstein_rs_signals(
    indices: dict, weinstein_rs_signal: dict, today: str,
) -> tuple[list[dict], list[dict]]:
    """Signaux Weinstein+RS du jour (spec 2026-12-03-ibkr-bot-weinstein-rs-
    signal-design.md), remplacant collect_new_signals comme source
    d'entrees pour ibkr_bot -- ne lit jamais signal_tracking.json. Meme
    forme de retour (found, rejets) et memes cles par signal que
    collect_new_signals, pour que le reste de daily.py (sizing,
    resolution de contrat, odds_check, select_entries) n'ait besoin
    d'aucun changement. INDICES_IN_SCOPE sert de garde redondante : le
    fichier est deja filtre a la generation (indices_score.py ne calcule
    que sur IBKR_WEINSTEIN_RS_MARKETS), mais une defense en profondeur
    reste coherente avec le reste du projet.

    Revue finale de branche, constat C1 : un fichier absent/corrompu
    (load_weinstein_rs_signal renvoie {}) ou perime (`updated` != `today`,
    ex. job indices.yml qui a tourne mais echoue avant ce point, ou qui
    n'a pas encore ete corrige pour committer ce fichier) degraderait
    silencieusement vers (found=[], rejets=[]) -- indistinguable d'une
    vraie journee sans aucun signal. Imprime un avertissement explicite
    et renvoie un rejet dedie (ticker=None, meme forme que
    "donnees_perimees" de collect_new_signals) pour que ce cas remonte
    dans run["signaux_rejetes"] (donc dans l'email/le statut du batch)
    plutot que de se confondre avec un jour calme.

    Revue finale de branche, constat I3 : l'entree (ici) et la sortie
    (ibkr_bot.portfolio.exit_reason, qui relit stage_label depuis
    docs/indices.json en direct) peuvent desormais diverger sur la phase
    Weinstein d'un ticker -- price_history.json peut rester figer sur
    d'anciens prix pendant que yfinance re-ajuste l'historique (split/
    dividende) cote indices.json. Un signal dont le ticker n'est plus
    "Achat" au moment de la collecte est rejete (raison
    "phase_incoherente"), meme si le fichier de signal affirme la
    bascule -- sinon le bot achete une position que le tout prochain run
    revendrait immediatement."""
    if not weinstein_rs_signal or weinstein_rs_signal.get("updated") != today:
        print(
            "Attention : signal Weinstein+RS absent, illisible ou perime "
            f"(updated={weinstein_rs_signal.get('updated')!r}, attendu {today!r}) -- "
            "aucune nouvelle entree Weinstein+RS ne sera proposee aujourd'hui."
        )
        raison = "signal_weinstein_rs_absent" if not weinstein_rs_signal else "signal_weinstein_rs_perime"
        return [], [{"ticker": None, "raison": raison}]

    currencies = indices.get("index_currency", {})
    companies_by_ticker = {c["ticker"]: c for c in indices.get("companies", [])}

    found: list[dict] = []
    rejets: list[dict] = []
    for raw in weinstein_rs_signal.get("signals", []):
        ticker = raw.get("ticker")
        if raw.get("triggered_date") != today:
            continue
        if raw.get("index") not in INDICES_IN_SCOPE:
            rejets.append({"ticker": ticker, "raison": "index_hors_perimetre"})
            continue
        company = companies_by_ticker.get(ticker)
        if company is None or _is_missing(company.get("current_price")):
            rejets.append({"ticker": ticker, "raison": "prix_indisponible"})
            continue
        if company.get("stage_label") != "Achat":
            rejets.append({"ticker": ticker, "raison": "phase_incoherente"})
            continue
        found.append({
            "id": f"{ticker}-{today}",
            "ticker": ticker,
            "name": company.get("name", ""),
            "index": raw["index"],
            "currency": currencies.get(raw["index"], ""),
            "sector": company.get("sector", ""),
            "entry_date": today,
            "paper_entry_price": raw.get("entry_price"),
            "target_exit_price": None,
            "score": round(raw.get("rs_percentile", 0.0) * 100, 1),
            "current_price": company["current_price"],
        })
    return found, rejets
