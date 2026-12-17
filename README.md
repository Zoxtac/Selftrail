# Selftrail

PWA de journal de voyage (FastAPI + SQLite + JavaScript natif), auto-hébergée dans un LXC Proxmox et utilisée sur iPhone en raccourci d'écran d'accueil.

Saisie hors-ligne avec synchronisation, journal organisé par jour (étapes avec ressenti, météo et température, lieux, activités, dépenses), photos depuis Immich, recherche de lieu par nom de ville (OpenStreetMap Nominatim, connexion requise ; hors-ligne : carte ou GPS), factures et documents de réservation stockés localement, export PDF personnalisable.

## Structure

```
app/                     Code de l'application
  main.py                API FastAPI, synchro, relais Immich
  export_pdf.py          Export PDF du journal
  pdf_fonts.py           Catalogue des polices/options du PDF et téléchargement des polices
  index.html, sw.js      Interface PWA et service worker
  static/                Leaflet, pdf.js et icônes PWA (icons/ : 180/192/512 px)
install-journal.sh       Installation / mise à jour dans le LXC
update-selftrail.sh      Script root de mise à jour depuis l'application (installé par install-journal.sh)
requirements.txt         Dépendances Python
```

Les données (`voyages.db`, `booking_photos/`) ne sont jamais versionnées (voir `.gitignore`).

## Ressources recommandées pour le LXC

Conteneur le plus léger possible : Debian (modèle `debian-12-standard` ou plus récent), non privilégié.


| Ressource       | Valeur minimale      | Remarque                                                                                  |
| --------------- | -------------------- | ----------------------------------------------------------------------------------------- |
| CPU             | 1 cœurs             | Marge pour l'export PDF et le traitement des images à l'envoi                            |
| RAM             | 1 Go (swap 256 Mo)   | nginx + uvicorn + SQLite, avec marge pour l'export PDF et le traitement de grosses images |
| Disque (rootfs) | 5 Go                 | ~1 Go pour Debian, nginx, Python et dépendances, le reste pour les données              |
| Réseau         | 1 interface, IP fixe | Requise par le script d'installation                                                      |

Dimensionnement du disque (estimations, à ajuster à l'usage) :

- Stockés dans le LXC (`/opt/carnets-de-voyage/data/`) : base SQLite, couvertures, factures et documents de réservation.
- Images réduites à 1600 px max et converties en WebP (qualité 70) à l'envoi ; PDF conservés tels quels, donc leur taille d'origine compte.
- Les photos du journal restent dans Immich : seules des miniatures/aperçus sont relayés à la demande, rien n'est copié dans le LXC. Les sélecteurs de photos (« du jour », « récentes », couverture) chargent 100 photos par page, avec un bouton « Charger plus de photos » pour afficher la suite.
- Prévoir donc : 1 Go (système) + ~10 Mo de polices + taille des factures/documents/couvertures ; les 5 Go minimum laissent environ 4 Go pour les données. Le disque d'un LXC Proxmox s'agrandit à chaud (`pct resize <id> rootfs +2G`).
- Le disque du serveur Immich est indépendant : il doit être dimensionné séparément pour la bibliothèque de photos.
- Sauvegarde : `data/` (dont `voyages.db`) est à inclure dans les sauvegardes Proxmox du conteneur.

## Installation dans le LXC (Debian/Ubuntu)

```bash
apt-get update && apt-get install -y git
git clone <url-du-depot> selftrail
cd selftrail
sudo ./install-journal.sh
```

Le script demande :


| Variable        | Rôle                                                      | Défaut |
| --------------- | ---------------------------------------------------------- | ------- |
| URL Immich      | Serveur Immich (ex.`http://adresse-immich:2283`)           | —      |
| Clé API Immich | Générée dans Immich (Paramètres du compte > Clés API) | —      |
| Nom de domaine  | Utilisé pour HTTPS (obligatoire)                          | —      |
| Adresse IP      | IP du conteneur (obligatoire)                              | —      |
| Certificat HTTPS | `generer` : certificat auto-signé de 100 ans ; `existant` : utiliser son propre certificat, à placer dans `/opt/carnets-de-voyage/certs/server.crt` (certificat + chaîne) et `server.key` (clé privée) ; le script affiche cet emplacement et vérifie les fichiers. Mémorisé dans le `.env` (`CERT_MODE`) ; uniquement avec nginx | `generer` |

### Clé API Immich (moindre privilège)

L'application n'utilise que la lecture : recherche d'images (`POST /api/search/metadata`) et miniatures/aperçus (`GET /api/assets/{id}/thumbnail`). Dans Immich (Paramètres du compte > Clés API), créer une clé avec uniquement ces deux permissions, et rien d'autre (pas de « Tous ») :


| Permission   | Usage                               |
| ------------ | ----------------------------------- |
| `asset.read` | Lister les photos d'une date        |
| `asset.view` | Afficher les miniatures et aperçus |

Aucune permission d'écriture, de téléchargement de l'original (`asset.download`) ni de suppression n'est nécessaire. Si une clé est compromise, elle ne permet que de consulter les photos du compte qui l'a créée.

Il installe nginx, Python et les dépendances, génère un certificat auto-signé de 100 ans, crée le service systemd `carnets-de-voyage` et vérifie que l'application répond en HTTPS.
Tout est sous `/opt/carnets-de-voyage` (code, `.env`, `data/`, `fonts/`, `certs/`).

### Mise à jour

```bash
cd selftrail && git pull && sudo ./install-journal.sh
```

La configuration, les données et le certificat sont conservés (Entrée pour garder les valeurs actuelles).
Si le domaine ou l'IP change, ajouter `--force-cert` pour régénérer le certificat (mode `generer` uniquement).

### Mise à jour depuis l'application

Menu ☰ > **Mise à jour**. L'application interroge la dernière **release GitHub** du dépôt `Zoxtac/Selftrail` (au démarrage, puis toutes les 6 h ; connexion nécessaire). Si une version plus récente existe, une pastille rouge apparaît sur l'entrée du menu et une fenêtre l'annonce (une seule fois par version).

1. **Télécharger la sauvegarde** : le même fichier que Menu ☰ > Sauvegarde est téléchargé dans le navigateur. Le bouton de mise à jour n'est actif qu'après ce téléchargement.
2. **Mettre à jour maintenant** : le serveur télécharge la release, remplace le code, redémarre le service, puis la page se recharge automatiquement.

Sécurité : le service web reste sans droits root. Il dépose seulement un fichier `update-request` dans `data/` ; une unité systemd root (`carnets-de-voyage-update.path`) lance alors `/opt/carnets-de-voyage/update.sh`, qui **relit lui-même** la dernière release (le contenu du fichier est ignoré), n'accepte qu'un tag `vX.Y.Z` du dépôt ci-dessus et télécharge l'archive en HTTPS. Les données, `.env`, certificats et polices ne sont pas touchés.

Filets de sécurité : copie de la base avant remplacement dans `data/backups/avant-maj-<version>-<date>.db` (les 5 dernières sont conservées) ; si les dépendances ne s'installent pas ou si le service ne répond plus après le redémarrage, l'ancienne version est remise en place automatiquement. Le service de mise à jour est installé par `install-journal.sh` : lancer une fois `git pull && sudo ./install-journal.sh` pour l'activer sur une installation existante. Le script d'installation (nginx, certificats, unités systemd) n'est pas rejoué par une mise à jour depuis l'application : relancer `install-journal.sh` si une release l'indique.

La version affichée est celle du fichier `app/VERSION`, mise à jour automatiquement par le script à partir du tag de la release.

### Mode non interactif

```bash
sudo DOMAIN=journal.exemple.lan SERVER_IP=192.0.2.10 IMMICH_URL=http://adresse-immich:2283 IMMICH_API_KEY=xxx INSTALL_NGINX=oui CERT_MODE=generer ./install-journal.sh
```

Variables disponibles en mode non interactif :
- `DOMAIN`, `SERVER_IP`, `IMMICH_URL`, `IMMICH_API_KEY` (obligatoires)
- `INSTALL_NGINX` : `oui` ou `non` (défaut : `oui`)
- `CERT_MODE` : `generer` ou `existant` (défaut : `generer` ; uniquement avec `INSTALL_NGINX=oui`)
- `CERT_DAYS` : nombre de jours de validité du certificat auto-signé (défaut : 36525 ≈ 100 ans)

### Après l'installation (une seule fois)

1. DNS : faire pointer le domaine vers l'IP du conteneur.
2. **Mode certificat auto-signé (`generer`)** : iPhone : ouvrir `https://<ip>/certificat.crt` dans Safari, installer le profil, puis l'activer dans Réglages > Général > Informations > Réglages des certificats de confiance.
   **Mode certificat existant (`existant`)** : installation sur le téléphone nécessaire uniquement si l'autorité n'est pas publique.
   Android (tous les modes) : ouvrir `https://<ip>/certificat.crt`, puis Paramètres > Sécurité > Plus de paramètres > Chiffrement et identifiants > Installer un certificat > Certificat d'autorité de certification (le chemin varie selon la marque).
3. Ouvrir `https://<domaine>/voyages` (Safari sur iPhone, Chrome sur Android), puis Partager > Sur l'écran d'accueil (iPhone) ou menu ⋮ > Installer l'application (Android).

**Icône générique (lettre grise) sur l'écran d'accueil** : le téléphone télécharge l'icône séparément de la page, et refuse de le faire tant que le certificat n'est pas installé et approuvé. Installer le certificat (étape 2), supprimer l'ancien raccourci, puis le recréer.

Logs : `journalctl -u carnets-de-voyage -f`. Configuration : `/opt/carnets-de-voyage/.env` (puis `systemctl restart carnets-de-voyage`).

## Sauvegarde et restauration

Menu ☰ > **Sauvegarde** (sous Réglages). Connexion au serveur nécessaire.

- **Télécharger une sauvegarde** : le navigateur télécharge `selftrail-sauvegarde-AAAA-MM-JJ.zip`, qui contient :
  - `voyages.db` : copie cohérente de la base (voyages, étapes, jours, activités, réservations, dépenses, réglages), prise sans arrêter l'application ;
  - `booking_photos/` : photos de réservations, factures et couvertures importées ;
  - `manifest.json` : application, format et date de la sauvegarde.

  Les photos Immich ne sont pas copiées (seules leurs références le sont) : elles restent sur le serveur Immich.
- **Restaurer une sauvegarde** : choisir un fichier `.zip`, puis confirmer. Toutes les données actuelles sont **remplacées** (pas de fusion). Les modifications hors ligne pas encore envoyées sont signalées puis perdues ; le cache local de l'appareil est rechargé, les autres appareils se mettent à jour à leur prochaine synchronisation.

Contrôles avant tout remplacement : seuls `manifest.json`, `voyages.db` et `booking_photos/<fichier>` sont acceptés (aucun chemin hors du dossier), archive limitée à 1 Go et à 2 Go une fois décompressée, base vérifiée (`PRAGMA integrity_check` et tables Selftrail présentes). Une sauvegarde d'une version antérieure est mise à niveau automatiquement.

**Copie de secours** : avant chaque restauration, l'état actuel est conservé dans `voyages.db.avant-restauration` et `booking_photos/.avant-restauration/` (dans `/opt/carnets-de-voyage/data`, remplacée à chaque restauration). Pour revenir en arrière : arrêter le service, remettre ces fichiers à leur place, puis redémarrer.

nginx accepte jusqu'à 1 Go et 10 minutes de traitement pour `/api/backup` et `/api/restore` (25 Mo pour le reste) ; une installation existante prend ce réglage à la mise à jour.

L'application n'a pas d'authentification : quiconque y accède peut télécharger ou restaurer les données. Garder l'accès limité au réseau local (ou protégé en amont).

## Journal par jour

Le ruban de l'onglet **Journal** liste les jours du voyage (période du voyage + toute date ayant une étape ou une activité). « Tous » affiche toutes les étapes (réordonnables) ; un jour n'affiche que ses étapes, il n'y a plus de fiche de description du jour (titre, récit, température : seules les étapes se renseignent) :

- **Étapes (lieux)** de ce jour (la **température** se saisit par étape et s'affiche en texte après la date du lieu, par ex. « Le Haillan · 2 déc. 2026, 7°C » ; il suffit de saisir le nombre, « °C » est ajouté automatiquement (idem dans le PDF), et l'heure d'une nouvelle étape est préremplie avec l'heure actuelle, modifiable) : heure et type de lieu (étape, visite, restaurant, point de vue, hébergement), photos Immich (un clic ouvre la visionneuse : flèches, balayage ou touches ←/→ pour passer d'une photo à l'autre de l'étape, ✕ ou Échap pour fermer), ressenti et météo. Le bouton « Modifier » d'une étape ouvre une fenêtre pour changer ses informations, ses photos, et gérer ses activités et les dépenses du jour.
- **Activités** : propres à chaque étape (heure, intitulé, catégorie : visite, balade, gastronomie, culture, détente, trajet). Elles s'ajoutent uniquement depuis la fenêtre de l'étape, s'affichent sous celle-ci et sont supprimées avec elle. Les activités créées avant cette règle sont rattachées à la première étape de leur jour ; celles d'un jour sans étape ne sont plus affichées.
- **Dépenses de l'étape** : propres à chaque étape (libellé, montant, catégorie), ajoutées depuis la fenêtre de l'étape et affichées proprement sous celle-ci avec le total de l'étape. L'onglet **Budget** en donne le récapitulatif par jour (total du jour, puis liste des dépenses, avec l'étape concernée). Les dépenses existantes sont rattachées à la première étape de leur jour ; une dépense saisie dans l'onglet Budget reste « hors étape ».

Les étapes ne peuvent être créées que dans la période du voyage (si le voyage a des dates de début et de fin) : le sélecteur de date de l'étape est borné et l'enregistrement est refusé hors période. L'onglet **Carte** sert uniquement à ajouter des étapes ; leur modification se fait depuis le Journal. Le lieu se choisit par clic sur la carte, recherche par nom ou « Ma position actuelle » : les champs latitude/longitude ne sont plus affichés (ils restent enregistrés en interne).
  - **Position GPS / clic sur la carte** : le champ Lieu est rempli automatiquement avec la rue et la ville (géocodage inverse OpenStreetMap/Nominatim, langue des Réglages ; hors ligne : coordonnées ; un nom saisi à la main n'est jamais écrasé par le GPS).

Chaque jour est identifié par sa date (un seul enregistrement par voyage et par date). Les jours, activités et dépenses se synchronisent hors-ligne comme le reste. Le **Bilan** compte jours écrits, activités, étapes, distance, photos, ressentis et météo par jour. Le **PDF** garde la couverture, la carte de l'itinéraire, les réservations et le bilan final, et produit **une page par étape** dans un style « carnet » ludique : fond de toutes les pages dans la couleur pastel dominante de la photo de couverture (couleur d'accent adoucie sans couverture), cadres arrondis avec étiquettes, lignes pointillées. Chaque étape commence par un cartouche de titre (pastille numérotée, silhouettes en arrière-plan) au-dessus de la date et du lieu (avec heure et température), puis « Ce qu'on a fait » (récit sur lignes), météo (pictos) et ressenti, « On a vu » (activités de l'étape) et jusqu'à **4 photos** entières (jamais recadrées, la grille s'adapte au format des photos).

Les données existantes restent valides : les anciennes fiches de jour (titre, récit) restent en base et dans le PDF, mais ne sont plus modifiables dans l'interface.

**Page d'accueil** : une bibliothèque où chaque voyage est un livre posé sur une étagère (couverture photo, ou couverture « toile » colorée avec emoji, marque-page, statut À venir / En cours / Terminé, nombre d'étapes sur chaque couverture), avec le total de voyages (le nom de l'application n'est pas répété sur les livres). L'icône Selftrail est affichée à côté du titre et sert de favicon (ordinateur) et d'icône PWA (iPhone).

## Charte graphique, polices et export PDF

L'interface reprend la charte Selftrail : papier aquarelle, encre, terracotta / sauge / azur / ocre, photos en polaroïds, épingles de carte. Navigation par barre d'onglets (5 onglets sur une page de voyage) : **Carte** (ajout d'étapes), **Journal** (ruban de jours, étapes, activités, dépenses), **Réservations**, **Budget**, **Bilan**. Sur une page de voyage, la barre du haut affiche au centre le titre du voyage et, en dessous en plus petit, ses dates et sa durée en jours, entre le bouton « ‹ Voyages » et le menu ; les pages Réglages et Sauvegarde reprennent cette barre (titre centré, même taille). Les réglages et la sauvegarde sont accessibles via le menu ☰ en haut à droite de toutes les pages.

### Réglages (langue, température, heure)

Les **Réglages** proposent trois choix, enregistrés sur le serveur et donc partagés entre les appareils (ils sont aussi mémorisés localement pour fonctionner hors-ligne). Accessibles via le bouton ☰ (menu hamburger) en haut à droite :

- **Langue** : Français (par défaut), English, Español, Deutsch, Italiano, Português. Elle s'applique à l'interface, aux dates et au PDF. Le français est la langue source : les traductions sont dans `app/i18n/<langue>.json` (clé = texte français) ; un texte absent reste en français. Les contenus saisis (titres, notes, lieux) ne sont pas traduits. Après un changement, l'application recharge la page et reste sur la page Réglages.
- **Température** : °C (par défaut) ou °F. La valeur est toujours enregistrée en °C ; seuls l'affichage, la saisie et le PDF changent d'unité. Après un changement, l'application recharge la page et reste sur la page Réglages.
- **Heure** : format français (14:30) ou anglais (2:30 PM), dans l'application et dans le PDF ; en format anglais, la saisie de l'heure d'une étape ou d'une activité se fait en 12 h avec un sélecteur AM/PM. Après un changement, l'application recharge la page et reste sur la page Réglages.

API : `GET/PUT /api/settings`, `GET /api/i18n/{langue}.js`. L'export PDF accepte `lang`, `unit` et `time_format` (par défaut : réglages du serveur).

- Ressenti : joyeux, émerveillé, aventurier, paisible, gourmand, fatigué mais comblé. Météo : ensoleillé, éclaircies, nuageux, pluie, venté, orage. Les anciennes valeurs sont migrées (ex. triste/colère → « fatigué mais comblé », neige/brouillard → « nuageux »).
- Six combinaisons de polices disponibles pour le PDF (Moderne, Patrick Hand, Éditorial Poétique, Manuscrit d'Explorateur, Calligraphie Souvenir, Revue de Voyage), choisies dans le menu d'export. L'application elle-même utilise uniquement « Moderne ».
- Le bouton « ＋ Nouveau voyage » de la page d'accueil est fixé en bas au centre de l'écran.
- Le bouton « Supprimer » d'un voyage ouvre une fenêtre de confirmation **centrée à l'écran**, aux couleurs de l'application : il faut **retaper le titre du voyage** pour activer « Supprimer définitivement », afin d'éviter toute suppression accidentelle.
- Le bouton « Exporter en PDF » ouvre une fenêtre : police (nom, description et phrase d'exemple dans la police), contenu à inclure (tout le voyage, jour sélectionné seul, bilan seul), taille du texte (avec exemple) et couleur du texte. La police choisie s'applique à tout le PDF, récits compris. Le PDF complet contient une couverture pleine page reprenant celle du livre sur l'étagère (photo choisie, ou à défaut la couverture « toile » générée avec ses couleurs, son liseré cousu, son emoji et son ruban) et une carte de titre « scotchée », l'itinéraire, une page par étape (titre, date, lieu, récit, météo, ressenti, activités, jusqu'à 4 photos en polaroïd légèrement inclinés avec ruban adhésif), les pages **Réservations** (type, fournisseur, date, référence, adresse, notes, image jointe ; les PDF joints ne sont pas inclus), une page de bilan et les numéros de page. Le paramètre d'API correspondant est `scope=full|day|summary` (avec `day=AAAA-MM-JJ`). Les choix de police, taille et couleur sont mémorisés sur l'appareil. Une fois le PDF généré, une **visionneuse PDF intégrée** (pdf.js embarqué dans `app/static/pdfjs`) l'affiche avec les boutons ✕/Fermer, navigation au clavier (Échap, retour du navigateur) et options Télécharger/Partager. La visionneuse offre aussi un zoom ajustable (−/+, 50 % à 400 %), bouton 100 %, pincement à deux doigts, et raccourcis clavier + − 0 ; elle s'applique aussi aux PDF joints aux réservations et aux factures de dépenses.
- Les polices sont téléchargées à l'installation dans `/opt/carnets-de-voyage/fonts/` (~10 Mo) puis servies localement (`/api/fonts.css`) : aucun CDN, l'application reste utilisable hors-ligne une fois les polices mises en cache.
  - Plus Jakarta Sans, Playfair Display, Lora, Caveat, Dancing Script, Patrick Hand : licence SIL OFL, depuis `raw.githubusercontent.com/google/fonts`. Ce sont des polices variables : en PDF, le gras reprend la graisse normale.
  - Les textes de licence OFL officiels sont téléchargés avec les polices (installation et mise à jour, le dossier fonts/ n'étant pas versionné dans git) dans `fonts/<police>/OFL.txt` et `fonts/OFL-NotoEmoji.txt`. L'OFL autorise l'usage, l'intégration (y compris dans un PDF), la copie et la redistribution, y compris commerciale, à condition de conserver la licence avec les polices et de ne pas vendre les polices seules.
  - Noto Emoji : icônes de ressenti et de météo dans le PDF, monochromes, licence OFL.
  - pdf.js (3.11.174) : visionneuse PDF embarquée, licence Apache-2.0, pour l'aperçu interactif des PDF générés.
- Le PDF contient une page d'itinéraire : le serveur télécharge alors les tuiles de carte OpenStreetMap (accès Internet sortant requis à l'export). Sans accès, la page est générée sur fond uni, sans fond de carte.
- Si `env: 'bash\r': No such file or directory` apparaît, le script a des fins de ligne Windows (CRLF) : `sed -i 's/\r$//' install-journal.sh`. Le dépôt force désormais LF pour les `.sh` (`.gitattributes`).
- Le LXC doit pouvoir joindre GitHub pendant l'installation (téléchargement des polices). En cas d'échec, l'installation continue : le PDF utilise les polices intégrées (Times/Helvetica), l'interface retombe sur les polices système et les icônes sont omises dans le PDF. Relancer `sudo ./install-journal.sh` (ou `python app/pdf_fonts.py` avec `FONTS_DIR` défini) pour réessayer ; les fichiers déjà présents ne sont pas retéléchargés.

