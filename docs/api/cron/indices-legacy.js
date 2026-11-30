// docs/api/cron/indices-legacy.js
// Force-redeploy 2026-11-30 : commit trivial pour obtenir un build neuf
// pendant le diagnostic du 401 persistant (longueur CRON_SECRET inchangee
// malgre plusieurs editions/redeploys via le dashboard Vercel).
// Appelé par Vercel Cron (docs/vercel.json) pour déclencher indices.yml,
// à la place du trigger `schedule:` de GitHub Actions -- retiré du
// workflow car mesuré peu fiable pour ce job précis : 8-9h de retard
// systématique entre l'heure du cron et la création réelle du run, et un
// créneau sur deux perdu sans aucune trace (audit du 2026-11-29, les
// autres workflows planifiés du même dépôt démarrant eux à l'heure).
// Marchés historiques (CAC40, DAX, NASDAQ, DOW, FTSE, SMI, IBEX35,
// FTSEMIB, NIKKEI225, HANGSENG, EUROSTOXX50, SBF120, AEXALL, SP500) :
// pas de filtre --markets, comportement legacy complet.
module.exports = async function handler(req, res) {
  if (req.headers.authorization !== `Bearer ${process.env.CRON_SECRET}`) {
    // Diagnostic temporaire (audit 401 du 2026-11-30) : longueurs seulement,
    // jamais les valeurs, pour distinguer secret absent / vide / different
    // sans exposer CRON_SECRET. A retirer une fois le 200 confirme.
    res.status(401).json({
      error: 'Non autorisé',
      debug: {
        envSecretDefined: typeof process.env.CRON_SECRET !== 'undefined',
        envSecretLength: (process.env.CRON_SECRET || '').length,
        receivedHeaderLength: (req.headers.authorization || '').length,
      },
    });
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
      body: JSON.stringify({ ref: 'main', inputs: { markets: '' } }),
    }
  );
  if (ghRes.status === 204) {
    res.status(200).json({ ok: true, markets: '(marchés historiques)' });
    return;
  }
  res.status(502).json({
    error: 'Échec du déclenchement GitHub',
    status: ghRes.status,
    detail: await ghRes.text(),
  });
};
