# NormaLabel

<p align="center"><img src="docs/logo/normalabel-logo.png" alt="NormaLabel logo: a thermal printer printing a shipping label" width="220"></p>

An AirPrint printer for your network that turns any shipping label PDF (eBay, Vinted, Pirate Ship and the like) into a correctly sized 4x6 label on a Westinghouse WHTP203e thermal printer.

You print from an iPhone, iPad or Mac as usual. NormaLabel finds the label on the page, rotates it, fits it to 4x6 at 203 dpi, and sends it to the printer over the network.

```
iPhone / Mac ──AirPrint──▶ NormaLabel (CUPS queue in this container)
                              │  PDF
                              ▼
                   find label · rotate · fit 4x6 · 203 dpi · 1-bit
                              │  TSPL2 over TCP 9100
                              ▼
                      Westinghouse WHTP203e
```

## What you need

- A WHTP203e (or another TSPL2 printer that takes raw jobs on TCP 9100) on your network, with a fixed IP address.
- A Docker host on the same network.
- A way for the container to be seen on the network: its own IP on a **macvlan** network (recommended), or **host** networking.

## Run it

The image is `richamillion/normalabel` on Docker Hub. `latest` is always a tested version; each version also has its own tag, such as `2026.12.29.2`.

### docker compose (macvlan)

Create a macvlan network that matches your LAN once (change the subnet, gateway and parent interface):

```sh
docker network create -d macvlan \
  --subnet=192.168.1.0/24 --gateway=192.168.1.1 -o parent=eth0 lan
```

`compose.yaml`:

```yaml
services:
  normalabel:
    image: richamillion/normalabel:latest
    container_name: normalabel
    hostname: normalabel              # shows up as normalabel.local
    restart: unless-stopped
    networks:
      lan:
        ipv4_address: 192.168.1.190   # a free address on your LAN
    environment:
      PRINTER_HOST: 192.168.1.100     # the label printer's IP (required)
      DISPLAY_NAME: NormaLabel        # name in the print dialog
    volumes:
      - ./data:/data                  # job history
      - ./ssl:/etc/cups/ssl           # CUPS certificate, kept across updates

networks:
  lan:
    external: true
```

```sh
docker compose up -d
docker compose logs -f        # expect: Advertising "NormaLabel"
```

### docker run (host networking)

```sh
docker run -d --name normalabel --network host --restart unless-stopped \
  -e PRINTER_HOST=192.168.1.100 \
  -v "$PWD/data:/data" -v "$PWD/ssl:/etc/cups/ssl" \
  richamillion/normalabel
```

With host networking, nothing else on the host may use port 631 or run a Bonjour responder. Stop the host's CUPS (`sudo systemctl disable --now cups cups.socket`). For a host avahi-daemon, stop it the same way, or set `USE_HOST_AVAHI=1` and mount `/etc/avahi/services:/etc/avahi/services` so the host publishes the printer.

To update either way: pull the new image and recreate the container (`docker compose pull && docker compose up -d`).

## Print

- **iPhone or iPad:** open the label PDF, then Share > Print, and choose **NormaLabel**. Leave the paper size at Letter. A page that is already 4x6 or 6x4 prints full size, rotated to fit; on a Letter or A4 page the label is found and cropped.
- **Mac:** System Settings > Printers & Scanners > Add Printer, pick **NormaLabel** (AirPrint), then print as usual.

Every page with a label prints. Blank pages and pages without a label, such as instructions, are skipped. If the printer is off, the job waits and prints once it's back.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `PRINTER_HOST` | none, required | IP address or host name of the label printer |
| `PRINTER_PORT` | `9100` | Printer's raw TCP port |
| `DISPLAY_NAME` | `NormaLabel` | Name shown in the print dialog |
| `QUEUE_NAME` | `NormaLabel` | CUPS queue name |
| `LOCATION` | empty | Location shown with the printer |
| `DENSITY` | `8` | Darkness, 0 to 15 |
| `SPEED` | `4` | Inches per second, 2 to 6 (slower gives crisper barcodes) |
| `GAP_MM` | `3` | Gap between labels |
| `DIRECTION` | `1` | Set `0` if labels come out upside down |
| `TEAR` | `1` | `0` turns off tear-off mode, so the printer doesn't feed each label out to the tear bar |
| `KEEP_JOBS` | `50` | How many past jobs to keep in `/data/jobs` |
| `ALLOW_FROM` | empty | Other subnets allowed to print, space-separated, e.g. `192.168.20.0/24` |
| `USE_HOST_AVAHI` | `0` | `1` to let the host's avahi-daemon advertise the printer |

## Networks and VLANs

- **Discovery:** Bonjour doesn't cross VLANs by itself. Phones on another VLAN need mDNS reflection on your router, plus a firewall rule allowing TCP 631 to NormaLabel's IP.
- **Who can print:** only NormaLabel's own subnet by default. Add other subnets with `ALLOW_FROM` if clients there get "forbidden" errors.
- **Printer access:** NormaLabel's IP must reach the printer on TCP 9100.
- **macvlan:** the Docker host itself can't reach a macvlan container's IP. Test from another device.

## Troubleshooting

- **Job history:** each job is kept in `data/jobs/<time>-job<N>/`, with the PDF as received (`input.pdf`), each label as sent (`label-p1.png`, …) and `report.json` with what NormaLabel decided for each page.
- **Queue status:** `http://<normalabel-ip>:631/printers/NormaLabel`
- **Not listed on the phone:** from a Mac on the same network, `dns-sd -B _ipp._tcp` should list NormaLabel. If it doesn't, check the network setup above.
- **Try a PDF without printing:**
  ```sh
  docker exec normalabel python3 /opt/normalabel/normalize.py /data/some-label.pdf
  ```
  This writes `<name>_p1.png` (a preview) and `<name>_p1.tspl` next to the PDF.

## Building it yourself

`docker build -t normalabel .` from this folder, then use `normalabel` as the image.

## License

Copyright (C) 2026 [Richamillion](https://github.com/Richamillion). Licensed under the [GNU General Public License v3.0](LICENSE): you can use, share and change it, as long as you keep this credit and share your changes under the same license.
