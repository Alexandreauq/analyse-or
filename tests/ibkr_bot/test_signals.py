import json

import ibkr_bot.signals as signals


def _indices(updated="2026-09-14", companies=None, currencies=None):
    return {
        "updated": updated,
        "index_currency": currencies or {
            "CAC40": "EUR", "DAX": "EUR", "NASDAQ": "USD", "DOW": "USD",
            "FTSE": "GBP", "SMI": "CHF", "IBEX35": "EUR", "FTSEMIB": "EUR",
            "NIKKEI225": "JPY", "HANGSENG": "HKD",
        },
        "companies": companies if companies is not None else [],
    }


def _paper_position(**overrides):
    position = {
        "id": "GLE.PA-2026-09-14",
        "ticker": "GLE.PA",
        "name": "Societe Generale",
        "index": "CAC40",
        "status": "open",
        "entry_date": "2026-09-14",
        "entry_price": 73.63,
        "target_exit_price": 105.19,
    }
    position.update(overrides)
    return position


def test_collect_new_signals_keeps_only_today_open_positions():
    positions = [
        _paper_position(id="GLE.PA-2026-09-14", ticker="GLE.PA", entry_date="2026-09-14"),
        _paper_position(id="BN.PA-2026-09-13", ticker="BN.PA", entry_date="2026-09-13"),
        _paper_position(id="MC.PA-2026-09-14", ticker="MC.PA", entry_date="2026-09-14",
                        status="closed"),
    ]
    indices = _indices(companies=[
        {"ticker": "GLE.PA", "index": "CAC40", "score": 12.4, "current_price": 74.1},
        {"ticker": "BN.PA", "index": "CAC40", "score": 30.0, "current_price": 60.0},
        {"ticker": "MC.PA", "index": "CAC40", "score": 26.9, "current_price": 415.0},
    ])
    found, rejets = signals.collect_new_signals(indices, positions, today="2026-09-14")

    assert [s["ticker"] for s in found] == ["GLE.PA"]
    assert rejets == []


def test_collect_new_signals_does_not_rebuy_a_signal_opened_yesterday():
    """Une alerte 'entree' reste affichee plusieurs jours : la position
    paper ouverte hier est toujours 'open' aujourd'hui, elle ne doit pas
    ressortir comme un nouveau signal (voir spec 4.6)."""
    positions = [_paper_position(id="GLE.PA-2026-09-13", entry_date="2026-09-13")]
    indices = _indices(companies=[
        {"ticker": "GLE.PA", "index": "CAC40", "score": 12.4, "current_price": 74.1},
    ])
    found, rejets = signals.collect_new_signals(indices, positions, today="2026-09-14")
    assert found == []
    assert rejets == []


def test_collect_new_signals_attaches_score_currency_and_current_price():
    positions = [_paper_position()]
    indices = _indices(companies=[
        {
            "ticker": "GLE.PA", "index": "CAC40", "score": 12.4, "current_price": 74.1,
            "sector": "Financial Services",
        },
    ])
    found, _ = signals.collect_new_signals(indices, positions, today="2026-09-14")

    assert found[0] == {
        "id": "GLE.PA-2026-09-14",
        "ticker": "GLE.PA",
        "name": "Societe Generale",
        "index": "CAC40",
        "currency": "EUR",
        "sector": "Financial Services",
        "entry_date": "2026-09-14",
        "paper_entry_price": 73.63,
        "target_exit_price": 105.19,
        "score": 12.4,
        "current_price": 74.1,
    }


def test_collect_new_signals_returns_nothing_when_indices_are_stale():
    """Donnees du jour perimees : aucun ordre ce jour-la, ni entree ni
    sortie (voir spec 4.5)."""
    positions = [_paper_position()]
    indices = _indices(updated="2026-09-13", companies=[
        {"ticker": "GLE.PA", "index": "CAC40", "score": 12.4, "current_price": 74.1},
    ])
    found, rejets = signals.collect_new_signals(indices, positions, today="2026-09-14")

    assert found == []
    assert rejets == [{"ticker": None, "raison": "donnees_perimees"}]


def test_collect_new_signals_rejects_nikkei_and_hangseng():
    positions = [
        _paper_position(id="7203.T-2026-09-14", ticker="7203.T", index="NIKKEI225"),
        _paper_position(id="0005.HK-2026-09-14", ticker="0005.HK", index="HANGSENG"),
    ]
    indices = _indices(companies=[
        {"ticker": "7203.T", "index": "NIKKEI225", "score": 40.0, "current_price": 2800.0},
        {"ticker": "0005.HK", "index": "HANGSENG", "score": 35.0, "current_price": 65.0},
    ])
    found, rejets = signals.collect_new_signals(indices, positions, today="2026-09-14")

    assert found == []
    assert rejets == [
        {"ticker": "7203.T", "raison": "index_hors_perimetre"},
        {"ticker": "0005.HK", "raison": "index_hors_perimetre"},
    ]


def test_collect_new_signals_rejects_ticker_absent_from_indices():
    positions = [_paper_position(ticker="DELISTED.PA", id="DELISTED.PA-2026-09-14")]
    indices = _indices(companies=[])
    found, rejets = signals.collect_new_signals(indices, positions, today="2026-09-14")

    assert found == []
    assert rejets == [{"ticker": "DELISTED.PA", "raison": "score_indisponible"}]


def test_collect_new_signals_rejects_missing_or_nan_score():
    positions = [
        _paper_position(id="A.PA-2026-09-14", ticker="A.PA"),
        _paper_position(id="B.PA-2026-09-14", ticker="B.PA"),
    ]
    indices = _indices(companies=[
        {"ticker": "A.PA", "index": "CAC40", "score": None, "current_price": 10.0},
        {"ticker": "B.PA", "index": "CAC40", "score": float("nan"), "current_price": 10.0},
    ])
    found, rejets = signals.collect_new_signals(indices, positions, today="2026-09-14")

    assert found == []
    assert rejets == [
        {"ticker": "A.PA", "raison": "score_indisponible"},
        {"ticker": "B.PA", "raison": "score_indisponible"},
    ]


def test_collect_new_signals_rejects_missing_or_nan_current_price():
    positions = [
        _paper_position(id="A.PA-2026-09-14", ticker="A.PA"),
        _paper_position(id="B.PA-2026-09-14", ticker="B.PA"),
    ]
    indices = _indices(companies=[
        {"ticker": "A.PA", "index": "CAC40", "score": 12.0, "current_price": None},
        {"ticker": "B.PA", "index": "CAC40", "score": 12.0, "current_price": float("nan")},
    ])
    found, rejets = signals.collect_new_signals(indices, positions, today="2026-09-14")

    assert found == []
    assert rejets == [
        {"ticker": "A.PA", "raison": "prix_indisponible"},
        {"ticker": "B.PA", "raison": "prix_indisponible"},
    ]


def test_collect_new_signals_rejects_missing_target_exit_price():
    positions = [_paper_position(target_exit_price=None)]
    indices = _indices(companies=[
        {"ticker": "GLE.PA", "index": "CAC40", "score": 12.4, "current_price": 74.1},
    ])
    found, rejets = signals.collect_new_signals(indices, positions, today="2026-09-14")

    assert found == []
    assert rejets == [{"ticker": "GLE.PA", "raison": "prix_indisponible"}]


def test_indices_are_fresh_compares_updated_to_today():
    assert signals.indices_are_fresh({"updated": "2026-09-14"}, "2026-09-14") is True
    assert signals.indices_are_fresh({"updated": "2026-09-13"}, "2026-09-14") is False
    assert signals.indices_are_fresh({}, "2026-09-14") is False


def test_load_indices_degrades_to_empty_dict(tmp_path):
    assert signals.load_indices(str(tmp_path / "absent.json")) == {}
    corrupted = tmp_path / "indices.json"
    corrupted.write_text("{not json", encoding="utf-8")
    assert signals.load_indices(str(corrupted)) == {}


def test_load_indices_reads_a_valid_file(tmp_path):
    path = tmp_path / "indices.json"
    path.write_text(json.dumps(_indices()), encoding="utf-8")
    assert signals.load_indices(str(path))["updated"] == "2026-09-14"


def test_load_signal_tracking_degrades_to_empty_list(tmp_path):
    assert signals.load_signal_tracking(str(tmp_path / "absent.json")) == []
    corrupted = tmp_path / "signal_tracking.json"
    corrupted.write_text("[[[", encoding="utf-8")
    assert signals.load_signal_tracking(str(corrupted)) == []


def test_load_signal_tracking_reads_positions_key(tmp_path):
    path = tmp_path / "signal_tracking.json"
    path.write_text(json.dumps({"positions": [_paper_position()]}), encoding="utf-8")
    result = signals.load_signal_tracking(str(path))
    assert [p["ticker"] for p in result] == ["GLE.PA"]


def test_collect_new_signals_rejects_a_company_in_weinstein_decline_phase():
    """Audit 2026-10-02 : garde-fou redondant -- meme si indices_score
    n'avait pas deja bloque l'alerte "entree" en amont (bug hypothetique
    de ce cote-la), le bot ne doit jamais ouvrir une position sur une
    societe en phase Weinstein "Declin"."""
    positions = [_paper_position(ticker="A.PA", id="A.PA-2026-10-02", entry_date="2026-10-02")]
    indices = _indices(updated="2026-10-02", companies=[
        {"ticker": "A.PA", "index": "CAC40", "score": 10.0, "current_price": 100.0,
         "sector": "Industrie", "stage_label": "Déclin"},
    ])
    signaux, rejets = signals.collect_new_signals(indices, positions, today="2026-10-02")

    assert signaux == []
    assert rejets == [{"ticker": "A.PA", "raison": "phase_weinstein_declin"}]


def test_collect_new_signals_accepts_a_company_without_decline_phase():
    """Non-regression : une societe sans phase Declin (ou sans
    stage_label du tout) continue d'etre acceptee comme avant."""
    positions = [_paper_position(ticker="A.PA", id="A.PA-2026-10-02", entry_date="2026-10-02")]
    indices = _indices(updated="2026-10-02", companies=[
        {"ticker": "A.PA", "index": "CAC40", "score": 10.0, "current_price": 100.0,
         "sector": "Industrie", "stage_label": "Achat"},
    ])
    signaux, rejets = signals.collect_new_signals(indices, positions, today="2026-10-02")

    assert len(signaux) == 1
    assert signaux[0]["ticker"] == "A.PA"
    assert rejets == []


def test_is_missing_covers_none_and_nan():
    assert signals._is_missing(None) is True
    assert signals._is_missing(float("nan")) is True
    assert signals._is_missing(0.0) is False
    assert signals._is_missing(12.4) is False


# --- collect_weinstein_rs_signals / load_weinstein_rs_signal ---------

def _weinstein_rs_signal(updated="2026-12-03", signals=None):
    return {
        "updated": updated,
        "signals": signals if signals is not None else [],
    }


def test_collect_weinstein_rs_signals_keeps_only_todays_triggered_date():
    weinstein_rs_signal = _weinstein_rs_signal(signals=[
        {"ticker": "GLE.PA", "index": "CAC40", "entry_price": 74.1,
         "triggered_date": "2026-12-03", "rs_percentile": 0.85},
        {"ticker": "BN.PA", "index": "CAC40", "entry_price": 60.0,
         "triggered_date": "2026-12-02", "rs_percentile": 0.90},
    ])
    indices = _indices(companies=[
        {"ticker": "GLE.PA", "index": "CAC40", "current_price": 74.1,
         "name": "Societe Generale", "sector": "Financial Services",
         "stage_label": "Achat"},
        {"ticker": "BN.PA", "index": "CAC40", "current_price": 60.0,
         "name": "Danone", "sector": "Consumer Defensive",
         "stage_label": "Achat"},
    ])
    found, rejets = signals.collect_weinstein_rs_signals(indices, weinstein_rs_signal, today="2026-12-03")
    assert [s["ticker"] for s in found] == ["GLE.PA"]
    assert rejets == []


def test_collect_weinstein_rs_signals_attaches_name_sector_currency_and_score():
    weinstein_rs_signal = _weinstein_rs_signal(signals=[
        {"ticker": "GLE.PA", "index": "CAC40", "entry_price": 74.1,
         "triggered_date": "2026-12-03", "rs_percentile": 0.85},
    ])
    indices = _indices(companies=[
        {"ticker": "GLE.PA", "index": "CAC40", "current_price": 74.5,
         "name": "Societe Generale", "sector": "Financial Services",
         "stage_label": "Achat"},
    ])
    found, rejets = signals.collect_weinstein_rs_signals(indices, weinstein_rs_signal, today="2026-12-03")
    assert found == [{
        "id": "GLE.PA-2026-12-03",
        "ticker": "GLE.PA",
        "name": "Societe Generale",
        "index": "CAC40",
        "currency": "EUR",
        "sector": "Financial Services",
        "entry_date": "2026-12-03",
        "paper_entry_price": 74.1,
        "target_exit_price": None,
        "score": 85.0,
        "current_price": 74.5,
    }]
    assert rejets == []


def test_collect_weinstein_rs_signals_rejects_index_outside_indices_in_scope():
    weinstein_rs_signal = _weinstein_rs_signal(signals=[
        {"ticker": "7203.T", "index": "NIKKEI225", "entry_price": 2000.0,
         "triggered_date": "2026-12-03", "rs_percentile": 0.9},
    ])
    indices = _indices(companies=[
        {"ticker": "7203.T", "index": "NIKKEI225", "current_price": 2000.0},
    ])
    found, rejets = signals.collect_weinstein_rs_signals(indices, weinstein_rs_signal, today="2026-12-03")
    assert found == []
    assert rejets == [{"ticker": "7203.T", "raison": "index_hors_perimetre"}]


def test_collect_weinstein_rs_signals_rejects_missing_or_nan_current_price():
    weinstein_rs_signal = _weinstein_rs_signal(signals=[
        {"ticker": "GLE.PA", "index": "CAC40", "entry_price": 74.1,
         "triggered_date": "2026-12-03", "rs_percentile": 0.85},
    ])
    indices = _indices(companies=[
        {"ticker": "GLE.PA", "index": "CAC40", "current_price": None},
    ])
    found, rejets = signals.collect_weinstein_rs_signals(indices, weinstein_rs_signal, today="2026-12-03")
    assert found == []
    assert rejets == [{"ticker": "GLE.PA", "raison": "prix_indisponible"}]


def test_collect_weinstein_rs_signals_rejects_ticker_absent_from_indices():
    weinstein_rs_signal = _weinstein_rs_signal(signals=[
        {"ticker": "GLE.PA", "index": "CAC40", "entry_price": 74.1,
         "triggered_date": "2026-12-03", "rs_percentile": 0.85},
    ])
    indices = _indices(companies=[])
    found, rejets = signals.collect_weinstein_rs_signals(indices, weinstein_rs_signal, today="2026-12-03")
    assert found == []
    assert rejets == [{"ticker": "GLE.PA", "raison": "prix_indisponible"}]


def test_load_weinstein_rs_signal_returns_empty_dict_when_file_missing_or_corrupt(tmp_path):
    missing_path = tmp_path / "does_not_exist.json"
    assert signals.load_weinstein_rs_signal(str(missing_path)) == {}

    corrupt_path = tmp_path / "corrupt.json"
    corrupt_path.write_text("not json", encoding="utf-8")
    assert signals.load_weinstein_rs_signal(str(corrupt_path)) == {}


def test_collect_weinstein_rs_signals_rejects_a_ticker_whose_live_phase_is_not_achat():
    """Revue finale de branche, constat I3 : price_history.json (source du
    fichier de signal) et docs/indices.json (stage_label en direct) peuvent
    diverger -- un ticker dont la phase live n'est plus "Achat" au moment de
    la collecte est rejete, meme si le signal affirme la bascule, pour ne
    jamais acheter une position que le tout prochain run revendrait."""
    weinstein_rs_signal = _weinstein_rs_signal(signals=[
        {"ticker": "GLE.PA", "index": "CAC40", "entry_price": 74.1,
         "triggered_date": "2026-12-03", "rs_percentile": 0.85},
    ])
    indices = _indices(companies=[
        {"ticker": "GLE.PA", "index": "CAC40", "current_price": 74.1,
         "name": "Societe Generale", "sector": "Financial Services",
         "stage_label": "Déclin"},
    ])
    found, rejets = signals.collect_weinstein_rs_signals(indices, weinstein_rs_signal, today="2026-12-03")
    assert found == []
    assert rejets == [{"ticker": "GLE.PA", "raison": "phase_incoherente"}]


def test_collect_weinstein_rs_signals_returns_nothing_and_warns_when_file_missing(capsys):
    """Revue finale de branche, constat C1 : un fichier de signal absent
    (load_weinstein_rs_signal renvoie {}, ex. premier deploiement ou job
    indices.yml qui n'a pas encore commite ce fichier) doit etre visible
    dans les logs du batch, pas se confondre silencieusement avec une
    vraie journee sans signal."""
    found, rejets = signals.collect_weinstein_rs_signals({}, {}, today="2026-12-03")
    assert found == []
    assert rejets == [{"ticker": None, "raison": "signal_weinstein_rs_absent"}]
    assert "Weinstein+RS" in capsys.readouterr().out


def test_collect_weinstein_rs_signals_returns_nothing_and_warns_when_file_stale(capsys):
    """Meme garde que ci-dessus, pour un fichier present mais dont
    `updated` ne correspond pas a `today` (ex. job indices.yml en echec
    apres avoir lu price_history.json mais avant d'avoir recrit ce
    fichier aujourd'hui)."""
    weinstein_rs_signal = _weinstein_rs_signal(updated="2026-12-02", signals=[
        {"ticker": "GLE.PA", "index": "CAC40", "entry_price": 74.1,
         "triggered_date": "2026-12-02", "rs_percentile": 0.85},
    ])
    indices = _indices(companies=[
        {"ticker": "GLE.PA", "index": "CAC40", "current_price": 74.1,
         "stage_label": "Achat"},
    ])
    found, rejets = signals.collect_weinstein_rs_signals(indices, weinstein_rs_signal, today="2026-12-03")
    assert found == []
    assert rejets == [{"ticker": None, "raison": "signal_weinstein_rs_perime"}]
    assert "Weinstein+RS" in capsys.readouterr().out
