#!/usr/bin/env bash
# Linux/macOS/WSL SSH deployer & runner for Course Studio on the existing videogen Windows VM.
# Reads .env.deploy (same file used by deploy/windows/redeploy-ssh.ps1). Never stores passwords.
#
# Examples:
#   bash deploy/windows/deploy-courses-ssh.sh --all
#   bash deploy/windows/deploy-courses-ssh.sh --deploy --start-dashboard
#   bash deploy/windows/deploy-courses-ssh.sh --automate --render --auto-approve --publish udemy_bundle,youtube
#   bash deploy/windows/deploy-courses-ssh.sh --tunnel
#   bash deploy/windows/deploy-courses-ssh.sh --all --dry-run
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
ENV_FILE="$REPO_ROOT/.env.deploy"

DEPLOY=false
AUTOMATE=false
RENDER=false
AUTO_APPROVE=false
START_DASHBOARD=false
TUNNEL=false
DRY_RUN=false
TTS_PROVIDER="edge_tts"
PUBLISH="udemy_bundle,youtube"
EXPECTED_CHANNEL="thegdportfolio"
DASHBOARD_PORT=8090
MANIFEST=""
SECTION=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --all) DEPLOY=true; AUTOMATE=true; RENDER=true; AUTO_APPROVE=true; START_DASHBOARD=true; shift ;;
    --deploy) DEPLOY=true; shift ;;
    --automate) AUTOMATE=true; shift ;;
    --render) RENDER=true; shift ;;
    --auto-approve) AUTO_APPROVE=true; shift ;;
    --start-dashboard) START_DASHBOARD=true; shift ;;
    --tunnel) TUNNEL=true; shift ;;
    --dry-run) DRY_RUN=true; shift ;;
    --tts-provider) TTS_PROVIDER="$2"; shift 2 ;;
    --publish) PUBLISH="$2"; shift 2 ;;
    --channel) EXPECTED_CHANNEL="$2"; shift 2 ;;
    --manifest) MANIFEST="$2"; shift 2 ;;
    --section) SECTION="$2"; shift 2 ;;
    --port) DASHBOARD_PORT="$2"; shift 2 ;;
    *) echo "Unknown flag: $1" >&2; exit 2 ;;
  esac
done

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Deploy env file not found: $ENV_FILE" >&2
  exit 1
fi

read_env_val() {
  local key="$1"
  local line
  line="$(grep -E "^[[:space:]]*${key}=" "$ENV_FILE" | tail -n 1 || true)"
  if [[ -z "$line" ]]; then return 0; fi
  local val="${line#*=}"
  val="${val%$'\r'}"
  val="${val#\"}"; val="${val%\"}"
  val="${val#\'}"; val="${val%\'}"
  printf '%s' "$val"
}

DEPLOY_HOST="$(read_env_val DEPLOY_HOST)"
DEPLOY_USER="$(read_env_val DEPLOY_USER)"; DEPLOY_USER="${DEPLOY_USER:-Administrator}"
DEPLOY_PORT="$(read_env_val DEPLOY_PORT)"; DEPLOY_PORT="${DEPLOY_PORT:-22}"
DEPLOY_SSH_KEY="$(read_env_val DEPLOY_SSH_KEY)"
DEPLOY_INSTALL_DIR="$(read_env_val DEPLOY_INSTALL_DIR)"; DEPLOY_INSTALL_DIR="${DEPLOY_INSTALL_DIR:-C:\\videogen}"

if [[ -z "$DEPLOY_HOST" ]]; then
  echo "DEPLOY_HOST is required in $ENV_FILE" >&2
  exit 1
fi

SSH_OPTS=(-p "$DEPLOY_PORT")
SCP_OPTS=(-P "$DEPLOY_PORT")
if [[ -n "$DEPLOY_SSH_KEY" ]]; then
  SSH_OPTS+=(-i "$DEPLOY_SSH_KEY")
  SCP_OPTS+=(-i "$DEPLOY_SSH_KEY")
fi
TARGET="${DEPLOY_USER}@${DEPLOY_HOST}"

if $TUNNEL; then
  echo "==> Forwarding http://127.0.0.1:${DASHBOARD_PORT} -> ${TARGET}:127.0.0.1:${DASHBOARD_PORT}"
  if $DRY_RUN; then
    echo "[DRY RUN] ssh -N -L ${DASHBOARD_PORT}:127.0.0.1:${DASHBOARD_PORT} ${SSH_OPTS[*]} ${TARGET}"
    exit 0
  fi
  exec ssh -N -L "${DASHBOARD_PORT}:127.0.0.1:${DASHBOARD_PORT}" "${SSH_OPTS[@]}" "$TARGET"
fi

REMOTE_BUNDLE="C:/Windows/Temp/course_studio_bundle.tar.gz"
if $DEPLOY; then
  TMP_TAR="$(mktemp /tmp/course_studio_XXXXXX.tar.gz)"
  trap 'rm -f "$TMP_TAR"' EXIT
  echo "==> Packing Course Studio bundle"
  if $DRY_RUN; then
    echo "[DRY RUN] tar -czf $TMP_TAR -C $REPO_ROOT videogen/course_studio videogen/cli.py config/courses courses deploy/windows/course-dashboard.ps1"
    echo "[DRY RUN] scp ${SCP_OPTS[*]} $TMP_TAR ${TARGET}:${REMOTE_BUNDLE}"
  else
    tar -czf "$TMP_TAR" -C "$REPO_ROOT" videogen/course_studio videogen/cli.py config/courses courses deploy/windows/course-dashboard.ps1
    scp "${SCP_OPTS[@]}" "$TMP_TAR" "${TARGET}:${REMOTE_BUNDLE}"
  fi
fi

PS_LOCAL="$(mktemp /tmp/cs_remote_XXXXXX.ps1)"
REMOTE_PS="C:/Windows/Temp/cs_remote_$$.ps1"
REMOTE_PS_WIN="C:\\Windows\\Temp\\cs_remote_$$.ps1"
trap 'rm -f "$PS_LOCAL" "${TMP_TAR:-}"' EXIT

{
  echo "\$ErrorActionPreference = 'Stop'"
  echo "\$inst = '${DEPLOY_INSTALL_DIR}'"
  echo "\$app = Join-Path \$inst 'app'"
  echo "New-Item -ItemType Directory -Force \$app | Out-Null"
  echo "Set-Location \$inst"
  echo "\$env:ENV_FILE = Join-Path \$inst '.env'"
  echo "\$env:DATA_DIR = Join-Path \$inst 'data'"
  echo "\$env:Path = \"\$inst\\bin;\$inst\\venv\\Scripts;\$env:Path\""
  echo "\$env:PYTHONPATH = \$app"
  echo "\$env:PYTHONUNBUFFERED = '1'"
  echo "\$env:COURSE_YOUTUBE_CHANNEL = '${EXPECTED_CHANNEL}'"
  echo "\$py = Join-Path \$inst 'venv\\Scripts\\python.exe'; if (-not (Test-Path \$py)) { \$py = Join-Path \$inst '.venv\\Scripts\\python.exe' }; if (-not (Test-Path \$py)) { \$py = 'python' }"
  echo "Write-Host \"Using python: \$py\""
  if $DEPLOY; then
    echo "tar -xzf 'C:\\Windows\\Temp\\course_studio_bundle.tar.gz' -C \$app"
    echo "Copy-Item -Force \"\$app\\deploy\\windows\\course-dashboard.ps1\" \"\$inst\\course-dashboard.ps1\""
    echo "Remove-Item 'C:\\Windows\\Temp\\course_studio_bundle.tar.gz' -Force -ErrorAction SilentlyContinue"
  fi
  echo "foreach (\$t in @('ffmpeg','ffprobe','rsvg-convert','java','node')) { Write-Host (\"tool \$t : \" + [bool](Get-Command \$t -ErrorAction SilentlyContinue)) }"
  echo "foreach (\$b in @('C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe','C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe','C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe')) { if (Test-Path \$b) { Write-Host \"browser found: \$b\" } }"
  if $AUTOMATE; then
    AUTO_CMD="& \$py -m videogen course automate --manifests-dir \"\$app\\config\\courses\" --courses-dir \"\$app\\courses\" --library-dir \"\$inst\\data\\courses\" --bundles-dir \"\$inst\\data\\bundles\""
    if [[ -n "$MANIFEST" ]]; then AUTO_CMD+=" --manifest '${MANIFEST}'"; else AUTO_CMD+=" --all-courses"; fi
    if [[ -n "$SECTION" ]]; then AUTO_CMD+=" --section '${SECTION}'"; fi
    AUTO_CMD+=" --tts-provider '${TTS_PROVIDER}'"
    if $RENDER; then AUTO_CMD+=" --render"; fi
    if $AUTO_APPROVE; then AUTO_CMD+=" --auto-approve"; fi
    if [[ -n "$PUBLISH" ]]; then AUTO_CMD+=" --publish '${PUBLISH}'"; fi
    echo "$AUTO_CMD"
    echo "if (\$LASTEXITCODE -ne 0) { throw \"course automate exited \$LASTEXITCODE\" }"
  fi
  if $START_DASHBOARD; then
    echo "& \$py -m videogen course dashboard --write-only --manifests-dir \"\$app\\config\\courses\" --courses-dir \"\$app\\courses\" --library-dir \"\$inst\\data\\courses\" --bundles-dir \"\$inst\\data\\bundles\""
    echo "\$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument \"-NoProfile -ExecutionPolicy Bypass -File \"\"\$inst\\course-dashboard.ps1\"\" -InstallDir \"\"\$inst\"\" -HostAddr 127.0.0.1 -Port ${DASHBOARD_PORT}\""
    echo "\$trigger = New-ScheduledTaskTrigger -AtStartup"
    echo "\$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -RunLevel Highest"
    echo "Register-ScheduledTask -TaskName 'course-dashboard' -Action \$action -Trigger \$trigger -Principal \$principal -Force | Out-Null"
    echo "Stop-ScheduledTask -TaskName 'course-dashboard' -ErrorAction SilentlyContinue"
    echo "Start-ScheduledTask -TaskName 'course-dashboard'"
    echo "Write-Host 'Dashboard live at http://127.0.0.1:${DASHBOARD_PORT}/'"
  fi
  echo "Remove-Item \$PSCommandPath -Force -ErrorAction SilentlyContinue"
} > "$PS_LOCAL"

echo "==> Target: ${TARGET} (${DEPLOY_INSTALL_DIR})"
if $DRY_RUN; then
  echo "[DRY RUN] Generated remote PowerShell:"
  sed 's/^/  /' "$PS_LOCAL"
  echo ""
  echo "[TUNNEL] bash deploy/windows/deploy-courses-ssh.sh --tunnel --port ${DASHBOARD_PORT}"
  exit 0
fi

scp "${SCP_OPTS[@]}" "$PS_LOCAL" "${TARGET}:${REMOTE_PS}"
ssh "${SSH_OPTS[@]}" "$TARGET" "powershell -NoProfile -ExecutionPolicy Bypass -File ${REMOTE_PS_WIN}"

echo ""
echo "Done! View the remote dashboard securely:"
echo "  bash deploy/windows/deploy-courses-ssh.sh --tunnel --port ${DASHBOARD_PORT}"
echo "  Then open http://127.0.0.1:${DASHBOARD_PORT}/"
