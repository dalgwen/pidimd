#!/usr/bin/env bash
set -euo pipefail

usage() {
    printf 'Usage: %s [--no-start]\n' "${0##*/}"
}

start_service=true
case $# in
    0) ;;
    1)
        if [[ $1 == --no-start ]]; then
            start_service=false
        elif [[ $1 == --help || $1 == -h ]]; then
            usage
            exit 0
        else
            usage >&2
            exit 2
        fi
        ;;
    *)
        usage >&2
        exit 2
        ;;
esac

if (( EUID == 0 )); then
    printf 'Erreur : lancez ce script avec le compte utilisateur qui exécutera pidimd, pas avec root ou sudo.\n' >&2
    exit 1
fi

if [[ -z ${HOME:-} || ! -d $HOME ]]; then
    printf 'Erreur : HOME doit désigner un répertoire existant.\n' >&2
    exit 1
fi

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
for source in "$script_dir/pidimd.py" "$script_dir/pibright.py" "$script_dir/pidimd.service" "$script_dir/config.json"; do
    if [[ ! -f $source ]]; then
        printf 'Erreur : fichier requis introuvable : %s\n' "$source" >&2
        exit 1
    fi
done

if ! command -v python3 >/dev/null 2>&1; then
    printf 'Erreur : Python 3.12 ou plus récent est requis.\n' >&2
    exit 1
fi
if ! python3 -c 'import sys; raise SystemExit(sys.version_info < (3, 12))'; then
    printf 'Erreur : Python 3.12 ou plus récent est requis.\n' >&2
    exit 1
fi
if ! command -v swayidle >/dev/null 2>&1; then
    printf 'Erreur : swayidle est requis ; installez-le avec le gestionnaire de paquets de votre distribution.\n' >&2
    exit 1
fi

if [[ $start_service == true ]]; then
    if ! command -v systemctl >/dev/null 2>&1; then
        printf 'Erreur : systemctl est introuvable ; utilisez --no-start pour préparer les fichiers.\n' >&2
        exit 1
    fi
    if ! systemctl --user show-environment >/dev/null 2>&1; then
        printf 'Erreur : le gestionnaire systemd utilisateur est indisponible ; relancez dans une session utilisateur ou utilisez --no-start.\n' >&2
        exit 1
    fi
fi

bin_dir="$HOME/.local/bin"
config_dir="$HOME/.config/pidimd"
config_path="$config_dir/config.json"
config_home=${XDG_CONFIG_HOME:-"$HOME/.config"}
service_dir="$config_home/systemd/user"
mkdir -p -- "$bin_dir" "$config_dir" "$service_dir"
install -m 755 -- "$script_dir/pidimd.py" "$bin_dir/pidimd"
install -m 755 -- "$script_dir/pibright.py" "$bin_dir/pibright"
install -m 644 -- "$script_dir/pidimd.service" "$service_dir/pidimd.service"
if [[ ! -e $config_path && ! -L $config_path ]]; then
    install -m 600 -- "$script_dir/config.json" "$config_path"
fi

if [[ $start_service == true ]]; then
    systemctl --user daemon-reload
    systemctl --user enable pidimd.service
    systemctl --user restart pidimd.service
    printf 'pidimd est installé, activé et démarré.\n'
else
    printf 'Fichiers installés. Pour activer le service dans une session systemd utilisateur : systemctl --user daemon-reload && systemctl --user enable --now pidimd.service\n'
fi