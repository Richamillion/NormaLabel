#!/bin/bash
# NormaLabel - Copyright (C) 2026 Richamillion (https://github.com/Richamillion)
# Licensed under the GNU General Public License v3.0. Keep this notice when you share or change this file.
# Starts CUPS, (re)creates the label queue from environment settings, and
# advertises it over Bonjour as an AirPrint printer.
set -euo pipefail

: "${PRINTER_HOST:?Set PRINTER_HOST to the IP address of the label printer}"
PRINTER_PORT="${PRINTER_PORT:-9100}"
QUEUE_NAME="${QUEUE_NAME:-NormaLabel}"
DISPLAY_NAME="${DISPLAY_NAME:-NormaLabel}"
LOCATION="${LOCATION:-}"
USE_HOST_AVAHI="${USE_HOST_AVAHI:-0}"

log() { echo "[normalabel] $*"; }

# --- settings file read by the CUPS backend (CUPS strips our env vars) -------
mkdir -p /etc/normalabel /data/jobs
python3 - <<EOF
import json
json.dump({
  "printer": {
    "density":   int("${DENSITY:-8}"),
    "speed":     int("${SPEED:-4}"),
    "gap_mm":    float("${GAP_MM:-3}"),
    "direction": int("${DIRECTION:-1}"),
    "tear":      "${TEAR:-1}" not in ("0", "false", "no"),
  },
  "jobs_dir":  "/data/jobs",
  "keep_jobs": int("${KEEP_JOBS:-50}"),
}, open("/etc/normalabel/config.json", "w"), indent=2)
EOF
chmod 644 /etc/normalabel/config.json
chown -R lp:lp /data

# --- CUPS --------------------------------------------------------------------
# Extra client subnets (other VLANs) allowed to print, e.g. "192.168.100.0/24"
sed -i '/^  # normalabel-allow$/,+1d' /etc/cups/cupsd.conf   # drop previous run's
for net in ${ALLOW_FROM:-}; do
  sed -i "s|^  Allow @LOCAL\$|&\n  # normalabel-allow\n  Allow $net|" /etc/cups/cupsd.conf
  log "Allowing printing from $net"
done
rm -f /run/cups/cups.sock
mkdir -p /run/cups
/usr/sbin/cupsd -f &
CUPSD_PID=$!
for _ in $(seq 1 30); do
  lpstat -r >/dev/null 2>&1 && break
  sleep 0.5
done
lpstat -r >/dev/null 2>&1 || { log "cupsd did not start"; exit 1; }

log "Configuring queue $QUEUE_NAME -> normalabel://$PRINTER_HOST:$PRINTER_PORT"
lpadmin -x "$QUEUE_NAME" 2>/dev/null || true
lpadmin -p "$QUEUE_NAME" -E \
  -v "normalabel://$PRINTER_HOST:$PRINTER_PORT" \
  -P /opt/normalabel/normalabel.ppd \
  -D "$DISPLAY_NAME" -L "$LOCATION" \
  -o printer-is-shared=true \
  -o printer-error-policy=abort-job \
  -o PageSize=Letter
lpadmin -d "$QUEUE_NAME"

# --- Bonjour / AirPrint advertisement ---------------------------------------
# CUPS's own DNS-SD is off (Browsing No); a static Avahi service file carries
# the full AirPrint TXT record so iOS lists the queue.
SERVICE_DIR=/etc/avahi/services
mkdir -p "$SERVICE_DIR"
SVC="$SERVICE_DIR/normalabel-$QUEUE_NAME.service"
cat > "$SVC" <<EOF
<?xml version="1.0" standalone='no'?>
<!DOCTYPE service-group SYSTEM "avahi-service.dtd">
<service-group>
  <name replace-wildcards="yes">$DISPLAY_NAME</name>
  <service>
    <type>_ipp._tcp</type>
    <subtype>_universal._sub._ipp._tcp</subtype>
    <port>631</port>
    <txt-record>txtvers=1</txt-record>
    <txt-record>qtotal=1</txt-record>
    <txt-record>rp=printers/$QUEUE_NAME</txt-record>
    <txt-record>ty=$DISPLAY_NAME (4x6 auto-crop)</txt-record>
    <txt-record>note=$LOCATION</txt-record>
    <txt-record>product=(GPL Ghostscript)</txt-record>
    <txt-record>printer-state=3</txt-record>
    <txt-record>printer-type=0x801046</txt-record>
    <txt-record>Transparent=T</txt-record>
    <txt-record>Binary=T</txt-record>
    <txt-record>Color=F</txt-record>
    <txt-record>Duplex=F</txt-record>
    <txt-record>Copies=T</txt-record>
    <txt-record>pdl=application/octet-stream,application/pdf,application/postscript,image/jpeg,image/png,image/pwg-raster,image/urf</txt-record>
    <txt-record>URF=DM3</txt-record>
    <txt-record>kind=document,envelope,label</txt-record>
  </service>
</service-group>
EOF
log "Advertising \"$DISPLAY_NAME\" via $SVC"

if [ "$USE_HOST_AVAHI" = "1" ]; then
  log "USE_HOST_AVAHI=1: the host's avahi-daemon publishes the service file"
  wait "$CUPSD_PID"
else
  rm -f /run/avahi-daemon/pid
  avahi-daemon --no-chroot --no-drop-root &
  AVAHI_PID=$!
  # if either daemon dies, exit so Docker's restart policy brings both back
  wait -n "$CUPSD_PID" "$AVAHI_PID"
  log "a daemon exited; stopping container"
  exit 1
fi
