// docs/api/cron/indices-new-markets.js
// Même mécanisme que indices-legacy.js (voir ce fichier pour le contexte
// complet) : déclenche indices.yml via Vercel Cron + workflow_dispatch,
// pour le créneau TSX60/ASX200/RUSSELL2000 (~2150 entreprises, ajoutées
// le 2026-11-14) qui tournait auparavant sur le cron GitHub "17 11 * * *".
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
      body: JSON.stringify({ ref: 'main', inputs: { markets: 'TSX60,ASX200,RUSSELL2000' } }),
    }
  );
  if (ghRes.status === 204) {
    res.status(200).json({ ok: true, markets: 'TSX60,ASX200,RUSSELL2000' });
    return;
  }
  res.status(502).json({
    error: 'Échec du déclenchement GitHub',
    status: ghRes.status,
    detail: await ghRes.text(),
  });
};
