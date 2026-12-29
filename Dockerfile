FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        cups cups-filters cups-client avahi-daemon \
        poppler-utils qpdf tesseract-ocr tesseract-ocr-osd \
        netcat-openbsd procps \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
        pdfplumber==0.11.* numpy pillow opencv-python-headless

# CUPS: listen on the LAN, accept any Host: name (iOS uses <host>.local),
# allow printing from local subnets, and leave Bonjour to the Avahi service
# file written by the entrypoint. Logs go to the container's stdout/stderr.
RUN sed -i \
        -e 's/^Listen localhost:631/Port 631/' \
        -e 's/^Browsing .*/Browsing No/' \
        -e 's|^<Location />$|<Location />\n  Allow @LOCAL|' \
        /etc/cups/cupsd.conf \
    && printf 'ServerAlias *\nDefaultShared Yes\nDefaultEncryption IfRequested\n' >> /etc/cups/cupsd.conf \
    && sed -i -E '/^(ErrorLog|AccessLog|PageLog) /d' /etc/cups/cups-files.conf \
    && printf 'ErrorLog stderr\nAccessLog stderr\nPageLog stderr\n' >> /etc/cups/cups-files.conf \
    && sed -i -e 's/^#\?enable-dbus=.*/enable-dbus=no/' /etc/avahi/avahi-daemon.conf \
    && grep -q '^enable-dbus=no' /etc/avahi/avahi-daemon.conf \
    && grep -q '^Port 631' /etc/cups/cupsd.conf \
    && grep -q 'Allow @LOCAL' /etc/cups/cupsd.conf

COPY app/normalize.py app/normalabel.ppd /opt/normalabel/
# The GPL-3.0 license text travels with the image
COPY LICENSE /opt/normalabel/LICENSE
COPY app/normalabel-backend /usr/lib/cups/backend/normalabel
COPY app/entrypoint.sh /entrypoint.sh
RUN chmod 0755 /usr/lib/cups/backend/normalabel /entrypoint.sh \
    && chmod 0644 /opt/normalabel/*

VOLUME /data
ENTRYPOINT ["/entrypoint.sh"]
