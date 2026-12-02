# ibkr_bot/status_publish.py
# Publie un resume operationnel du dernier batch dans docs/ibkr_bot_status.json
# du depot (ecrit puis commite/pousse depuis le VPS) — le bot n'a
# deliberement pas d'API HTTP (decision de securite prise apres
# l'incident du token API du Bot Or, voir deploy/README-ibkr.md), donc
# c'est le seul canal par lequel le site statique peut savoir ce qui
# s'est passe.
#
# TICKERS DES POSITIONS OUVERTES : publies UNIQUEMENT tant que
# run["mode"] == "dry_run" (decision explicite de l'utilisateur,
# 2026-09-20 : "seulement tant que c'est en simulation", face au risque
# qu'exposer les tickers/positions publiquement poserait si le bot passe
# un jour en argent reel). Des que le mode passe a "reel",
# build_public_status omet le champ "positions" et retombe sur le statut
# operationnel seul (compteurs, pas de ticker ni de montant) — aucune
# intervention manuelle requise, la bascule est automatique et suit le
# meme etat (state.json dry_run) que le reste du bot.
import json
import math
import os
import subprocess

import ibkr_bot.portfolio as portfolio

STATUS_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "ibkr_bot_status.json"
)
# Historique d'evolution du compte (date, base_cash, equity_eur) -- une
# entree par jour, accumulee par append_equity_history (voir sa docstring),
# publiee dans le MEME commit/push que le statut (voir push_status_file).
# Alimente le graphique "evolution" admin-only du carrousel Portefeuille >
# Or (demande utilisateur 2026-12-02 : aucun des 3 bots du site n'avait
# jusque-la de suivi dans le temps, seulement des instantanes ecrases).
EQUITY_HISTORY_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "ibkr_bot_equity_history.json"
)
GITHUB_REPO_SLUG = "Alexandreauq/analyse-or"
GIT_TIMEOUT_SECONDS = 30


def append_equity_history(entry: dict, path: str = EQUITY_HISTORY_PATH) -> bool:
    """Ajoute UNE entree a l'historique d'evolution du compte -- accumule
    au fil des jours, contrairement a journal.save_account_snapshot (un
    instantane ecrase a chaque run). Une seconde ecriture pour la MEME
    date (entry["date"], ex. deux batches le meme jour) REMPLACE l'entree
    du jour au lieu d'en ajouter une deuxieme. Pas de politique de
    retention (contrairement a indices_score.py::HISTORY_RETENTION_DAYS) :
    une entree par jour pour un seul compte reste de l'ordre de quelques
    dizaines de Ko meme sur plusieurs annees -- YAGNI. Purement informatif,
    jamais appelee pour decider quoi que ce soit : un echec n'interrompt
    jamais le batch (meme contrat que save_account_snapshot)."""
    try:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                history = json.load(fh)
            if not isinstance(history, list):
                history = []
        except Exception:
            history = []
        history = [h for h in history if h.get("date") != entry.get("date")]
        history.append(entry)
        history.sort(key=lambda h: h.get("date") or "")
        dirname = os.path.dirname(path)
        if dirname:
            os.makedirs(dirname, exist_ok=True)
        tmp_path = f"{path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(history, fh, ensure_ascii=False, indent=2, allow_nan=False)
        os.replace(tmp_path, path)
        return True
    except Exception as e:
        print(f"Erreur ecriture historique d'equite : {e}")
        return False


def _sanitize_number(v):
    """Convertit les nombres non-finis (NaN, Inf) en None, pour eviter
    ValueError lors de la serialisation JSON avec allow_nan=False (voir
    write_status_file). Reuse le meme pattern que api.py::_sanitize_number."""
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v


def _public_position(position: dict) -> dict:
    """Un sous-ensemble d'une position ouverte (voir
    journal.build_position_record pour sa forme complete) — ticker/nom/
    indice pour pouvoir lier vers la fiche entreprise, quantite/prix
    d'entree/date pour le contexte, et prix/valeur/P&L actualises en euros.
    Jamais `conid` (identifiant de contrat IBKR interne, aucune valeur
    d'affichage). Les 4 champs EUR (prix_actuel, valeur_actuelle_eur, pnl_eur,
    pnl_eur_pct) sont sanitises contre NaN/Inf (voir write_status_file qui
    serialise avec allow_nan=False)."""
    return {
        "ticker": position.get("ticker"),
        "name": position.get("name"),
        "index": position.get("index"),
        "quantite": position.get("quantite"),
        "prix_entree": position.get("prix_execution_reference"),
        "date_entree": position.get("date_entree"),
        "prix_actuel": _sanitize_number(position.get("prix_actuel")),
        "valeur_actuelle_eur": _sanitize_number(position.get("valeur_actuelle_eur")),
        "pnl_eur": _sanitize_number(position.get("pnl_eur")),
        "pnl_eur_pct": _sanitize_number(position.get("pnl_eur_pct")),
    }


def build_public_status(run: dict, positions: list[dict] | None = None) -> dict:
    """Extrait uniquement des champs operationnels d'un run (voir
    _nouveau_run dans daily.py pour sa forme complete) — compteurs et
    booleens. `positions` (les positions ACTUELLEMENT ouvertes, pas
    seulement les entrees/sorties de ce run — voir portfolio.load_positions)
    n'est inclus, avec tickers, QUE si run["mode"] == "dry_run" (voir
    commentaire de module) ; absent sinon, jamais un ticker ou un montant
    de position en mode reel."""
    status = {
        "timestamp": run.get("timestamp"),
        "date": run.get("date"),
        "mode": run.get("mode"),
        "statut": run.get("statut"),
        "git_pull_ok": (run.get("git_pull") or {}).get("ok"),
        "preflight_ok": (run.get("preflight") or {}).get("ok"),
        "entrees_count": len(run.get("entrees") or []),
        "sorties_count": len(run.get("sorties") or []),
        "signaux_rejetes_count": len(run.get("signaux_rejetes") or []),
        "anomalies_count": len(run.get("anomalies") or []),
        "erreurs_count": len(run.get("erreurs") or []),
    }
    if run.get("mode") == "dry_run":
        status["positions"] = [_public_position(p) for p in (positions or [])]
    return status


def write_status_file(status: dict, path: str = STATUS_PATH) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(status, fh, ensure_ascii=False, indent=2, allow_nan=False)


def _redact(text: str, token: str) -> str:
    """Le token peut apparaitre dans la sortie de git lui-meme (ex. un
    message d'erreur qui reecrit l'URL distante) — jamais laisser passer
    tel quel dans un detail qui pourrait finir journalise/maile."""
    return (text or "").replace(token, "***") if token else (text or "")


def push_status_file(
    repo_dir: str, token: str, path: str = STATUS_PATH, run_fn=subprocess.run,
    extra_paths: tuple[str, ...] = (),
) -> dict:
    """git add + commit + push du fichier de statut, plus tout fichier de
    `extra_paths` (ex. EQUITY_HISTORY_PATH) dans le MEME commit/push — un
    seul aller-retour git, pas un par fichier. Le token ne transite que
    comme argument de commande (jamais ecrit dans .git/config, jamais
    journalise en clair) — construit une URL authentifiee juste pour ce
    push, sans toucher au remote "origin" habituel (celui utilise par
    git pull, credential-free, reste inchange). Degrade toujours vers
    {"ok": False, "detail": ...} plutot que de lever : un echec de
    publication ne doit jamais faire echouer le batch de trading qui
    l'appelle."""
    push_url = f"https://x-access-token:{token}@github.com/{GITHUB_REPO_SLUG}.git"
    try:
        relative_path = os.path.relpath(path, repo_dir)
        # Rattrape les commits atterris pendant le batch (peut durer
        # 20+ min avec les tentatives de preflight) — meme mecanique que
        # indices.yml (git pull --rebase --autostash avant de pousser).
        run_fn(["git", "pull", "--rebase", "--autostash"], cwd=repo_dir,
               capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS)
        run_fn(["git", "add", relative_path], cwd=repo_dir,
               capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS)
        for extra_path in extra_paths:
            run_fn(["git", "add", os.path.relpath(extra_path, repo_dir)], cwd=repo_dir,
                   capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS)
        diff = run_fn(["git", "diff", "--cached", "--quiet"], cwd=repo_dir,
                      capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS)
        if diff.returncode == 0:
            return {"ok": True, "detail": "rien a publier (statut inchange)"}
        commit = run_fn(["git", "commit", "-m", "Statut Bot Actions IBKR"], cwd=repo_dir,
                        capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS)
        if commit.returncode != 0:
            return {"ok": False, "detail": _redact(commit.stderr, token)[:300]}
        push = run_fn(["git", "push", push_url, "HEAD:main"], cwd=repo_dir,
                      capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS)
        if push.returncode != 0:
            return {"ok": False, "detail": _redact(push.stderr, token)[:300]}
        return {"ok": True, "detail": "publie"}
    except Exception as e:
        return {"ok": False, "detail": _redact(str(e), token)[:300]}


def publish_status(
    run: dict, *, repo_dir: str, path: str = STATUS_PATH,
    equity_history_path: str = EQUITY_HISTORY_PATH, run_fn=subprocess.run,
    load_positions_fn=portfolio.load_positions,
) -> dict:
    """Point d'entree unique, appele depuis _terminer (daily.py) apres
    CHAQUE batch, quel que soit son statut (kill_switch,
    hors_jour_de_bourse, gateway_indisponible, termine...). Ne leve
    jamais — un GITHUB_PUSH_TOKEN absent ou une panne reseau degradent
    vers {"ok": False, ...}, jamais une exception qui remonterait
    jusqu'au batch de trading. `load_positions_fn` injectable (tests) —
    les positions ACTUELLEMENT ouvertes (positions.json), pas seulement
    celles entrees/sorties par ce run. N'ECRIT PAS equity_history_path
    (deja ecrit plus tot dans le batch par append_equity_history, voir
    daily.py) — se contente de l'inclure dans le meme commit/push que le
    statut, si le fichier existe et a change."""
    token = os.environ.get("GITHUB_PUSH_TOKEN")
    if not token:
        return {"ok": False, "detail": "GITHUB_PUSH_TOKEN absent de l'environnement"}
    try:
        positions = load_positions_fn() if run.get("mode") == "dry_run" else None
        status = build_public_status(run, positions)
        write_status_file(status, path)
        return push_status_file(repo_dir, token, path, run_fn=run_fn,
                                 extra_paths=(equity_history_path,))
    except Exception as e:
        return {"ok": False, "detail": _redact(str(e), token)[:300]}
