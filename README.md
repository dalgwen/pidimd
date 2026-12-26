# pidimd — extinction/réveil intelligents du retroéclairage sur Raspberry Pi OS (labwc/Wayland).

Principe :
  * l'inactivité est détectée par `swayidle` (protocole ext_idle_notifier_v1 supporté par labwc) ;
  * au terme du délai d'inactivité, la luminosité du backlight descend à `dim_level` (défaut 15 %) ;
  * dès le retour d'activité, la luminosité d'avant est restaurée ;
  * une petite API HTTP JSON (locale par défaut) permet de piloter tout ça à distance.

Fichiers :
  ~/.config/pidimd/config.json   configuration (timeout, dim_level, port, token…)
  ~/.local/state/pidimd/state.json  état persistant (luminosité de référence)