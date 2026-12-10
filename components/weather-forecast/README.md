# Syvdages vejrudsigt for Central Park

Aktivér eller opdatér den daglige kørsel fra projektets rodmappe:

```powershell
.\components\weather-forecast\publish.ps1 -Schedule
```

CronJobbet `central-park-forecast` starter en ny pod hver dag kl. 18.00 i New York og følger lokal sommertid. Hvis klyngen kortvarigt er utilgængelig, kan den starte en forsinket kørsel op til fire timer senere.

Start en ekstra engangskørsel med:

```powershell
.\components\weather-forecast\publish.ps1
```

Hver kørsel starter ét Job i `bd-gr-02`. Podden henter en timeprognose fra [Open-Meteo](https://open-meteo.com/en/docs) for Central Park på Manhattan (40.7829, -73.9654) og sender de næste syv hele døgn fra i morgen kl. 00.00 i New York. Det giver normalt 168 beskeder, 167 ved overgangen til sommertid og 169 ved overgangen til vintertid. Næste aften opdateres seks overlappende døgn, og et nyt døgn kommer med. Jobbet kræver HTTPS-adgang til `api.open-meteo.com` og læser Kafka-adressen og emnet fra platformens ConfigMap.

Abonnér på `weather-events`. Hver JSON-besked indeholder `forecast_for` (lokal prognosetime med UTC-offset), `fetched_at` (hentetid i UTC), placering, kilde, temperatur i °C, luftfugtighed i procent, vind i km/t og nedbør i mm for den foregående time. Felterne hedder `temperature_c`, `humidity_pct`, `wind_speed_kmh` og `precipitation_mm`. Manglende værdier fra kilden angives som JSON-null.

Ved gentagne kørsler har samme placering og prognosetime samme `event_id`. Brug den senest hentede version ved planlægning, og behold hentetidspunktet, hvis tidligere prognoser skal sammenlignes. Før modelberegning skal enheder og tidsintervaller svare til dem, modellen blev trænet med.

## Replay archived forecasts on the simulation clock

Use the replay worker with an archive in the JSON Lines format shown above.
Sort by `fetched_at` and use the original issue timestamp in that field.
The worker publishes a revision once the shared clock reaches its issue time
and saves progress after Kafka acknowledges all messages for that revision.
Keep the checkpoint on persistent storage when running in a pod. Use one
worker per checkpoint and keep the real-time forecast schedule suspended when
running an archive-only demo.

To build an archive from Open-Meteo's Previous Runs API, run:

```sh
python3 download_archive.py --start 2025-01-01 --end 2026-09-30 > forecast_archive.jsonl
```

This exports archived GFS forecasts at 1- to 7-day lead times, giving the
scorer a 7-day prediction horizon that is revised once a day. The source
provides a lead time for each value rather than the original publication
timestamp, so the exporter uses the target time minus the advertised lead as
the replay availability time and records that basis on each event. Upload the
file to the HDFS path in [the archive Job](archive-replay.yaml).

```sh
python3 -m pip install kafka-python==2.2.15
SIMULATION_CLOCK_URL=http://localhost:3001/api/simulation \
KAFKA_BOOTSTRAP_SERVERS=localhost:9092 KAFKA_WEATHER_TOPIC=weather-events \
python3 replay_archive.py --archive forecasts.jsonl --checkpoint forecast-progress.txt
```
