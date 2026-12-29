# Normalabel

An AirPrint printer for your network that turns any shipping label (eBay,
Vinted, …) into a correctly sized 4x6 label on the Westinghouse WHTP203e.

```
iPhone / Mac ──AirPrint──▶ CUPS queue "Normalabel" (this container)
                              │  job arrives as PDF
                              ▼
                   normalabel backend → normalize.py
                   (find label · rotate · fit 4x6 · 203 dpi · 1-bit)
                              │  TSPL2 over TCP 9100
                              ▼
                        Westinghouse WHTP203e
```

## 1. Network

The compose file puts Normalabel on the existing macvlan network `lan` (rename it in `compose.yaml` to match yours)
at **192.168.1.190**, with the Bonjour name **normalabel.local**. It has its own
IP and runs its own Bonjour responder, so it can't clash with CUPS or Avahi
on the host.

If you don't have a macvlan network yet, create one that matches your LAN, for example:

```bash
docker network create -d macvlan --subnet=192.168.1.0/24 --gateway=192.168.1.1 -o parent=eth0 lan
```

For iPhones and Macs to find it and print:

- **Same VLAN, or an mDNS reflector.** Bonjour discovery doesn't cross VLANs
  by itself. Devices on the 192.168.1.x VLAN find it directly. Devices on
  another VLAN need mDNS reflection between the VLANs on your router
  (e.g. "mDNS repeater" / Avahi reflector), plus a firewall rule allowing
  TCP 631 to 192.168.1.190.
- **Printing is allowed from local subnets only** (CUPS `Allow @LOCAL`, which
  here means the 192.168.1.x subnet). If clients on other VLANs get
  "forbidden" errors, see Troubleshooting.
- **The label printer must be reachable from 192.168.1.190** on TCP 9100.
- **macvlan quirk:** the Docker host itself can't reach 192.168.1.190 (macvlan
  isolates host and container). Test from another device. This is normal.

<details><summary>Not using macvlan (host networking instead)</summary>

Swap the `networks:` block for `network_mode: host` (see the end of
`compose.yaml`). Then nothing else on the server may use port 631 or run
a second Bonjour responder:

```bash
sudo ss -ltnp | grep ':631 '         # should print nothing
systemctl is-active cups avahi-daemon
```
Stop host CUPS with `sudo systemctl disable --now cups cups.socket`. For a host
avahi-daemon, either stop it the same way, or set `USE_HOST_AVAHI: 1` and mount
`/etc/avahi/services:/etc/avahi/services`.
</details>

## 2. Configure and start

GitHub builds the image and keeps it at `ghcr.io/richamillion/normalabel` (see [Updating](#updating)); the server only pulls it.
While the repo is private, the package is too, so sign in to GitHub's registry once on the server with a token
that has only the `read:packages` scope:

```bash
docker login ghcr.io -u <your-github-user>
```

Copy `.env.example` to `.env` (or fill in the "env" box in Dockge) and set `PRINTER_HOST` to the printer's IP address
(the one that worked with `send.sh`). Then:

```bash
docker compose pull && docker compose up -d
docker compose logs -f        # expect "Advertising "Normalabel""
```

To build on the server instead, swap the `image:` line in `compose.yaml` for `build: .` and run `docker compose up -d --build`.

Give the printer a fixed IP (a DHCP reservation in your router) so it doesn't
change under Normalabel.

## 3. Print

- **iPhone/iPad:** open the label PDF → Share → Print → choose **Normalabel**.
  Leave the paper size at **Letter**: PDFs reach Normalabel untouched either
  way. A page that is already 4x6 or 6x4 (e.g. your own custom label) prints
  full size, rotated to fit; a Letter/A4 page has its label found and cropped.
- **Mac:** System Settings → Printers & Scanners → Add Printer → pick
  **Normalabel** (use "AirPrint"), then print as usual.

Multi-page PDFs are fine: every page with a label prints. Blank pages and pages
with no label on them (e.g. instructions) are skipped.

## Tuning

Change values in `.env` (or Dockge's env box), then `docker compose up -d` or Deploy in Dockge:

| Setting   | Default | Meaning |
|-----------|---------|---------|
| DENSITY   | 8       | Darkness 0–15 |
| SPEED     | 4       | Inches/sec, 2–6 (slower = crisper barcodes) |
| GAP_MM    | 3       | Gap between labels |
| DIRECTION | 1       | Set 0 if labels come out upside down |

## Troubleshooting

- **Every job is kept** in `/srv/appdata/normalabel/jobs/<time>-job<N>/`: the PDF as received
  (`input.pdf`), each label exactly as sent (`label-p1.png`, …) and
  `report.json` with what Normalabel decided for each page. If a label prints
  wrong, that folder is what to look at (or send over).
- **Job status:** `http://192.168.1.190:631/printers/Normalabel` (from any
  device except the Docker host itself)
- **Logs:** `docker compose logs -f`
- **Printer not listed on the iPhone:** the phone must be on the 192.168.1.x
  VLAN, or your router must reflect mDNS between the phone's VLAN and it.
  From a Mac on the same network, `dns-sd -B _ipp._tcp` should list
  "Normalabel".
- **Listed, but printing fails with "forbidden"/"not authorized"** from
  another VLAN: add that subnet to `ALLOW_FROM` in `.env`
  (space-separated, e.g. `ALLOW_FROM: 192.168.20.0/24`) and `docker compose up -d`.
- **Printer off or unreachable:** the job waits and retries; it prints once
  the printer is back.

## Updating

Releases go through a test on the server first:

1. **Build:** every push to `main` builds a new image (Actions tab shows progress) and gives it a version, for example `2026.12.29.14` (year, month, day, then the build number). It goes to `ghcr.io/richamillion/normalabel:<version>` only.
2. **Test:** set `IMAGE=ghcr.io/richamillion/normalabel:<version>` in `.env`, run `docker compose pull && docker compose up -d`, and print a label.
3. **Promote:** if it works, run **Actions > Promote image > Run workflow** with that version. It points `latest` at that same image and copies it to Docker Hub (`richamillion/normalabel`, public) as the version and as `latest`. Nothing is rebuilt. Then take `IMAGE` back out of `.env`.

If the new version doesn't work, take `IMAGE` out of `.env` and `docker compose up -d`: `latest` is still the last version that passed.

## Test without the queue

```bash
docker compose exec normalabel python3 /opt/normalabel/normalize.py /data/some-label.pdf
```
writes `<name>_p1.png` (preview) and `<name>_p1.tspl` next to the PDF.
