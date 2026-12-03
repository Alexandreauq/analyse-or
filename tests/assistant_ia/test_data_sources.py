# tests/assistant_ia/test_data_sources.py
from datetime import datetime, timezone

import pytest

import assistant_ia.data_sources as data_sources


@pytest.fixture(autouse=True)
def _reinitialise_throttle_gdelt():
    """_dernier_appel_gdelt (module-level, voir fetch_gdelt_articles) doit
    jamais fuiter d'un test a l'autre -- sans ca, l'ordre d'execution des
    tests de ce fichier changerait si le throttle proactif declenche un
    sleep_fn inattendu."""
    data_sources._dernier_appel_gdelt = 0.0
    yield
    data_sources._dernier_appel_gdelt = 0.0


class _FakeResponse:
    def __init__(self, status_code=200, json_data=None):
        self.status_code = status_code
        self._json_data = json_data or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._json_data


def test_fetch_indices_data_calls_the_public_url():
    appels = []

    def fake_get(url, timeout=None):
        appels.append(url)
        return _FakeResponse(json_data={"companies": []})

    data_sources.fetch_indices_data(http_get=fake_get, cache={})

    assert appels == ["https://alexandreauq.github.io/analyse-or/indices.json"]


def test_fetch_indices_data_reuses_a_fresh_cache_entry():
    appels = []

    def fake_get(url, timeout=None):
        appels.append(url)
        return _FakeResponse(json_data={"companies": ["premier_appel"]})

    cache = {}
    horloge = {"t": 1000.0}
    premier = data_sources.fetch_indices_data(http_get=fake_get, now_fn=lambda: horloge["t"], cache=cache)
    horloge["t"] += 60.0  # bien avant les 600s de TTL
    second = data_sources.fetch_indices_data(http_get=fake_get, now_fn=lambda: horloge["t"], cache=cache)

    assert len(appels) == 1  # un seul appel reseau, le second est servi par le cache
    assert premier == second == {"companies": ["premier_appel"]}


def test_fetch_indices_data_refetches_after_the_cache_ttl_expires():
    appels = []

    def fake_get(url, timeout=None):
        appels.append(url)
        return _FakeResponse(json_data={"companies": [f"appel_{len(appels)}"]})

    cache = {}
    horloge = {"t": 1000.0}
    data_sources.fetch_indices_data(http_get=fake_get, now_fn=lambda: horloge["t"], cache=cache)
    horloge["t"] += 700.0  # au-dela des 600s de TTL
    data_sources.fetch_indices_data(http_get=fake_get, now_fn=lambda: horloge["t"], cache=cache)

    assert len(appels) == 2


def test_fetch_bot_dashboard_or_uses_the_gold_bot_url_and_token(monkeypatch):
    monkeypatch.setenv("BOT_API_TOKEN", "secret-or")
    appels = []

    def fake_get(url, headers=None, timeout=None):
        appels.append((url, headers))
        return _FakeResponse(json_data={"balance": 981.45})

    resultat = data_sources.fetch_bot_dashboard("or", http_get=fake_get)

    assert appels == [("https://goldbot.fr:8443/dashboard", {"X-Bot-Token": "secret-or"})]
    assert resultat == {"balance": 981.45}


def test_fetch_bot_dashboard_actions_uses_the_ibkr_bot_url_and_token(monkeypatch):
    monkeypatch.setenv("IBKR_BOT_API_TOKEN", "secret-actions")
    appels = []

    def fake_get(url, headers=None, timeout=None):
        appels.append((url, headers))
        return _FakeResponse(json_data={"balance": 20.0})

    data_sources.fetch_bot_dashboard("actions", http_get=fake_get)

    assert appels == [("https://goldbot.fr:8444/dashboard", {"X-Bot-Token": "secret-actions"})]


def test_fetch_bot_dashboard_degrades_on_network_failure(monkeypatch):
    monkeypatch.setenv("BOT_API_TOKEN", "secret-or")

    def fake_get(url, headers=None, timeout=None):
        raise RuntimeError("timeout reseau")

    resultat = data_sources.fetch_bot_dashboard("or", http_get=fake_get)

    assert "erreur" in resultat


def test_fetch_bot_dashboard_rejects_an_unknown_bot_name():
    with pytest.raises(ValueError):
        data_sources.fetch_bot_dashboard("inconnu", http_get=lambda *a, **k: None)


def test_fetch_finnhub_sends_the_token_in_a_header_never_in_the_url(monkeypatch):
    monkeypatch.setenv("FINNHUB_API_TOKEN", "secret-finnhub")
    appels = []

    def fake_get(url, params=None, headers=None, timeout=None):
        appels.append((url, params, headers))
        return _FakeResponse(json_data=[])

    data_sources.fetch_finnhub_company_news(
        "AAPL", "2026-10-01", "2026-10-03", http_get=fake_get, cache={})

    url, params, headers = appels[0]
    assert headers == {"X-Finnhub-Token": "secret-finnhub"}
    assert "secret-finnhub" not in url
    assert params == {"symbol": "AAPL", "from": "2026-10-01", "to": "2026-10-03"}


def test_fetch_finnhub_refuses_without_a_token(monkeypatch):
    monkeypatch.delenv("FINNHUB_API_TOKEN", raising=False)

    resultat = data_sources.fetch_finnhub_company_news(
        "AAPL", "2026-10-01", "2026-10-03", http_get=lambda *a, **k: None, cache={})

    assert "FINNHUB_API_TOKEN" in resultat["erreur"]


def test_fetch_gdelt_sends_the_window_and_needs_no_key(monkeypatch):
    monkeypatch.delenv("FINNHUB_API_TOKEN", raising=False)
    appels = []

    def fake_get(url, params=None, headers=None, timeout=None):
        appels.append(params)
        return _FakeResponse(json_data={"articles": []})

    debut = datetime(2026, 10, 1, 12, 0, 0, tzinfo=timezone.utc)
    data_sources.fetch_gdelt_articles("\"Safran\"", debut, 7200, "k", http_get=fake_get, cache={})

    assert appels[0]["query"] == '"Safran"'
    assert appels[0]["startdatetime"] == "20261001120000"
    assert appels[0]["format"] == "json"


def test_fetch_gdelt_reuses_a_fresh_cache_entry():
    appels = []

    def fake_get(url, params=None, headers=None, timeout=None):
        appels.append(1)
        return _FakeResponse(json_data={"articles": []})

    cache = {}
    debut = datetime(2026, 10, 1, tzinfo=timezone.utc)
    data_sources.fetch_gdelt_articles("q", debut, 3600, "marche", http_get=fake_get,
                                      now_fn=lambda: 1000.0, cache=cache)
    data_sources.fetch_gdelt_articles("q", debut, 3600, "marche", http_get=fake_get,
                                      now_fn=lambda: 1100.0, cache=cache)

    assert len(appels) == 1


def test_fetch_gdelt_treats_the_rate_limit_text_as_an_error_and_never_caches_it():
    class _TexteBrut(_FakeResponse):
        def json(self):
            raise ValueError("Please limit requests to one every 5 seconds")

    cache = {}
    dodo = []
    resultat = data_sources.fetch_gdelt_articles(
        "q", datetime(2026, 10, 1, tzinfo=timezone.utc), 3600, "marche",
        http_get=lambda *a, **k: _TexteBrut(), cache=cache, sleep_fn=dodo.append)

    assert resultat["erreur"].startswith("actualites indisponibles (")
    assert cache == {}
    # 2 tentatives (defaut) -> 1 reprise entre les deux, donc 1 appel a sleep_fn.
    assert dodo == [5]


def test_fetch_gdelt_retries_once_after_a_transient_refusal_then_succeeds():
    """FIX (revue 2026-10-25) : actualites_marche echouait en production
    des qu'une autre requete GDELT (gold_bot/ibkr_bot/l'Analyste/l'indices
    rebuild, tous sur la meme IP VPS) tombait dans la fenetre de 5
    secondes documentee par GDELT -- aucune reprise n'existait avant ce
    correctif, la 1ere collision suffisait a faire remonter l'erreur
    jusqu'a l'utilisateur."""
    class _TexteBrut(_FakeResponse):
        def json(self):
            raise ValueError("Please limit requests to one every 5 seconds")

    appels = []
    dodo = []

    def http_get_factice(*a, **k):
        appels.append(1)
        if len(appels) == 1:
            return _TexteBrut()
        return _FakeResponse(json_data={"articles": ["ok"]})

    resultat = data_sources.fetch_gdelt_articles(
        "q", datetime(2026, 10, 1, tzinfo=timezone.utc), 3600, "marche",
        http_get=http_get_factice, cache={}, sleep_fn=dodo.append)

    assert len(appels) == 2
    assert dodo == [5]
    assert resultat == {"articles": ["ok"]}


def test_fetch_gdelt_throttles_proactively_between_two_calls():
    """FIX (2026-12-03) : le retry reactif (revue 2026-10-25, test
    ci-dessus) ne suffit pas quand une meme conversation enchaine 2-3
    appels GDELT a quelques centaines de ms d'intervalle (une entreprise
    comparee a une autre + le contexte marche) -- chaque appel doit
    attendre son propre tour avant meme de partir sur le reseau."""
    appels = []

    def fake_get(url, params=None, headers=None, timeout=None):
        appels.append(1)
        return _FakeResponse(json_data={"articles": []})

    dodo = []
    debut = datetime(2026, 10, 1, tzinfo=timezone.utc)
    data_sources.fetch_gdelt_articles(
        "q1", debut, 3600, "cle1", http_get=fake_get, now_fn=lambda: 1000.0, cache={}, sleep_fn=dodo.append)
    data_sources.fetch_gdelt_articles(
        "q2", debut, 3600, "cle2", http_get=fake_get, now_fn=lambda: 1001.0, cache={}, sleep_fn=dodo.append)

    assert len(appels) == 2
    assert dodo == [4.0]  # 5s d'ecart minimum - 1s deja ecoulee depuis le 1er appel


def test_fetch_gdelt_does_not_throttle_when_enough_time_already_elapsed():
    def fake_get(url, params=None, headers=None, timeout=None):
        return _FakeResponse(json_data={"articles": []})

    dodo = []
    debut = datetime(2026, 10, 1, tzinfo=timezone.utc)
    data_sources.fetch_gdelt_articles(
        "q1", debut, 3600, "cle1", http_get=fake_get, now_fn=lambda: 1000.0, cache={}, sleep_fn=dodo.append)
    data_sources.fetch_gdelt_articles(
        "q2", debut, 3600, "cle2", http_get=fake_get, now_fn=lambda: 1010.0, cache={}, sleep_fn=dodo.append)

    assert dodo == []


def test_fetch_gdelt_cache_hit_never_triggers_the_throttle():
    appels = []

    def fake_get(url, params=None, headers=None, timeout=None):
        appels.append(1)
        return _FakeResponse(json_data={"articles": ["x"]})

    dodo = []
    cache = {}
    debut = datetime(2026, 10, 1, tzinfo=timezone.utc)
    data_sources.fetch_gdelt_articles(
        "q", debut, 3600, "k", http_get=fake_get, now_fn=lambda: 1000.0, cache=cache, sleep_fn=dodo.append)
    data_sources.fetch_gdelt_articles(
        "q", debut, 3600, "k", http_get=fake_get, now_fn=lambda: 1000.5, cache=cache, sleep_fn=dodo.append)

    assert len(appels) == 1  # 2e appel reutilise le cache, aucun vrai appel reseau
    assert dodo == []


def test_fetch_news_error_never_leaks_the_finnhub_token(monkeypatch):
    monkeypatch.setenv("FINNHUB_API_TOKEN", "secret-finnhub")

    def fake_get(url, params=None, headers=None, timeout=None):
        raise RuntimeError("HTTP 429 pour https://finnhub.io/api/v1/company-news?token=secret-finnhub")

    resultat = data_sources.fetch_finnhub_company_news(
        "AAPL", "2026-10-01", "2026-10-03", http_get=fake_get, cache={}, sleep_fn=lambda s: None)

    assert "secret-finnhub" not in resultat["erreur"]
    assert resultat["erreur"] == "actualites indisponibles (RuntimeError)"


def test_fetch_gdelt_articles_sends_enddatetime_when_fin_is_provided():
    appels = []
    def http_get_factice(url, params=None, headers=None, timeout=None):
        appels.append(params)
        class Reponse:
            def raise_for_status(self): pass
            def json(self): return {"articles": []}
        return Reponse()

    debut = datetime(2026, 1, 1)
    fin = datetime(2026, 1, 15)
    data_sources.fetch_gdelt_articles(
        "test", debut, 60, "cle-test", fin=fin,
        http_get=http_get_factice, now_fn=lambda: 0.0, cache={}, sleep_fn=lambda s: None)

    assert appels[0]["enddatetime"] == "20260115000000"


def test_fetch_gdelt_articles_omits_enddatetime_when_fin_is_absent():
    appels = []
    def http_get_factice(url, params=None, headers=None, timeout=None):
        appels.append(params)
        class Reponse:
            def raise_for_status(self): pass
            def json(self): return {"articles": []}
        return Reponse()

    data_sources.fetch_gdelt_articles(
        "test", datetime(2026, 1, 1), 60, "cle-test-2",
        http_get=http_get_factice, now_fn=lambda: 0.0, cache={}, sleep_fn=lambda s: None)

    assert "enddatetime" not in appels[0]
