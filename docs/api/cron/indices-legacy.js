// docs/api/cron/indices-legacy.js
// Appelé par Vercel Cron (docs/vercel.json) pour déclencher indices.yml,
// à la place du trigger `schedule:` de GitHub Actions -- retiré du
// workflow car mesuré peu fiable pour ce job précis : 8-9h de retard
// systématique entre l'heure du cron et la création réelle du run, et un
// créneau sur deux perdu sans aucune trace (audit du 2026-11-29, les
// autres workflows planifiés du même dépôt démarrant eux à l'heure).
// Marchés historiques (CAC40, DAX, NASDAQ, DOW, FTSE, SMI, IBEX35,
// FTSEMIB, NIKKEI225, HANGSENG, EUROSTOXX50, SBF120, AEXALL, SP500,
// ETF -- ~1360 entreprises) : liste explicite, PAS une chaîne vide.
// indices_score.py:9532 traite `markets=""` comme target_markets=None,
// c'est-à-dire l'univers COMPLET (~3510 entreprises, TSX60/ASX200/
// RUSSELL2000 inclus) -- une chaîne vide ne veut PAS dire "aucun
// marché", elle veut dire "pas de filtre". C'était le bug qui faisait
// tourner ce cron "léger" sur tout l'univers (~602 min projetées pour
// 3510 entreprises, juste au-dessus du timeout-minutes:600 du runner
// self-hosted) -- diagnostiqué le 2026-12-03 via les logs du run
// 47043923285 ("Progression : 100/3510 entreprises traitees").
module.exports = async function handler(req, res) {
  if (req.headers.authorization !== `Bearer ${process.env.CRON_SECRET}`) {
    res.status(401).json({ error: 'Non autorisé' });
    return;
  }
  const token = process.env.GH_DISPATCH_TOKEN;
  if (!token) {
    res.status(500).json({ error: 'GH_DISPATCH_TOKEN manquant côté Vercel' });
    return;
  }
  const ghRes = await fetch(
    'https://api.github.com/repos/Alexandreauq/analyse-or/actions/workflows/indices.yml/dispatches',
    {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        ref: 'main',
        inputs: {
          markets:
            'SP500,NIKKEI225,AEXALL,NASDAQ,FTSE,HANGSENG,SBF120,ETF,CAC40,DAX,FTSEMIB,IBEX35,DOW,SMI,EUROSTOXX50',
        },
      }),
    }
  );
  if (ghRes.status === 204) {
    res.status(200).json({ ok: true, markets: '(marchés historiques, ~1360 entreprises)' });
    return;
  }
  res.status(502).json({
    error: 'Échec du déclenchement GitHub',
    status: ghRes.status,
    detail: await ghRes.text(),
  });
};
