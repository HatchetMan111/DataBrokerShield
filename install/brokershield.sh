#!/usr/bin/env bash
#===============================================================================
# BrokerShield – Proxmox VE Installer (Community-Scripts-Stil)
#-------------------------------------------------------------------------------
# Erstellt einen unprivilegierten LXC-Container (Debian 13) und installiert
# darin BrokerShield – ein lokales Dashboard für digitale Souveränität:
# Löschungsanfragen an 770+ Datenbroker (DSGVO Art. 17 / CCPA / generisch)
# verwalten, Status verfolgen, Wiedervorlagen für Re-Checks, optionaler
# Ollama-Assistent (extern) und SMTP-Versand. Läuft komplett lokal, keine
# Cloud, keine Accounts.
#
# Broker-Seed: eraser (https://github.com/digisamroc/eraser, MIT) + kuratierte
# EU-/DE-Broker (SCHUFA, Boniversum, CRIF, ...) – siehe app/seed.py.
#
# Einzeiler auf dem Proxmox-Host (gepinnte Revision APP_REF, siehe unten):
#   bash -c "$(wget -qLO - https://raw.githubusercontent.com/HatchetMan111/DataBrokerShield/v1.0.0/install/brokershield.sh)"
#
# Debug-Ablauf (vollständiges bash -x Log; ACHTUNG: enthält Secrets, Log danach sichern/löschen):
#   DEBUG=1 bash -c "$(wget -qLO - https://raw.githubusercontent.com/HatchetMan111/DataBrokerShield/v1.0.0/install/brokershield.sh)"
#
# Weitere Aufrufe:
#   ./brokershield.sh --update        # neuesten Stand im vorhandenen CT installieren
#   ./brokershield.sh --uninstall     # Container vollständig entfernen (DESTRUKTIV!)
#   CTID=160 VAR_CPU=2 ./brokershield.sh   # nicht-interaktiv mit eigenen Werten
#===============================================================================
set -Eeuo pipefail

#==============================
# Konfiguration (per Env überschreibbar)
#==============================
readonly APP_ID="brokershield"
readonly APP_NAME="BrokerShield"
readonly UPSTREAM_REPO="HatchetMan111/DataBrokerShield"
# Gepinnte Upstream-Stände (kein 'main'). Zum Aktualisieren die SHA hier eintragen
# oder per Env überschreiben (APP_REF/FDB_REF; Nicht-SHA-Werte laufen ungepinnt mit Warnung).
# Default ist ein Release-Tag (eine SHA-Konstante kann nicht auf den Commit zeigen, der sie enthält).
# Vor dem ersten Einsatz: Fix-Commit taggen (`git tag v1.0.0`) und Tag pushen.
readonly APP_REF="${APP_REF:-v1.0.0}"
readonly FDB_REPO="gary23w/f-ck_data_brokers"
readonly FDB_REF="${FDB_REF:-b6b4cd2cbbc38e88bfa270158f361f64572dcd91}"
SCRIPT_URL="${SCRIPT_URL:-https://raw.githubusercontent.com/${UPSTREAM_REPO}/${APP_REF}/install/brokershield.sh}"

# BrokerShield ist ein leichtgewichtiges Dashboard (FastAPI + SQLite):
# keine neuronale Inferenz, kein Build-Schritt – Standardwerte genügen.
VAR_DISK="${VAR_DISK:-8}"         # GB
VAR_CPU="${VAR_CPU:-2}"
VAR_RAM="${VAR_RAM:-2048}"        # MB
VAR_SWAP="${VAR_SWAP:-512}"       # MB

VAR_OS="debian"
VAR_VERSION="13"
CT_TYPE="1"                       # 1 = unprivileged
BRIDGE="${BRIDGE:-vmbr0}"
NET_MODE="${NET_MODE:-dhcp}"      # dhcp | static
NET_CIDR="${NET_CIDR:-}"          # z. B. 192.168.1.100/24 (bei NET_MODE=static)
NET_GW="${NET_GW:-}"              # z. B. 192.168.1.1

WEB_PORT_EXPLICIT=0
[[ -n "${WEB_PORT:-}" ]] && WEB_PORT_EXPLICIT=1
WEB_PORT="${WEB_PORT:-8080}"
ADMIN_PASSWORD="${ADMIN_PASSWORD:-admin}"
TEMPLATE_STORAGE="${TEMPLATE_STORAGE:-local}"

MODE="${MODE:-install}"           # install | update | uninstall
DEBUG="${DEBUG:-0}"
GUEST_LOG_FILE="/var/log/${APP_ID}-install.log"

TARGET_CTID=""
ENV_CTID="${CTID:-}"
STORAGE=""
TEMPLATE=""
NET_CFG="ip=dhcp"

TMPDIR_INSTALL="$(mktemp -d /tmp/${APP_ID}-install.XXXXXX)"
LOG_FILE="$(mktemp --suffix=.log "/tmp/${APP_ID}-install-XXXXXX")"

trap 'rm -rf "$TMPDIR_INSTALL"' EXIT

#==============================
# Logging + vollständige Fehlermeldungskette
# ALLE Logzeilen gehen nach stderr, damit stdout für Funktionsrückgaben
# (resolve_self) sauber bleibt.
#==============================
exec > >(tee -a "$LOG_FILE") 2>&1

if [[ -n "${NO_COLOR:-}" ]]; then
  msg_info()  { printf '[Info]  %s\n' "$*" >&2; }
  msg_ok()    { printf ' [OK]   %s\n' "$*" >&2; }
  msg_warn()  { printf ' [WARN] %s\n' "$*" >&2; }
  msg_error() { printf '[Fehler] %s\n' "$*" >&2; }
else
  msg_info()  { printf '\033[1;36m[Info]\033[0m  %s\n' "$*" >&2; }
  msg_ok()    { printf '\033[1;32m [OK]\033[0m  %s\n' "$*" >&2; }
  msg_warn()  { printf '\033[1;33m [WARN]\033[0m %s\n' "$*" >&2; }
  msg_error() { printf '\033[1;31m[Fehler]\033[0m %s\n' "$*" >&2; }
fi

die() {
  msg_error "$*"
  msg_error "Komplettes Installationslog: $LOG_FILE"
  exit 1
}

enable_debug() {
  PS4='+ $(date +%H:%M:%S) [${BASH_SOURCE##*/}:${LINENO}] '
  set -x
  msg_warn "Debug-Modus aktiv (bash -x) – jede Anweisung wird ins Log mitgeschrieben."
  msg_warn "ACHTUNG: xtrace protokolliert auch Secrets (Passwörter). Logfile ($LOG_FILE) danach nur gesichert weitergeben oder löschen."
}

print_call_stack() {
  local frame=0 line func file
  while IFS=' ' read -r line func file; do
    msg_error "  aufrufend: ${func}() (${file}:${line})"
    frame=$((frame + 1))
  done < <(while caller "$frame" 2>/dev/null; do frame=$((frame + 1)); done)
}

on_error() {
  local exit_code="$1"
  local failed_cmd="$2"
  trap - ERR
  set +Eeuo pipefail

  printf '\n' >&2
  msg_error "Installationsfehler – vollständige Fehlermeldungskette:"
  msg_error "Exit-Code : ${exit_code}"
  msg_error "Fehlschlag: ${failed_cmd}"
  print_call_stack

  if [[ "${PHASE:-host}" == "guest" ]]; then
    msg_error "--- systemctl status ${APP_ID} ---"
    systemctl --no-pager -l status "$APP_ID" 2>&1 | tail -n 25 || true
    msg_error "--- journalctl -u ${APP_ID} (letzte 40 Zeilen) ---"
    journalctl --no-pager -n 40 -u "$APP_ID" 2>&1 || true
    msg_error "--- offene Ports (ss -tlnp) ---"
    ss -tlnp 2>/dev/null || true
    msg_error "--- Speicher/Platte ---"
    free -m 2>/dev/null || true
    df -h / 2>/dev/null || true
    msg_error "Gast-Log: ${GUEST_LOG_FILE} (pct enter \$CTID → less ${GUEST_LOG_FILE})"
  fi

  msg_error "Alle Ausgaben wurden mitgeschrieben: ${LOG_FILE} (Phase: ${PHASE:-host})"
  msg_error "Zum Nachvollziehen mit vollem Shelltrace erneut ausführen:"
  msg_error "  DEBUG=1 bash -c \"\$(wget -qLO - ${SCRIPT_URL})\""
  exit "$exit_code"
}

trap 'on_error $? "$BASH_COMMAND"' ERR

on_signal() {
  msg_error "Signal ${1:-} erhalten – breche ab. Eine bereits gestartete Gast-Phase läuft ggf. im Container weiter (prüfen: pct exec ${CTID:-<CTID>} -- systemctl status ${APP_ID})."
  exit 130
}
trap 'on_signal INT' INT
trap 'on_signal TERM' TERM

if [[ "$DEBUG" == "1" ]]; then
  enable_debug
fi

PHASE="${BS_PHASE:-host}"

#==============================
# Hilfsfunktionen
#==============================
have() { command -v "$1" >/dev/null 2>&1; }

acquire_lock() {
  local lock_file="/run/lock/${APP_ID}-install.lock"
  exec 9>"${lock_file}"
  flock -n 9 || die "Ein weiterer ${APP_NAME}-Installer läuft bereits (Lock: ${lock_file})."
  msg_info "Installations-Lock gehalten: ${lock_file}"
}

# xtrace um Stellen mit Secrets aussetzen (pct create --password, ADMIN_PASSWORD).
# Nutzung: local _xt=0; if xtrace_suspend; then _xt=1; fi; ...; xtrace_resume "${_xt}"
xtrace_suspend() { case $- in *x*) set +x; return 0 ;; *) return 1 ;; esac; }
xtrace_resume()  { [[ "${1:-0}" == "1" ]] && set -x; return 0; }

ask_default() { # ask_default <Prompt> <Default>
  local reply=""
  if [[ -t 0 ]]; then
    read -r -p "$1 [$2]: " reply </dev/tty || reply=""
    printf '%s\n' "${reply:-$2}"
  else
    msg_info "$1 → nicht-interaktiv, verwende Default: $2"
    printf '%s\n' "$2"
  fi
}

ask_required_value() { # ask_required_value <Option> <Wert>
  if (($# < 2)) || [[ -z "$2" ]] || [[ "$2" == --* ]]; then
    die "Option $1 benötigt einen Wert (--help anzeigen)."
  fi
  printf '%s\n' "$2"
}

confirm_or_die() { # confirm_or_die <Frage>
  local reply=""
  if [[ -r /dev/tty ]]; then
    read -r -p "$1 [y/N]: " reply </dev/tty || reply=""
  elif [[ -t 0 ]]; then
    read -r -p "$1 [y/N]: " reply || reply=""
  else
    die "$1 – nicht-interaktiv und Bestätigung erforderlich (TTY fehlt)."
  fi
  case "$reply" in y|Y|yes|YES|Yes|ja|JA|Ja) return 0 ;; *) die "Abgebrochen." ;; esac
}

ask_admin_password() { # setzt ADMIN_PASSWORD (nur interaktiv + leer = behalten)
  if [[ -r /dev/tty ]]; then
    local p1="" p2=""
    read -r -s -p "Admin-Passwort für die Web-UI (Enter = behalten, mind. 8 Zeichen): " p1 </dev/tty || p1=""
    printf '\n' >&2
    if [[ -z "$p1" ]]; then
      [[ "$ADMIN_PASSWORD" != "admin" ]] || msg_warn "Kein Passwort gesetzt – unsicherer Default 'admin' wird verwendet. Bitte nach der Installation in der UI ändern!"
      return 0
    fi
    read -r -s -p "Admin-Passwort wiederholen: " p2 </dev/tty || p2=""
    printf '\n' >&2
    [[ "$p1" == "$p2" ]] || die "Passwörter stimmen nicht überein."
    (( ${#p1} >= 8 )) || die "Admin-Passwort muss mindestens 8 Zeichen lang sein."
    ADMIN_PASSWORD="$p1"
    msg_ok "Admin-Passwort übernommen (wird nicht angezeigt)."
  else
    msg_warn "Nicht-interaktiv: ADMIN_PASSWORD kommt aus der Umgebung (Default: 'admin' – bitte ändern!)."
  fi
}

fetch_to() { # fetch_to <URL> <Zieldatei>
  local url="$1" out="$2" attempt
  for attempt in 1 2 3; do
    if curl -fsSL --retry 3 --retry-delay 2 --connect-timeout 15 -o "${out}.part" "$url"; then
      mv "${out}.part" "$out"
      return 0
    fi
    msg_warn "Download-Versuch ${attempt}/3 fehlgeschlagen: $url"
    sleep 2
  done
  die "Konnte Datei nicht laden: $url"
}

wait_for_http() { # wait_for_http <URL> <Timeout-Sekunden>
  local url="$1" timeout_s="$2" elapsed=0 code=""
  until code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 5 "$url" 2>/dev/null)" && [[ "$code" =~ ^(200|301|302|307|308|401)$ ]]; do
    if (( elapsed >= timeout_s )); then
      msg_error "HTTP-Check fehlgeschlagen nach ${timeout_s}s: $url (letzter Code: ${code:-keiner})"
      return 1
    fi
    if (( elapsed > 0 && elapsed % 15 == 0 )); then
      msg_info "Warte auf HTTP-Antwort von ${url} … (${elapsed}s)"
    fi
    sleep 3
    elapsed=$((elapsed + 3))
  done
  return 0
}

require_active_unit() { # require_active_unit <unit>
  if ! systemctl is-active --quiet "$1"; then
    msg_error "systemd-Unit '$1' ist NICHT aktiv (Status: $(systemctl is-active "$1" 2>&1 || true))"
    journalctl --no-pager -u "$1" -n 30 2>&1 || true
    return 1
  fi
  msg_ok "Service läuft: $1"
}

#==============================
# HOST-PHASE: Start-Verifikation + Diagnose (LXC-Spawn-Fehler)
#==============================

ct_status() {  # ct_status <ctid> → running | stopped | ...
  pct status "$1" 2>/dev/null | awk '{print $2}'
}

thin_pool_info() {  # thin_pool_info <storage> → "vg:pool:pct" oder leer (nur lvmthin)
  local storage="$1" cfg="/etc/pve/storage.cfg" vg="" pool="" pctval=""
  [[ -r "$cfg" ]] || return 1
  local in_section=0 line key val
  while IFS= read -r line || [[ -n "$line" ]]; do
    if [[ "$line" =~ ^([a-z0-9]+):[[:space:]]([A-Za-z0-9_.-]+) ]]; then
      in_section=0
      if [[ "${BASH_REMATCH[1]}" == "lvmthin" && "${BASH_REMATCH[2]}" == "$storage" ]]; then
        in_section=1
      fi
      continue
    fi
    (( in_section )) || continue
    read -r key val <<<"$line"
    case "$key" in
      vg) vg="${val:-}" ;;
      thinpool) pool="${val:-}" ;;
    esac
  done < "$cfg"
  [[ -n "$vg" && -n "$pool" ]] || return 1
  pctval="$(lvs --noheadings --units g -o data_percent "${vg}/${pool}" 2>/dev/null | tr -d ' ' || true)"
  [[ -n "$pctval" ]] && printf '%s:%s:%s' "$vg" "$pool" "$pctval"
}

check_thin_pool_space() {  # Vorab-Warnung vor pct create
  local info pct vg pool
  info="$(thin_pool_info "$STORAGE" 2>/dev/null || true)" || return 0
  [[ -n "$info" ]] || return 0
  vg="${info%%:*}"
  pool="${info#*:}"; pool="${pool%%:*}"
  pct="${info##*:}"
  msg_info "Thin-Pool ${vg}/${pool}: ${pct}% real belegt (das ist die echte Auslastung, nicht die dünne Freiraum-Anzeige)."
  if awk -v p="$pct" 'BEGIN{exit !(p >= 95)}'; then
    if [[ "${FORCE:-}" == "1" ]]; then
      msg_warn "FORCE=1 gesetzt – fahre trotz ${pct}% vollem Thin-Pool fort (Start kann scheitern)."
    else
      die "Thin-Pool ist zu ${pct}% voll – der Container-Start wird scheitern (Spawn-Fehler). Alte/orphane Volumes löschen (lvs ${vg}; lvremove für Volumes gelöschter VMs/CTs) oder mit STORAGE=local auf ein Verzeichnis-Storage ausweichen. FORCE=1 schaltet diese Prüfung ab."
    fi
  fi
  if awk -v p="$pct" 'BEGIN{exit !(p >= 80)}'; then
    msg_warn "Thin-Pool zu ${pct}% belegt – wenn der Start scheitert, zuerst Volumes aufräumen."
  fi
}

ct_rootfs_storage() {  # ct_rootfs_storage <ctid> → Storage-Name des Rootfs
  pct config "$1" 2>/dev/null | awk '/^rootfs:/ {split($2, a, ":"); print a[1]}'
}

diagnose_start_failure() {
  msg_error "--- Start-Diagnose CT ${CTID} ---"
  msg_error "Status : $(ct_status "$CTID" || echo 'unbekannt')"
  local store="${STORAGE:-$(ct_rootfs_storage "$CTID")}"
  local info vg pool pct
  if [[ -n "$store" ]] && info="$(thin_pool_info "$store" 2>/dev/null || true)" && [[ -n "$info" ]]; then
    vg="${info%%:*}"
    pool="${info#*:}"; pool="${pool%%:*}"
    pct="${info##*:}"
    msg_error "Thin-Pool ${vg}/${pool}: ${pct}% real belegt"
    lvs --noheadings --units g -o lv_name,lv_size,data_percent "${vg}/${pool}" 2>/dev/null | sort -k3 -r | head -12 || true
    if awk -v p="$pct" 'BEGIN{exit !(p >= 95)}'; then
      msg_error "→ Thin-Pool fast voll: lvs ${vg}; lvremove für Volumes gelöschter VMs/CTs; oder pct destroy ${CTID} && STORAGE=local Installer erneut."
    else
      msg_error "→ Thin-Pool NICHT voll — Ursache liegt woanders, siehe LXC-Debug-Log unten."
    fi
  fi
  vgs --noheadings --units g 2>/dev/null | head -5 || true
  msg_error "RAM (Host): $(free -m | awk 'NR==2{print $3" MB benutzt, "$7" MB frei"}' 2>/dev/null || echo 'unbekannt')"
  # Diagnose bleibt read-only: Container wird hier NICHT gestartet (kein Bypass der PVE-Locks).
  local llog="/tmp/${APP_ID}-lxc-${CTID}.log"
  msg_error "Manuelle Prüfung (Debug-Log, startet den CT): lxc-start -n ${CTID} --logfile ${llog} --logpriority DEBUG"
  msg_error "Danach: pct status ${CTID} && grep -iE 'error|failed|cannot|denied|exec format' ${llog} | tail -12"
  if [[ -r "$llog" ]] && grep -q "Exec format error" "$llog" 2>/dev/null; then
    msg_error "→ 'Exec format error' = Architektur-Mismatch! Host-Arch: $(host_arch), Rootfs-Init falsch kompiliert/wrong template."
    msg_error "  Fix: pct stop ${CTID} 2>/dev/null; pct destroy ${CTID}; Installer erneut — er wählt das host-arch-passende Template ($(host_arch))."
  fi
  msg_error "Subuid/Subgid (nötig für unprivilegierte CTs): $(grep -hE '^(root|pve)' /etc/subuid /etc/subgid 2>/dev/null | tr '\n' ' ' || echo 'FEHLT → unprivilegierte CTs können nicht starten!')"
  msg_error "Versionen: $(pveversion -v 2>/dev/null | grep -iE '^(kernel|lxc-pve|pve-container)' | tr '\n' '|' || echo 'unbekannt')"
  msg_error "Behebungen: 1) Debug-Log oben lesen (erste echte Fehlerzeile)"
  msg_error "           2) Versionen abgleichen: apt update && apt full-upgrade (ARM-Port kann hinten sein)"
  msg_error "           3) STORAGE=local (Verzeichnis-Storage) und Installer erneut"
}

ensure_ct_running() {  # mit Polling (bis ~30 s) + Diagnose, Fehlertext von pct start wird gezeigt
  local attempt status err
  for attempt in 1 2 3 4 5 6 7 8 9 10; do
    status="$(ct_status "$CTID" 2>/dev/null || true)"
    [[ "$status" == "running" ]] && return 0
    err="$(pct start "$CTID" 2>&1 >/dev/null)" || true
    [[ -n "$err" ]] && msg_warn "pct start ${CTID} (Versuch ${attempt}): ${err}"
    sleep 3
    status="$(ct_status "$CTID" 2>/dev/null || true)"
    [[ "$status" == "running" ]] && return 0
  done
  diagnose_start_failure
  die "Container ${CTID} startet nicht (Spawn-Fehler) – Diagnose oben. Häufigste Ursache: überprovisionierter/voller Thin-Pool."
}

#==============================
# GAST-PHASE: Installation im LXC (Debian 13)
#==============================
APT_UPDATED=0
apt_install() {
  if (( APT_UPDATED == 0 )); then
    msg_info "apt-get update …"
    DEBIAN_FRONTEND=noninteractive apt-get update || return 1
    APT_UPDATED=1
  fi
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "$@"
}

install_app() {
  msg_info "Installiere System-Abhängigkeiten …"
  apt_install build-essential ca-certificates curl jq git python3 python3-venv python3-pip \
    || die "System-Abhängigkeiten konnten nicht installiert werden (apt-Log oben prüfen)."
  msg_ok "System-Abhängigkeiten installiert."

  msg_info "Lade BrokerShield aus dem Repo (${UPSTREAM_REPO}@${APP_REF}) …"
  # Laufenden Dienst stoppen, damit kein Code unter dem laufenden Prozess getauscht wird.
  if systemctl cat "${APP_ID}.service" >/dev/null 2>&1; then
    msg_info "Stoppe ${APP_ID} für das Update/den Code-Tausch …"
    systemctl stop "${APP_ID}" || true
  fi

  local staging backup=""
  staging="$(mktemp -d "/opt/.${APP_ID}-src.XXXXXX")"
  rm_staging() { rm -rf "$staging"; }
  if ! git clone --depth 1 "https://github.com/${UPSTREAM_REPO}.git" "${staging}/src"; then
    rm_staging
    die "Konnte ${UPSTREAM_REPO} nicht klonen – Netzwerk/GitHub erreichbar? (Details oben im Log)"
  fi
  if [[ "${APP_REF}" =~ ^([0-9a-f]{40}|v[0-9]+\.[0-9]+\.[0-9]+)$ ]]; then
    if ! git -C "${staging}/src" fetch -q --depth 1 origin "${APP_REF}" || ! git -C "${staging}/src" checkout -q FETCH_HEAD; then
      rm_staging; die "Gepinnte Revision ${APP_REF} nicht verfügbar (APP_REF/Tag prüfen)."
    fi
    if [[ "${APP_REF}" =~ ^[0-9a-f]{40}$ ]]; then
      local actual_commit
      actual_commit="$(git -C "${staging}/src" rev-parse HEAD)"
      if [[ "$actual_commit" != "${APP_REF}" ]]; then
        rm_staging; die "Revisions-Mismatch: erwartet ${APP_REF}, erhalten ${actual_commit}."
      fi
    fi
  else
    msg_warn "APP_REF='${APP_REF}' ist kein Commit-SHA – ungepinnter Stand wird installiert!"
    git -C "${staging}/src" checkout -q "${APP_REF}" 2>/dev/null || true
  fi
  [[ -d "${staging}/src/app" ]] || { rm_staging; die "Repo-Struktur unerwartet (app/ fehlt)."; }

  mkdir -p /opt/brokershield
  # DB-Backup vor dem Code-Tausch (nur bei bestehender DB)
  if [[ -f /var/lib/brokershield/data/brokershield.db ]]; then
    local db_backup
    db_backup="/var/lib/brokershield/data/brokershield.db.pre-update-$(date +%Y%m%d-%H%M%S)"
    if cp -a /var/lib/brokershield/data/brokershield.db "${db_backup}"; then
      msg_info "DB-Backup angelegt: ${db_backup}"
    else
      msg_warn "DB-Backup nach ${db_backup} fehlgeschlagen – Update läuft ohne Backup weiter."
    fi
  fi
  # Alten Code als Backup beiseitelegen, neuen Code einschieben (Rollback bei Fehler).
  if [[ -d /opt/brokershield/app ]]; then
    backup="/opt/brokershield/.app-backup-$(date +%Y%m%d-%H%M%S)"
    mv /opt/brokershield/app "$backup" || { rm_staging; die "Konnte alten App-Code nicht sichern (nach ${backup})."; }
    msg_info "Alter App-Code gesichert unter: ${backup}"
  fi
  if ! mv "${staging}/src/app" /opt/brokershield/app; then
    [[ -n "$backup" && -d "$backup" ]] && mv "$backup" /opt/brokershield/app
    rm_staging; die "Konnte neuen App-Code nicht installieren – alter Stand wurde zurückgespielt (falls Backup vorhanden)."
  fi
  if ! cp "${staging}/src/requirements.txt" /opt/brokershield/requirements.txt; then
    rm -rf /opt/brokershield/app
    [[ -n "$backup" && -d "$backup" ]] && mv "$backup" /opt/brokershield/app
    rm_staging; die "requirements.txt konnte nicht übernommen werden – alter Stand wurde zurückgespielt."
  fi
  rm -rf /opt/brokershield/deploy.new
  if cp -a "${staging}/src/deploy" /opt/brokershield/deploy.new; then
    rm -rf /opt/brokershield/deploy
    mv /opt/brokershield/deploy.new /opt/brokershield/deploy
  else
    msg_warn "deploy/-Vorlagen konnten nicht übernommen werden – Unit-Erzeugung wird fehlschlagen."
  fi
  git -C "${staging}/src" rev-parse HEAD > /opt/brokershield/installed_commit.txt
  rm_staging
  msg_ok "App-Code übertragen (Commit $(cut -c1-7 /opt/brokershield/installed_commit.txt))."

  create_service_user
  create_venv
  write_data_dirs
  install_fdb_engine
  write_env_file
  start_service
  if [[ -n "$backup" && -d "$backup" ]]; then
    msg_info "Entferne App-Backup ${backup} (DB-Backups bleiben unter /var/lib/brokershield/data/)."
    rm -rf "$backup"
  fi
}

install_fdb_engine() {
  # Phase-1-Merge: fdb-Engine-Liste als Clone nach /opt/fdb; der wöchentliche
  # Timer zieht exakt die in fdb_ref.txt gepinnte Revision nach (kein Auto-main).
  msg_info "Lade fdb-Brokerliste (${FDB_REPO}@${FDB_REF}) …"
  printf '%s\n' "${FDB_REF}" > /opt/brokershield/fdb_ref.txt
  if [[ ! -d /opt/fdb/.git ]]; then
    rm -rf /opt/fdb
    if ! git clone -q --depth 1 "https://github.com/${FDB_REPO}.git" /opt/fdb; then
      die "Konnte f-ck_data_brokers nicht klonen (Netzwerk/GitHub prüfen)."
    fi
  fi
  if [[ "${FDB_REF}" =~ ^[0-9a-f]{40}$ ]]; then
    if git -C /opt/fdb fetch -q --depth 1 origin "${FDB_REF}" && git -C /opt/fdb checkout -q FETCH_HEAD; then
      msg_ok "fdb auf gepinnte Revision ${FDB_REF} gebracht."
    elif [[ -f /opt/fdb/brokers.json ]]; then
      msg_warn "fdb: gepinnte Revision ${FDB_REF} nicht ladbar – vorhandener Bestand wird verwendet (Timer versucht es erneut)."
    else
      die "fdb: gepinnte Revision ${FDB_REF} nicht ladbar und kein Bestand vorhanden."
    fi
  else
    msg_warn "FDB_REF='${FDB_REF}' ist kein Commit-SHA – ungepinnter fdb-Stand!"
    git -C /opt/fdb pull --ff-only -q >/dev/null 2>&1 || msg_warn "fdb-Pull auf ungepinnten Stand fehlgeschlagen – Bestand wird verwendet."
  fi
  chown -R brokershield:brokershield /opt/fdb
  if [[ -f /opt/fdb/brokers.json ]]; then
    msg_ok "fdb-Brokerliste unter /opt/fdb (Import läuft beim ersten Dienststart)."
  else
    msg_warn "brokers.json fehlt unter /opt/fdb – fdb-Import wird übersprungen, bis Daten vorliegen."
  fi
}

write_timers() {
  msg_info "Installiere systemd-Timer (Broker-Update wöchentlich, Eskalation täglich, IMAP-Poll) …"
  local unit_src="/opt/brokershield/deploy" dest="/etc/systemd/system" u t
  [[ -d "${unit_src}" ]] || die "Unit-Vorlagen fehlen unter ${unit_src} (Repo-Stand/Installation defekt)."
  for u in "${APP_ID}-fdb-update.service" "${APP_ID}-fdb-update.timer" \
           "${APP_ID}-escalate.service" "${APP_ID}-escalate.timer" \
           "${APP_ID}-imap-poll.service" "${APP_ID}-imap-poll.timer"; do
    [[ -f "${unit_src}/${u}" ]] || die "Unit-Vorlage fehlt: ${unit_src}/${u}"
    install -m 644 "${unit_src}/${u}" "${dest}/${u}"
  done
  systemctl daemon-reload || die "systemctl daemon-reload fehlgeschlagen."
  for t in fdb-update escalate imap-poll; do
    if systemctl enable --now "${APP_ID}-${t}.timer" >/dev/null 2>&1 && systemctl is-active --quiet "${APP_ID}-${t}.timer"; then
      msg_ok "Timer aktiv: ${APP_ID}-${t}.timer"
    else
      msg_warn "Timer ${APP_ID}-${t}.timer konnte nicht aktiviert werden – prüfen: systemctl status ${APP_ID}-${t}.timer"
    fi
  done
}

create_service_user() {
  if id -u "$APP_ID" >/dev/null 2>&1; then
    msg_ok "Dienstbenutzer '${APP_ID}' existiert bereits."
    return 0
  fi
  useradd --system --home-dir /var/lib/brokershield --shell /usr/sbin/nologin "$APP_ID"
  msg_ok "Dienstbenutzer '${APP_ID}' angelegt."
}

create_venv() {
  if [[ -x /opt/brokershield/venv/bin/python && -x /opt/brokershield/venv/bin/uvicorn ]]; then
    msg_info "venv vorhanden – prüfe Abhängigkeiten …"
    /opt/brokershield/venv/bin/pip install --no-cache-dir --quiet -r /opt/brokershield/requirements.txt || die "pip-Update der Abhängigkeiten fehlgeschlagen."
  else
    msg_info "Erstelle Python-Umgebung (FastAPI, SQLAlchemy, …) …"
    python3 -m venv /opt/brokershield/venv
    /opt/brokershield/venv/bin/pip install --no-cache-dir --timeout 300 -r /opt/brokershield/requirements.txt \
      || die "pip install fehlgeschlagen – kompletter pip-Output steht oben im Log."
  fi
  msg_ok "Python-Umgebung fertig."
}

write_data_dirs() {
  msg_info "Lege Datenverzeichnisse an (/var/lib/brokershield) …"
  install -d -o brokershield -g brokershield -m 0750 \
    /var/lib/brokershield /var/lib/brokershield/data \
    /etc/brokershield
  # DB liegt außerhalb von /opt → überlebt App-Updates (Code-Tausch ersetzt nur /opt/brokershield/app).
  if [[ -f /opt/brokershield/data/brokershield.db && ! -f /var/lib/brokershield/data/brokershield.db ]]; then
    mv /opt/brokershield/data/brokershield.db /var/lib/brokershield/data/brokershield.db
  elif [[ -f /opt/brokershield/data/brokershield.db && -f /var/lib/brokershield/data/brokershield.db ]]; then
    msg_warn "SQLite-DB existiert sowohl in /opt als auch in /var/lib – weiter verwendet wird /var/lib; /opt-Kopie manuell prüfen/entfernen."
  fi
  # Code gehört root (Dienst-User kann ihn nicht überschreiben), Daten/Env dem Dienst-User.
  chown -R root:brokershield /opt/brokershield
  chown -R brokershield:brokershield /var/lib/brokershield /etc/brokershield
  msg_ok "Datenverzeichnisse angelegt."
}

write_env_file() {
  local _xt=0
  if xtrace_suspend; then _xt=1; fi
  if [[ ! -f /etc/brokershield/brokershield.env ]]; then
    [[ -n "${ADMIN_PASSWORD:-}" ]] || die "ADMIN_PASSWORD ist leer – bitte ADMIN_PASSWORD setzen."
    case "$ADMIN_PASSWORD" in
      *$'\n'*|*$'\r'*) die "ADMIN_PASSWORD enthält einen Zeilenumbruch – ungültig für die Env-Datei." ;;
    esac
    ( umask 077; printf 'BROKERSHIELD_ADMIN_PASSWORD=%s\n' "${ADMIN_PASSWORD}" > /etc/brokershield/brokershield.env )
    xtrace_resume "${_xt}"
    chmod 600 /etc/brokershield/brokershield.env
    chown brokershield:brokershield /etc/brokershield/brokershield.env
    msg_ok "Env-Datei erstellt (Admin-Passwort gesetzt – bitte ändern!)."
  else
    xtrace_resume "${_xt}"
    msg_ok "Env-Datei existiert – Passwort/Settings bleiben erhalten (ADMIN_PASSWORD-Env wird hier nicht angewendet)."
  fi
}

write_systemd_unit() {
  msg_info "Schreibe systemd-Unit ${APP_ID}.service …"
  local src="/opt/brokershield/deploy/${APP_ID}.service" dest="/etc/systemd/system/${APP_ID}.service"
  [[ -f "${src}" ]] || die "Unit-Vorlage fehlt: ${src} (Installation unvollständig)."
  grep -q '^\[Install\]' "${src}" || die "Unit-Vorlage ${src} hat keine [Install]-Sektion – Autostart wäre unmöglich. Vorlage prüfen!"
  sed "s/--port %WEB_PORT%/--port ${WEB_PORT}/" "${src}" > "${dest}"
  chmod 644 "${dest}"
  grep -q -- "--port ${WEB_PORT}" "${dest}" || die "Port ${WEB_PORT} wurde nicht in ${dest} eingetragen (Vorlage/Platzhalter prüfen)."
  msg_ok "systemd-Unit geschrieben (bind 0.0.0.0:${WEB_PORT}, Restart=always, [Install] geprüft)."
}

start_service() {
  write_systemd_unit
  write_timers
  # daemon-reload passiert in write_timers (nach dem Schreiben aller Units).
  systemctl enable "${APP_ID}" || die "systemctl enable ${APP_ID} fehlgeschlagen."
  systemctl is-enabled --quiet "${APP_ID}" || die "${APP_ID}.service ist nicht enabled – Autostart fehlt (Unit prüfen)."
  msg_ok "${APP_ID}.service aktiviert (Autostart beim Boot, Restart=always)."
  msg_info "(Re)starte Service …"
  systemctl restart "${APP_ID}"
}

verify_service_and_web() {
  require_active_unit "${APP_ID}" || die "${APP_ID}-Service läuft nicht – Diagnose siehe oben."

  msg_info "Warte auf Web-UI unter 127.0.0.1:${WEB_PORT} (max. 60 s) …"
  wait_for_http "http://127.0.0.1:${WEB_PORT}/healthz" 60 || {
    journalctl --no-pager -n 40 -u ${APP_ID} 2>&1 || true
    die "Web-UI antwortet nicht auf Port ${WEB_PORT}."
  }
  msg_ok "Web-UI antwortet auf 127.0.0.1:${WEB_PORT}/healthz (HTTP 200)."

  msg_info "Prüfe Bind-Adresse (muss 0.0.0.0:${WEB_PORT} sein) …"
  local bind_line
  bind_line="$(ss -tlnp 2>/dev/null | grep ":${WEB_PORT} " || true)"
  if [[ -z "$bind_line" ]]; then
    ss -tlnp || true
    die "Kein Listener auf Port ${WEB_PORT} gefunden!"
  fi
  if echo "$bind_line" | grep -q "127.0.0.1:${WEB_PORT}"; then
    msg_info "Listener: ${bind_line}"
    die "Dienst lauscht nur auf 127.0.0.1 -> von außerhalb NICHT erreichbar!"
  fi
  msg_ok "Dienst lauscht korrekt: $(echo "$bind_line" | awk '{print $4}')"

  # Firewall: Debian-Standard im LXC hat keine nftables-Regeln, aber falls
  # ufw aktiv ist, den Port freigeben (idempotent).
  if have ufw && [[ "$(ufw status 2>/dev/null | head -n1)" == *"active"* ]]; then
    if ufw allow "${WEB_PORT}/tcp" >/dev/null 2>&1; then
      msg_ok "ufw: Port ${WEB_PORT}/tcp freigegeben."
    else
      msg_warn "ufw ist aktiv, aber Port ${WEB_PORT}/tcp konnte nicht freigegeben werden (ufw allow ${WEB_PORT}/tcp manuell ausführen)."
    fi
  else
    msg_info "ufw nicht aktiv – keine Firewall-Regel erforderlich."
  fi
}

print_guest_summary() {
  local ip="${CT_IP:-127.0.0.1}" pw_hint
  if grep -qx 'BROKERSHIELD_ADMIN_PASSWORD=admin' /etc/brokershield/brokershield.env 2>/dev/null; then
    pw_hint="Passwort 'admin' (Default! bitte in der UI ändern!)"
  else
    pw_hint="Passwort aus /etc/brokershield/brokershield.env (gesetzt, wird nicht angezeigt)"
  fi
  cat <<SUMMARY

==========================================================
  ${APP_NAME} wurde erfolgreich installiert ✔
==========================================================
  Web-UI      :  http://${ip}:${WEB_PORT}
  Login       :  ${pw_hint}
  Broker-DB   :  ~2200 Broker (eraser-Seed + EU-Kuratierung + fdb-Register-Liste)
  Automatik   :  fdb-Broker-Update wöchentlich · Eskalationslauf täglich (Timer)
  Container   :  unprivileged LXC, onboot=1
  Daten       :  /var/lib/brokershield (SQLite-DB, überlebt Updates)
  Einstellungen: /etc/brokershield/brokershield.env (Ollama/SMTP/Passwort)
  Dienst      :  systemctl status brokershield
  Logs        :  ${GUEST_LOG_FILE} · journalctl -u brokershield

  Update      :  Einzeiler auf dem Proxmox-Host erneut ausführen
  Deinstall   :  ./brokershield.sh --uninstall
==========================================================

SUMMARY
}

guest_main() {
  acquire_lock
  msg_info "${APP_NAME} – Gast-Phase (MODE=${MODE}) auf $(hostname), Start: $(date -Is)."
  [[ $EUID -eq 0 ]] || die "Gast-Phase muss als root laufen."
  case "$MODE" in
    install|update) ;;
    *) die "Gast-Phase mit MODE='${MODE}' ist ungültig (erwartet: install|update). Deinstallieren geht nur über den Host (--uninstall)." ;;
  esac
  if [[ -r /etc/os-release ]]; then
    local guest_id guest_ver
    guest_id="$(awk -F= '/^ID=/{print $2; exit}' /etc/os-release | tr -d '"')"
    guest_ver="$(awk -F= '/^VERSION_ID=/{print $2; exit}' /etc/os-release | tr -d '"')"
    [[ "${guest_id}" == "debian" ]] || die "Gast ist kein Debian (ID=${guest_id:-?}) – dieser Installer erwartet Debian ${VAR_VERSION}."
    [[ "${guest_ver}" == "${VAR_VERSION}" ]] || msg_warn "Gast-Version ${guest_ver:-?} weicht von erwartet (${VAR_VERSION}) ab – Installation auf eigenes Risiko."
  fi
  apt_install ca-certificates curl jq git || die "Basis-Pakete (ca-certificates/curl/jq/git) konnten nicht installiert werden."

  install_app
  verify_service_and_web

  print_guest_summary
}

#==============================
# HOST-PHASE: Proxmox-Node
#==============================
check_host_prereqs() {
  [[ $EUID -eq 0 ]] || die "Bitte als root auf dem Proxmox-Host ausführen (sudo su -)."
  [[ -d /etc/pve ]] || die "Dies ist kein Proxmox-VE-Host (/etc/pve fehlt). Script auf dem PVE-Node starten."
  local cmd
  for cmd in pct pvesm pveam pvesh curl openssl dpkg ip; do
    have "$cmd" || die "Benötigtes Werkzeug nicht gefunden: $cmd – nur auf Proxmox VE ausführen."
  done
  have jq || die "jq fehlt auf dem Host (Storage-Auswahl braucht es). Bitte installieren: apt-get update && apt-get install -y jq"
  for cmd in lvs vgs; do
    have "$cmd" || msg_warn "${cmd} nicht gefunden – Thin-Pool-Diagnose eingeschränkt."
  done
}

check_upstream_reachable() {
  [[ "$UPSTREAM_REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] \
    || die "UPSTREAM_REPO hat kein USER/REPO-Format (ist: '${UPSTREAM_REPO}')."
  if ! curl -fsSL --max-time 15 --retry 2 "https://github.com/${UPSTREAM_REPO}" -o /dev/null; then
    die "Repo ${UPSTREAM_REPO} nicht erreichbar – URL im Installer (UPSTREAM_REPO) korrekt?"
  fi
  msg_ok "Upstream-Repo erreichbar: https://github.com/${UPSTREAM_REPO}"
}

find_ct_ids_by_name() {
  local vmid hostname
  while read -r vmid; do
    [[ "$vmid" =~ ^[0-9]+$ ]] || continue
    hostname="$(pct config "$vmid" 2>/dev/null | awk -F': ' '/^hostname:/{print $2}')"
    if [[ "$hostname" == "$APP_ID" ]]; then
      printf '%s\n' "$vmid"
    fi
  done < <(pct list 2>/dev/null | awk 'NR>1{print $1}')
}

find_ct_by_name() { find_ct_ids_by_name | head -n1; }

ct_hostname() { pct config "$1" 2>/dev/null | awk -F': ' '/^hostname:/{print $2}'; }

validate_ctid() { [[ "${1:-}" =~ ^[0-9]+$ ]] && (( 10#$1 >= 100 && 10#$1 <= 999999999 )); }

id_in_use() { pct status "$1" >/dev/null 2>&1 || qm status "$1" >/dev/null 2>&1; }

ensure_ct_identity() { # ensure_ct_identity <CTID>: Hostname muss APP_ID sein, sonst Abbruch
  local id="$1" hn=""
  validate_ctid "$id" || die "Ungültige CT-ID: ${id:-<leer>} (erwartet: 100–999999999)."
  hn="$(ct_hostname "$id")"
  [[ -n "$hn" ]] || die "CT ${id} existiert nicht oder Hostname ist nicht lesbar (pct config ${id} prüfen)."
  [[ "$hn" == "$APP_ID" ]] || die "CT ${id} heißt '${hn}', erwartet '${APP_ID}' – Abbruch, um den falschen Container zu schützen."
  msg_ok "CT ${id} ist '${APP_ID}' (Identität geprüft)."
}

next_free_ctid() {
  pvesh get /cluster/nextid 2>/dev/null || printf '999\n'
}

storage_rootdir_list() {
  # Nur JSON (avail in Bytes lt. PVE-API). Kein Text-Parser mit Einheiten-Heuristik.
  local json=""
  json="$(pvesm status -content rootdir --output-format json 2>/dev/null || true)"
  [[ -n "$json" ]] || return 1
  printf '%s' "$json" | jq -e . >/dev/null 2>&1 || return 1
  printf '%s' "$json" | jq -r '
    .[]
    | select(.active == 1 or .active == true)
    | select(((.content // "") | tostring) | contains("rootdir"))
    | [(.storage // .name), (.avail // 0)]
    | @tsv'
}

fmt_gib() { awk -v b="$1" 'BEGIN { printf "%.1f", b / 1073741824 }'; }

storage_avail_bytes() { # storage_avail_bytes <Name>
  storage_rootdir_list | awk -v s="$1" '$1 == s { print $2; found = 1 } END { exit !found }'
}

select_storage() {
  local -a names=() frees=()
  local name avail storage_list

  if [[ -n "$STORAGE" ]] && storage_avail_bytes "$STORAGE" >/dev/null; then
    msg_info "Storage per Env vorgegeben und gültig: ${STORAGE}"
    return 0
  fi
  [[ -z "$STORAGE" ]] || msg_warn "Vorgegebener STORAGE '${STORAGE}' ist nicht aktiv – wähle neu."
  STORAGE=""

  storage_list="$(storage_rootdir_list)" || die "Storage-Liste nicht verfügbar ('pvesm status -content rootdir --output-format json' manuell prüfen)."
  while IFS=$'\t' read -r name avail; do
    [[ -n "$name" ]] || continue
    names+=("$name")
    frees+=("$avail")
  done <<<"$storage_list"

  ((${#names[@]})) || die "Kein aktiver Storage mit Inhaltstyp 'rootdir' gefunden."

  local best=0 i
  for i in "${!frees[@]}"; do
    (( ${frees[$i]} > ${frees[$best]} )) && best=$i
  done

  if (( ${#names[@]} == 1 )) || [[ ! -t 0 ]]; then
    STORAGE="${names[$best]}"
    msg_info "Storage automatisch gewählt (meiste freie Kapazität): ${STORAGE}"
    return 0
  fi

  local choice
  msg_info "Verfügbare Storages (rootdir):"
  for i in "${!names[@]}"; do
    printf '  %2d) %-20s frei: %s GB%s\n' "$((i+1))" "${names[$i]}" "$(fmt_gib "${frees[$i]}")" "$([[ $i == "$best" ]] && echo '  <- meiste freie Kapazität')" >&2
  done
  choice="$(ask_default "Welchen Storage verwenden?" "$((best+1))")"
  if [[ "$choice" =~ ^[0-9]+$ ]] && (( 10#$choice >= 1 && 10#$choice <= ${#names[@]} )); then
    STORAGE="${names[$((10#$choice-1))]}"
  else
    die "Ungültige Storage-Auswahl: ${choice}"
  fi
}

ensure_capacity() {
  local need_bytes=$(( VAR_DISK * 1073741824 ))
  local avail_bytes
  avail_bytes="$(storage_avail_bytes "$STORAGE" 2>/dev/null || true)"
  [[ -n "$avail_bytes" ]] || { msg_warn "Freier Speicher nicht ermittelbar – Kapazitätscheck übersprungen."; return 0; }
  if (( avail_bytes < need_bytes )); then
    die "Storage '${STORAGE}' hat nur $(fmt_gib "$avail_bytes") GB frei – ${VAR_DISK} GB angefordert."
  fi
  msg_ok "Kapazität ausreichend: $(fmt_gib "$avail_bytes") GB frei ≥ ${VAR_DISK} GB."
}

host_arch() {  # → amd64 | arm64 | unknown
  local a
  a="$(dpkg --print-architecture 2>/dev/null)" && [[ -n "$a" ]] && { printf '%s' "$a"; return 0; }
  case "$(uname -m)" in
    x86_64) printf 'amd64' ;;
    aarch64 | arm64) printf 'arm64' ;;
    *) printf 'unknown' ;;
  esac
}

ensure_debian_template() {
  # pveam available listet ALLE Architekturen; ohne Arch-Filter wird ein im
  # Cache liegendes falsch-arch-Template genutzt → 'Exec format error' beim Start.
  local tmpl arch pat="${VAR_OS}-${VAR_VERSION}-standard" pat_re="${VAR_OS}-${VAR_VERSION}-standard"
  arch="$(host_arch)"
  [[ "$arch" != "unknown" ]] || die "Host-Architektur nicht erkennbar (dpkg --print-architecture / uname -m)."
  pvesm status "${TEMPLATE_STORAGE}" >/dev/null 2>&1 \
    || die "TEMPLATE_STORAGE '${TEMPLATE_STORAGE}' nicht gefunden ('pvesm status' prüfen oder TEMPLATE_STORAGE=<storage mit vztmpl> setzen)."
  msg_info "Suche neuestes ${pat}-Template für ${arch} …"
  pveam update >/dev/null 2>&1 || msg_warn "pveam update fehlgeschlagen – verwende die vorhandene Template-Liste."
  tmpl="$(pveam available --section system 2>/dev/null | awk -v p="$pat" '$2 ~ p {print $2}' | grep -- "_${arch}.tar.zst$" | sort -rV | head -n1)"
  [[ -n "$tmpl" ]] || die "Kein ${pat}-Template für ${arch} gefunden ('pveam available' manuell prüfen)."
  if ! pveam list "${TEMPLATE_STORAGE}" 2>/dev/null | grep -qF "${TEMPLATE_STORAGE}:vztmpl/${tmpl}"; then
    if pveam list "${TEMPLATE_STORAGE}" 2>/dev/null | grep -Eq "${pat_re}[_-][0-9][^-]*(amd64|arm64)[.]tar[.]zst$" \
      && ! pveam list "${TEMPLATE_STORAGE}" 2>/dev/null | grep -qF -- "_${arch}.tar.zst"; then
      msg_warn "Im Cache liegt nur ein ${pat}-Template der FALSCHEN Architektur — lade das passende (${arch}) herunter."
      msg_warn "Aufräumen optional: pveam remove ${TEMPLATE_STORAGE}:vztmpl/<falsches-template>.tar.zst"
    fi
    msg_info "Lade Template herunter: ${tmpl} …"
    pveam download "${TEMPLATE_STORAGE}" "$tmpl"
  else
    msg_info "Template bereits vorhanden: ${tmpl}"
  fi
  TEMPLATE="$tmpl"
}

valid_ipv4() {
  local ip="$1" o
  [[ "$ip" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || return 1
  local -a octets=()
  IFS=. read -ra octets <<<"$ip"
  for o in "${octets[@]}"; do
    (( 10#$o <= 255 )) || return 1
  done
  return 0
}

validate_int_range() { # <Name> <Wert> <Min> <Max>
  local name="$1" val="$2" minv="$3" maxv="$4"
  [[ "$val" =~ ^[0-9]+$ ]] || die "${name} muss eine Ganzzahl sein (ist: '${val}')."
  (( 10#$val >= minv && 10#$val <= maxv )) || die "${name} muss zwischen ${minv} und ${maxv} liegen (ist: ${val})."
}

validate_settings() {
  if ! [[ "$WEB_PORT" =~ ^[0-9]+$ ]] || (( 10#$WEB_PORT < 1024 || 10#$WEB_PORT > 65535 )); then
    die "WEB_PORT muss zwischen 1024 und 65535 liegen (ist: ${WEB_PORT})."
  fi
  [[ "$NET_MODE" == "dhcp" || "$NET_MODE" == "static" ]] || die "NET_MODE muss 'dhcp' oder 'static' sein."
  validate_int_range "VAR_DISK (GB)" "${VAR_DISK}" 2 1000
  validate_int_range "VAR_CPU" "${VAR_CPU}" 1 64
  validate_int_range "VAR_RAM (MB)" "${VAR_RAM}" 512 1048576
  validate_int_range "VAR_SWAP (MB)" "${VAR_SWAP}" 0 16384
  [[ "$BRIDGE" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || die "BRIDGE ist ungültig (ist: '${BRIDGE}')."
  if have ip; then
    ip link show "$BRIDGE" >/dev/null 2>&1 || die "Bridge/Interface '${BRIDGE}' existiert auf dem Host nicht ('ip link' prüfen oder BRIDGE setzen)."
  fi
  if [[ "$NET_MODE" == "static" ]]; then
    [[ "$NET_CIDR" =~ ^(.+)/([0-9]+)$ ]] || die "NET_CIDR muss die Form IPv4/Prefixlen haben (ist: '${NET_CIDR}')."
    local cidr_ip="${BASH_REMATCH[1]}" cidr_len="${BASH_REMATCH[2]}"
    valid_ipv4 "${cidr_ip}" || die "NET_CIDR enthält keine gültige IPv4-Adresse (ist: '${NET_CIDR}')."
    (( 10#${cidr_len} <= 32 )) || die "NET_CIDR-Prefixlen muss <= 32 sein (ist: '${NET_CIDR}')."
    valid_ipv4 "${NET_GW}" || die "NET_GW ist keine gültige IPv4-Adresse (ist: '${NET_GW}')."
  fi
  if [[ -n "${TIMEZONE_OVERRIDE:-}" && "${TIMEZONE_OVERRIDE}" != "host" && ! -e "/usr/share/zoneinfo/${TIMEZONE_OVERRIDE}" ]]; then
    die "TIMEZONE_OVERRIDE '${TIMEZONE_OVERRIDE}' existiert nicht unter /usr/share/zoneinfo."
  fi
  if [[ "${ADMIN_PASSWORD}" == "admin" ]]; then
    msg_warn "ADMIN_PASSWORD ist der unsichere Default 'admin' – nach der Installation ändern oder ADMIN_PASSWORD per Env setzen."
  fi
}

resolve_self() {
  local cand="${BASH_SOURCE[0]:-}"
  if [[ -z "$cand" || "$cand" == "bash" || ! -f "$cand" || ! -r "$cand" ]]; then
    cand="$0"
  fi
  if [[ -f "$cand" && -r "$cand" && "$(head -c 2 "$cand" 2>/dev/null)" == "#!" ]]; then
    readlink -f "$cand"
    return 0
  fi
  msg_warn "Script wurde gepipe't – lade Kopie für den Container-Transfer …"
  fetch_to "$SCRIPT_URL" "${TMPDIR_INSTALL}/${APP_ID}-install.sh"
  local path
  path="$(readlink -f "${TMPDIR_INSTALL}/${APP_ID}-install.sh")"
  [[ -s "$path" ]] || die "Heruntergeladene Installer-Kopie fehlt/ist leer: ${path}"
  [[ "$(head -c 2 "$path" 2>/dev/null)" == "#!" ]] || die "Heruntergeladene Installer-Kopie ist kein Shell-Script (URL/Pin prüfen: ${SCRIPT_URL})."
  printf '%s\n' "$path"
}

create_container() {
  msg_info "Erstelle LXC ${APP_ID} (ID ${CTID}, ${VAR_CPU} vCPU / ${VAR_RAM} MB RAM / ${VAR_DISK} GB Disk, unprivileged) …"
  local ct_password _xt=0
  if xtrace_suspend; then _xt=1; fi
  ct_password="$(openssl rand -hex 8)"
  local tz_args=()
  if [[ -n "${TIMEZONE_OVERRIDE:-}" ]]; then
    tz_args=(--timezone "$TIMEZONE_OVERRIDE")
  elif [[ -r /etc/timezone ]]; then
    tz_args=(--timezone "$(tr -d '[:space:]' </etc/timezone)")
  fi

  pct create "$CTID" "${TEMPLATE_STORAGE}:vztmpl/${TEMPLATE}" \
    --hostname "$APP_ID" \
    --password "$ct_password" \
    --unprivileged "$CT_TYPE" \
    --cores "$VAR_CPU" \
    --memory "$VAR_RAM" \
    --swap "$VAR_SWAP" \
    --rootfs "${STORAGE}:${VAR_DISK}" \
    --net0 "name=eth0,bridge=${BRIDGE},${NET_CFG},firewall=0" \
    --onboot 1 \
    --tags "community-scripts,${APP_ID}" \
    --description "${APP_NAME} – Datenbroker-Lösch-Dashboard. Web-UI: http://<CT-IP>:${WEB_PORT} · Installer: bash -c \$(wget -qLO - ${SCRIPT_URL})" \
    "${tz_args[@]+"${tz_args[@]}"}"
  xtrace_resume "${_xt}"; unset ct_password

  msg_ok "Container erstellt (Root-Passwort wurde zufällig gesetzt und wird nicht angezeigt – am Host einfach 'pct enter ${CTID}' nutzen oder im CT per 'passwd' selbst setzen)."
  # Expliziter Start mit Verifikation: pct create --start 1 schluckt
  # Spawn-Fehler (sync_wait/„Failed to spawn") und meldet trotzdem Erfolg.
  ensure_ct_running
}

wait_for_ct_ip() {
  local attempts=45 ip="" i
  msg_info "Warte auf Netzwerk im Container …"
  for ((i = 1; i <= attempts; i++)); do
    ip="$(pct exec "$CTID" -- sh -c 'hostname -I 2>/dev/null' 2>/dev/null | grep -oE '([0-9]{1,3}\.){3}[0-9]{1,3}' | head -n1 || true)"
    if [[ -n "$ip" ]]; then
      break
    fi
    if (( i % 5 == 0 )); then
      msg_info "Warte auf IPv4 im Container … (${i}×2s)"
    fi
    sleep 2
  done
  [[ -n "$ip" ]] || die "Container hat keine IP erhalten (DHCP/Netzwerk prüfen: pct enter ${CTID})."
  CT_IP="$ip"
  msg_ok "Container-IP: ${CT_IP}"
}

run_guest_phase() {
  local self_path
  self_path="$(resolve_self)"
  [[ "$self_path" != *$'\n'* && -s "$self_path" ]] ||
    die "Interner Fehler: Installer-Pfad ungültig (${self_path@Q})."

  msg_info "Übertrage Installer in den Container …"
  pct push "$CTID" "$self_path" "/root/${APP_ID}-install.sh" >/dev/null
  pct exec "$CTID" -- test -s "/root/${APP_ID}-install.sh" ||
    die "Installer nach pct push im Container nicht vorhanden/leer."

  msg_info "Führe Gast-Installation aus (Log im Container: tail -f ${GUEST_LOG_FILE}) …"
  local _xt=0
  if xtrace_suspend; then _xt=1; fi
  if ! pct exec "$CTID" -- env \
      BS_PHASE=guest \
      MODE="$MODE" \
      WEB_PORT="$WEB_PORT" \
      ADMIN_PASSWORD="$ADMIN_PASSWORD" \
      UPSTREAM_REPO="$UPSTREAM_REPO" \
      CT_IP="${CT_IP:-}" \
      DEBUG="$DEBUG" \
      DEBIAN_FRONTEND=noninteractive \
      LC_ALL=C.UTF-8 LANG=C.UTF-8 \
      bash "/root/${APP_ID}-install.sh"; then
    xtrace_resume "${_xt}"
    msg_error "Gast-Phase fehlgeschlagen – Container-Logauszug:"
    pct exec "$CTID" -- tail -n 80 "$GUEST_LOG_FILE" 2>/dev/null || true
    die "Installation im Container fehlgeschlagen (siehe Auszug oben sowie $LOG_FILE). Der Installer bleibt im CT unter /root/${APP_ID}-install.sh für die Diagnose."
  fi
  xtrace_resume "${_xt}"
  pct exec "$CTID" -- rm -f "/root/${APP_ID}-install.sh" >/dev/null 2>&1 || true
  msg_ok "Übertragener Installer im Container wieder entfernt."
}

do_uninstall() {
  local -a existing_ids=()
  mapfile -t existing_ids < <(find_ct_ids_by_name)
  local target="${TARGET_CTID:-${ENV_CTID:-}}"
  if [[ -z "$target" ]]; then
    if (( ${#existing_ids[@]} == 0 )); then
      die "Kein ${APP_NAME}-Container gefunden (pct list)."
    elif (( ${#existing_ids[@]} > 1 )); then
      die "Mehrere ${APP_NAME}-Container gefunden (IDs: ${existing_ids[*]}). Bitte mit --ctid <ID> genau einen auswählen."
    else
      target="${existing_ids[0]}"
    fi
  fi
  validate_ctid "$target" || die "Ungültige CT-ID für die Deinstallation: '${target}'."
  if (( ${#existing_ids[@]} > 0 )); then
    local found=0 eid
    for eid in "${existing_ids[@]}"; do [[ "$eid" == "$target" ]] && found=1; done
    (( found )) || die "CT ${target} ist nicht unter den '${APP_ID}'-Containern (${existing_ids[*]}) – Abbruch zum Schutz vor falschem Ziel."
  fi
  ensure_ct_identity "$target"
  msg_warn "Deinstalliert ${APP_NAME} inklusive ALLER Daten (Profile, Anfragen-Historie!) aus CT ${target}!"
  confirm_or_die "Wirklich löschen? (pct stop + pct destroy ${target})"
  if ! pct stop "$target" >/dev/null 2>&1; then
    msg_warn "pct stop ${target} ist fehlgeschlagen – pct destroy wird es vermutlich ebenfalls ablehnen."
  fi
  pct destroy --purge "$target"
  msg_ok "Container ${target} entfernt."
}

show_help() {
  cat <<HELP
${APP_NAME} – Proxmox-Installer (Community-Scripts-Stil)

Aufruf:
  bash brokershield.sh [Optionen]

Optionen:
  --update       Neuester Stand im vorhandenen Container
  --uninstall    Container inkl. Daten entfernen (interaktive Bestätigung)
  --ctid N       Vorhandene/vorgesehene CT-ID verwenden
  --port N       Web-UI-Port (Default: ${WEB_PORT})
  --debug        Volles bash -x-Tracing
  -h | --help    Diese Hilfe

Env-Variablen (Auswahl): CTID VAR_DISK VAR_CPU VAR_RAM VAR_SWAP BRIDGE NET_MODE
  NET_CIDR NET_GW WEB_PORT ADMIN_PASSWORD STORAGE TEMPLATE_STORAGE DEBUG
  APP_REF FDB_REF TIMEZONE_OVERRIDE FORCE MODE
  (Defaults stehen im Kopfteil des Scripts.)

Hinweis: BrokerShield ist leichtgewichtig (FastAPI+SQLite) – Standard-
Ressourcen (2 vCPU / 2 GB RAM / 8 GB Disk) reichen komfortabel.
Ollama läuft bewusst extern (BROKERSHIELD_OLLAMA_URL in der UI setzen).
HELP
}

parse_args() {
  while (($#)); do
    case "$1" in
      --update) MODE="update" ;;
      --uninstall) MODE="uninstall" ;;
      --debug) DEBUG=1; enable_debug ;;
      --ctid=*) TARGET_CTID="$(ask_required_value "$1" "${1#--ctid=}")" ;;
      --ctid) TARGET_CTID="$(ask_required_value "$1" "${2:-}")"; shift ;;
      --port=*) WEB_PORT="$(ask_required_value "$1" "${1#--port=}")"; WEB_PORT_EXPLICIT=1 ;;
      --port) WEB_PORT="$(ask_required_value "$1" "${2:-}")"; WEB_PORT_EXPLICIT=1; shift ;;
      -h|--help) show_help; exit 0 ;;
      *) die "Unbekannte Option: $1 (--help anzeigen)" ;;
    esac
    shift
  done
}

detect_existing_port() { # Port aus der bestehenden Unit im CT lesen (für Updates ohne --port)
  pct exec "$CTID" -- sh -c "sed -n 's/.*--port \([0-9][0-9]*\).*/\1/p' /etc/systemd/system/${APP_ID}.service 2>/dev/null | head -n1" 2>/dev/null || true
}

verify_external_web() { # 0 = extern (Host -> CT-IP) erreichbar, 1 = nicht erreichbar
  msg_info "Verifikation von außen: ${APP_NAME} wirklich erreichbar?"
  local external_ok=0 http_code="" curl_rc=0 attempt=0
  local health_url="http://${CT_IP}:${WEB_PORT}/healthz"
  for attempt in 1 2 3 4 5; do
    http_code="$(curl --noproxy '*' -s -m 5 -o /dev/null -w '%{http_code}' "${health_url}" 2>/dev/null)"
    curl_rc=$?
    if [[ "${http_code}" == "200" ]]; then
      external_ok=1
      break
    fi
    if (( attempt < 5 )); then sleep 2; fi
  done
  if (( external_ok )); then
    msg_ok "Web-UI vom Host aus erreichbar (HTTP 200): ${health_url}"
    return 0
  fi
  msg_error "Web-UI vom Host aus NICHT erreichbar: ${health_url} (letzter HTTP-Code: ${http_code:-keiner}, curl-rc: ${curl_rc})"
  msg_error "Diagnose:"
  msg_error "  pct exec ${CTID} -- systemctl status ${APP_ID}"
  msg_error "  pct exec ${CTID} -- journalctl -u ${APP_ID} -n 60 --no-pager"
  msg_error "  pct exec ${CTID} -- ss -tlnp | grep ${WEB_PORT}"
  msg_error "Netzwerk/Bridge/Firewall zwischen Host und CT prüfen, wenn der gast-interne Check erfolgreich war."
  return 1
}

print_host_success() {
  local pw_hint
  if [[ "${ADMIN_PASSWORD}" == "admin" ]]; then
    pw_hint="Passwort 'admin' (Default! in der UI ändern!)"
  else
    pw_hint="Passwort wie gesetzt (ADMIN_PASSWORD/Env-Datei, wird nicht angezeigt)"
  fi
  cat <<SUCCESS

========================================================================
  Installation abgeschlossen ✔  —  Deine Daten. Deine Hoheit.
------------------------------------------------------------------------
  Web-UI   :  http://${CT_IP}:${WEB_PORT}
  Login    :  ${pw_hint}
  Container:  ${APP_ID} (ID ${CTID}, unprivileged, onboot=1)
  Einstieg :  pct enter ${CTID}
  Update   :  Einzeiler erneut ausführen (erkennt den Container automatisch)
  Deinstall:  bash brokershield.sh --uninstall
  Logs     :  Host: ${LOG_FILE} · CT: ${GUEST_LOG_FILE}
========================================================================

SUCCESS
}

host_main() {
  parse_args "$@"
  acquire_lock

  # Deinstallieren braucht weder GitHub noch Port-/jq-Checks (offline möglich).
  if [[ "$MODE" == "uninstall" ]]; then
    [[ $EUID -eq 0 ]] || die "Bitte als root auf dem Proxmox-Host ausführen (sudo su -)."
    [[ -d /etc/pve ]] || die "Dies ist kein Proxmox-VE-Host (/etc/pve fehlt)."
    have pct || die "pct nicht gefunden – nur auf Proxmox VE ausführen."
    do_uninstall
    return 0
  fi

  check_host_prereqs
  validate_settings
  check_upstream_reachable

  cat <<BANNER
  ____  ____  _   _ ____    _____ _   _  ____ ___ ____ _____ ____
 | __ )|  _ \| | | |  _ \  | ____| | | |/ ___|_ _/ ___| ____|  _ \
 |  _ \| |_) | | | | |_) | |  _| | |_| | |  _ | |\___ \  _| | |_) |
 | |_) |  _ <| |_| |  _ <  | |___|  _  | |_| || | ___) | |___|  _ <
 |____/|_| \_\\___/|_| \_\ |_____|_| |_|\____|___|____/|_____|_| \_\

  BrokerShield – Proxmox-LXC-Installer (Community-Scripts-Stil)
  Digitale Souveränität: ~2200 Datenbroker im Blick behalten (eraser + EU-Kuratierung + US-Register)
BANNER

  # Existierende Container erkennen → Ziel eindeutig auflösen (kein stilles head -n1).
  local -a existing_ids=()
  mapfile -t existing_ids < <(find_ct_ids_by_name)
  local desired="${TARGET_CTID:-${ENV_CTID:-}}" existing=""
  if (( ${#existing_ids[@]} > 1 )); then
    local in_list=0 eid
    for eid in "${existing_ids[@]}"; do [[ "$eid" == "$desired" ]] && in_list=1; done
    (( in_list )) || die "Mehrere ${APP_NAME}-Container gefunden (IDs: ${existing_ids[*]}). Bitte genau einen per --ctid wählen (Update/Uninstall) oder alle entfernen."
    existing="$desired"
  elif (( ${#existing_ids[@]} == 1 )); then
    existing="${existing_ids[0]}"
  fi

  if [[ -n "$desired" && -n "$existing" && "$desired" != "$existing" ]]; then
    die "Gefundener ${APP_ID}-Container hat ID ${existing}, gewünscht ist ${desired}. Abbruch – kein Update auf den fremden Container. Ohne --ctid/CTID wird der vorhandene Container erkannt."
  fi
  if [[ -n "$desired" ]]; then
    CTID="$desired"
  elif [[ -n "$existing" ]]; then
    CTID="$existing"
  fi

  if [[ -n "$existing" && "$MODE" == "install" && ( -z "$desired" || "$desired" == "$existing" ) ]]; then
    MODE="update"
    msg_info "Vorhandener Container erkannt (ID ${existing}) – wechsle in den Update-Modus."
  fi

  if [[ "$MODE" == "update" ]]; then
    CTID="${CTID:?Keine CT-ID für Update ermittelbar (--ctid angeben)}"
    ensure_ct_identity "$CTID"
    # Port des bestehenden CT übernehmen, wenn der Nutzer keinen explizit gesetzt hat.
    if (( ! WEB_PORT_EXPLICIT )); then
      local existing_port=""
      existing_port="$(detect_existing_port)"
      if [[ "$existing_port" =~ ^[0-9]+$ ]]; then
        WEB_PORT="$existing_port"
        msg_info "Übernehme bestehenden Web-Port ${WEB_PORT} aus dem Container."
      else
        msg_warn "Bestehender Web-Port nicht ermittelbar – verwende ${WEB_PORT}."
      fi
    fi
    validate_settings
    msg_info "Stelle lauffähigen Container ${CTID} sicher …"
    ensure_ct_running
    wait_for_ct_ip
    run_guest_phase
    verify_external_web || die "Update ist installiert, aber die Web-UI ist vom Host aus nicht erreichbar – Diagnose oben."
    msg_ok "Update abgeschlossen → http://${CT_IP}:${WEB_PORT}"
    return 0
  fi

  # Frische Installation: erst alle Parameter erfragen, dann teure/lange Schritte.
  CTID="${CTID:-$(next_free_ctid)}"
  CTID="$(ask_default "CT-ID" "$CTID")"
  validate_ctid "$CTID" || die "Ungültige CT-ID: '${CTID}' (erwartet: 100–999999999)."
  if id_in_use "$CTID"; then
    die "CT/VM-ID ${CTID} ist bereits vergeben (pct list / qm list prüfen)."
  fi

  VAR_DISK="$(ask_default "Disk (GB)" "$VAR_DISK")"
  VAR_CPU="$(ask_default "vCPU-Kerne" "$VAR_CPU")"
  VAR_RAM="$(ask_default "RAM (MB)" "$VAR_RAM")"
  VAR_SWAP="$(ask_default "Swap (MB)" "${VAR_SWAP:-512}")"
  WEB_PORT="$(ask_default "Web-Port" "$WEB_PORT")"
  BRIDGE="$(ask_default "Bridge" "$BRIDGE")"
  NET_MODE="$(ask_default "Netzwerkmodus (dhcp/static)" "$NET_MODE")"
  if [[ "$NET_MODE" == "static" ]]; then
    [[ -n "$NET_CIDR" ]] || NET_CIDR="$(ask_default "Statische IP/CIDR (z. B. 192.168.1.100/24)" "")"
    [[ -n "$NET_GW" ]] || NET_GW="$(ask_default "Standard-Gateway (z. B. 192.168.1.1)" "")"
  fi
  ask_admin_password

  validate_settings

  select_storage
  check_thin_pool_space
  ensure_debian_template

  if [[ "$NET_MODE" == "static" ]]; then
    NET_CFG="ip=${NET_CIDR},gw=${NET_GW}"
  fi

  ensure_capacity
  create_container
  wait_for_ct_ip
  run_guest_phase

  verify_external_web || {
    msg_error "Installation ist im Container vorhanden, aber extern nicht erreichbar. Erneuter Lauf wechselt in den Update-Modus: Einzeiler erneut ausführen."
    exit 1
  }
  print_host_success
}

#==============================
# Einstiegspunkt
#==============================
if [[ "$PHASE" == "guest" ]]; then
  exec > >(tee -a "$GUEST_LOG_FILE") 2>&1
  guest_main
else
  host_main "$@"
fi
