#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
INSTALL_ROOT=/opt/eltex-sw-plg01-manager
PACKAGE_DIR=${INSTALL_ROOT}/eltex_sw_plg01_manager
TOOLS_DIR=${INSTALL_ROOT}/tools
VENV_DIR=${INSTALL_ROOT}/.venv
CONFIG_DIR=/etc/eltex-sw-plg01-manager
CONFIG_FILE=${CONFIG_DIR}/config.toml
SERVICE_FILE=/etc/systemd/system/eltex-sw-plg01-manager.service
SERVICE_USER=eltex-plug-manager

install_file() {
    local owner=$1
    local group=$2
    local mode=$3
    local source=$4
    local destination=$5

    if [[ -e ${destination} && ${source} -ef ${destination} ]]; then
        chown "${owner}:${group}" "${destination}"
        chmod "${mode}" "${destination}"
        return
    fi
    install -o "${owner}" -g "${group}" -m "${mode}" \
        "${source}" "${destination}"
}

usage() {
    echo "Usage: sudo $0 [--config /path/to/config.toml] [--start]"
}

SOURCE_CONFIG=
START_SERVICE=0
while (($#)); do
    case "$1" in
        --config)
            if (($# < 2)); then
                usage >&2
                exit 2
            fi
            SOURCE_CONFIG=$2
            shift 2
            ;;
        --start)
            START_SERVICE=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            usage >&2
            exit 2
            ;;
    esac
done

if ((EUID != 0)); then
    echo "This installer must be run as root (use sudo)." >&2
    exit 1
fi
if [[ -n ${SOURCE_CONFIG} && ! -f ${SOURCE_CONFIG} ]]; then
    echo "Configuration file not found: ${SOURCE_CONFIG}" >&2
    exit 1
fi
if ! command -v python3 >/dev/null; then
    echo "Python 3.11 or newer is required." >&2
    exit 1
fi
python3 -c 'import sys; raise SystemExit(sys.version_info < (3, 11))' || {
    echo "Python 3.11 or newer is required." >&2
    exit 1
}
if ! command -v systemctl >/dev/null; then
    echo "systemd is required." >&2
    exit 1
fi
if ! python3 -m venv --help >/dev/null 2>&1; then
    echo "Python venv support is required (install python3-venv)." >&2
    exit 1
fi

if ! getent passwd "${SERVICE_USER}" >/dev/null; then
    useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin "${SERVICE_USER}"
fi

install -d -o root -g root -m 0755 \
    "${INSTALL_ROOT}" "${PACKAGE_DIR}" "${TOOLS_DIR}"
python3 -m venv "${VENV_DIR}"
"${VENV_DIR}/bin/python3" -m pip install \
    --disable-pip-version-check \
    --upgrade \
    --requirement "${SCRIPT_DIR}/requirements.txt"
install_file root root 0755 \
    "${SCRIPT_DIR}/eltex_sw_plg01_configurator.py" \
    "${INSTALL_ROOT}/eltex_sw_plg01_configurator.py"
install_file root root 0755 \
    "${SCRIPT_DIR}/tools/plgreg.py" \
    "${TOOLS_DIR}/plgreg.py"
for source in \
    __init__.py __main__.py config.py discovery.py http_server.py model.py \
    mqtt.py prometheus.py server.py README.md config.example.toml \
    requirements.txt; do
    install_file root root 0644 \
        "${SCRIPT_DIR}/${source}" "${PACKAGE_DIR}/${source}"
done

install -d -o root -g "${SERVICE_USER}" -m 0750 "${CONFIG_DIR}"
if [[ -n ${SOURCE_CONFIG} ]]; then
    install_file root "${SERVICE_USER}" 0640 \
        "${SOURCE_CONFIG}" "${CONFIG_FILE}"
elif [[ ! -e ${CONFIG_FILE} ]]; then
    install_file root "${SERVICE_USER}" 0640 \
        "${SCRIPT_DIR}/config.example.toml" "${CONFIG_FILE}"
fi
install_file root root 0644 \
    "${SCRIPT_DIR}/systemd/eltex-sw-plg01-manager.service" "${SERVICE_FILE}"

cd "${INSTALL_ROOT}"
if [[ -f ${CONFIG_DIR}/environment ]]; then
    set -a
    # The root-owned file uses the same simple KEY=VALUE syntax as systemd.
    # shellcheck disable=SC1091
    source "${CONFIG_DIR}/environment"
    set +a
fi
"${VENV_DIR}/bin/python3" -m eltex_sw_plg01_manager \
    --config "${CONFIG_FILE}" \
    --check-config
systemctl daemon-reload
systemctl enable eltex-sw-plg01-manager.service

if ((START_SERVICE)); then
    systemctl restart eltex-sw-plg01-manager.service
    systemctl --no-pager --full status eltex-sw-plg01-manager.service || true
else
    echo
    echo "Installed successfully. Review ${CONFIG_FILE}, then start with:"
    echo "  sudo systemctl start eltex-sw-plg01-manager.service"
fi
