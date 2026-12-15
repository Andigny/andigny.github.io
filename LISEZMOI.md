# Mettre Situation Desk en ligne (Render, offre gratuite)

## 1. Déposer les fichiers sur GitHub
1. Crée un compte sur https://github.com si tu n'en as pas.
2. Crée un nouveau dépôt, par exemple `defcon` (privé ou public).
3. Sur la page du dépôt : « uploading an existing file » (ou Add file > Upload files).
4. Glisse les fichiers contenus dans ce dossier, pas le dossier lui-même, puis « Commit changes ».

`render.yaml` et `server.py` doivent être visibles à la racine du dépôt.

## 2. Lancer sur Render
1. Crée un compte sur https://render.com en te connectant avec GitHub.
2. New > Blueprint, puis choisis le dépôt `defcon` (autorise Render à y accéder).
3. Render lit `render.yaml` : vérifie que l'offre indiquée est bien « free », puis valide.
4. Au bout de quelques minutes, l'adresse en `.onrender.com` s'affiche dans le service.

## À savoir
- Sans visite pendant 15 minutes, le site s'endort. La visite suivante prend environ une minute.
- L'adresse est publique : toute personne qui l'a peut ouvrir la page.
- Mode mur 21:9 : ajoute `/#mur` à la fin de l'adresse.
- Pour modifier le site, remplace le fichier sur GitHub : Render redéploie tout seul.
- Nouvelle chaîne TV dans `index.html` : ajoute aussi son nom YouTube dans `LIVE_HANDLES` (`server.py`).

## Tester sur ton PC avant
`python server.py` dans ce dossier, puis http://localhost:8000
(arrête d'abord l'ancienne version, qui utilise le même port).
