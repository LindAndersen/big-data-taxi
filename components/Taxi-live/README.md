# Afspilning af taxiafhentninger

`producer.py` afspiller historiske ture med gule taxaer i New York som en strøm af hændelser. Scriptet læser én månedlig Parquet-fil, filtrerer efter turenes starttidspunkt og udsender én JSON-hændelse pr. tur i kronologisk rækkefølge. Tiden mellem hændelserne skaleres efter afspilningshastigheden.

## Opsætning

Kør kommandoerne fra projektets rodmappe. Installer DuckDB i det Python-miljø, du bruger til at køre scriptet.

```powershell
python -m pip install duckdb
```

Scriptet læser `/raw/taxi/yellow_tripdata_YYYY-MM.parquet` fra HDFS, medmindre du angiver `--file`. Både læsning fra HDFS og publicering til Kafka kræver, at `kubectl` er konfigureret til den Kubernetes-klynge, hvor taxiplatformen kører. Forhåndsvisning med en lokal fil kræver kun Python og DuckDB.

De dokumenterede data i HDFS dækker januar 2025 til og med september 2026. Scriptet tjekker, om filen findes, hver gang det køres, så nye måneder kan bruges, så snart de er uploadet. Hvis filen mangler, afslutter scriptet med beskeden `Can't watch the future` og viser den måned og filsti, det slog op.

## Lokal forhåndsvisning

Brug en lokal kopi af Parquet-filen for januar 2025 til at afspille ét minuts taxiafhentninger ved 60 gange normal hastighed. Scriptet skriver JSON-hændelserne til standardoutput og antallet af ture til standardfejlstrømmen.

```powershell
python components/Taxi-live/producer.py --month 2025-01 --start 2025-01-01T00:00:00 --end 2025-01-01T00:01:00 --speed 60 --file yellow_tripdata_2025-01.parquet --preview
```

## Publicering til Kafka

Taxiemnet (`taxi-pickups`) indeholder Avro-hændelser, der udsendes på simuleringsuret, så `producer.py` publicerer ikke længere til Kafka. Brug `--preview` til at vise hændelserne som JSON, og brug `continuous.py` (nedenfor) til at publicere.

## Kør en forhåndsvisning i en pod

Jobbet i `components/Taxi-live/pod` kører én afspilning i `bd-gr-02`. Det bruger en servicekonto med adgang til platformens NameNode-pod, Kafka-pod og pipeline-ConfigMap.

Kør fra projektets rodmappe. Erstat billednavnet med et register og repository, som du kan skrive til, og som klyngen kan hente fra. Kør først den lokale test af billedet, og publicer derefter billedet og start jobbet.

```powershell
$image = 'REGISTRY/REPOSITORY/taxi-replay:0.1.0'
docker build -t $image components/Taxi-live
docker run --rm $image --help
docker push $image
(kubectl kustomize components/Taxi-live/pod) -replace 'image: taxi-replay:0\.1\.0', "image: $image" | kubectl apply -f -
kubectl -n bd-gr-02 logs -f job/taxi-replay --pod-running-timeout=5m
```

Jobbet viser som standard afhentninger den 15. februar 2026 kl. 08.00–08.01 i loggen. For en ny kørsel kan du ændre argumenterne og give jobbet et nyt navn i `pod/replay.yaml`, før du anvender manifestet igen. Fjern `--preview` for at sende hændelserne til Kafka.

## Kommandolinjeparametre

| Parameter | Beskrivelse |
| --- | --- |
| `--month YYYY-MM` | Påkrævet. Vælger en måned fra januar 2025 og frem. |
| `--start` | Inklusivt starttidspunkt i lokal New York-tid uden tidszoneangivelse. Standard er midnat ved starten af den valgte måned. |
| `--end` | Eksklusivt sluttidspunkt i lokal New York-tid uden tidszoneangivelse. Standard er midnat ved starten af den følgende måned. |
| `--speed` | Positiv, endelig faktor for afspilningshastigheden. Standard er `1`, som svarer til realtid. Ved `60` afspilles ét minuts data på ét sekund. |
| `--file` | Sti til en lokal kopi af Parquet-filen for den valgte måned. Kan bruges til både forhåndsvisning og publicering til Kafka. |
| `--preview` | Skriver JSON-hændelser til standardoutput. |
| `--namespace` | Kubernetes-namespace. Standard er `bd-gr-02`. |
| `--release` | Navnet på platformens release. Standard er `taxi-platform`. |

Brug `DDTHH:MM` for at genbruge år og måned fra `--month`. Med `--month 2026-02` betyder `15T08:00` den 15. februar kl. 08.00. Fulde ISO-tidsstempler som `2026-02-15T08:00` virker også. Tidsintervallet skal ligge inden for den valgte måned. Vælg et kort interval til en hurtig afprøvning. Standardintervallet dækker hele måneden, og afspilningen regnes fra det valgte starttidspunkt.

Scriptet sammenligner antallet af downloadede bytes med filstørrelsen i HDFS. Hvis overførslen fejler, eller størrelserne afviger, prøver scriptet op til tre gange i alt. Hvis download stadig fejler, eller scriptet melder, at Parquet-filen er ugyldig, kan du prøve samme tidsinterval med `--file` og en lokal kopi af filen, som du ved virker.

## Hændelsesformat

Hver linje indeholder én hændelse for en taxiafhentning. Hændelsens ID består af den valgte måned og rækkenummeret i Parquet-filen. Tidspunktet for afhentningen er angivet i lokal New York-tid uden tidszoneangivelse.

```json
{"event_id":"2025-01/42","event_type":"taxi.pickup","tpep_pickup_datetime":"2025-01-01T00:00:12","VendorID":2,"PULocationID":161}
```
## Sammenhængende afspilning fra januar 2025

`continuous.py` sender hver tur som ren Avro-binær (uden Schema Registry-header) skrevet med [`taxi_pickup.avsc`](../../deploy/helm/taxi-platform/files/avro/taxi_pickup.avsc). `tpep_pickup_datetime` er New York-klokkeslæt uden tidszone (`local-timestamp-micros`), og hver hændelse har `simulation_generation`. Jobbet monterer skemaerne fra ConfigMap'en `taxi-platform-avro-schemas` på `/schemas` (`AVRO_SCHEMA_DIR`); lokalt bruges kopien i repoet.

Jobbet `taxi-continuous` bruger den eksisterende servicekonto `taxi-replay`, platformens ConfigMap og en separat persistent volume til fremskridt. Jobbet gennemgår de sammenhængende månedsfiler, der findes i HDFS ved opstart. Et hul før en senere måned giver en fejl. Efter sidste måned afslutter jobbet.

Byg og publicer imaget med et nyt tag fra projektets rodmappe. Opdatér image-tagget i manifestet før du starter jobbet.

```powershell
docker buildx build --platform linux/amd64 --push -f components/Taxi-live/continuous.Dockerfile -t frederiklindandersen/taxi-continuous:0.4.0 components/Taxi-live
kubectl -n bd-gr-02 apply -f components/Taxi-live/pod/continuous.yaml
```

Med `SIMULATION_CLOCK_URL` læser producenten det fælles ur fra backendens
`/api/simulation`. Start, pause og hastighed styres fra dashboardet. Uden
den indstilling kan en selvstændig afspilning stadig bruge `--set-speed`.

Efter Kafka har bekræftet en gruppe beskeder, gemmes seneste måned, afhentningstid og rækkenummer. Ved podgenstart fortsætter jobbet fra dette punkt. Et nedbrud mellem publicering og lagring kan gentage beskeder; forbrugere kan genkende dem på `event_id`. Behold PVC'en `taxi-continuous-state-simulation` ved genstart.
