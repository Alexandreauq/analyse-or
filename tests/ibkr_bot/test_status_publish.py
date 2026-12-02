# tests/ibkr_bot/test_status_publish.py
import json
import os

import ibkr_bot.status_publish as status_publish


class _Resultat:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


# --- build_public_status ------------------------------------------------

def test_build_public_status_extracts_operational_fields_only():
    """Le detail des entrees/sorties/rejets/anomalies/erreurs du run
    lui-meme (ex. un vrai ordre passe) ne doit jamais fuiter dans le
    statut public, quel que soit le mode — seuls des compteurs et des
    booleens en ressortent pour ces champs-la (les positions OUVERTES,
    elles, sont un champ separe, testees plus bas)."""
    run = {
        "timestamp": "2026-09-19T14:45:00Z", "date": "2026-09-19", "mode": "reel",
        "statut": "termine",
        "git_pull": {"ok": True, "detail": "Already up to date."},
        "preflight": {"ok": True, "tentatives": 1, "detail": "authentifie"},
        "entrees": [{"ticker": "AAPL", "quantite": 10, "prix": 200.0}],
        "sorties": [{"ticker": "MC.PA", "montant": 5000.0}],
        "signaux_rejetes": [{"ticker": "BA.L", "raison": "solde_insuffisant"}],
        "anomalies": [{"ticker": "TTE.PA", "detail": "quantite inattendue"}],
        "erreurs": [{"etape": "journalisation", "detail": "echec disque"}],
    }
    status = status_publish.build_public_status(run)

    assert status == {
        "timestamp": "2026-09-19T14:45:00Z", "date": "2026-09-19", "mode": "reel",
        "statut": "termine", "git_pull_ok": True, "preflight_ok": True,
        "entrees_count": 1, "sorties_count": 1, "signaux_rejetes_count": 1,
        "anomalies_count": 1, "erreurs_count": 1,
    }
    dumped = json.dumps(status)
    assert "AAPL" not in dumped
    assert "MC.PA" not in dumped
    assert "200.0" not in dumped
    assert "5000.0" not in dumped


def test_build_public_status_handles_missing_optional_fields():
    """Un run minimal (ex. kill_switch, sorti avant que git_pull/preflight
    ne soient meme tentes) ne doit jamais lever."""
    run = {"timestamp": "t", "date": "2026-09-19", "mode": "dry_run", "statut": "kill_switch"}
    status = status_publish.build_public_status(run)
    assert status["git_pull_ok"] is None
    assert status["preflight_ok"] is None
    assert status["entrees_count"] == 0
    assert status["erreurs_count"] == 0


def test_build_public_status_includes_sanitized_positions_in_dry_run():
    """Decision explicite de l'utilisateur (2026-09-20) : les tickers des
    positions OUVERTES sont publies tant que le bot est en simulation —
    mais seulement un sous-ensemble (jamais conid, l'identifiant de
    contrat IBKR interne)."""
    run = {"timestamp": "t", "date": "2026-09-20", "mode": "dry_run", "statut": "termine"}
    positions = [{
        "id": "sig-1", "ticker": "AAPL", "name": "Apple Inc.", "index": "NASDAQ",
        "conid": 265598, "devise": "USD", "quantite": 5,
        "prix_execution_reference": 200.0, "paper_entry_price": 198.5,
        "date_entree": "2026-09-15", "target_exit_price": 250.0, "date_limite": "2027-03-15",
    }]
    status = status_publish.build_public_status(run, positions)

    assert status["positions"] == [{
        "ticker": "AAPL", "name": "Apple Inc.", "index": "NASDAQ",
        "quantite": 5, "prix_entree": 200.0, "date_entree": "2026-09-15",
        "prix_actuel": None, "valeur_actuelle_eur": None, "pnl_eur": None, "pnl_eur_pct": None,
    }]
    assert "conid" not in json.dumps(status)
    assert "265598" not in json.dumps(status)


def test_public_position_includes_eur_pnl_fields_when_present():
    position = {
        "ticker": "III.L", "name": "3i Group", "index": "FTSE", "quantite": 20,
        "prix_execution_reference": 29.5, "date_entree": "2026-09-15",
        "prix_actuel": 31.0, "valeur_actuelle_eur": 720.93,
        "pnl_eur": -16.57, "pnl_eur_pct": -2.25,
    }

    public = status_publish._public_position(position)

    assert public["prix_actuel"] == 31.0
    assert public["valeur_actuelle_eur"] == 720.93
    assert public["pnl_eur"] == -16.57
    assert public["pnl_eur_pct"] == -2.25


def test_public_position_defaults_eur_pnl_fields_to_none_when_not_yet_valued():
    position = {
        "ticker": "MC.PA", "name": "LVMH", "index": "CAC40", "quantite": 5,
        "prix_execution_reference": 90.5, "date_entree": "2026-09-15",
    }

    public = status_publish._public_position(position)

    assert public["prix_actuel"] is None
    assert public["pnl_eur"] is None


def test_public_position_sanitizes_non_finite_pnl_fields():
    """Les champs EUR (prix_actuel, valeur_actuelle_eur, pnl_eur,
    pnl_eur_pct) doivent convertir NaN/Inf en None pour eviter ValueError
    lors de json.dump(..., allow_nan=False) dans write_status_file. Reuse
    le meme pattern que api.py pour /dashboard."""
    position = {
        "ticker": "III.L", "name": "3i Group", "index": "FTSE", "quantite": 20,
        "prix_execution_reference": 29.5, "date_entree": "2026-09-15",
        "prix_actuel": float("nan"),
        "valeur_actuelle_eur": float("inf"),
        "pnl_eur": float("-inf"),
        "pnl_eur_pct": float("nan"),
    }

    public = status_publish._public_position(position)

    assert public["prix_actuel"] is None
    assert public["valeur_actuelle_eur"] is None
    assert public["pnl_eur"] is None
    assert public["pnl_eur_pct"] is None


def test_build_public_status_omits_positions_when_mode_is_reel():
    """La bascule vers argent reel doit automatiquement arreter de publier
    les tickers/positions, sans intervention manuelle — meme si une liste
    de positions est passee, elle est ignoree en mode reel."""
    run = {"timestamp": "t", "date": "2026-09-20", "mode": "reel", "statut": "termine"}
    positions = [{"ticker": "AAPL", "name": "Apple Inc.", "index": "NASDAQ", "quantite": 5}]
    status = status_publish.build_public_status(run, positions)

    assert "positions" not in status
    assert "AAPL" not in json.dumps(status)


def test_build_public_status_dry_run_with_no_open_positions_is_empty_list():
    run = {"timestamp": "t", "date": "2026-09-20", "mode": "dry_run", "statut": "termine"}
    status = status_publish.build_public_status(run, None)
    assert status["positions"] == []


# --- write_status_file ----------------------------------------------------

def test_write_status_file_writes_valid_json(tmp_path):
    path = tmp_path / "sub" / "ibkr_bot_status.json"
    status_publish.write_status_file({"statut": "termine"}, path=str(path))
    assert json.loads(path.read_text(encoding="utf-8")) == {"statut": "termine"}


# --- append_equity_history -------------------------------------------------

def test_append_equity_history_creates_the_file_on_first_write(tmp_path):
    path = tmp_path / "sub" / "ibkr_bot_equity_history.json"
    ok = status_publish.append_equity_history(
        {"date": "2026-12-02", "base_cash": 150.0, "equity_eur": 152.3}, path=str(path),
    )
    assert ok is True
    assert json.loads(path.read_text(encoding="utf-8")) == [
        {"date": "2026-12-02", "base_cash": 150.0, "equity_eur": 152.3},
    ]


def test_append_equity_history_accumulates_across_different_dates(tmp_path):
    path = tmp_path / "ibkr_bot_equity_history.json"
    status_publish.append_equity_history(
        {"date": "2026-12-01", "base_cash": 100.0, "equity_eur": 100.0}, path=str(path))
    status_publish.append_equity_history(
        {"date": "2026-12-02", "base_cash": 150.0, "equity_eur": 152.3}, path=str(path))

    history = json.loads(path.read_text(encoding="utf-8"))
    assert history == [
        {"date": "2026-12-01", "base_cash": 100.0, "equity_eur": 100.0},
        {"date": "2026-12-02", "base_cash": 150.0, "equity_eur": 152.3},
    ]


def test_append_equity_history_replaces_the_entry_for_the_same_date(tmp_path):
    """Deux batches le meme jour (run manuel de verification) ne doivent
    jamais produire deux entrees pour la meme date — seule la plus
    recente doit survivre."""
    path = tmp_path / "ibkr_bot_equity_history.json"
    status_publish.append_equity_history(
        {"date": "2026-12-02", "base_cash": 100.0, "equity_eur": 100.0}, path=str(path))
    status_publish.append_equity_history(
        {"date": "2026-12-02", "base_cash": 150.0, "equity_eur": 152.3}, path=str(path))

    history = json.loads(path.read_text(encoding="utf-8"))
    assert history == [{"date": "2026-12-02", "base_cash": 150.0, "equity_eur": 152.3}]


def test_append_equity_history_sorts_by_date_regardless_of_write_order(tmp_path):
    path = tmp_path / "ibkr_bot_equity_history.json"
    status_publish.append_equity_history(
        {"date": "2026-12-02", "base_cash": 1.0, "equity_eur": 1.0}, path=str(path))
    status_publish.append_equity_history(
        {"date": "2026-12-01", "base_cash": 2.0, "equity_eur": 2.0}, path=str(path))

    history = json.loads(path.read_text(encoding="utf-8"))
    assert [h["date"] for h in history] == ["2026-12-01", "2026-12-02"]


def test_append_equity_history_degrades_gracefully_on_corrupt_existing_file(tmp_path):
    path = tmp_path / "ibkr_bot_equity_history.json"
    path.write_text("{ceci n'est pas du json valide", encoding="utf-8")

    ok = status_publish.append_equity_history(
        {"date": "2026-12-02", "base_cash": 1.0, "equity_eur": 1.0}, path=str(path))

    assert ok is True
    assert json.loads(path.read_text(encoding="utf-8")) == [
        {"date": "2026-12-02", "base_cash": 1.0, "equity_eur": 1.0},
    ]


def test_append_equity_history_never_raises_on_unwritable_path():
    """Meme contrat que save_account_snapshot (journal.py) : un echec
    d'ecriture degrade vers False, ne leve jamais."""
    ok = status_publish.append_equity_history(
        {"date": "2026-12-02", "base_cash": 1.0, "equity_eur": 1.0},
        path="/chemin/introuvable/\x00invalide/x.json",
    )
    assert ok is False


# --- push_status_file -----------------------------------------------------

def test_push_status_file_commits_and_pushes_when_status_changed(tmp_path):
    appels = []

    def fake_run(cmd, **kwargs):
        appels.append(cmd)
        if cmd[:2] == ["git", "diff"]:
            return _Resultat(returncode=1)  # des changements en attente
        return _Resultat(returncode=0)

    path = tmp_path / "docs" / "ibkr_bot_status.json"
    resultat = status_publish.push_status_file(
        str(tmp_path), "fake-token-123", path=str(path), run_fn=fake_run,
    )

    assert resultat == {"ok": True, "detail": "publie"}
    commands = [c[:2] for c in appels]
    assert ["git", "pull"] in commands
    assert ["git", "add"] in commands
    assert ["git", "diff"] in commands
    assert ["git", "commit"] in commands
    push_cmd = next(c for c in appels if c[:2] == ["git", "push"])
    assert "fake-token-123" in push_cmd[2]
    assert push_cmd[2].startswith("https://x-access-token:fake-token-123@github.com/")
    assert push_cmd[3] == "HEAD:main"
    # Le remote "origin" habituel (credential-free, utilise par git pull
    # ailleurs dans daily.py) ne doit jamais etre touche par ce mecanisme.
    assert not any(c[:3] == ["git", "remote", "set-url"] for c in appels)


def test_push_status_file_skips_commit_when_nothing_changed(tmp_path):
    appels = []

    def fake_run(cmd, **kwargs):
        appels.append(cmd)
        if cmd[:2] == ["git", "diff"]:
            return _Resultat(returncode=0)  # rien en attente
        return _Resultat(returncode=0)

    resultat = status_publish.push_status_file(
        str(tmp_path), "fake-token", path=str(tmp_path / "docs" / "s.json"), run_fn=fake_run,
    )

    assert resultat == {"ok": True, "detail": "rien a publier (statut inchange)"}
    assert not any(c[:2] == ["git", "commit"] for c in appels)
    assert not any(c[:2] == ["git", "push"] for c in appels)


def test_push_status_file_redacts_token_from_commit_failure_detail(tmp_path):
    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["git", "diff"]:
            return _Resultat(returncode=1)
        if cmd[:2] == ["git", "commit"]:
            return _Resultat(returncode=1, stderr="fatal: identity unknown, token=secret-token-xyz")
        return _Resultat(returncode=0)

    resultat = status_publish.push_status_file(
        str(tmp_path), "secret-token-xyz", path=str(tmp_path / "docs" / "s.json"), run_fn=fake_run,
    )

    assert resultat["ok"] is False
    assert "secret-token-xyz" not in resultat["detail"]
    assert "***" in resultat["detail"]


def test_push_status_file_redacts_token_from_push_failure_detail(tmp_path):
    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["git", "diff"]:
            return _Resultat(returncode=1)
        if cmd[:2] == ["git", "push"]:
            return _Resultat(
                returncode=1,
                stderr="fatal: unable to access 'https://x-access-token:secret-token-xyz@github.com/...'",
            )
        return _Resultat(returncode=0)

    resultat = status_publish.push_status_file(
        str(tmp_path), "secret-token-xyz", path=str(tmp_path / "docs" / "s.json"), run_fn=fake_run,
    )

    assert resultat["ok"] is False
    assert "secret-token-xyz" not in resultat["detail"]


def test_push_status_file_degrades_gracefully_on_exception(tmp_path):
    def boom(*args, **kwargs):
        raise OSError("git introuvable, token=secret-token-xyz")

    resultat = status_publish.push_status_file(
        str(tmp_path), "secret-token-xyz", path=str(tmp_path / "docs" / "s.json"), run_fn=boom,
    )

    assert resultat["ok"] is False
    assert "secret-token-xyz" not in resultat["detail"]
    assert "git introuvable" in resultat["detail"]


def test_push_status_file_also_adds_extra_paths_in_the_same_commit(tmp_path):
    """extra_paths (ex. EQUITY_HISTORY_PATH) doit etre inclus dans le MEME
    commit/push que le statut -- un seul aller-retour git, pas un par
    fichier."""
    appels = []

    def fake_run(cmd, **kwargs):
        appels.append(cmd)
        if cmd[:2] == ["git", "diff"]:
            return _Resultat(returncode=1)
        return _Resultat(returncode=0)

    status_path = tmp_path / "docs" / "ibkr_bot_status.json"
    equity_path = tmp_path / "docs" / "ibkr_bot_equity_history.json"
    resultat = status_publish.push_status_file(
        str(tmp_path), "fake-token", path=str(status_path), run_fn=fake_run,
        extra_paths=(str(equity_path),),
    )

    assert resultat == {"ok": True, "detail": "publie"}
    add_commands = [c for c in appels if c[:2] == ["git", "add"]]
    assert len(add_commands) == 2
    assert [os.path.join("docs", "ibkr_bot_status.json")] == [add_commands[0][2]]
    assert [os.path.join("docs", "ibkr_bot_equity_history.json")] == [add_commands[1][2]]
    # Un seul commit/push malgre les deux fichiers.
    assert sum(1 for c in appels if c[:2] == ["git", "commit"]) == 1
    assert sum(1 for c in appels if c[:2] == ["git", "push"]) == 1


def test_push_status_file_defaults_to_no_extra_paths(tmp_path):
    """Comportement inchange pour tout appelant qui ne passe pas
    extra_paths (les 5 tests push_status_file ci-dessus, non modifies) :
    un seul `git add`, celui du fichier de statut."""
    appels = []

    def fake_run(cmd, **kwargs):
        appels.append(cmd)
        if cmd[:2] == ["git", "diff"]:
            return _Resultat(returncode=1)
        return _Resultat(returncode=0)

    status_publish.push_status_file(
        str(tmp_path), "fake-token", path=str(tmp_path / "docs" / "s.json"), run_fn=fake_run,
    )

    assert sum(1 for c in appels if c[:2] == ["git", "add"]) == 1


# --- publish_status (point d'entree) --------------------------------------

def test_publish_status_returns_early_without_token(tmp_path, monkeypatch):
    """Aucun GITHUB_PUSH_TOKEN dans l'environnement -> ne doit RIEN
    ecrire ni tenter le moindre appel git (voir la fuite decouverte plus
    tot avec update_nikkei_hangseng_price_history : mieux vaut un court-
    circuit avant toute E/S)."""
    monkeypatch.delenv("GITHUB_PUSH_TOKEN", raising=False)
    calls = []
    monkeypatch.setattr(status_publish, "write_status_file", lambda *a, **k: calls.append("write"))
    monkeypatch.setattr(status_publish, "push_status_file", lambda *a, **k: calls.append("push"))

    resultat = status_publish.publish_status(
        {"date": "2026-09-19", "statut": "termine"}, repo_dir=str(tmp_path),
    )

    assert resultat["ok"] is False
    assert "GITHUB_PUSH_TOKEN" in resultat["detail"]
    assert calls == []


def test_publish_status_writes_and_pushes_when_token_present(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_PUSH_TOKEN", "fake-token")
    appels = []

    def fake_run(cmd, **kwargs):
        appels.append(cmd)
        if cmd[:2] == ["git", "diff"]:
            return _Resultat(returncode=1)
        return _Resultat(returncode=0)

    path = tmp_path / "docs" / "ibkr_bot_status.json"
    run = {"timestamp": "t", "date": "2026-09-19", "mode": "dry_run", "statut": "termine"}

    resultat = status_publish.publish_status(
        run, repo_dir=str(tmp_path), path=str(path), run_fn=fake_run,
        load_positions_fn=lambda: [],
    )

    assert resultat["ok"] is True
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["statut"] == "termine"
    assert any(c[:2] == ["git", "push"] for c in appels)


def test_publish_status_loads_and_includes_positions_in_dry_run(tmp_path, monkeypatch):
    """Preuve que publish_status cable bien load_positions_fn jusque dans
    le fichier ecrit — si l'appel etait supprime, ce test doit echouer."""
    monkeypatch.setenv("GITHUB_PUSH_TOKEN", "fake-token")

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["git", "diff"]:
            return _Resultat(returncode=1)
        return _Resultat(returncode=0)

    path = tmp_path / "docs" / "ibkr_bot_status.json"
    run = {"timestamp": "t", "date": "2026-09-20", "mode": "dry_run", "statut": "termine"}
    fake_positions = [{"ticker": "AAPL", "name": "Apple Inc.", "index": "NASDAQ",
                       "conid": 123, "quantite": 5, "prix_execution_reference": 200.0,
                       "date_entree": "2026-09-15"}]

    status_publish.publish_status(
        run, repo_dir=str(tmp_path), path=str(path), run_fn=fake_run,
        load_positions_fn=lambda: fake_positions,
    )

    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["positions"] == [{
        "ticker": "AAPL", "name": "Apple Inc.", "index": "NASDAQ",
        "quantite": 5, "prix_entree": 200.0, "date_entree": "2026-09-15",
        "prix_actuel": None, "valeur_actuelle_eur": None, "pnl_eur": None, "pnl_eur_pct": None,
    }]


def test_publish_status_does_not_load_positions_when_mode_is_reel(tmp_path, monkeypatch):
    """En mode reel, load_positions_fn ne doit meme pas etre appelee —
    defense en profondeur en plus du filtrage dans build_public_status."""
    monkeypatch.setenv("GITHUB_PUSH_TOKEN", "fake-token")

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["git", "diff"]:
            return _Resultat(returncode=1)
        return _Resultat(returncode=0)

    called = []

    def boom_if_called():
        called.append(True)
        return [{"ticker": "AAPL"}]

    run = {"timestamp": "t", "date": "2026-09-20", "mode": "reel", "statut": "termine"}
    status_publish.publish_status(
        run, repo_dir=str(tmp_path), path=str(tmp_path / "docs" / "s.json"), run_fn=fake_run,
        load_positions_fn=boom_if_called,
    )

    assert called == []


def test_publish_status_degrades_gracefully_when_write_fails(tmp_path, monkeypatch):
    """Un disque plein/repertoire inexistant lors de l'ecriture du fichier
    ne doit jamais faire remonter d'exception jusqu'a _terminer."""
    monkeypatch.setenv("GITHUB_PUSH_TOKEN", "fake-token")

    def boom(*args, **kwargs):
        raise OSError("no space left on device")

    monkeypatch.setattr(status_publish, "write_status_file", boom)

    resultat = status_publish.publish_status(
        {"date": "2026-09-19", "statut": "termine"}, repo_dir=str(tmp_path),
    )

    assert resultat["ok"] is False
    assert "no space left" in resultat["detail"]


def test_publish_status_includes_equity_history_path_in_the_same_push(tmp_path, monkeypatch):
    """Preuve que publish_status cable equity_history_path jusqu'a
    push_status_file (extra_paths) -- si ce branchement etait supprime,
    ce test doit echouer."""
    monkeypatch.setenv("GITHUB_PUSH_TOKEN", "fake-token")
    appels = []

    def fake_run(cmd, **kwargs):
        appels.append(cmd)
        if cmd[:2] == ["git", "diff"]:
            return _Resultat(returncode=1)
        return _Resultat(returncode=0)

    status_path = tmp_path / "docs" / "ibkr_bot_status.json"
    equity_path = tmp_path / "docs" / "ibkr_bot_equity_history.json"
    run = {"timestamp": "t", "date": "2026-12-02", "mode": "reel", "statut": "termine"}

    status_publish.publish_status(
        run, repo_dir=str(tmp_path), path=str(status_path),
        equity_history_path=str(equity_path), run_fn=fake_run,
    )

    add_commands = [c[2] for c in appels if c[:2] == ["git", "add"]]
    assert os.path.join("docs", "ibkr_bot_equity_history.json") in add_commands
