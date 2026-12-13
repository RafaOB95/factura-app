#!/usr/bin/env bash
# Activa la revisión automática: cada vez que un ticket falla, el bot arranca la tarea de Claude
# "Revisar ticket fallido de Factura", que busca la causa, la arregla y vuelve a poner el ticket en la fila.
# La URL y la llave salen de claude.ai/code/routines → la tarea → Add another trigger → API → Generate token.
# Uso:  sudo bash /opt/factura/bot/servidor/activar-revision.sh
set -e
[ "$(id -u)" = 0 ] || { echo "Corre: sudo bash $0"; exit 1; }
echo "Pega la URL del disparador (https://api.anthropic.com/v1/claude_code/routines/.../fire):"
read -r URL
case "$URL" in https://api.anthropic.com/v1/claude_code/routines/*/fire) ;; *) echo "Esa URL no parece la del disparador. No cambié nada."; exit 1;; esac
echo "Pega la llave (empieza con sk-ant-oat01-). No se mostrará:"
read -rs TOK; echo
case "$TOK" in sk-ant-oat01-*) ;; *) echo "Eso no parece la llave del disparador. No cambié nada."; exit 1;; esac
sed -i '/^REVISION_URL=/d;/^REVISION_TOKEN=/d' /etc/factura.env
echo "REVISION_URL=$URL" >> /etc/factura.env
echo "REVISION_TOKEN=$TOK" >> /etc/factura.env
chmod 600 /etc/factura.env
systemctl restart factura-bot
echo "Listo: desde ahora cada ticket que falle le llega a Claude para revisarlo."
