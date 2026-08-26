# Matrila — trouver le site officiel d'une entreprise, ou se taire

À partir d'un CSV de 500 PME françaises, retrouve le site web officiel de
chacune, ou déclare une abstention assumée quand la preuve manque. Sur ce
jeu de données : **178 sites trouvés (35.6 %), 322 abstentions (64.4 %),
zéro échec d'infrastructure**. Sur les 178 réponses, **145 reposent sur un
identifiant légal du site lui-même (SIREN, SIRET, TVA)** et 33 sur une
corroboration adresse + dénomination, à considérer avec plus de prudence.

La partie 2, sur le signal de cession, est en fin de document.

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

Corollaire : les sources tierces, annuaires comme moteurs de recherche,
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

Les fichiers de sortie ne sont pas versionnés dans ce dépôt. Le détail par
niveau de preuve, le rendement par générateur et le gain net de chaque tour
de cascade sont produits par `python -m matrila stats`, et je les présente
en direct pendant l'entretien.

## Ce que le programme refuse de faire

- **Il ne renvoie jamais un domaine d'agrégateur ou de réseau social**,
  même quand la page porte le bon SIREN. La liste noire (societe.com,
  pappers.fr, usinenouvelle.com, linkedin.com, etc.) s'applique sur le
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
Le domaine résout et répond 200, mais il a expiré, été racheté, et sert
aujourd'hui du spam SEO en thaï pour du matériel de concassage minier. Un
programme qui aurait fait confiance à la source livrait cela comme site
officiel.

Le candidat traverse bien le pipeline, produit par le générateur
d'agrégateur avec le bon SIREN sur la fiche source. Le vérificateur ne
trouve aucune trace du SIREN sur la page, lève le drapeau `lang_not_fr`
et rend une confiance de 0. Résultat : `ABSTAINED`, avec le candidat
journalisé dans les runners-up. Ce cas est une fixture d'intégration dans
`tests/test_verify.py`.

### Deux FOUND, deux niveaux de confiance

| Entreprise | Domaine | Preuve | Confiance | Extrait retenu |
|---|---|---|---|---|
| NEXTEAM ESCOUT MACHINING | nexteam-group.com | `siren_exact` sur `/mentions-legales/` | 0.95 | `420 847 840` |
| ATLAS COPCO FRANCE | atlas-copco.fr | `address_and_name` sur `/` | 0.80 | `14 LOUIS BLERIOT, 95740 FREPILLON` |

Les deux sortent `FOUND`, et la comparaison résume tout le problème. Le
premier est incontestable : le SIREN de la filiale est publié sur le site
du groupe, comme la LCEN l'exige, donc le site du groupe **est**
légalement celui de la filiale. Le second est plausible sans être
garanti : le nom et l'adresse française apparaissent, mais rien n'exclut
qu'il s'agisse du site du groupe international mentionnant sa filiale et
son adresse de contact.

Autrement dit, un domaine de groupe n'est ni bon ni mauvais en soi : seule
la preuve par identifiant permet de trancher. C'est pourquoi le seuil est
réglé à 0.75 et non à 0.80, et pourquoi les 33 cas `address_and_name`
partent en audit manuel séparé.

## Limites connues

- Le générateur G2, dérivé du patronyme du dirigeant, a été construit à
  partir du cas PANIF 4 vers maisonportelada. Sa contribution réelle au
  taux de couverture n'est pas mesurée isolément. C'est un générateur
  fondé sur un exemple frappant plutôt que sur une mesure, et il faudrait
  l'ablater proprement pour trancher.
- Le générateur G3 (Wikidata) a un rendement quasi nul sur des PME
  industrielles françaises, peu référencées. Il coûte une requête unique,
  je le garde à ce prix là.
- Les générateurs G4 et G6 s'appuient sur DuckDuckGo, qui bannit vite
  l'adresse IP. Requête plafonnée à une toutes les cinq secondes et
  Mojeek en repli, sans quoi le taux d'échec explose. C'est le maillon le
  plus fragile du pipeline.
- Les entreprises sans site web sont indiscernables des entreprises dont
  le site est introuvable par ces méthodes. Le programme ne prétend pas
  trancher.
- Le générateur OpenStreetMap prévu à l'origine n'a pas été implémenté
  dans le temps imparti.
- Le déterminisme du code ne couvre pas la variabilité des moteurs de
  recherche externes. La reproductibilité des chiffres publiés repose sur
  le cache disque, pas sur les moteurs eux-mêmes.

## Reproductibilité

Deux modes, à choisir selon ce qu'on veut vérifier.

**Vérification instantanée.** Une fois les fichiers de sortie en place :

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
tar xzf cache_reference.tar.gz --strip-components=1 -C cache
python -m matrila run
```

Compter 3 à 4 heures. Le goulot n'est pas le réseau, tous les appels sont
servis depuis le cache, mais le parcours Python : les milliers de
vérifications concurrentes, le parsing HTML, l'accès sérialisé au cache
SQLite et l'ordonnancement asyncio.

L'archive de cache est une extraction filtrée du cache de production,
restreinte aux entrées touchant les domaines effectivement évalués. Elle
ne contient pas la requête POST Wikidata unique, qui sera refetchée
automatiquement au premier rejeu, sans impact sur les décisions. La
reproduction est donc fidèle aux décisions près, pas bit à bit.

Tout appel réseau, HTTP, DNS, résultats DDG et Mojeek, passe par un cache
SQLite disque avec TTL infini.

## Installation

Requiert Python 3.11 ou plus.

```
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
```

Le fichier `data/entreprises_exercice_matrila.csv` de ce dépôt est un
placeholder : les données fournies pour l'exercice ne sont pas publiées.
Remplacez-le par le jeu de données réel avant exécution.

## Usage

```
python -m matrila enrich [--limit N]   # étape 0, API Recherche d'Entreprises (DINUM)
python -m matrila run [--limit N]      # pipeline complet en cascade
python -m matrila stats                # répartition + zone grise + gain par tour
python -m matrila stats --with-audit   # + précision calculée depuis les audits annotés
python -m matrila check                # vérification rapide, moins d'une seconde
python -m matrila audit [--force]      # (ré)génère les CSV d'audit
python -m matrila export-cache         # cache réduit rejouable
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
    wikidata.py           G3 : SPARQL bulk unique (P1616 vers P856)
    search.py             G4 : DuckDuckGo, filtrage local par tokens du nom
    aggregators.py        G5 : fiches d'annuaires, extraction du lien externe
    siren_search.py       G6 : SIREN entre guillemets sur le moteur
    _search_engines.py    wrappers DDG + fallback Mojeek

tests/
  test_normalize.py      fonctions pures (~35 cas)
  test_generators.py     G1/G2/G3 hors ligne (mock http)
  test_verify.py         vérificateur, incluant la fixture maisonportelada

DECISIONS.md             journal d'arbitrage, une entrée par choix non évident
data/                    jeu d'entrée (placeholder dans ce dépôt)
out/                     fichiers produits (non versionnés)
```

---

# Partie 2 — Un signal de cession

## Le signal : la holding fraîchement créée par le dirigeant

Quand le dirigeant d'une PME française apparaît, depuis moins de vingt-quatre
mois, comme dirigeant d'une société nouvellement immatriculée dont l'activité
est celle d'une société holding, et dont l'adresse est le plus souvent la
même que celle de la PME, il y a une probabilité élevée qu'une opération sur
le capital soit en préparation.

## Pourquoi j'y crois

La transmission d'une PME française passe presque systématiquement par une
holding, et cette holding existe avant la vente, pas après.

Côté vendeur, le dirigeant qui prépare une cession crée une holding à
laquelle il apporte ses titres avant de vendre, ce qui lui permet de mettre
la plus-value en report d'imposition au titre de l'article 150-0 B ter du
CGI. L'apport doit précéder la cession, sans quoi le mécanisme ne
fonctionne pas : le signal est donc structurellement en avance sur la vente.

Côté repreneur, une reprise avec effet de levier suppose une holding
d'acquisition, immatriculée pendant la négociation, avant tout changement
d'actionnariat visible.

Dans les deux cas, la création de la holding est publique et immatriculée
au registre national des entreprises **plusieurs mois avant** la publication
BODACC de la vente. C'est ce décalage qui fait l'intérêt du signal : le
BODACC est un indicateur retardé, celui-ci est un indicateur avancé sur la
même opération.

Deux propriétés pratiques renforcent le choix. D'abord la source est la même
API publique et gratuite que celle utilisée en partie 1, donc l'intégration
est immédiate et le coût marginal nul. Ensuite le signal est nominatif : il
ne dit pas seulement qu'une opération se prépare, il désigne la personne qui
la prépare, ce qui est directement actionnable pour une prise de contact.

J'ai écarté le signal le plus évident, l'âge du dirigeant approchant la
retraite. Il est réel, mais il est massivement exploité, il ne date pas
l'opération, et il produit un volume ingérable de faux positifs : un
dirigeant de 63 ans peut rester en poste dix ans.

## Extraction automatique

Source : `https://recherche-entreprises.api.gouv.fr`, gratuite, sans clé,
plafonnée à 7 appels par seconde. Le code réutilise la couche HTTP et le
cache disque de la partie 1.

L'algorithme, pour chaque entreprise cible :

1. Récupérer ses dirigeants personnes physiques, ainsi que l'adresse de son
   siège.
2. Pour chaque dirigeant, interroger l'API sur son nom et son prénom afin de
   lister les autres sociétés où il figure comme dirigeant.
3. Ne retenir que celles créées depuis moins de vingt-quatre mois, dont le
   code d'activité correspond à une société holding ou à une activité de
   siège social (64.20Z, 64.30Z, 70.10Z), et qui ne sont pas l'entreprise
   cible elle-même.
4. Marquer l'entreprise cible, avec un score renforcé si la holding partage
   la commune du siège, si sa dénomination reprend celle de la cible ou le
   patronyme du dirigeant, et si sa création est récente.
5. Sortir le SIREN de la holding, sa date de création et son dirigeant comme
   preuve, dans le même format d'`Evidence` que la partie 1.

Comme en partie 1, aucune ligne n'est marquée sans preuve nominative
vérifiable, et l'absence de holding ne vaut pas absence de projet de
cession : le programme ne conclut rien dans ce sens.

Point à vérifier à l'implémentation : le paramètre exact de recherche par
dirigeant dans l'API, dont la documentation évolue.

## Cinq vérifications manuelles

| # | Entreprise cible (SIREN) | Dirigeant | Holding détectée (SIREN) | Créée le | Même commune | Vérifié sur |
|---|---|---|---|---|---|---|
| 1 | 817759558 | Frederic, Paul BUTTIN | 843953357 |  15 décembre 2018 | Oui | Yes |
| 2 | 388237331 | Hubert GARIN | 330527078 | 20 juillet 1965  | Non  | Oui |
| 3 | 301852026 | Christophe, Roger THOMAS | 343294195 | 1 janvier 1988 | Oui | Oui |
| 4 | 404968190 | Charles, Pierre, Jacques, Marie YVON | 883166100 | 1 mai 2020 | Oui | Oui |
| 5 | 493378038 | Catherine JATTEAU (CISTERNE) | 493389670 | 27 novembre 2006 | Oui | Oui |

Méthode : ouvrir la fiche de l'entreprise sur `annuaire-entreprises.data.gouv.fr`,
relever le dirigeant, chercher son nom dans le moteur du même site, et
examiner les autres sociétés où il apparaît. Reporter celles dont
l'activité est une activité de holding et dont l'immatriculation est
récente.

## Ce qui me ferait dire que le signal est faux

Trois tests de réfutation, par ordre de sévérité.

**Le taux de base.** Constituer deux cohortes de PME comparables en taille,
secteur et région, l'une où une holding dirigeant a été créée il y a plus de
vingt-quatre mois, l'autre non, puis mesurer dans chacune la proportion
d'entreprises ayant connu un changement de contrôle dans les vingt-quatre
mois suivants. Si les deux taux sont voisins, le signal ne porte aucune
information et je l'abandonne. C'est le test décisif, et il est faisable
entièrement sur données publiques.

**La confusion patrimoniale.** Une part des holdings créées par des
dirigeants n'a aucun rapport avec une cession : structuration familiale,
détention d'immobilier, optimisation de la rémunération. Si la revue
manuelle d'un échantillon montre que la majorité des holdings détectées sont
de nature purement patrimoniale, notamment des sociétés civiles immobilières
mal classées, le signal est trop bruité pour être livré tel quel.

**L'inversion du sens.** Une holding peut être créée pour organiser une
croissance externe, donc pour **acheter** plutôt que pour vendre. Si les cas
observés penchent majoritairement de ce côté, le signal reste intéressant
mais change complètement de destinataire, et le présenter comme un signal de
cession serait une erreur.

Un quatrième point relève de la limite plutôt que de la réfutation :
l'homonymie sur les noms de dirigeants. Sans identifiant de personne
physique dans les données publiques, deux Jean Martin sont indiscernables.
Cela impose de restreindre le rapprochement par la commune ou le
département, et d'abaisser la confiance en dessous du seuil quand le
patronyme est trop courant.

---

## Ce dont je suis sûr

Je défends sans réserve la séparation des trois états de sortie. `FOUND`,
`ABSTAINED` et `FAILED` existent dans le modèle de données dès le premier
fichier écrit, et ne sont jamais confondus dans la sortie. Une abstention
est un verdict, un échec est un incident, et les additionner fausserait à la
fois le taux de couverture et le taux d'abstention que je publie.

Je défends la définition de la preuve. Retrouver le SIREN sur le domaine
n'est pas une heuristique statistique mais une auto-déclaration légale,
imposée par l'article 6-III de la LCEN. C'est ce qui me permet d'annoncer
une confiance de 0.95 sans mentir, et c'est pourquoi 145 des 178 réponses
reposent sur un identifiant lu sur le site lui-même.

Je défends l'unicité du point de décision. Un seul vérificateur, un seul
barème, un seul seuil, tous dans `config.py`. Quel que soit le générateur
qui a produit un candidat, il subit le même examen. Quand on me demandera
pourquoi tel cas est sorti à 0.4, il n'y aura qu'une seule réponse à donner.

Je défends le cache disque, posé dès la première ligne de code, par lequel
passe chaque appel réseau. Il ne sert pas à aller plus vite, il sert à
pouvoir régler le seuil par vingt itérations au lieu de trois, et il rend
les chiffres publiés reproductibles.

Je défends le test d'intégration bâti sur `maisonportelada.fr`, un cas réel
du jeu de données. Tant qu'il passe, je sais que le programme ne fait
confiance à aucune source tierce.

Je défends deux détails d'implémentation qui rapportent plus qu'ils n'en ont
l'air. L'extraction du sigle depuis les parenthèses de la raison sociale
complète, qui rattrape les PME industrielles dont le domaine est le sigle et
non la dénomination. Et l'exigence d'adjacence entre la voie et le code
postal dans une fenêtre bornée, plus stricte qu'une simple co-présence des
deux, qui écarte les sites de groupe listant plusieurs adresses.

## Ce dont je ne suis pas sûr

Le seuil de 0.75 laisse passer 33 réponses au niveau `address_and_name`,
c'est-à-dire sans identifiant légal. C'est mon incertitude principale et
elle est assumée : je n'ai pas eu le temps de mener l'audit manuel jusqu'au
bout, donc je ne peux pas encore dire si ce niveau mérite d'être conservé.
Les 33 cas sont isolés dans un fichier prévu pour ça. Si leur précision
descend sous 90 %, je relève le seuil à 0.85 et j'accepte de perdre ces
33 lignes de couverture.

La fenêtre d'adjacence de 100 caractères est un chiffre empirique. Il
fonctionne sur les formats de page que j'ai observés, je n'ai pas de raison
théorique de le préférer à 60 ou à 200.

Le générateur par patronyme du dirigeant est né d'un cas frappant, pas d'une
mesure. Je ne connais pas sa contribution propre hors cascade, et il se peut
qu'il ne justifie pas sa place.

Je ne sais pas non plus ce que Mojeek couvre réellement par rapport à
DuckDuckGo. Il joue le rôle de repli, il a débloqué le run complet, mais son
rendement propre n'est pas mesuré.

Deux fragilités techniques enfin. L'extraction des alias depuis les
parenthèses de la raison sociale s'appuie sur un format d'API non
contractuel, qui peut changer sans préavis. Et la liste noire d'agrégateurs
est statique, alors que de nouveaux annuaires SEO apparaissent en
permanence : elle vieillira.

Un dernier point d'inconfort : `looks_parked` est traité en
disqualification, alors que tous les autres drapeaux sont des malus
surmontables. L'asymétrie se justifie, un domaine parqué ne peut pas être un
site officiel, mais elle rompt la logique du reste du barème.

## Une journée de plus

Je terminerais d'abord l'audit manuel des 33 cas `address_and_name`, en
notant pour chacun le motif d'erreur plutôt que le seul verdict, puis je
trancherais le seuil sur la mesure obtenue. Sans taux de précision en face
du taux de couverture, je ne rends que la moitié de l'information, et pas
celle qui compte le plus pour vous.

Je mesurerais ensuite chaque générateur isolément, sans cascade, sur un
échantillon déterministe. La cascade est une optimisation de coût, mais elle
empêche de connaître le rendement propre d'une source : je ne peux
aujourd'hui pas dire lesquelles méritent d'être gardées.

J'implémenterais le générateur OpenStreetMap, mais uniquement sur la
population que j'ai mesurée : 46 des 322 abstentions ont une façade grand
public, dont une vingtaine de boulangeries et une vingtaine de commerces de
quincaillerie et matériaux. C'est la seule population qu'OSM cartographie
vraiment, et c'est aussi celle qui échoue le plus à la vérification par
SIREN, faute de mentions légales conformes. Gain estimé entre 3 et 8
réponses, ce qui l'a fait passer après le reste.

Je renforcerais la vérification en croisant plusieurs adresses
d'établissement plutôt qu'une seule correspondance, ce qui permettrait
probablement de relever le seuil sans perdre de couverture.

Enfin, deux pistes plus lourdes. Un moteur de recherche moins fragile, avec
rotation de sources et backoff long, puisque c'est aujourd'hui le maillon
faible. Et surtout un index inversé construit sur les mentions légales
publiques : plutôt que de chercher le site d'une entreprise puis d'y
vérifier le SIREN, indexer les pages légales du web français par le SIREN
qu'elles publient, et faire une jointure. La partie 1 deviendrait une
recherche exacte au lieu d'une devinette vérifiée.
