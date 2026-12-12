#!/usr/bin/env bash
# One triage Job: install the CLIs, clone the repo, let Claude investigate read-only,
# then send its summary to Pushover. The full answer stays in the Job's logs.
set -euo pipefail

notify() {
    curl -fsS --retry 3 https://api.pushover.net/1/messages.json \
        --form-string "token=${PUSHOVER_TOKEN}" \
        --form-string "user=${PUSHOVER_USER_KEY}" \
        --form-string "title=$1" \
        --form-string "message=${2:0:1024}" \
        >/dev/null
}
trap 'notify "Triage failed: ${ALERT_NAMES}" "Line ${LINENO}. kubectl -n observability logs job/${JOB_NAME}"' ERR

bin="${HOME}/bin"
mkdir -p "${bin}"
export PATH="${bin}:${HOME}/.local/bin:${PATH}"

curl -fsSL "https://dl.k8s.io/release/v${KUBECTL_VERSION}/bin/linux/amd64/kubectl" -o "${bin}/kubectl"
curl -fsSL "https://github.com/siderolabs/talos/releases/download/v${TALOSCTL_VERSION}/talosctl-linux-amd64" -o "${bin}/talosctl"
curl -fsSL "https://github.com/fluxcd/flux2/releases/download/v${FLUX_VERSION}/flux_${FLUX_VERSION}_linux_amd64.tar.gz" | tar -xz -C "${bin}" flux
chmod +x "${bin}/kubectl" "${bin}/talosctl"
curl -fsSL https://claude.ai/install.sh | bash -s "${CLAUDE_VERSION}" >/dev/null

# The mounted talosconfig is read-only; copy it so the node can be set once
export TALOSCONFIG="${HOME}/talosconfig"
cp /var/run/secrets/talos.dev/config "${TALOSCONFIG}"
talosctl config node "${NODE}"

git clone --quiet --depth 1 https://github.com/chillincool/chillincool-infra "${HOME}/repo"
printf '%s\n' "${ALERTS}" >"${HOME}/alerts.json"
cd "${HOME}/repo"

echo "Triage for: ${ALERT_NAMES}"
printf '%s\n' "${ALERTS}"

# Everything outside this list is denied in print mode. RBAC and the os:reader Talos role
# are what actually keep it read-only; the list keeps it off the network (no curl, no web).
summary=$(claude -p "$(cat /app/prompt.md)" \
    --model "${CLAUDE_MODEL}" \
    --max-turns 40 \
    --output-format text \
    --allowedTools \
        "Read" "Grep" "Glob" \
        "Bash(kubectl get:*)" "Bash(kubectl describe:*)" "Bash(kubectl logs:*)" \
        "Bash(kubectl top:*)" "Bash(kubectl events:*)" "Bash(kubectl explain:*)" \
        "Bash(flux get:*)" "Bash(flux events:*)" "Bash(flux logs:*)" "Bash(flux tree:*)" \
        "Bash(talosctl get:*)" "Bash(talosctl logs:*)" "Bash(talosctl dmesg:*)" \
        "Bash(talosctl services:*)" "Bash(talosctl service:*)" "Bash(talosctl health:*)" \
        "Bash(talosctl usage:*)" "Bash(talosctl mounts:*)" "Bash(talosctl memory:*)" \
        "Bash(git log:*)" "Bash(git show:*)" \
        "Bash(grep:*)" "Bash(head:*)" "Bash(tail:*)" "Bash(sort:*)" "Bash(uniq:*)" "Bash(wc:*)")

echo "----- summary -----"
printf '%s\n' "${summary}"
notify "Claude: ${ALERT_NAMES}" "${summary}"
