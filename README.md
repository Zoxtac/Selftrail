# Selftrail

PWA de journal de voyage auto-hébergée dans un LXC Proxmox, utilisée sur iPhone (écran d'accueil). Journal par jour (étapes, ressenti, météo, activités, dépenses, réservations), photos depuis Immich, carte, fonctionnement hors ligne avec synchronisation, export PDF personnalisable.

**Version actuelle : 1.0.3** · Site de présentation : [zoxtac.github.io/Selftrail-web](https://zoxtac.github.io/Selftrail-web/)

## Structure

```
app/                     Code de l'application
  main.py                API FastAPI, synchro, relais Immich, mise à jour
  export_pdf.py          Export PDF du journal
  pdf_fonts.py           Catalogue des polices et options du PDF
  index.html, sw.js      Interface PWA et service worker
  i18n/                  Traductions (une langue par fichier)
  static/                Leaflet, pdf.js et icônes PWA
install-journal.sh       Installation / mise à jour dans le LXC
update-selftrail.sh      Script root de mise à jour depuis l'application
requirements.txt         Dépendances Python
```

## Ressources du LXC

Debian 12+ non privilégié : 1 cœur, 1 Go de RAM (swap 256 Mo), 5 Go de disque, IP fixe. Les photos restent dans Immich ; seuls la base, les couvertures et les documents de réservation sont stockés dans `/opt/carnets-de-voyage/data/` (à inclure dans les sauvegardes Proxmox).

## Installation

```bash
apt-get update && apt-get install -y git
git clone --branch v1.0.3 --depth 1 https://github.com/Zoxtac/Selftrail.git && cd Selftrail
sudo ./install-journal.sh
```

Le script demande :

| Information | Rôle | Défaut |
| --- | --- | --- |
| URL Immich | Serveur Immich (ex. `http://adresse-immich:2283`) | — |
| Clé API Immich | Générée dans Immich (Paramètres du compte > Clés API) | — |
| Nom de domaine | Utilisé pour HTTPS (obligatoire) | — |
| Adresse IP | IP du conteneur (obligatoire) | — |
| Installer nginx | Reverse proxy HTTPS (`oui` / `non`) | `oui` |
| Certificat HTTPS | `generer` : auto-signé de 100 ans ; `existant` : certificat à placer dans `/opt/carnets-de-voyage/certs/` (`server.crt`, `server.key`) | `generer` |

Il installe nginx, Python, les polices, le service `carnets-de-voyage` et le service de mise à jour. Tout est sous `/opt/carnets-de-voyage` (`.env`, `data/`, `certs/`).

Mode non interactif : fournir ces informations en variables `DOMAIN`, `SERVER_IP`, `IMMICH_URL`, `IMMICH_API_KEY`, `INSTALL_NGINX`, `CERT_MODE`.

**Clé API Immich** : créer une clé avec uniquement `asset.read` et `asset.view` (lecture seule).

**Après l'installation (une fois)** :
1. DNS : faire pointer le domaine vers l'IP du conteneur.
2. Installer le certificat sur le téléphone (mode auto-signé) : ouvrir `https://<ip>/certificat.crt`, installer le profil, puis l'approuver (iPhone : Réglages > Général > Informations > Réglages des certificats de confiance).
3. Ouvrir `https://<domaine>/voyages`, puis Partager > Sur l'écran d'accueil (iPhone) ou Installer l'application (Android). Si l'icône reste grise, refaire le raccourci une fois le certificat approuvé.

## Mise à jour

Le serveur consulte les releases GitHub une fois par jour. À l'ouverture de l'application, une fenêtre signale une nouvelle version (« Plus tard » la repousse) et une bulle « ! » apparaît dans le menu ☰ > **Mise à jour**, où le bouton « Rechercher une mise à jour » force la vérification. La sauvegarde est téléchargée d'abord, puis le serveur se met à jour et la page se recharge. En cas d'échec, l'ancienne version est remise en place ; la base est copiée dans `data/backups/` avant chaque mise à jour.

Pour activer ce service sur une installation existante, relancer une fois `git pull && sudo ./install-journal.sh` (réglages et données conservés).

## Sauvegarde et restauration

Menu ☰ > **Sauvegarde** : téléchargement d'un `.zip` (base + photos de réservations ; les photos Immich restent sur Immich) ou restauration d'un fichier, qui **remplace** toutes les données actuelles.

## Réglages

Menu ☰ > **Réglages** : langue (FR, EN, ES, DE, IT, PT), température (°C/°F) et format de l'heure, partagés entre les appareils.

## Export PDF

Bouton « Exporter en PDF » d'un voyage : police, contenu (voyage, jour ou bilan), taille et couleur du texte. Couverture du livre en pleine page, itinéraire, une page par étape, réservations et bilan. Les photos de chaque étape se réordonnent avec ◀ ▶ : les 4 premières sont reprises dans le PDF.

## Notes

- L'application n'a pas d'authentification : la garder sur le réseau local.
- Logs : `journalctl -u carnets-de-voyage -f`. Configuration : `/opt/carnets-de-voyage/.env`.
- Licences : polices SIL OFL, pdf.js Apache-2.0.
