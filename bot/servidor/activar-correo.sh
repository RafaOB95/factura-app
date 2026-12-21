#!/usr/bin/env bash
# Buzón de recepción de facturas (solo lectura): el bot lee los correos con factura dirigidos a usuario+alias@gmail.com
# Uso en el servidor:  sudo bash /opt/factura/bot/servidor/activar-correo.sh
set -e
[ "$(id -u)" = 0 ] || { echo "Corre: sudo bash $0"; exit 1; }
read -rp "Correo de Gmail (p. ej. tucorreo@gmail.com): " USUARIO
case "$USUARIO" in *@*) ;; *) echo "Eso no parece un correo. No cambié nada."; exit 1;; esac
echo "Pega la contraseña de aplicación de 16 letras (con o sin espacios). No se mostrará."
read -rs CLAVE; echo
CLAVE=$(echo "$CLAVE" | tr -d ' ')
[ ${#CLAVE} -eq 16 ] || { echo "La contraseña de aplicación debe tener 16 letras. No cambié nada."; exit 1; }
sed -i '/^CORREO_USUARIO=/d;/^CORREO_CLAVE=/d' /etc/factura.env
echo "CORREO_USUARIO=$USUARIO" >> /etc/factura.env
echo "CORREO_CLAVE=$CLAVE" >> /etc/factura.env
chmod 600 /etc/factura.env
systemctl restart factura-bot
sleep 5
systemctl --no-pager status factura-bot | head -5
echo; echo "Listo: el bot revisará ese buzón cada 5 minutos (solo lectura)."
