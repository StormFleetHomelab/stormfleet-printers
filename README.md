# StormFleet Printers

A one-page web dashboard for Bambu Lab printers, fed by Home Assistant: current job, temperatures, AMS trays drawn as spools in the colour each tray actually reports, and the chamber camera still. It runs on a wall tablet next to my printers.

![The printers page, running on the bundled sample data](printers-page.png)

## The idea

This page started as a by-product. My home dashboard already fetched the *entire* Home Assistant state list every ten seconds, just to draw two small printer status cards, and then threw nearly all of that data away. The printers were reporting far more than the cards had room for: tray colours, usage totals, SD card health, the works.

So instead of adding another integration or another poller, the dashboard kept the slice it was already fetching and built a real page out of it. That is the whole trick, and it generalises: if your dashboard already pulls full state for a glanceable card, you are probably discarding enough data to build the detailed view for free.

This repo is that page, lifted out of the bigger dashboard and made standalone. The front end renders one normalised data structure (`printer_detail`); a small adapter builds that structure from the [ha-bambulab](https://github.com/greghesp/ha-bambulab) integration's entities. Camera stills and model cover images ride a separate, slower loop and are served from memory, never inside the JSON, because a 50 KB still has no business in a 10-second data poll.

## What each printer section shows

- A hero image of the printer with four callout bubbles hanging over its corners: hotend and target, the active filament, AMS humidity and temperature, heatbed and target. The same numbers also appear in the cards below. The duplication is deliberate: the hero is the glance, the cards are the detail.
- The AMS bar: four tray spools plus the external spool, set slightly apart so it does not read as a fifth tray. Each spool is drawn in the colour that tray reports, and the tray in use glows in its own colour while a print runs.
- A progress band: percentage, status, stage, layer count, time remaining, and the task name.
- Three cards: current job (with the model's cover image), printer health and settings, and the live chamber camera still.
- On a wide screen two printers sit side by side. Below 1200 px the page stacks, which is how it reads on a phone.

## Running it

Standard library only, Python 3. Nothing to install.

**Sample mode** is the default and needs no Home Assistant at all:

```
python3 printers_page.py
```

Open `http://<host>:8090/`. The page renders the bundled `sample_data.json`: one printer mid-print with an active tray, one finished, an empty tray, and placeholder panels where the camera still and cover image would go. This is the fastest way to see whether you like the page before wiring anything up.

**Home Assistant mode** polls a real install:

1. In Home Assistant, create a long-lived access token (your profile page, at the bottom).
2. Copy `config.example.json` to `config.json` and fill in your details (below).
3. Run it with the token in the environment:

```
HA_TOKEN=<your token> python3 printers_page.py
```

The token is read from the `HA_TOKEN` environment variable only. It is never read from or written to any file in this repo, and `config.json` is the kind of file you keep out of version control.

Useful flags: `--port` (default 8090) and `--host` (default 0.0.0.0).

## Configuration

`config.json` fields:

| Field | Meaning |
|---|---|
| `ha_url` | Base URL of your Home Assistant, for example `http://homeassistant.local:8123`. |
| `ha_dashboard_url` | Optional. Adds a small house icon in each printer header linking to that URL, handy if you keep a fuller printer dashboard inside Home Assistant itself. |
| `poll_seconds` | How often the state list is polled. Default 10. |
| `media_seconds` | How often camera stills and cover images refresh. Default 60. |
| `printers` | One entry per printer: `key` (used in media URLs), `name` (shown on the page), `model` (shown next to the online dot), `prefix`, and `ams_prefix`. |

The `prefix` is the entity prefix the ha-bambulab integration uses for that printer: the page reads `sensor.<prefix>_print_status`, `camera.<prefix>_camera`, and so on. Look at any of your printer's entity IDs and take everything before the final suffix.

`ams_prefix` defaults to `prefix`, and on most installs that is correct. On some installs the AMS entities live under a *second* prefix, different from the printer's own. If your trays show up empty, check what your `..._ams_1_tray_1` entity is actually called and set `ams_prefix` to match it. This cost me a morning once; the config field exists so it does not cost you one.

## Spool art, and how tray colours map to it

The spools are a generated three-quarter render of a filament spool with neutral grey flanges (`assets/spool-master.webp`), recoloured per tray colour by `assets/make-spools.py`. Only the filament pack is recoloured, by luminance ratio, so the strand texture and sheen survive and the flanges stay grey on every variant. Six variants ship in `assets/`: blue `#2850E0`, yellow `#FFF144`, black `#161616`, white `#FFFFFF`, red `#F72323`, and grey `#898989`.

When the page draws a tray, it looks the tray's reported colour hex up in that table. A colour that is not in the table falls back to the grey spool, and the real hex is still printed under the spool, so the page never lies about a colour; it just may not have art for it yet. To add a colour, add its hex to `TARGETS` in `make-spools.py`, run it (it needs Pillow, NumPy and SciPy; the server itself needs none of those), and add the new hex-to-variant entry to the `SPOOLV` table near the top of the page script in `printers_page.py`.

The hero image, `assets/p1s-hero-alpha.png`, is my own render of a P1S with the background keyed out. Swap in a photo or render of your own printer under the same file name if you would rather look at yours.

## Compatibility

The page itself is data-driven: it renders the normalised `printer_detail` structure and does not care where the numbers came from. The adapter bundled here builds that structure from the ha-bambulab integration's entities, so out of the box it works with the printers that integration supports: the P1S, P1P, X1C, X2D, H2D and A1 family, with the entity prefix set per printer in the config.

Per-model honesty:

- The P1S has no chamber temperature sensor. On a P1S the hero's bottom-left bubble carries AMS humidity and temperature instead, and says so. An X1C or H2D does have a real chamber sensor; the adapter does not currently surface it in that bubble.
- The H2D is a dual-extruder machine. The page models one hotend, so it shows one extruder's numbers, not both.
- The A1 and its AMS lite report tray data differently, and AMS humidity may not exist there. Anything missing renders as a dash rather than a guess.
- The layout assumes one AMS (four trays) plus an external spool per printer. A printer with two AMS units will only show the first.

Beyond Bambu, this is not a drop-in. A Moonraker/Klipper, OctoPrint or PrusaLink setup would need a small adapter that produces the same normalised structure; the front end would then work unchanged. Writing that adapter is a well-bounded job, but it has not been done here, and I would rather say so than imply it.

## Honest limitations

- **No remaining-filament percentage.** These printers report `remain: -1` (unknown) on every tray, through this integration. The spools therefore show filament type and colour only, and the page says so under the AMS bar rather than inventing a fill level.
- **No fan speeds.** The integration registers the fan sensors as disabled, so they never appear in the state list the page reads.
- **No print queue.** The queue built in Bambu Handy is not exposed in the printer's local data or in the cloud task list, so the page cannot show queued jobs. Handy remains the only window on the queue.
- **Camera stills come through the Home Assistant camera proxy**, refreshed about once a minute. They are snapshots, not a stream. The printers' own print-snapshot image is unavailable (its snapshot interval is 0), so the camera still stands in for it.
- **Elapsed and end times** are only reported around a live print. On a finished printer they read as dashes, because that is what the printer reports.
- If Home Assistant becomes unreachable, the page keeps showing the last known data under an amber banner that says exactly that. Stale data is labelled, never presented as live.

## What is not in this repo

- Anything about my network: no addresses, no hostnames, no credentials, no entity prefixes from my machines. The config examples use obvious placeholders.
- The rest of the dashboard this page was lifted from. This is the printers page, standalone, and nothing else.
- Any way to control a printer. The page is read-only, by design.

## Status

Running 24/7 on the tablet at my printer cabinet, fed by a dedicated Home Assistant instance for the printers. The standalone version in this repo is verified against the bundled sample data; the same page code runs live at home against the real thing.

## Disclaimer

This is a personal hobby project, shared in the hope it is useful to someone else building the same thing. It is not affiliated with, endorsed by, or sponsored by Bambu Lab or the Home Assistant project. All product names belong to their respective owners. Questions and corrections are welcome at code@stormrig.net.
