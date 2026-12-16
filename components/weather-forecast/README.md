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

Hver JSON-besked indeholder `forecast_for` (lokal prognosetime med UTC-offset), `fetched_at` (hentetid i UTC), placering, kilde, temperatur i °C, luftfugtighed i procent, vind i km/t og nedbør i mm for den foregående time. Felterne hedder `temperature_c`, `humidity_pct`, `wind_speed_kmh` og `precipitation_mm`. Manglende værdier fra kilden angives som JSON-null.

Ved gentagne kørsler har samme placering og prognosetime samme `event_id`. Brug den senest hentede version ved planlægning, og behold hentetidspunktet, hvis tidligere prognoser skal sammenlignes. Før modelberegning skal enheder og tidsintervaller svare til dem, modellen blev trænet med.

## Simulation: NOAA observations on the shared clock

In the simulation profile this component replays **observed** weather, not forecasts.
[replay_noaa.py](replay_noaa.py) reads the NOAA LCD files for Central Park
(`/raw/weather/LCD_USW00094728_<year>.csv`) and publishes every routine hourly report
(`FM-15`) to the weather topic (`weather-observations`) once the shared simulation clock
reaches its time.

- Messages are plain Avro binary written with
  [`weather_observation.avsc`](../../deploy/helm/taxi-platform/files/avro/weather_observation.avsc)
  (no Schema Registry header). The Helm chart ships the schemas in the ConfigMap
  `taxi-platform-avro-schemas`, mounted at `/schemas` (`AVRO_SCHEMA_DIR`).
- NOAA `DATE` values are local standard time (UTC−5 all year); `observed_at` is the UTC
  instant. Trace precipitation (`T`) becomes 0.0 mm. Wind stays in m/s.
- Each event carries `simulation_generation`. The replay keeps one checkpoint per
  generation and starts over when the simulation is reset.
- The [streaming job](../live-streaming) stores each report and PostgreSQL closes the
  hourly averages used for retraining.

The chart runs it as the `noaaReplay` Job (enabled in `deploy/simulation-values.yaml`),
with the image built from [Replay.Dockerfile](Replay.Dockerfile):

```sh
docker buildx build --platform linux/amd64 --push -f components/weather-forecast/Replay.Dockerfile \
  -t frederiklindandersen/taxi-weather-replay:0.3.0 components/weather-forecast
```

Forecasts no longer pass through Kafka in the simulation: the prediction service fetches
them from Open-Meteo's Previous Runs API as the simulation clock advances (see
[spark-ml](../spark-ml/README.md)). The daily `central-park-forecast` job above is only for
a real-calendar setup and still publishes JSON forecasts; keep it suspended in the
simulation.
