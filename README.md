<!-- Links and badges name the repository as epheterson/car-command here; scripts/publish-snapshot.sh writes in the real path. -->

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="brand/mark-arrive-night.svg">
  <img src="brand/mark-arrive.svg" alt="" width="132">
</picture>

<h1>Car Command</h1>

<p>A self-hosted drive and charge log for Lucid and Tesla.</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="brand/media/demo-dark.gif">
  <img src="brand/media/demo-light.gif" alt="The demo car, a Lucid Gravity named Comet, on a phone: Now, the Timeline, a drive on its map, Stats and Places" width="220">
</picture>

<p>
<a href="https://github.com/epheterson/car-command/actions/workflows/test.yml"><img alt="tests" src="https://img.shields.io/github/actions/workflow/status/epheterson/car-command/test.yml?branch=main&label=tests"></a>
<a href="https://github.com/epheterson/car-command/releases/latest"><img alt="latest release" src="https://img.shields.io/github/v/release/epheterson/car-command?label=release"></a>
<a href="LICENSE"><img alt="PolyForm Noncommercial license" src="https://img.shields.io/badge/license-PolyForm%20Noncommercial-555"></a>
</p>

<p>Source-available (<a href="LICENSE">PolyForm Noncommercial</a>), free for personal use. More than 3,800 tests. Built with <a href="https://claude.com/claude-code">Claude Code</a> and reviewed by its maintainer.</p>

</div>

## What it is

A logbook and dashboard for your household's electric cars, on a machine you own.

- **Lucid and Tesla on one site:** the Gravity through the [Lucid connector](docs/lucid.md); a Tesla live about once a second, or through the TeslaFi or TeslaMate you already run. Other brands through [CarConnectivity](https://github.com/tillsteinbach/CarConnectivity) are untested.
- **Your history comes with you:** import years of drives and charges from TeslaFi, TeslaMate or Tessie.
- **Real costs:** every charge priced at your own rates, by the hour, Supercharger bills included; home charges split into sun, Powerwall and grid.
- **Battery, service, logbook:** battery health, efficiency, service reminders, a mileage logbook, alerts, export.
- **Commands, if you want them:** charging, climate, locks and more, with Face ID for anything that opens the car. [More](docs/commands.md)
- **Home Assistant, garage door:** each car published over MQTT and discovered automatically; a garage door that opens as you turn in and closes as you leave.

<table>
<tr>
<td width="33%" valign="top"><a href="docs/screenshots/timeline.png"><img src="docs/screenshots/thumbs/timeline.png" alt="Timeline"></a><br><b>Timeline</b><br>Drives and the stops between.</td>
<td width="33%" valign="top"><a href="docs/screenshots/drive.png"><img src="docs/screenshots/thumbs/drive.png" alt="Drive"></a><br><b>Drive</b><br>Route, speed, energy and cost.</td>
<td width="33%" valign="top"><a href="docs/screenshots/calendar.png"><img src="docs/screenshots/thumbs/calendar.png" alt="Calendar"></a><br><b>Calendar</b><br>A month or a year at a glance.</td>
</tr>
<tr>
<td valign="top"><a href="docs/screenshots/stats.png"><img src="docs/screenshots/thumbs/stats.png" alt="Stats"></a><br><b>Stats</b><br>Cars side by side, month by month.</td>
<td valign="top"><a href="docs/screenshots/charging.png"><img src="docs/screenshots/thumbs/charging.png" alt="Charging"></a><br><b>Charging</b><br>Every charge, priced.</td>
<td valign="top"><a href="docs/screenshots/map.png"><img src="docs/screenshots/thumbs/map.png" alt="Map"></a><br><b>Map</b><br>Every drive, each car in its colour.</td>
</tr>
</table>

## Quick start

**Try it with no car** (a throwaway container on port 3045, with six weeks of a demo Lucid Gravity):

```sh
docker run -d --name carcommand-demo -p 3045:3044 -v carcommand-demo:/data ghcr.io/epheterson/car-command
docker exec carcommand-demo carcommand demo
docker exec carcommand-demo carcommand web python3 setup_code.py
```

Open `http://<host>:3045` and choose a password with that code. Remove it with `docker stop carcommand-demo && docker rm carcommand-demo && docker volume rm carcommand-demo`.

**Then the real one:**

```sh
docker run -d --name carcommand --restart unless-stopped --stop-timeout 30 -p 3044:3044 -v carcommand:/data ghcr.io/epheterson/car-command
docker exec carcommand carcommand web python3 setup_code.py
```

1. The second line prints the setup code. Docker Desktop (Mac, Windows) always asks for it; on Linux it is skipped from your home network in the first hour, and never hurts.
2. Open `http://<host>:3044`, choose a password with the code, and add your cars under **Settings › Cars and sources**.

Everything lives in the `carcommand` volume. No port forwarding is needed, at home or away. It is a web app, not a store app: [reach it from your phone and add it to the Home Screen](docs/install.md#on-your-phone). [Docker Compose, platforms (Synology, Unraid, Proxmox, Raspberry Pi), backups and upgrades](docs/install.md) · [Troubleshooting](docs/troubleshooting.md)

**Do I need a server?** There is no hosted version. It runs on a machine of yours that stays on: a NAS, a mini PC, a Mac mini, a Raspberry Pi, or a small VPS with 1 GB of memory (it uses about 650 MB). A laptop that sleeps leaves gaps: Lucid and direct Tesla have nothing to fill them from afterwards.

## Sources

| Source | Live data | History before you connect |
|---|---|---|
| Lucid Gravity ([what it stores and asks](docs/lucid.md)) | each minute, 15 s driving | none: history starts the day you connect |
| TeslaFi | each minute | its export |
| TeslaMate | as it records | its database |
| Tessie | none | its API |
| Tesla, direct | about once a second, with the [stream](docs/tesla-stream.md) | import from TeslaFi or TeslaMate |
| Audi, Cupra, SEAT, Škoda, VW, Tronity ([CarConnectivity](https://github.com/tillsteinbach/CarConnectivity#connectors)) | per connector (untested) | none |

The easy Tesla path is the TeslaFi or TeslaMate you already run. Direct is a [checklist](docs/tesla-app.md). [Details](docs/sources.md)

## Limits

- **Tested on a Lucid Gravity and Teslas only.** A Lucid Air uses the same connector but is untested, as are other brands. Reports are welcome.
- **Lucid history starts the day you connect.** There is nothing to import.
- **Tesla direct** needs your own developer app with a card on file, a hostname you control on HTTPS, and a key on each car. Tesla bills per use: [roughly $2 to $3 a car a month](docs/costs.md#tesla-fleet-api), inside Tesla's monthly credit for two cars. The live stream runs under Docker Compose only for now.

## Privacy

Your cars' data stays in your own database. What leaves your machine:

| Sent to | What | When |
|---|---|---|
| Each car source, and only it | your sign-in for that brand | always |
| OpenFreeMap | the map tiles you view | map backgrounds on |
| OpenStreetMap Nominatim | a new stop's position, to about 100 m | place names on (or name places locally with [local maps](docs/maps.md)) |
| Open-Meteo | a drive's start, to about 1 km, and its date | weather on |
| OpenEI | the utility you pick | finding your rate plan |
| GitHub | nothing about you: it downloads regional energy prices | when the ones it came with are old or lack your region |
| Esri, AWS | the satellite tiles you view; elevation squares along your drives | only if you turn them on |
| Your MQTT broker, alert service | car state, alerts | when you set them up |

## Documentation

[Install](docs/install.md) · [Sources](docs/sources.md) · [Lucid](docs/lucid.md) · [Tesla app](docs/tesla-app.md) · [Tesla live stream](docs/tesla-stream.md) · [Commands](docs/commands.md) · [Costs](docs/costs.md) · [Local maps](docs/maps.md) · [API](docs/api.md) · [Troubleshooting](docs/troubleshooting.md) · [Roadmap](docs/roadmap.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

## Credits

- **Car data:** [CarConnectivity](https://github.com/tillsteinbach/CarConnectivity) and its connectors.
- **Maps:** © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright) (ODbL), extracts from [Geofabrik](https://download.geofabrik.de), backgrounds from [OpenFreeMap](https://openfreemap.org) (© [OpenMapTiles](https://www.openmaptiles.org/)). The local maps add-on runs [Valhalla](https://github.com/valhalla/valhalla) (MIT) and [osmium](https://osmcode.org/osmium-tool/) (GPL-3.0, as a separate tool).
- **Prices:** US EIA, Eurostat and the EU Weekly Oil Bulletin; US utility plans from [OpenEI](https://openei.org/wiki/Utility_Rate_Database); utilities by ZIP code from NREL's [U.S. Electric Utility Companies and Rates: Look-up by Zipcode](https://data.openei.org/submissions/6225) ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), filtered and re-encoded).
- **Terrain:** [Terrain Tiles](https://registry.opendata.aws/terrain-tiles/) (Mapzen/Tilezen) on AWS Open Data, a blend of SRTM, USGS 3DEP, EU-DEM and other national models; each source and its attribution is listed in [joerd's attribution.md](https://github.com/tilezen/joerd/blob/master/docs/attribution.md).
- **Weather:** [Open-Meteo](https://open-meteo.com).
- **Icons:** [Lucide](https://lucide.dev) (ISC) and [MingCute](https://github.com/Richard9394/MingCute) (Apache-2.0).

## License

[PolyForm Noncommercial 1.0.0](LICENSE): free for any noncommercial use. Selling it or hosting it as a service needs permission.

---

Built with ❤️ in California by [@epheterson](https://github.com/epheterson) and [Claude Code](https://claude.com/claude-code).
