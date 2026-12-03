# Bot IBKR actions — signal d'entrée Weinstein + force relative

**Statut** : brainstormé et validé avec l'utilisateur le 2026-12-03, prêt pour relecture puis `writing-plans`.

## Contexte et origine

Le bot IBKR actions trade aujourd'hui sur le signal "entrée" du moteur de
scoring fondamental (`indices_score.py`) — un signal basé sur le score
composite 7 facteurs + un prix de valorisation, avec le stage Weinstein en
simple filtre d'exclusion (jamais une exigence). Une session de recherche
exploratoire (`docs/superpowers/research/weinstein_rs_backtest/`, 5 études
distinctes, non branchées sur le bot) a validé une stratégie **entièrement
différente** : transition vers la phase Achat de Weinstein + filtre de force
relative. Résumé de cette recherche :

- Stratégie backtestée (reconstruite le 2026-10-11, script original perdu,
  recherche exhaustive avant reconstruction) : univers ~1300 tickers larges
  capitalisations mondiales, phase Achat = prix > MM30 semaines ET pente MM30
  sur 4 semaines > ±0.5% de bruit, force relative = rendement 13 semaines,
  percentile cross-sectionnel ≥ 0.70 (top 30%), stop -10%, sortie à la fin de
  la phase Achat, coût 0.30% aller-retour.
- **Écart non résolu** entre les chiffres de cette reconstruction (+112.5%
  validation 2024→2026, vs +71.7% buy&hold équipondéré même univers) et des
  chiffres mémorisés d'une session antérieure (+99.3%/+144.8%) — traité comme
  signal d'alerte sur les chiffres absolus, mais la conclusion qualitative
  (bat le buy&hold) n'est pas remise en cause par cet écart.
- **Filtre de confirmation par volume testé et rejeté** (aucune des 6
  combinaisons N×seuil n'approche la version sans filtre) — à ne pas réintégrer.
- **Robustesse renforcée** : 5/7 fenêtres fixes non chevauchantes et 47/61
  fenêtres glissantes battent le buy&hold ; la seule période perdante est la
  reprise en V post-Covid (2020-21, mécaniquement expliquée) — depuis
  mi-2021, 52/52 fenêtres glissantes battent le buy&hold sans exception.
  Seuil de force relative testé de 0.60 à 0.80 : aucune sensibilité
  significative (pas de signature de sur-ajustement).
- **Biais de survivance vérifié pour de vrai** (pas supposé) sur
  CAC40+DOW : 9/10 sorties d'indice sont en fait toujours suivies sous un
  indice plus large (SBF120/SP500/NASDAQ) — biais réel mais plus petit que
  redouté. FTSE100 et 6 autres indices du périmètre restent un angle mort
  non vérifié.
- **Aucun test prospectif n'existe** pour cette stratégie (tout est
  rétrospectif sur le même historique) — limite explicitement non comblée
  par ce chantier, qui porte la stratégie en production directement, à la
  demande explicite de l'utilisateur (voir Décisions ci-dessous).

**Audit du code actuel (vérifié directement, pas supposé)** :

- `indices_score.py:7624-7753` (`compute_company_alerts`) — le signal
  "entrée" (kind=`"entree"`) déclenche si LES 4 conditions suivantes sont
  vraies ensemble : `near_entry` (cours ≤ `entry_price`, à moins de 5% au-dessus),
  `score_favorable` (score composite brut au-dessus d'une bande d'hystérésis
  de 5 points, avec mémoire du dernier régime confirmé), `percentile_favorable`
  (score percentile recalibré ≥ 0.0, si profil recalibré), et
  `stage_label != "Déclin"` (exclusion seulement). Nature **fondamentale**,
  pas technique — la stratégie Weinstein+RS n'en est pas une variante, c'est
  un signal d'une nature différente.
- `indices_score.py:8115-8151` (`estimate_entry_exit_prices`) — `entry_price`/
  `exit_price` sont une moyenne de repères valorisation (`fair_value` ajusté
  au bêta) et technique (MM200 décalée par le momentum, exclue en phase
  Déclin). Aucun lien avec "sortie à la fin de la phase Achat" — ces prix de
  repère n'ont pas de sens pour le nouveau signal.
- `indices_score.py:8046-8049` — `WEINSTEIN_MA_WEEKS=30`,
  `WEINSTEIN_SLOPE_LOOKBACK_WEEKS=4`, `WEINSTEIN_SLOPE_NOISE_FLOOR_PCT=0.5` —
  **déjà en production, constantes identiques au backtest**. La
  classification de phase elle-même (`classify_weinstein_stage`, ligne
  `6235`, appelée sur `history.resample("W").last()`) n'est pas à réécrire,
  seulement réutilisée.
- **Aucun calcul de force relative / percentile cross-sectionnel n'existe
  nulle part dans `indices_score.py`** (recherche exhaustive) — composant
  entièrement nouveau.
- `docs/price_history.json` — alimenté à chaque run quotidien
  (`update_price_history`, ligne `7028`), couvre aujourd'hui **3619 tickers
  / 18 marchés** (vs ~1300 au moment du backtest, avant l'ajout du 14/11 de
  TSX60/ASX200/RUSSELL2000).
- `ibkr_bot/signals.py::INDICES_IN_SCOPE` — 8 marchés (CAC40, DAX, NASDAQ,
  DOW, FTSE, SMI, IBEX35, FTSEMIB), 391 tickers. Sous-ensemble à la fois de
  l'univers de production actuel et de celui du backtest.
- `ibkr_bot/portfolio.py:321-330` (`exit_reason`) — sortie sur le premier
  motif déclenché : `stop_loss` (-20%), `objectif_atteint`
  (`target_exit_price`), `delai_max` (6 mois). `ibkr_bot/sizing.py:152-198`
  (`compute_quantity_by_risk`) — risque = 5% du solde / 20% de distance de
  stop, indépendant du signal source.
- Seul `ibkr_bot/signals.py` lit le kind `"entree"` en Python (hors tests).
  Le frontend et l'assistant IA (filtre `alertKind`) ne font qu'afficher/
  filtrer la liste déjà produite — changer uniquement ce qu'`ibkr_bot`
  consomme ne casse aucun affichage existant.

## Décisions validées avec l'utilisateur

1. **Portée : signal séparé, ibkr_bot uniquement.** Le signal "entrée"
   fondamental actuel (`compute_company_alerts`, kind=`"entree"`) **n'est
   PAS modifié** — il continue d'alimenter `docs/signal_tracking.json`, la
   page publique "Suivi des signaux" et les badges d'alerte vus par tout
   visiteur/membre, exactement comme aujourd'hui. Le nouveau signal
   Weinstein+RS est calculé et stocké séparément ; seul `ibkr_bot` le
   consulte. Raison : l'utilisateur a demandé d'utiliser cette stratégie
   *pour le bot*, pas de redéfinir silencieusement un contenu public avec
   une stratégie jamais prouvée en conditions réelles.
2. **Univers de la force relative : restreint aux 8 marchés
   `INDICES_IN_SCOPE`** (391 tickers), pas l'univers complet actuel (3619
   tickers/18 marchés) ni une reconstruction de l'univers ~1300 tickers du
   backtest. Raison : rester le plus proche possible de ce qui a été
   validé, plutôt que d'introduire une nouvelle variable (univers 3x plus
   large, jamais testée) en même temps que le passage en production.
3. **Sortie : stop -20% et délai 6 mois conservés** (plus prudents que les
   -10%/pas de délai explicite du backtest), **`objectif_atteint` remplacé
   par une sortie de phase** (`stage_label` du ticker n'est plus `"Achat"`)
   — mécaniquement identique à "sortie à la fin de la phase Achat" du
   backtest, en réutilisant le `stage_label` déjà calculé chaque jour par
   `indices_score.py` pour CE ticker (pas de nouveau calcul de stage
   nécessaire à la sortie).
4. **Remplacement complet, pas additif.** `ibkr_bot` arrête de consulter le
   signal fondamental et ne trade plus que sur Weinstein+RS — décision
   explicite de l'utilisateur ("remplacer direct le signal de production"),
   malgré l'absence de test prospectif pour cette stratégie (limite
   assumée, pas cachée).
5. **Paramètres conservés tels quels, non retouchés** : force relative sur
   13 semaines, seuil percentile ≥ 0.70 (top 30%, la borne la plus
   inclusive testée dans le backtest, jamais optimisée) — aucun
   recalibrage, pour préserver la validité de ce qui a été backtesté.
   Aucun filtre de confirmation par volume (testé et rejeté par la
   recherche).

## Portée exacte

### 1. `indices_score.py` — nouveau calcul, fichier séparé

Nouvelle fonction `compute_weinstein_rs_signal(companies, price_history,
target_markets=IBKR_WEINSTEIN_RS_MARKETS)` (constante locale = les 8
marchés d'`INDICES_IN_SCOPE`, dupliquée ici plutôt qu'importée d'`ibkr_bot`
pour ne pas créer de dépendance inverse site→bot — **décision à relire en
implémentation si une meilleure option apparaît**), appelée dans `main()`
juste après `update_price_history` et le calcul des stages Weinstein
existants (même section, pour réutiliser les objets déjà en mémoire — pas
une deuxième lecture de `price_history.json`).

Pour chaque ticker dans `target_markets` :

- **Transition de phase** : `stage_label` de la semaine courante == `"Achat"`
  ET `stage_label` de la semaine précédente != `"Achat"` (nécessite
  l'historique de stage sur au moins 2 semaines — PAS seulement le stage du
  jour déjà stocké sur `company`). Implémenté avec des tableaux **numpy
  bool purs** (`arr & ~arr_shift`), jamais un `.shift(1)` pandas suivi d'un
  `~` sur une colonne object/NaN — c'est exactement le bug trouvé et corrigé
  dans le backtest (`backtest_engine.py::compute_entry_signal`,
  voir `README.md` du dossier de recherche) : reproduire la même erreur en
  production donnerait un signal qui se déclenche sur 100% des semaines
  Achat au lieu de la seule semaine de bascule.
- **Force relative** : rendement sur les 13 dernières semaines de clôture
  hebdomadaire, percentile cross-sectionnel calculé **uniquement parmi les
  tickers de `target_markets`** (pas l'univers complet) ≥ 0.70.
- Signal = transition ET force relative, toutes deux vraies.

Écrit dans un nouveau fichier `docs/ibkr_weinstein_rs_signal.json` (jamais
dans `signal_tracking.json` ni dans l'`alerts[]` de `docs/indices.json`) :
`{"updated": "<ISO>", "signals": [{"ticker", "index", "entry_price"
(= cours de clôture du jour), "triggered_date"}]}` — un ticker apparaît une
seule fois par nouvelle transition (même dédoublonnage par date que
l'existant `newly_triggered_entree`).

### 2. `ibkr_bot/signals.py` — nouvelle source

Remplace la lecture actuelle de `docs/signal_tracking.json` par une lecture
de `docs/ibkr_weinstein_rs_signal.json`, ne retient que les entrées dont
`triggered_date == aujourd'hui`. `INDICES_IN_SCOPE` reste la même constante
(sert maintenant de garde redondante en plus du filtrage déjà fait côté
génération — défense en profondeur, même esprit que le reste du projet).

### 3. `ibkr_bot/portfolio.py` — sortie par fin de phase

`exit_reason()` : le motif `objectif_atteint` (actuellement
`cours >= target_exit_price`) est remplacé par un nouveau motif
`fin_de_phase_achat` : `company.stage_label != "Achat"` (lu depuis
`docs/indices.json`, déjà rafraîchi chaque jour — aucun nouveau calcul de
stage nécessaire ici). `stop_loss` (-20%) et `delai_max` (6 mois) ne
changent pas.

### 4. Déploiement — prudence sur le passage en argent réel

Même convention que le reste du projet (simulation par défaut, bascule en
réel = geste manuel explicite, voir `project_portfolio_ibkr` /
`project_gold_bot_ai_discretion`) : premier déploiement avec `dry_run=True`
conservé le temps que l'utilisateur observe au moins un cycle complet
(détection + ordre simulé) avant de repasser en réel manuellement — **à
confirmer avec l'utilisateur au moment du déploiement**, pas une décision
unilatérale de ce chantier.

## Non-objectifs

- **Aucun test prospectif/paper-trading dédié à ce signal** — explicitement
  hors scope de ce chantier (remplacement direct demandé), limite assumée
  et déjà discutée avec l'utilisateur.
- **Aucune extension du périmètre de marchés** au-delà des 8 déjà couverts
  par `INDICES_IN_SCOPE` (pas d'ajout de TSX60/ASX200/RUSSELL2000/etc. à ce
  qu'`ibkr_bot` peut trader — c'est un chantier séparé, indépendant de
  celui-ci).
- **Aucune vérification supplémentaire du biais de survivance** (FTSE100 et
  les 6 autres indices non vérifiés restent un angle mort connu, pas
  comblé ici).
- **Le signal fondamental existant n'est touché nulle part** — aucune
  modification de `compute_company_alerts`, `estimate_entry_exit_prices`,
  ni du contenu de `docs/signal_tracking.json`/la page "Suivi des signaux".

## Tests requis

- `indices_score.py` : nouveaux cas pour `compute_weinstein_rs_signal` —
  transition correctement détectée (semaine de bascule seulement, pas
  chaque semaine en phase Achat, avec un cas explicite couvrant le bug
  numpy/pandas object-dtype du backtest), force relative calculée
  uniquement sur `target_markets` (un ticker hors scope ne doit pas
  influencer le percentile), seuil 0.70 respecté aux bornes, aucun signal
  si aucune transition cette semaine. Écriture correcte de
  `docs/ibkr_weinstein_rs_signal.json` (dédoublonnage par ticker+date).
- `ibkr_bot/signals.py` : lit bien le nouveau fichier, filtre par
  `triggered_date == aujourd'hui` ET `INDICES_IN_SCOPE`, ignore l'ancien
  `signal_tracking.json` entièrement. Fichier absent ou JSON vide/corrompu
  (premier déploiement, ou run `indices.yml` qui a échoué avant d'écrire) →
  liste de signaux vide, jamais une exception.
- `ibkr_bot/portfolio.py` : `exit_reason()` renvoie `fin_de_phase_achat`
  quand `stage_label != "Achat"` (et pas `objectif_atteint`, qui n'existe
  plus pour ces positions), `stop_loss`/`delai_max` inchangés par
  régression.
- Test de non-régression explicite : `compute_company_alerts` et
  `signal_tracking.json` produisent exactement la même sortie qu'avant ce
  chantier pour un même jeu de données (le signal fondamental public n'a
  pas bougé).
