#!/usr/bin/env bash
# Activa el agente con IA (Claude) para portales que el bot no conoce.
# Uso en el servidor:  sudo bash /opt/factura/bot/servidor/activar-ia.sh
set -e
[ "$(id -u)" = 0 ] || { echo "Corre: sudo bash $0"; exit 1; }
DIR=/opt/factura
sudo -u factura git -C "$DIR" pull --ff-only
sudo -u factura "$DIR/venv/bin/pip" install -q -r "$DIR/bot/requirements.txt"
echo "Pega tu API key de Anthropic (empieza con sk-ant-). No se mostrará."
read -rs KEY; echo
case "$KEY" in sk-ant-*) ;; *) echo "Eso no parece una API key de Anthropic (debe empezar con sk-ant-). No cambié nada."; exit 1;; esac
sed -i '/^ANTHROPIC_API_KEY=/d' /etc/factura.env
echo "ANTHROPIC_API_KEY=$KEY" >> /etc/factura.env
chmod 600 /etc/factura.env
systemctl restart factura-bot
sleep 5
systemctl --no-pager status factura-bot | head -8
echo; echo "Listo: el agente con IA está activo."
