#!/usr/bin/env bash
set -euo pipefail
umask 077

app="$HOME/.local/lib/oci-a1-stack-retry"
cfg="$HOME/.config/oci-a1-stack-retry"
units="$HOME/.config/systemd/user"
here="$(cd -- "$(dirname -- "$0")" && pwd)"
name="oci-a1-stack-retry"

case "${1:-install}" in
  --check)
    systemctl --user start "$name-check.service" || { journalctl --user -u "$name-check.service" -n 30 --no-pager; exit 1; }
    journalctl --user -u "$name-check.service" -n 20 --no-pager
    exit 0 ;;
  --start)
    grep -qx 'CONFIRM_FREE_QUOTA=yes' "$cfg/config.env" || { echo 'Verify the free quota and set CONFIRM_FREE_QUOTA=yes first.' >&2; exit 1; }
    systemctl --user start "$name-check.service"
    systemctl --user enable --now "$name.service"
    printf '%s\n' "Follow logs: journalctl --user -u $name.service -f"
    exit 0 ;;
  --stop)
    systemctl --user disable --now "$name.service"
    printf '%s\n' 'Stopped local retries. An already-submitted OCI job may still finish.'
    exit 0 ;;
  install) ;;
  *) echo 'Usage: bash setup.sh [install|--check|--start|--stop]' >&2; exit 2 ;;
esac

install -d -m 700 "$app" "$cfg" "$units"
install -m 600 "$here/retry.py" "$app/retry.py"
oci_version=3.98.0
if [[ ! -x "$app/venv/bin/python" ]]; then
  python3 -m venv "$app/venv"
fi
installed_version=""
if [[ -x "$app/venv/bin/oci" ]]; then
  installed_version="$("$app/venv/bin/oci" --version 2>/dev/null)" || installed_version=""
fi
if [[ "$installed_version" != "$oci_version" ]]; then
  "$app/venv/bin/python" -m pip install "oci-cli==$oci_version"
fi
if [[ ! -e "$cfg/config.env" ]]; then
  install -m 600 "$here/config.env.example" "$cfg/config.env"
fi
cat > "$units/$name.service" <<'EOF'
[Unit]
Description=Bounded OCI Always Free A1 stack retry

[Service]
Type=simple
Environment=OCI_BIN=%h/.local/lib/oci-a1-stack-retry/venv/bin/oci
EnvironmentFile=%h/.config/oci-a1-stack-retry/config.env
ExecStart=%h/.local/lib/oci-a1-stack-retry/venv/bin/python %h/.local/lib/oci-a1-stack-retry/retry.py --apply
Restart=no
UMask=0077
NoNewPrivileges=true

[Install]
WantedBy=default.target
EOF
cat > "$units/$name-check.service" <<'EOF'
[Unit]
Description=Validate an OCI A1 plan without applying

[Service]
Type=oneshot
Environment=OCI_BIN=%h/.local/lib/oci-a1-stack-retry/venv/bin/oci
EnvironmentFile=%h/.config/oci-a1-stack-retry/config.env
ExecStart=%h/.local/lib/oci-a1-stack-retry/venv/bin/python %h/.local/lib/oci-a1-stack-retry/retry.py
UMask=0077
NoNewPrivileges=true
TimeoutStartSec=32min
EOF
systemctl --user daemon-reload
printf '%s\n' "Installed but NOT started. Edit $cfg/config.env, then run: bash setup.sh --check"
