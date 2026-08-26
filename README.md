# Matrila — trouver le site officiel d'une entreprise, ou se taire

À partir d'un CSV de 500 PME françaises, retrouve le site web officiel de
chacune, ou déclare une abstention assumée quand la preuve manque. Sur ce
jeu de données : **178 sites trouvés (35.6 %), 322 abstentions (64.4 %),
zéro échec d'infrastructure**. Sur les 178 réponses, **145 reposent sur un
identifiant légal du site lui-même (SIREN, SIRET, TVA)** et 33 sur une
corroboration adresse + dénomination, à considérer avec plus de prudence.

## Le parti pris

L'énoncé pose qu'une donnée fausse livrée à un client jette le doute sur
tout le reste, donc coûte plus cher qu'une donnée absente. Le programme est
construit autour de cette asymétrie : un seul vérificateur, un seul barème,
un seul seuil, et un refus par défaut. Savoir se taire est la partie la
plus intéressante.

Le renversement central : le SIREN n'est pas ce qu'on cherche, il est déjà
dans le fichier d'entrée. **C'est la preuve.** L'article 6-III de la LCEN
oblige tout éditeur d'un site professionnel à publier ses informations
d'identification, dont son numéro RCS. Retrouver le SIREN de l'entreprise
sur son domaine candidat n'est donc pas une heuristique statistique, c'est
une auto-déclaration légale. Toute réponse du programme portant cette
preuve engage le site, pas nous.

Corollaire : les sources tierces — annuaires, moteurs de recherche —
produisent des candidats, jamais des réponses. Un domaine annoncé par une
fiche d'agrégateur à côté du bon SIREN n'est confirmé que si ce même SIREN
est ensuite retrouvé sur le domaine annoncé.

## Architecture

Deux étages, aux objectifs opposés, qu'il ne faut jamais mélanger.

- **Génération**, orientée rappel. Sept générateurs alimentent un pot
  commun de candidats. Le bruit n'a aucune importance à ce stade : rien
  n'est décidé.
- **Vérification**, orientée précision. Le seul endroit du programme où
  une décision est prise. Le vérificateur applique le même barème et le
  même seuil à tous les candidats, indépendamment de leur provenance.

### Barème

| Preuve | Confiance |
|---|---|
| SIREN ou SIRET exact trouvé sur le domaine | 0.95 |
| Numéro de TVA contenant le SIREN | 0.90 |
| Adresse d'un établissement (voie + code postal adjacents) et dénomination | 0.80 |
| Dénomination présente et autre SIREN valide, OU dénomination sans aucune adresse cible | 0.50 (`site_de_groupe`) |
| Dénomination seule | 0.30 |

Seuil unique : **0.75**. Sous ce seuil, l'entreprise sort en `ABSTAINED`
avec le candidat le plus fort journalisé dans les runners-up pour audit.

### Cascade

Les générateurs sont classés par coût croissant. Les plus coûteux ne
tournent que sur le reliquat des entreprises qu'un tour de vérification a
laissées sans réponse.

```
CSV (500 entreprises)
    |
    v
enrichissement API DINUM (raison sociale complète,
    |                     établissements, dirigeants, sigle, alias)
    v
round 1 : G1 (nom) + G2 (dirigeant) + G3 (Wikidata)
    |
    v
vérification
    |
    +--> FOUND
    +--> ABSTAINED --> round 2 : G4 (moteur) + G5 (agrégateur)
                          |
                          v
                       vérification
                          |
                          +--> FOUND
                          +--> ABSTAINED --> round 3 : G6 (SIREN littéral)
                                                 |
                                                 v
                                             vérification
                                                 |
                                                 +--> FOUND
                                                 +--> ABSTAINED
```

Chaque tour journalise combien d'entreprises passent d'`ABSTAINED` à
`FOUND`, ce qui donne le gain net du bloc de générateurs ajouté.

Trois états en sortie, jamais deux : `FOUND` (verdict positif),
`ABSTAINED` (verdict négatif assumé), `FAILED` (pipeline cassé sur cette
ligne, généralement rate-limit externe). Confondre `ABSTAINED` et `FAILED`
fausse à la fois la couverture et le taux d'abstention.

## Résultats

Sur les 500 entreprises du CSV fourni :

| Statut | Nombre | Part |
|---|---|---|
| FOUND | 178 | 35.6 % |
| ABSTAINED | 322 | 64.4 % |
| FAILED | 0 | 0.0 % |

Des 178 réponses, **145 portent une preuve par identifiant légal** (SIREN,
SIRET ou TVA lisible sur la page) et **33 reposent sur la seule
corroboration adresse + dénomination**. Ces 33 dernières sont livrées avec
la confiance 0.80, au-dessus du seuil, mais tracées dans
`out/audit_address_and_name.csv` pour audit manuel : à ce niveau de preuve,
un site de groupe présentant le contact d'une filiale peut être confondu
avec le site propre de cette filiale.

Le détail par niveau de preuve et le rendement par générateur (nombre de
FOUND attribués à chacun) sont calculables depuis les fichiers de sortie
avec `python -m matrila stats`. Tableau à compléter :

<!-- TODO : coller ici la sortie de `python -m matrila stats`, blocs
"FOUND par preuve la plus forte" et "Cascade (gain par tour)". -->

## Ce que le programme refuse de faire

- **Il ne renvoie jamais un domaine d'agrégateur ou de réseau social**,
  même quand la page porte le bon SIREN. La liste noire (societe.com,
  pappers.fr, usinenouvelle.com, linkedin.com, ...) s'applique sur le
  domaine enregistrable, ce qui attrape aussi les sous-domaines.
- **Il ne renvoie pas le site du groupe pour une filiale.** Ce cas sort
  à 0.50 avec la preuve `site_de_groupe`, sous le seuil, donc en
  abstention. Le candidat reste dans les runners-up avec sa preuve
  qualifiée, pour analyse séparée. Aucun mensonge dans un sens ni dans
  l'autre.
- **Il ne fait jamais confiance au champ « site web » d'une source
  tierce.** Les fiches d'annuaire génèrent des candidats, jamais des
  réponses.

### Le cas maisonportelada.fr

La fiche annuaire de PANIF 4 (SIREN 432464022, boulangerie industrielle à
La Verpillière) annonce `maisonportelada.fr`, patronyme de la dirigeante.
Le domaine résout et répond 200 — mais il a expiré, été racheté, et sert
aujourd'hui du spam SEO en thaï pour du matériel de concassage minier. Un
programme qui aurait fait confiance à la source livrait cela comme site
officiel.

Le candidat traverse bien le pipeline (produit par le générateur
d'agrégateur avec le bon SIREN sur la fiche source). Le vérificateur ne
trouve aucune trace du SIREN sur la page, lève le drapeau `lang_not_fr`
et rend une confiance de 0. Résultat : `ABSTAINED`, avec le candidat
journalisé dans les runners-up. Ce cas est une fixture d'intégration dans
`tests/test_verify.py`.

### Deux FOUND, deux niveaux de confiance

| Entreprise | Domaine | Preuve | Confiance | Extrait retenu |
|---|---|---|---|---|
| NEXTEAM ESCOUT MACHINING | nexteam-group.com | `siren_exact` sur `/mentions-legales/` | 0.95 | `420 847 840` |
| ATLAS COPCO FRANCE | atlas-copco.fr | `address_and_name` sur `/` | 0.80 | `14 LOUIS BLERIOT, 95740 FREPILLON` |

Les deux sortent `FOUND`. Le premier est incontestable : le SIREN de la
société est publié sur son propre site, comme la LCEN l'exige. Le second
est plausible sans être garanti : le nom et l'adresse française
apparaissent, mais rien n'exclut que ce soit le site du groupe international
mentionnant sa filiale française et son adresse de contact. C'est pourquoi
le seuil est réglé à 0.75 et pas à 0.80, et pourquoi les 33 cas
`address_and_name` partent en audit manuel séparé.

## Limites connues

- Le générateur G2, dérivé du patronyme du dirigeant, a été construit à
  partir du cas PANIF 4 → maisonportelada. Sa contribution réelle au taux
  de couverture n'est pas mesurée isolément. C'est un générateur fondé sur
  un exemple frappant plutôt que sur une mesure statistique — à ablater
  proprement pour trancher.
- Le générateur G3 (Wikidata) a un rendement quasi nul sur des PME
  françaises industrielles, peu référencées. Coût d'une requête, on le
  garde par principe.
- Les générateurs G4 et G6 s'appuient sur DuckDuckGo, qui bannit vite
  l'adresse IP. Requête plafonnée à une toutes les cinq secondes et Mojeek
  en repli, sans quoi le taux d'échec explose. C'est le maillon le plus
  fragile du pipeline.
- Les entreprises sans site web sont indiscernables des entreprises dont
  le site est introuvable par ces méthodes. Le programme ne prétend pas
  trancher.
- Le générateur OpenStreetMap prévu à l'origine n'a pas été implémenté
  dans le temps imparti.
- Le déterminisme du code ne couvre pas la variabilité des moteurs de
  recherche externes. La reproductibilité des chiffres publiés repose sur
  le cache disque (voir plus bas), pas sur les moteurs eux-mêmes.

## Reproductibilité

Deux modes, à choisir selon ce qu'on veut vérifier.

**Vérification instantanée.** L'évaluateur peut lancer :

```
python -m matrila check
```

La commande lit `out/resultats.csv` et `out/pipeline_state.jsonl`, croise
leurs répartitions, imprime le résumé et retourne un code d'erreur en cas
de divergence. Aucune requête réseau, aucun rejeu, moins d'une seconde.

**Rejeu complet.** Pour reconstruire les fichiers de sortie à partir des
mêmes données brutes :

```
rm -rf cache/ && mkdir cache
tar xzf out/cache_reference.tar.gz --strip-components=1 -C cache
python -m matrila run
```

Compter 3 à 4 heures. Le goulot n'est pas le réseau — tous les appels sont
servis depuis le cache — mais le parcours Python : les milliers de
verify_candidate concurrents, le parsing HTML par selectolax, l'accès
sérialisé au cache SQLite, l'ordonnancement asyncio.

L'archive `out/cache_reference.tar.gz` est une extraction filtrée du cache
de production, restreinte aux entrées touchant les domaines effectivement
évalués. Elle ne contient pas la requête POST Wikidata unique, qui sera
refetchée automatiquement au premier rejeu (un appel réseau supplémentaire,
sans impact sur les décisions).

Tout appel réseau — HTTP, DNS, résultats DDG et Mojeek — passe par un
cache SQLite disque avec TTL infini. Rejouer sur cache tiède donne les
mêmes chiffres.

## Installation

Requiert Python 3.11 ou plus. En place :

```
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
```

## Usage

```
python -m matrila enrich [--limit N]      # étape 0, API Recherche d'Entreprises (DINUM)
python -m matrila run [--limit N]         # pipeline complet en cascade
python -m matrila stats                   # répartition + zone grise + gain par tour
python -m matrila stats --with-audit      # + précision calculée depuis les audits annotés
python -m matrila check                   # vérification rapide < 1 s
python -m matrila audit [--force]         # (ré)génère les CSV d'audit
python -m matrila export-cache            # cache réduit rejouable
python -m matrila benchmark --sample N    # (placeholder)
```

## Structure du dépôt

```
src/matrila/
  config.py            constantes : seuil, barème, blacklist, TLDs, UA, RPS
  models.py            Status FOUND/ABSTAINED/FAILED, Company, Candidate, Evidence, PipelineResult
  cache.py             SQLite disque, TTL infini, tracking optionnel des hits
  http.py              client httpx async, rate-limit par netloc, DNS async, cached_search
  normalize.py         fonctions pures, SIREN par groupements, variantes de nom, alias
  enrich.py            étape 0 (API DINUM), sample déterministe, JSONL
  verify.py            le vérificateur (barème unique, seuil unique)
  pipeline.py          cascade en trois tours, batching, journal
  persist.py           écriture resultats.csv, pipeline_state.jsonl, audits
  cli.py               entrées CLI

  generators/
    guess_name.py         G1 : depuis raison sociale + sigle + alias + noms commerciaux
    guess_director.py     G2 : union des dirigeants CSV et API
    wikidata.py           G3 : SPARQL bulk unique (P1616 → P856)
    search.py             G4 : DuckDuckGo, filtrage local par tokens du nom
    aggregators.py        G5 : fiches d'annuaires, extraction du lien externe
    siren_search.py       G6 : "N N N" entre guillemets sur le moteur
    _search_engines.py    wrappers DDG + fallback Mojeek

tests/
  test_normalize.py      fonctions pures (~35 cas)
  test_generators.py     G1/G2/G3 hors ligne (mock http)
  test_verify.py         vérificateur, incluant la fixture maisonportelada

DECISIONS.md            journal d'arbitrage, une entrée par choix non évident
data/
  entreprises_exercice_matrila.csv    500 lignes d'entrée
out/                                  fichiers produits (gitignoré, hors archive)
  resultats.csv, pipeline_state.jsonl, pipeline_log.jsonl,
  audit_address_and_name.csv, audit_siren_exact.csv,
  cache_reference.tar.gz
```

---

## Ce dont je suis sûr

Question : qu'est-ce que je suis prêt à défendre sans qualifier ?

- [matière] distinction `ABSTAINED` vs `FAILED` matérialisée dès le
  modèle, jamais mélangée dans la sortie
- [matière] test d'intégration `maisonportelada` bloquant dans la suite,
  bâti sur un cas réel du CSV
- [matière] vérificateur unique, barème unique, seuil unique dans
  `config.py` — un seul endroit où une décision est prise
- [matière] cache disque non négociable dès la première ligne de code,
  chaque appel réseau y passe
- [matière] preuve définie comme auto-déclaration légale du site (LCEN
  6-III), pas comme heuristique statistique
- [matière] 145 des 178 FOUND reposent sur SIREN, SIRET ou TVA
  effectivement lus sur le domaine
- [matière] extraction du sigle depuis les parenthèses de `nom_complet`,
  qui rattrape les PME industrielles où le sigle est le domaine (SODIPA,
  MGE, etc.)
- [matière] contrainte d'adjacence voie + code postal dans une fenêtre
  bornée, plus stricte que "voie et CP présents séparément" — évite le
  faux positif du site groupe listant plusieurs adresses
- [matière] tie-break de départage par longueur de domaine avant l'ordre
  alphabétique, préfère la racine courte (kramer.fr sur
  kramer-equitation.fr)

## Ce dont je ne suis pas sûr

Question : où est-ce que je ferais un pas de côté si on me pousse ?

- [matière] seuil 0.75 laisse passer 33 FOUND en `address_and_name`
  (0.80) sans identifiant légal — l'audit doit trancher
- [matière] fenêtre d'adjacence à 100 caractères : chiffre choisi
  empiriquement, sensible aux formats de contact des sites
- [matière] G2 (dirigeant) : dérivé d'un cas frappant, sa contribution
  réelle sans cascade n'est pas mesurée
- [matière] Mojeek en repli sur DDG : couvre-t-il ce que DDG couvre ?
  Rendement propre non mesuré
- [matière] extraction des alias depuis les parenthèses de `nom_complet` :
  format API DINUM non contractuel, peut casser
- [matière] blacklist statique : suffit-elle pour tous les annuaires SEO
  qui apparaîtront demain ?
- [matière] archive de cache publiée est une extraction filtrée, sans la
  requête POST Wikidata (refetchée au premier rejeu, sans impact sur les
  décisions) — la reproduction est aux décisions près, pas bit-à-bit
- [matière] `looks_parked` traité en disqualification alors que les
  autres flags sont des malus — asymétrie assumée mais à justifier

## Une journée de plus

Question : où je concentrerais l'effort si j'avais huit heures de plus ?

- [matière] audit systématique des 33 `address_and_name` visant précision
  ≥ 90 %, puis décision documentée sur le seuil (relever à 0.85 ou
  exiger une corroboration)
- [matière] G7 OpenStreetMap : 46 abstentions à façade grand public sur
  322, dont ~21 boulangeries (NAF 10.71C) et ~25 quincailleries et
  matériaux (NAF 47.52B), seule population où OSM apporterait quelque
  chose, gain estimé entre 3 et 8 lignes, écarté au lot final faute de
  temps
- [matière] benchmark isolé de chaque générateur, sans cascade, sur
  échantillon déterministe, pour mesurer précision propre et rendement
  net (commande `benchmark --sample N` prévue au CLI, non implémentée)
- [matière] corroboration croisée entre plusieurs adresses
  d'établissement (siège + secondaires) plutôt qu'un seul match
- [matière] retry DDG plus intelligent : backoff exponentiel long,
  rotation d'engines (DDG, Mojeek, Startpage, Bing anonyme)
- [matière] restauration d'un cache complet fidèle bit-à-bit pour
  reproduction stricte
- [matière] index inversé sur les mentions légales publiques (Sirene,
  RNE, INPI) comme source primaire complémentaire du crawl
