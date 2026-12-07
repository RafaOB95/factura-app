#!/bin/bash
# Instala el bot de facturación en un servidor Ubuntu 24.04 (Lightsail, Hetzner, etc.).
# Se corre una vez, como root (el "launch script" de Lightsail lo hace solo):
#   curl -fsSL https://raw.githubusercontent.com/RafaOB95/factura-app/main/bot/servidor/instalar.sh | bash
# Después, entra por SSH y corre:  sudo factura-config
set -euxo pipefail
export DEBIAN_FRONTEND=noninteractive

REPO=https://github.com/RafaOB95/factura-app.git
DIR=/opt/factura

# 1. Memoria de respaldo (el navegador del bot + el OCR caben mejor con 2 GB de swap)
if ! swapon --show | grep -q /swapfile; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

# 2. Paquetes del sistema
apt-get update
apt-get install -y git python3-venv python3-pip tzdata
timedatectl set-timezone America/Mexico_City || true

# 3. Usuario sin privilegios para el bot
id factura &>/dev/null || useradd --system --create-home --home-dir /home/factura --shell /usr/sbin/nologin factura

# 4. Código
if [ -d "$DIR/.git" ]; then git -C "$DIR" pull --ff-only; else git clone --depth 1 "$REPO" "$DIR"; fi
chown -R factura:factura "$DIR"

# 5. Python + navegador
sudo -u factura python3 -m venv "$DIR/venv"
sudo -u factura "$DIR/venv/bin/pip" install --upgrade pip
sudo -u factura "$DIR/venv/bin/pip" install -r "$DIR/bot/requirements.txt"
"$DIR/venv/bin/playwright" install-deps chromium
sudo -u factura env HOME=/home/factura "$DIR/venv/bin/playwright" install chromium

# 6. Comando para poner las llaves (no se guardan en el script de arranque)
cat > /usr/local/bin/factura-config <<'EOS'
#!/bin/bash
set -e
[ "$(id -u)" = 0 ] || { echo "Córrelo con sudo: sudo factura-config"; exit 1; }
echo "Pega los datos de Supabase (Project Settings). No se muestran en pantalla."
read -rp  "SUPABASE_URL (https://....supabase.co): " URL
read -rsp "SUPABASE_SERVICE_ROLE_KEY (secret / service_role): " KEY; echo
read -rsp "DATABASE_URL (Connect → Session pooler, con tu contraseña): " DB; echo
umask 077
cat > /etc/factura.env <<EOF
SUPABASE_URL=$URL
SUPABASE_SERVICE_ROLE_KEY=$KEY
DATABASE_URL=$DB
EOF
chown root:factura /etc/factura.env && chmod 640 /etc/factura.env
systemctl enable --now factura-bot
systemctl restart factura-bot
sleep 5
systemctl --no-pager status factura-bot | head -15
echo; echo "Listo. Para ver qué hace el bot:  sudo journalctl -u factura-bot -f"
EOS
chmod 755 /usr/local/bin/factura-config

# 7. Servicio: arranca solo, se reinicia si falla, y se actualiza del repo al arrancar
cat > /etc/systemd/system/factura-bot.service <<EOF
[Unit]
Description=Bot de facturación (lector + portales)
After=network-online.target
Wants=network-online.target
ConditionPathExists=/etc/factura.env

[Service]
User=factura
WorkingDirectory=$DIR/bot
EnvironmentFile=/etc/factura.env
Environment=HOME=/home/factura PYTHONUNBUFFERED=1
ExecStartPre=-/usr/bin/git -C $DIR pull --ff-only
ExecStartPre=-$DIR/venv/bin/pip install -q -r $DIR/bot/requirements.txt
ExecStart=$DIR/venv/bin/python -m backend.worker
Restart=always
RestartSec=15
MemoryMax=1800M

[Install]
WantedBy=multi-user.target
EOF

# Reinicio diario de madrugada para tomar actualizaciones del código
cat > /etc/cron.d/factura-bot <<'EOF'
30 4 * * * root systemctl try-restart factura-bot
EOF

systemctl daemon-reload
echo "Instalación terminada. Falta: sudo factura-config" | tee /home/factura/LEEME.txt
