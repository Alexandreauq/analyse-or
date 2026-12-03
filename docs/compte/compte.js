// docs/compte/compte.js
// Page « Mon compte » : un panneau latéral (plein écran sur mobile) avec le
// profil, les suivis, les alertes, l'historique des questions à l'IA et les
// droits sur les données (export, import, suppression). Elle s'appuie sur
// les modules favoris.js, alertes.js, historique.js et portefeuille.js
// quand ils sont chargés.
//
//   Compte.definirSourceIndices(fn)  fn() -> Promise<indicesData> (fournie par le site)
//   Compte.ouvrirMonCompte(onglet?)  'profil' | 'suivis' | 'alertes' | 'historique' | 'donnees'
(function () {
  const C = (window.Compte = window.Compte || {});
  // Icônes des onglets (tracés fixes, jamais de données) : sur mobile, la
  // barre affiche icône + libellé court sur une seule ligne (compte.css).
  const ICONES = {
    profil: '<circle cx="12" cy="8" r="4"/><path d="M4 21c1.5-4 4.5-6 8-6s6.5 2 8 6"/>',
    suivis: '<path d="M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9l-5.2 2.7 1-5.8L3.5 9.7l5.9-.9z"/>',
    alertes: '<path d="M6 16V11a6 6 0 0112 0v5l1.5 2h-15z"/><path d="M10 20.5a2 2 0 004 0"/>',
    historique: '<path d="M4 5h16v11H9l-5 4z"/><path d="M8.5 9.5h7M8.5 12.5h4"/>',
    donnees: '<ellipse cx="12" cy="6" rx="7" ry="2.8"/><path d="M5 6v12c0 1.5 3.1 2.8 7 2.8s7-1.3 7-2.8V6"/><path d="M5 12c0 1.5 3.1 2.8 7 2.8s7-1.3 7-2.8"/>',
    admin: '<path d="M12 3l8 3v6c0 4.5-3.4 8-8 9-4.6-1-8-4.5-8-9V6z"/><path d="M9 12l2 2 4-4"/>',
  };
  // [clé, libellé complet, libellé court (mobile)]
  const ONGLETS_BASE = [
    ['profil', 'Profil', 'Profil'],
    ['suivis', 'Mes suivis', 'Suivis'],
    ['alertes', 'Alertes', 'Alertes'],
    ['historique', 'Historique IA', 'IA'],
    ['donnees', 'Mes données', 'Données'],
  ];

  function ongletsPour(membre) {
    return membre && membre.role === 'admin'
      ? [...ONGLETS_BASE, ['admin', 'Administration', 'Admin']]
      : ONGLETS_BASE;
  }

  function boutonOnglet([cle, libelle, court]) {
    const icone = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    icone.setAttribute('class', 'moncompte-onglet-icone');
    icone.setAttribute('viewBox', '0 0 24 24');
    icone.setAttribute('aria-hidden', 'true');
    icone.setAttribute('focusable', 'false');
    icone.innerHTML = ICONES[cle] || '';
    return el('button', {
      type: 'button', role: 'tab', class: 'moncompte-onglet', 'data-onglet': cle,
      onclick: () => afficherOnglet(cle),
    }, [
      icone,
      el('span', { class: 'moncompte-onglet-long', text: libelle }),
      el('span', { class: 'moncompte-onglet-court', text: court }),
    ]);
  }
  let sourceIndices = async () => null;
  let panneau = null;   // {voile, boite, corps, onglets, demonter, retourFocus}

  function el(tag, attrs, enfants) {
    const noeud = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([cle, valeur]) => {
      if (valeur === undefined || valeur === null || valeur === false) return;
      if (cle === 'class') noeud.className = valeur;
      else if (cle === 'text') noeud.textContent = valeur;
      else if (cle.startsWith('on')) noeud.addEventListener(cle.slice(2), valeur);
      else noeud.setAttribute(cle, valeur === true ? '' : valeur);
    });
    (enfants || []).forEach(enfant => enfant && noeud.append(enfant));
    return noeud;
  }

  function zoneMessage() {
    return el('p', { class: 'compte-message', role: 'status', 'aria-live': 'polite' });
  }

  function annoncer(zone, texte, type) {
    zone.textContent = texte || '';
    zone.dataset.type = type || '';
  }

  function dateCourte(iso) {
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? '' : d.toLocaleDateString('fr-FR', { day: '2-digit', month: '2-digit', year: 'numeric' });
  }

  // ------------------------------------------------------------- onglets

  function ongletProfil(corps, membre) {
    const message = zoneMessage();
    const champ = el('input', {
      class: 'compte-input', id: 'compteNomAffiche', type: 'text', maxlength: '80',
      value: membre.display_name || '', autocomplete: 'nickname',
    });
    const formulaire = el('form', { class: 'compte-form', novalidate: true }, [
      el('div', { class: 'compte-champ' }, [el('label', { for: 'compteNomAffiche', text: 'Nom affiché' }), champ]),
      el('button', { type: 'submit', class: 'compte-bouton compte-bouton-principal', text: 'Enregistrer' }),
      message,
    ]);
    formulaire.addEventListener('submit', async e => {
      e.preventDefault();
      const bouton = formulaire.querySelector('button[type="submit"]');
      bouton.disabled = true;
      try {
        const moi = await C.fetch('/me', { method: 'PATCH', body: { display_name: champ.value } });
        C.definirMembre(moi);
        annoncer(message, 'Nom enregistré.', 'succes');
      } catch (err) {
        annoncer(message, err.message, 'erreur');
      } finally {
        bouton.disabled = false;
      }
    });
    corps.append(
      el('dl', { class: 'moncompte-infos' }, [
        el('dt', { text: 'Adresse e-mail' }), el('dd', { text: membre.email }),
        el('dt', { text: 'Statut' }),
        el('dd', { text: membre.email_verified ? 'Adresse confirmée' : 'Adresse non confirmée : alertes et assistant IA désactivés' }),
        el('dt', { text: 'Questions à l’IA restantes aujourd’hui' }),
        el('dd', { text: !membre.email_verified ? 'Après confirmation de l’adresse'
          : (membre.quota_ia_restant == null ? 'Illimité' : String(membre.quota_ia_restant)) }),
      ]),
      formulaire,
    );
  }

  async function ongletAvecIndices(corps, monter) {
    corps.append(el('p', { class: 'compte-texte', text: 'Chargement…' }));
    let donnees = null;
    try { donnees = await sourceIndices(); } catch (e) { /* liste vide, le module l'indique */ }
    if (!panneau || !corps.isConnected) return null;
    corps.replaceChildren();
    const racine = el('div');
    corps.append(racine);
    return monter(racine, donnees);
  }

  // Un meme fil de questions/reponses partage conversation_id (genere par
  // le site, voir homeConversationId dans docs/index.html) ; les echanges
  // d'avant ce correctif (2026-12-01) n'en ont pas -- chacun reste sa
  // propre conversation d'un seul echange (cle synthetique par id, jamais
  // fusionnee avec un autre echange sans identifiant).
  function regrouperParConversation(echanges) {
    const groupes = [];
    const index = new Map();
    echanges.forEach(ech => {
      const cle = ech.conversation_id || `solo-${ech.id}`;
      if (!index.has(cle)) {
        const groupe = { echanges: [] };
        index.set(cle, groupe);
        groupes.push(groupe);
      }
      index.get(cle).echanges.push(ech);
    });
    // L'API renvoie le plus recent en premier ; a l'interieur d'un
    // groupe on remet l'ordre naturel d'une conversation (plus ancien
    // d'abord).
    groupes.forEach(g => g.echanges.reverse());
    return groupes;
  }

  function blocEchange(ech, message, recharger) {
    return el('details', { class: 'moncompte-echange' }, [
      el('summary', {}, [
        el('span', { class: 'moncompte-question', text: ech.question }),
        el('span', { class: 'moncompte-date', text: dateCourte(ech.created_at) }),
      ]),
      el('p', { class: 'moncompte-reponse', text: ech.answer }),
      el('button', {
        type: 'button', class: 'compte-lien', text: 'Supprimer',
        onclick: async () => {
          try { await C.historique.effacerEchange(ech.id); await recharger(); } catch (err) { annoncer(message, err.message, 'erreur'); }
        },
      }),
    ]);
  }

  function blocConversation(groupe, message, recharger) {
    if (groupe.echanges.length === 1) return blocEchange(groupe.echanges[0], message, recharger);
    const premier = groupe.echanges[0];
    return el('details', { class: 'moncompte-echange moncompte-conversation' }, [
      el('summary', {}, [
        el('span', { class: 'moncompte-question', text: premier.question }),
        el('span', { class: 'moncompte-date', text: `${groupe.echanges.length} échanges · ${dateCourte(premier.created_at)}` }),
      ]),
      el('div', { class: 'moncompte-conversation-tours' }, groupe.echanges.map(ech => blocEchange(ech, message, recharger))),
    ]);
  }

  async function ongletHistorique(corps) {
    if (!C.historique) {
      corps.append(el('p', { class: 'compte-texte', text: 'Historique indisponible.' }));
      return;
    }
    const message = zoneMessage();
    const liste = el('ul', { class: 'moncompte-liste' });
    const toutEffacer = el('button', {
      type: 'button', class: 'compte-lien', text: 'Tout effacer',
      onclick: async () => {
        if (!confirm('Effacer tout l’historique de tes questions à l’IA ?')) return;
        try { await C.historique.effacerTout(); await charger(); } catch (err) { annoncer(message, err.message, 'erreur'); }
      },
    });
    corps.append(el('div', { class: 'moncompte-barre' }, [el('p', { class: 'compte-texte', text: 'Tes 100 dernières questions à l’assistant, groupées par conversation.' }), toutEffacer]), message, liste);

    async function charger() {
      liste.replaceChildren(el('li', { class: 'compte-texte', text: 'Chargement…' }));
      try {
        const echanges = await C.historique.echangesIA();
        liste.replaceChildren();
        toutEffacer.hidden = !echanges.length;
        if (!echanges.length) {
          liste.append(el('li', { class: 'compte-texte', text: 'Aucune question pour l’instant.' }));
          return;
        }
        regrouperParConversation(echanges).forEach(groupe => {
          liste.append(el('li', {}, [blocConversation(groupe, message, charger)]));
        });
      } catch (err) {
        liste.replaceChildren();
        annoncer(message, err.message, 'erreur');
      }
    }
    await charger();
  }

  function ongletDonnees(corps, membre) {
    const message = zoneMessage();
    const exporter = el('button', {
      type: 'button', class: 'compte-bouton', text: 'Télécharger mes données',
      onclick: async () => {
        exporter.disabled = true;
        try {
          // Pas de C.fetch ici : la réponse est un fichier à enregistrer, pas du JSON à lire.
          const reponse = await fetch('/api/compte/export', { credentials: 'same-origin' });
          if (!reponse.ok) throw new Error('Export impossible pour l’instant, réessaie.');
          const blob = await reponse.blob();
          const lien = el('a', {
            href: URL.createObjectURL(blob),
            download: `nomi-mes-donnees-${new Date().toISOString().slice(0, 10)}.json`,
          });
          document.body.append(lien);
          lien.click();
          lien.remove();
          setTimeout(() => URL.revokeObjectURL(lien.href), 1000);
          annoncer(message, 'Fichier téléchargé.', 'succes');
        } catch (err) {
          annoncer(message, err.message, 'erreur');
        } finally {
          exporter.disabled = false;
        }
      },
    });
    const importer = typeof C.proposerImport === 'function' ? el('button', {
      type: 'button', class: 'compte-bouton', text: 'Importer les données de cet appareil',
      onclick: () => { fermer(); C.proposerImport({ forcer: true }); },
    }) : null;

    const formSuppression = suppressionHtml(membre, message);
    corps.append(
      el('section', { class: 'moncompte-bloc' }, [
        el('h3', { text: 'Exporter' }),
        el('p', { class: 'compte-texte', text: 'Un fichier JSON avec tout ce que ton compte contient : profil, favoris, portefeuille, historique, alertes.' }),
        exporter,
      ]),
      importer ? el('section', { class: 'moncompte-bloc' }, [
        el('h3', { text: 'Importer' }),
        el('p', { class: 'compte-texte', text: 'Ajoute à ton compte le portefeuille, l’historique et les réglages gardés dans ce navigateur. Rien n’est effacé de l’appareil.' }),
        importer,
      ]) : null,
      formSuppression,
      message,
      el('p', { class: 'compte-texte moncompte-legal' }, [
        el('a', { href: 'legal/confidentialite.html', text: 'Politique de confidentialité' }),
        document.createTextNode(' · '),
        el('a', { href: 'legal/mentions-legales.html', text: 'Mentions légales' }),
      ]),
    );
  }

  function suppressionHtml(membre, message) {
    const sansMotDePasse = membre.connexion_google_seule === true;
    const champ = el('input', {
      class: 'compte-input', id: 'compteSuppressionMdp', type: 'password', autocomplete: 'current-password',
    });
    const bouton = el('button', { type: 'submit', class: 'compte-bouton moncompte-danger', text: 'Supprimer définitivement mon compte' });
    const formulaire = el('form', { class: 'compte-form', novalidate: true }, [
      el('div', { class: 'compte-champ' }, [
        el('label', { for: 'compteSuppressionMdp', text: 'Mot de passe (laisse vide si tu te connectes avec Google)' }),
        champ,
      ]),
      bouton,
    ]);
    formulaire.addEventListener('submit', async e => {
      e.preventDefault();
      if (!confirm('Supprimer définitivement ton compte et toutes ses données ? Cette action est irréversible.')) return;
      bouton.disabled = true;
      try {
        await C.fetch('/account', { method: 'DELETE', body: champ.value ? { password: champ.value } : {} });
        fermer();
        C.definirMembre(null);
      } catch (err) {
        annoncer(message, err.message, 'erreur');
        bouton.disabled = false;
      }
    });
    return el('section', { class: 'moncompte-bloc moncompte-bloc-danger' }, [
      el('h3', { text: 'Supprimer mon compte' }),
      el('p', { class: 'compte-texte', text: sansMotDePasse
        ? 'Toutes tes données seront effacées. Par sécurité, reconnecte-toi avec Google juste avant.'
        : 'Toutes tes données (favoris, portefeuille, historique, alertes) seront effacées. Cette action est irréversible.' }),
      formulaire,
    ]);
  }

  function tuileAdmin(libelle, valeur) {
    return el('div', { class: 'moncompte-admin-tuile' }, [
      el('p', { class: 'moncompte-admin-tuile-valeur', text: String(valeur) }),
      el('p', { class: 'moncompte-admin-tuile-libelle', text: libelle }),
    ]);
  }

  function ligneAdmin(m) {
    return el('tr', {}, [
      el('td', { text: m.email }),
      el('td', { text: m.display_name || '—' }),
      el('td', { text: m.role }),
      el('td', { text: m.email_verified ? 'Oui' : 'Non' }),
      el('td', { text: dateCourte(m.created_at) }),
      el('td', { text: m.last_login_at ? dateCourte(m.last_login_at) : '—' }),
      el('td', {}, [el('span', {
        class: 'moncompte-admin-point' + (m.connecte ? ' moncompte-admin-point-actif' : ''),
        'aria-label': m.connecte ? 'Connecté' : 'Non connecté',
        text: m.connecte ? '●' : '○',
      })]),
    ]);
  }

  async function ongletAdmin(corps) {
    const message = zoneMessage();
    const tuiles = el('div', { class: 'moncompte-admin-tuiles' });
    const tableau = el('table', { class: 'moncompte-admin-tableau' });
    const actualiser = el('button', {
      type: 'button', class: 'compte-bouton', text: 'Actualiser',
      onclick: () => charger(),
    });
    corps.append(
      el('div', { class: 'moncompte-barre' }, [
        el('p', { class: 'compte-texte', text: 'Vue d’ensemble des membres inscrits.' }),
        actualiser,
      ]),
      message, tuiles, tableau,
    );

    async function charger() {
      actualiser.disabled = true;
      annoncer(message, '', '');
      tuiles.replaceChildren(el('p', { class: 'compte-texte', text: 'Chargement…' }));
      tableau.replaceChildren();
      try {
        const [stats, membres] = await Promise.all([C.fetch('/admin/stats'), C.fetch('/admin/users')]);
        tuiles.replaceChildren(
          tuileAdmin('Membres', stats.total_membres),
          tuileAdmin('Adresses confirmées', stats.verifies),
          tuileAdmin('Connectés maintenant', stats.connectes_maintenant),
        );
        tableau.replaceChildren(
          el('thead', {}, [el('tr', {}, [
            el('th', { text: 'E-mail' }), el('th', { text: 'Nom' }), el('th', { text: 'Rôle' }),
            el('th', { text: 'Confirmé' }), el('th', { text: 'Inscrit le' }),
            el('th', { text: 'Dernière connexion' }), el('th', { text: 'Connecté' }),
          ])]),
          el('tbody', {}, membres.map(ligneAdmin)),
        );
      } catch (err) {
        annoncer(message, err.message, 'erreur');
      } finally {
        actualiser.disabled = false;
      }
    }
    await charger();
  }

  // ------------------------------------------------------------- panneau

  function surTouche(e) {
    if (!panneau) return;
    if (e.key === 'Escape' && !e.defaultPrevented) { e.preventDefault(); fermer(); return; }
    if (e.key !== 'Tab') return;
    const liste = Array.from(panneau.boite.querySelectorAll(
      'a[href], button:not([disabled]), input:not([disabled]), select, textarea, summary, [tabindex]:not([tabindex="-1"])',
    )).filter(n => n.offsetParent !== null);
    if (!liste.length) return;
    const premier = liste[0], dernier = liste[liste.length - 1];
    if (e.shiftKey && document.activeElement === premier) { e.preventDefault(); dernier.focus(); }
    else if (!e.shiftKey && document.activeElement === dernier) { e.preventDefault(); premier.focus(); }
  }

  async function afficherOnglet(nom) {
    if (!panneau) return;
    if (typeof panneau.demonter === 'function') panneau.demonter();
    panneau.demonter = null;
    panneau.onglets.forEach(b => b.setAttribute('aria-selected', String(b.dataset.onglet === nom)));
    const corps = panneau.corps;
    corps.replaceChildren();
    const membre = C.membre && C.membre();
    if (!membre) { fermer(); return; }
    if (nom === 'profil') ongletProfil(corps, membre);
    else if (nom === 'historique') await ongletHistorique(corps);
    else if (nom === 'donnees') ongletDonnees(corps, membre);
    else if (nom === 'suivis' && typeof C.monterMesSuivis === 'function') {
      const instance = await ongletAvecIndices(corps, (racine, donnees) => C.monterMesSuivis(racine, () => donnees));
      if (panneau) panneau.demonter = instance && instance.detruire;
    } else if (nom === 'alertes' && typeof C.monterAlertes === 'function') {
      const demonter = await ongletAvecIndices(corps, (racine, donnees) => C.monterAlertes(racine, donnees));
      if (panneau) panneau.demonter = demonter;
    } else if (nom === 'admin') {
      await ongletAdmin(corps);
    } else {
      corps.append(el('p', { class: 'compte-texte', text: 'Section indisponible.' }));
    }
  }

  function ouvrirMonCompte(onglet) {
    if (!C.estConnecte || !C.estConnecte()) {
      if (typeof C.ouvrirConnexion === 'function') C.ouvrirConnexion('connexion');
      return;
    }
    if (!panneau) {
      const idTitre = 'moncompteTitre';
      const membreActuel = C.membre && C.membre();
      const onglets = ongletsPour(membreActuel).map(boutonOnglet);
      const corps = el('div', { class: 'moncompte-corps', role: 'tabpanel' });
      const boite = el('div', { class: 'moncompte', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': idTitre }, [
        el('div', { class: 'compte-entete' }, [
          el('h2', { id: idTitre, class: 'compte-titre', text: 'Mon compte' }),
          el('button', { type: 'button', class: 'compte-fermer', 'aria-label': 'Fermer', text: '×', onclick: fermer }),
        ]),
        el('div', { class: 'moncompte-onglets', role: 'tablist' }, onglets),
        corps,
      ]);
      const voile = el('div', { class: 'compte-voile moncompte-voile' }, [boite]);
      voile.addEventListener('mousedown', e => { if (e.target === voile) fermer(); });
      panneau = { voile, boite, corps, onglets, demonter: null, retourFocus: document.activeElement };
      document.body.append(voile);
      document.documentElement.classList.add('compte-modale-ouverte');
      document.addEventListener('keydown', surTouche);
    }
    afficherOnglet(onglet || 'profil');
    // Le focus va sur l'onglet affiché, pas toujours sur « Profil ».
    const actif = panneau.onglets.find(b => b.getAttribute('aria-selected') === 'true');
    if (actif) actif.focus();
  }

  function fermer() {
    if (!panneau) return;
    const { voile, demonter, retourFocus } = panneau;
    if (typeof demonter === 'function') demonter();
    panneau = null;
    voile.remove();
    document.documentElement.classList.remove('compte-modale-ouverte');
    document.removeEventListener('keydown', surTouche);
    if (retourFocus && typeof retourFocus.focus === 'function' && document.contains(retourFocus)) retourFocus.focus();
  }

  // Déconnexion pendant que le panneau est ouvert : il se ferme.
  window.addEventListener('compte:change', e => { if (!e.detail) fermer(); });

  Object.assign(C, {
    ouvrirMonCompte,
    fermerMonCompte: fermer,
    definirSourceIndices(fn) { if (typeof fn === 'function') sourceIndices = fn; },
  });
})();
