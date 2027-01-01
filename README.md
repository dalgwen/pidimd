# pidimd — extinction/réveil intelligents du retroéclairage sur Raspberry Pi OS (labwc/Wayland).

Principe :
  * l'inactivité est détectée par `swayidle` (protocole ext_idle_notifier_v1 supporté par labwc) ;
  * au terme du délai d'inactivité, la luminosité du backlight descend à `dim_level` (défaut 15 %) ;
  * lorsque `dim_level` vaut `0`, toutes les sorties Wayland sont éteintes avec `wlopm --off '*'` au lieu de modifier le backlight ;
  * dès le retour d'activité, la luminosité revient à `active_level` (défaut 100 %) ;
  * une petite API HTTP JSON (locale par défaut) permet de piloter tout ça à distance.

Fichiers :
  ~/.config/pidimd/config.json   configuration (timeout, dim_level, active_level, port, token…)
  ~/.local/state/pidimd/state.json  état persistant (luminosité de référence et écran éteint)

Installation
------------

Sur Raspberry Pi OS avec labwc/Wayland, installer d'abord Python 3.12 ou plus
récent et `swayidle` (par exemple avec le gestionnaire de paquets de la
distribution), puis lancer le script depuis une session du compte qui exécutera
le service. Ce minimum reste disponible par défaut sur Ubuntu 24.04 LTS, tandis
que Debian 13 fournit une version plus récente :

    ./install.sh

Le script installe `pidimd` et `pibright` dans `~/.local/bin`, copie le service
dans `~/.config/systemd/user` et l'active pour l'utilisateur courant. Le modèle
`config.json` est installé dans `~/.config/pidimd/config.json` avec les
permissions `600`, uniquement si aucune configuration ni aucun lien n'y existe
déjà. Ce chemin reste sous `HOME/.config` même si `XDG_CONFIG_HOME` est défini ;
cette variable déplace seulement le service systemd. Il ne modifie pas la
configuration existante, n'installe aucun paquet système et ne change pas les
permissions du rétroéclairage. Pour préparer les fichiers sans démarrer ni
activer le service (par exemple avant l'ouverture de la session utilisateur),
utiliser :

    ./install.sh --no-start

Puis, dans une session utilisateur systemd, recharger et démarrer le service :

    systemctl --user daemon-reload
    systemctl --user enable --now pidimd.service

Vérifier son état avec `systemctl --user status pidimd.service` et les journaux
avec `journalctl --user -u pidimd.service`. Le démon attend l'apparition du
socket Wayland, mais il faut une session labwc/Wayland pour que `swayidle`
détecte l'inactivité. Selon le matériel et la distribution, l'utilisateur peut
également devoir obtenir explicitement le droit d'écrire dans le fichier
`brightness` du rétroéclairage ; le script ne modifie pas ces permissions.
Le niveau `dim_level` peut être réglé avec `pibright dim-level 0`. Cette valeur
nécessite `wlopm` disponible dans le `PATH` du service ; ce programme n'est pas
installé par `install.sh`. Le démon utilise `wlopm --off '*'` pour toutes les
sorties Wayland, puis `wlopm --on '*'` au réveil. Si `wlopm` est absent ou
échoue, la commande `dim`/`undim` signale l'erreur et l'état reste mémorisé pour
permettre une nouvelle tentative. Les autres valeurs de `dim_level` gardent le
réglage de luminosité du backlight. Au réveil, le niveau du backlight est défini
par `active_level` (défaut 100 %), indépendamment de la luminosité enregistrée
avant la veille. Le paramètre `restore_level` des anciennes configurations est
ignoré et supprimé lors de la prochaine modification de configuration. Régler le
niveau actif avec `pibright active-level 80`.

Pour désinstaller, arrêter/désactiver le service et supprimer uniquement les
fichiers installés :

    systemctl --user disable --now pidimd.service
    rm "$HOME/.config/systemd/user/pidimd.service" "$HOME/.local/bin/pidimd" "$HOME/.local/bin/pibright"
    systemctl --user daemon-reload

La configuration dans `~/.config/pidimd` et l'état dans `~/.local/state/pidimd`
ne sont pas supprimés.