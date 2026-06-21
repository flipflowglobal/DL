#!/data/data/com.termux/files/usr/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
# AUREON — Termux SSH Remote Access Helper
# Branch: termux/android-build
#
# Sets up openssh in Termux so you can SSH into your Android device
# from a laptop/desktop and run AUREON remotely.
#
# Usage:
#   bash termux-ssh.sh setup    # install openssh, generate keys, start sshd
#   bash termux-ssh.sh start    # start sshd
#   bash termux-ssh.sh stop     # stop sshd
#   bash termux-ssh.sh status   # show connection info
#   bash termux-ssh.sh key      # print public key
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
info() { echo -e "${GREEN}[SSH]${NC} $*"; }
warn() { echo -e "${YELLOW}[SSH]${NC} $*"; }
die()  { echo -e "${RED}[SSH]${NC} $*"; exit 1; }

CMD="${1:-status}"

case "$CMD" in
    setup)
        info "Installing openssh …"
        pkg install -y openssh

        info "Generating SSH host keys (if missing) …"
        [[ -f ~/.ssh/id_ed25519 ]] || ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519 -N ""

        info "Setting a password for SSH login …"
        passwd

        info "Starting sshd on port 8022 …"
        sshd

        IP=$(ip route get 8.8.8.8 2>/dev/null | awk '{print $7; exit}' || hostname -I | awk '{print $1}')
        USER=$(whoami)

        echo
        echo "  ╔══════════════════════════════════════════════════╗"
        echo "  ║  SSH access configured                           ║"
        echo "  ╚══════════════════════════════════════════════════╝"
        echo
        echo "  From your laptop/desktop:"
        echo "    ssh -p 8022 ${USER}@${IP}"
        echo
        echo "  Device IP:  ${IP}"
        echo "  Port:       8022"
        echo "  Username:   ${USER}"
        echo
        echo "  Grant storage access (run once in Termux):"
        echo "    termux-setup-storage"
        echo
        ;;

    start)
        info "Starting sshd on port 8022 …"
        pkill sshd 2>/dev/null || true
        sshd
        info "sshd started"
        ;;

    stop)
        pkill sshd 2>/dev/null && info "sshd stopped" || warn "sshd was not running"
        ;;

    status)
        IP=$(ip route get 8.8.8.8 2>/dev/null | awk '{print $7; exit}' || hostname -I | awk '{print $1}' || echo "unknown")
        USER=$(whoami)
        if pgrep sshd >/dev/null 2>&1; then
            info "sshd is RUNNING"
            echo "  ssh -p 8022 ${USER}@${IP}"
        else
            warn "sshd is NOT running — start with:  bash termux-ssh.sh start"
        fi
        ;;

    key)
        if [[ -f ~/.ssh/id_ed25519.pub ]]; then
            cat ~/.ssh/id_ed25519.pub
        else
            warn "No public key found. Run: bash termux-ssh.sh setup"
        fi
        ;;

    *)
        echo "Usage: bash termux-ssh.sh [setup|start|stop|status|key]"
        exit 1
        ;;
esac
