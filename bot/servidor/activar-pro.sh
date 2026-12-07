#!/usr/bin/env bash
# Activa el aprendizaje de portales nuevos con TU suscripción de Claude (Pro/Max), vía Claude Code.
# SOLO para uso personal durante el piloto. Antes de abrir la app al público, usa activar-ia.sh (API key).
# Uso:  sudo bash /opt/factura/bot/servidor/activar-pro.sh
set -e
[ "$(id -u)" = 0 ] || { echo "Corre: sudo bash $0"; exit 1; }
DIR=/opt/factura
CLAUDE=/home/factura/.local/bin/claude
sudo -u factura git -C "$DIR" pull --ff-only
sudo -u factura "$DIR/venv/bin/pip" install -q -r "$DIR/bot/requirements.txt"
if [ ! -x "$CLAUDE" ]; then
  echo "Instalando Claude Code..."
  sudo -u factura -H bash -c 'curl -fsSL https://claude.ai/install.sh | bash'
fi
if [ "$1" != "--solo-token" ]; then
  echo
  echo "1) Abre el enlace que aparece abajo, inicia sesión con tu cuenta de Claude y autoriza."
  echo "2) Pega aquí el código que te da la página."
  echo "3) Al final se muestra un token que empieza con sk-ant-oat: cópialo (botón 'Copy from terminal')."
  echo "   (Si el enlace sale cortado: genera el token en tu Mac con 'claude setup-token' y corre este"
  echo "    script con --solo-token)"
  echo
  sudo -u factura -H "$CLAUDE" setup-token
fi
echo
echo "Pega el token que empieza con sk-ant-oat (no se mostrará):"
read -rs TOKEN; echo
case "$TOKEN" in sk-ant-*) ;; *) echo "Eso no parece el token (debe empezar con sk-ant-). No cambié nada."; exit 1;; esac
sed -i '/^CLAUDE_CODE_OAUTH_TOKEN=/d;/^CLAUDE_BIN=/d' /etc/factura.env
echo "CLAUDE_CODE_OAUTH_TOKEN=$TOKEN" >> /etc/factura.env
echo "CLAUDE_BIN=$CLAUDE" >> /etc/factura.env
chmod 600 /etc/factura.env
systemctl restart factura-bot
sleep 5
systemctl --no-pager status factura-bot | head -6
echo; echo "Listo: los portales nuevos se aprenden con tu suscripción de Claude."
