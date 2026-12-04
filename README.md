# Prishtina GTFS Feed 🇽🇰

Automatically generated GTFS and GTFS-Realtime data for city and suburban buses in Prishtina operated by Trafiku Urban, built from the data used by the Trafiku Urban app. The static feed is updated every day.

## Feeds

| Feed | URL |
|---|---|
| GTFS (static) | [`prishtina_gtfs.zip`](https://github.com/hoermalmeister/prishtina_gtfs/raw/main/prishtina_gtfs.zip) |
| GTFS-RT Vehicle Positions | `https://<railway-domain>/vehicle_positions.pb` |
| GTFS-RT Trip Updates | `https://<railway-domain>/trip_updates.pb` |

## How the static feed is built

The source API (`https://tu.appbites.dev/api/public`) provides lines with directions and ordered stops (`/zones`), stops (`/stations`) and, for every direction–stop pair, a list of departures for weekdays and weekends (`/schedules/{direction}/{stop}`). It does not provide trips.

- `fetch.py` downloads everything into `data/raw.json.gz` (about 1,700 requests, run daily by GitHub Actions).
- `build_gtfs.py` assembles trips by aligning the departure lists along each direction: buses do not overtake each other, so the k-th departure at one stop corresponds to the k-th departure at the next one, with gaps where trips start or end.
- Only stops that have a timetable are used in `stop_times.txt`. Stops without times (for example during a diversion) are kept in `stops.txt` as reserve stops without trips.
- Exception: directions where fewer than half of the stops have a timetable (typically only the first stop – lines 6, 6A, 7, 8, 10, 16, 23, …). Their trips start from the departures at the first timed stop and the times at the following stops are estimated from measured running times in `data/travel_times.json`: measured segment time (n ≥ 2) > navigation ETA × 0.95 > straight-line distance × median min/km of the direction. Estimated times have `timepoint=0`, published times `timepoint=1`.
- `data/travel_times.json` is produced by `tools/measure_runtimes.py` from vehicle samples collected with `tools/collect_upcoming.py` (stop passes from `passed_stations`, ETA from `upcomingStations`; intervals at the terminus with a stationary bus and „> 30“ are ignored). `data/line_geometry.json` from the same collector gives `shapes.txt`. Both files are static and only need refreshing when routes change.
- The collector also stores the positions of all active vehicles from the socket every 10 s (`positions.jsonl`). `measure_runtimes.py` turns trajectories into stop passes (within 60 m of a stop) for every direction, regardless of the line the vehicle reports, so it also measures runs where a vehicle reports a wrong line (a bus reporting „10“ on line 20). Coordinates in `upcoming_samples.jsonl` are used the same way. On the same runs the position-based times agree with the `passed_stations` method (median ratio 1.01).
- Refresh: `python tools/collect_upcoming.py 90 all` (with upcomingStations) or `python tools/collect_upcoming.py 480 pos` (positions only, no API requests – suitable for a whole day, e.g. to catch the 5 daily runs of line 20), then `python tools/measure_runtimes.py upcoming_samples.jsonl positions.jsonl data/raw.json.gz data/travel_times.json`.
- Service: `week` = Monday–Friday, `weekend` = Saturday–Sunday (public holidays are not available in the source data).
- Shapes: the collector stores each route line under the line the vehicle reports at that moment, which is often still the previous direction at a terminus. The build therefore picks, for every direction, the best-fitting line from all collected lines in both orientations. A line is used only if its stops are on average within 150 m of it; otherwise the direction has no shape (listed in the build log).
- Stop order: where the API stop order disagrees with the chosen line only by local swaps (at most 15 % of stops, each moved by at most 4 positions), stops are reordered by their position on the line and each trip's times are assigned in ascending order. Larger disagreements keep the API order and drop the shape.
- Line 20: the times listed at the last stop of the direction to Agim Ramadani are really the departures from that stop in the opposite direction; they are moved there (`LAST_STOP_IS_OPPOSITE_DEPARTURE` in `build_gtfs.py`).
- Source data fixes: stops with obviously wrong coordinates are moved to the midpoint of their neighbours on the route; a direction listed twice for the same line (7C) is used once. Both are reported in the build log.

## Realtime

Vehicles sometimes report a different line than they drive (e.g. a bus reporting line 10 runs line 20). When a vehicle is more than 400 m from every direction of its reported line, trips of other lines within 150 m are considered (with lower priority); once matched, the vehicle stays on that trip also where both routes share streets.

`realtime/` is a GTFS-RT server for Railway. It keeps a socket.io connection to `wss://tu.appbites.dev` (path `/ws/socket.io`, event `bus_update`, the full vehicle list about every 3 seconds). The messages contain position, heading, line and direction, but no trip, so the trip is determined from the position: the vehicle is projected onto the route of each trip of its direction running today, the scheduled time at that point is interpolated from the timetable, and the trip with the smallest deviation (−10 to +40 minutes) is chosen. Each trip gets at most one vehicle, and a vehicle keeps its previous trip while it remains plausible. Only vehicles with `is_active` and without "NO RECENT DATA" are used.

- **Vehicle Positions** – all vehicles in service (with trip when matched)
- **Trip Updates** – matched trips; the current deviation is applied to all stops of the trip

### Railway

1. **+ New → GitHub Repo → `prishtina_gtfs`**.
2. **Settings**: builder Railpack, start command `python realtime/server.py`, healthcheck path `/healthz`; Watch Paths `/realtime/**`, `/requirements.txt`.
3. **Networking → Generate Domain**.

Optional variables: `BUILD_INTERVAL` (10 s), `STATIC_REFRESH_HOURS` (12), `INCLUDE_INACTIVE` (0), `STATIC_GTFS_URL`.

Endpoints: `/vehicle_positions.pb`, `/trip_updates.pb`, `.json` variants, `/status`, `/debug/vehicles.json` (last raw `bus_update`), `/healthz`.

### Render (Zadar + Prishtina in one service)

`render/hub.py` runs several realtime servers in one web process, so they fit the Render free tier (750 instance hours per workspace and month = one always-on service). Each feed is the unchanged `realtime/server.py` of its repository, mounted under its own path:

- `/prishtina/trip_updates.pb`, `/prishtina/trip_updates.json`, `/prishtina/status`
- `/zadar/trip_updates.pb`, `/zadar/trip_updates.json`, `/zadar/status`

The hub serves Trip Updates only (`TU_ONLY=1`, saves CPU); set `TU_ONLY=0` to add `vehicle_positions.pb`. Debug JSON is built on request, not in every cycle.
- `/` overview, `/healthz` liveness

Responses are gzip-compressed when the client sends `Accept-Encoding: gzip` (MOTIS/Transitous does); Trip Updates shrink about 5×. `render/build.sh` installs the dependencies and clones the code of the other feeds (currently zadar_gtfs).

Render setup (**New → Web Service**, this repository):

| Setting | Value |
|---|---|
| Runtime | Python 3 |
| Build Command | `bash render/build.sh` |
| Start Command | `python render/hub.py` |
| Instance Type | Free |
| Health Check Path | `/healthz` |
| Environment | `ZADAR_API_KEY` (required for Zadar); optional `FEEDS`, `TU_ONLY` (1), `BUILD_INTERVAL` (20), `POLL_INTERVAL` (30) |
| Build Filters → Included Paths | `realtime/**`, `render/**` (daily data commits then do not restart the service) |

A change to the Zadar realtime code needs **Manual Deploy → Deploy latest commit**, because it lives in another repository. Free services sleep after 15 minutes without requests; once Transitous polls the feeds every minute this does not happen.

## License

This data is provided under the **CC BY-NC-ND 4.0** license.

[![CC BY-NC-ND 4.0](https://i.creativecommons.org/l/by-nc-nd/4.0/88x31.png)](http://creativecommons.org/licenses/by-nc-nd/4.0/)

* **BY (Attribution):** You must give appropriate credit to the author.
* **NC (NonCommercial):** You may not use the material for commercial purposes.
* **ND (NoDerivatives):** If you remix, transform, or build upon the material, you may not distribute the modified material.
