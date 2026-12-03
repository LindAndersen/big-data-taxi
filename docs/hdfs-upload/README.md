# Uploadguide til taxi-projektets HDFS

En praktisk guide til alle på holdet: adgang til Kubernetes, upload af egne filer, automatisk hentning af taxidata og kontrol af resultatet.

**Opdateret 30. november 2026.** Guiden beskriver vores uploadarbejde. Spark, ML-træning og streaming har deres egne vejledninger i projektet.

## 1. Start her

| Det vil du gøre | Gå til |
| --- | --- |
| Uploade en ny fil eller mappe hurtigt | [Hurtig upload](#3-hurtig-upload-af-egne-filer) |
| Hente flere måneders taxidata automatisk | [Taxidata](#4-hent-taxidata-direkte-til-hdfs) |
| Lægge vejrdata fra 2025 og 2026 i raw | [Vejrdata](#5-upload-af-vejrdata) |
| Sætte din computer eller en ny import-pod op | [Opsætning](#6-opsætning-fra-bunden) |
| Genskabe historiske data fra 2009–2024 | [Historiske data](#7-genskab-historiske-data) |
| Genoptage efter fejl eller mistet forbindelse | [Genoptagelse](#9-genoptagelse-og-lange-overførsler) |
| Forstå eller løse en fejl | [Fejlfinding](#10-fejlfinding) |

**Kommandoerne køres to forskellige steder:**

- **PowerShell på din computer:** forbind til Kubernetes og kopier filer fra din computer til en pod.
- **Bash inde i `taxi-import`:** kør Python-scripts og HDFS-kommandoer. Prompten ligner `root@taxi-import:/home/root/code#`.

Kopiér kun teksten inde i kodeblokkene. Kør blokkene i rækkefølge for det forløb, du følger.

### Hvad gør vi egentlig?

Kubernetes kører vores programmer i pods. `taxi-import` er en lille arbejdscontainer med Python og Hadoop-værktøjer. Den fungerer som vores indgang til HDFS.

Når vi uploader lokale vejrdata, er forløbet: filerne på din computer kopieres til `/tmp` i `taxi-import`, og derefter uploader Python dem til HDFS. `/tmp/weather-raw` er altså en midlertidig mappe i podden; `/raw/weather` er den fælles mappe i HDFS.

Taxidata henter vi direkte fra TLC til HDFS gennem Python-scriptet i podden. Du skal derfor ikke manuelt downloade hver måned til din computer.

## 2. Hvor skal data ligge?

| HDFS-mappe | Indhold | Periode |
| --- | --- | --- |
| `/historical/taxi` | Originale Yellow Taxi-filer i Parquet | Januar 2009 til december 2024 |
| `/historical/weather` | Originale vejrdata i CSV | 2009–2024 |
| `/raw/taxi` | Originale Yellow Taxi-filer i Parquet | Fra januar 2025 og frem |
| `/raw/weather` | Originale vejrdata i CSV | Fra januar 2025 og frem |
| `/processed` | Datasæt bearbejdet af vores jobs | Afhænger af jobbet |
| `/models` | Gemte modeller | Afhænger af træningen |

**Skellet er årsskiftet 2024/2025.** Nye data fra 2025 og frem skal i `raw`. Vores historiske data slutter i december 2024.

Uploaden ændrer ikke kolonner, datoer eller filformat. Taxifilerne dækker hele NYC; Manhattan filtreres senere i databehandlingen.

### Det vi har gennemført

- Vi fik adgang med gruppens kubeconfig og brugte namespace `bd-gr-02`.
- Vi oprettede `taxi-import`, kopierede de to scripts ind og testede forbindelsen til HDFS.
- De historiske data er placeret under `/historical`; vejroversigten viste 16 CSV-filer for 2009–2024.
- Vi uploadede 21 taxifiler for **januar 2025 til september 2026** til `/raw/taxi`.
- Vi uploadede `LCD_USW00094728_2025.csv` og `LCD_USW00094728_2026.csv` til `/raw/weather` og kontrollerede filstørrelserne.

September 2026 er slutmåneden i vores gennemførte taxibatch. Tjek TLC's udgivelser, før du vælger senere måneder. Et årstal i en vejrfil betyder heller ikke nødvendigvis, at filen indeholder et helt år.

## 3. Hurtig upload af egne filer

Dette forløb kræver, at `taxi-import` kører, og at `upload_hdfs.py` ligger i `/tmp` i podden. Hvis det ikke er tilfældet, følg [opsætningen](#6-opsætning-fra-bunden) først.

### A. Vælg gruppens adgang — PowerShell

Ret filnavnet, hvis din kubeconfig hedder noget andet:

```powershell
$env:KUBECONFIG = "$env:USERPROFILE\.kube\bd-gr-02-sa-bd-gr-02-kubeconfig.yaml"
kubectl config current-context
kubectl -n bd-gr-02 get pod taxi-import
```

Vi bruger gruppens context `bd-gr-02-context`. At vælge namespace alene skifter ikke de brugerrettigheder, du forbinder med.

### B. Kopiér input til podden — PowerShell

Eksemplet uploader vejrdata. Opret en mappe `weather-raw` i Downloads og læg kun de nye CSV-filer til `/raw/weather` i den.

```powershell
Set-Location "$env:USERPROFILE\Downloads"
Get-ChildItem .\weather-raw
kubectl -n bd-gr-02 cp ./weather-raw taxi-import:/tmp/
kubectl -n bd-gr-02 exec -it taxi-import -- /bin/bash
```

Du er nu inde i podden.

### C. Upload og kontrollér — Bash inde i taxi-import

```bash
ls -lh /tmp/weather-raw
python /tmp/upload_hdfs.py --source /tmp/weather-raw --dest /raw/weather --dry-run
python /tmp/upload_hdfs.py --source /tmp/weather-raw --dest /raw/weather
hdfs dfs -fs hdfs://taxi-platform-namenode:8020 -ls /raw/weather
```

`--dry-run` viser planen uden at uploade. Den efterfølgende kommando uden flaget udfører uploaden.

Forvent `OK: ... (size verified)` for hver fil og til sidst `Upload complete`. HDFS-listen skal derefter vise filerne i den rigtige mappe.

**Til andre filer:** brug samme fremgangsmåde med en anden lokal mappe, `--source` og `--dest`. Scriptet uploader alle filer i kildemappen, også i undermapper. Det sorterer ikke automatisk efter år, og det pakker ikke ZIP-filer ud.

**Eksisterende filnavne bliver afvist.** Brug en inputmappe med kun de filer, som mangler. Læs [forskellen mellem scriptsene](#8-kontrol-af-upload-og-scriptadfærd), før du gentager en delvist gennemført upload.

## 4. Hent taxidata direkte til HDFS

Brug `download_taxi_hdfs.py` til TLC Yellow Taxi-data. Scriptet danner selv en adresse for hver måned, så du slipper for manuelle downloads.

### A. Åbn poddens terminal

**PowerShell:**

```powershell
kubectl -n bd-gr-02 exec -it taxi-import -- /bin/bash
```

Alternativt: åbn K9s med gruppens adgang, vælg `taxi-import` og tryk `s`.

### B. Se planen — Bash inde i taxi-import

Dette er perioden, vi uploadede til `raw`: januar 2025 til og med september 2026.

```bash
python /tmp/download_taxi_hdfs.py --start 2025-01 --end 2026-09 --dest /raw/taxi --plan
```

Planen viser filstørrelser, hvilke filer der mangler og ledig HDFS-plads. `PLAN ONLY` betyder, at der endnu ikke er uploadet noget ved denne kørsel.

### C. Udfør uploaden — Bash inde i taxi-import

```bash
python /tmp/download_taxi_hdfs.py --start 2025-01 --end 2026-09 --dest /raw/taxi
```

Vent på `Finished. Files remain in their original Parquet format.` Hvis du får `INCOMPLETE`, mangler nogle måneder stadig; scriptet viser hvilke.

### D. Kontrollér resultatet

```bash
hdfs dfs -fs hdfs://taxi-platform-namenode:8020 -ls /raw/taxi
hdfs dfs -fs hdfs://taxi-platform-namenode:8020 -count /raw/taxi
hdfs dfs -fs hdfs://taxi-platform-namenode:8020 -du -h -s /raw/taxi
```

Vores periode på 21 måneder giver 21 forventede Parquet-filer. Tjek også filnavnene: den første er `yellow_tripdata_2025-01.parquet`, og den sidste er `yellow_tripdata_2026-09.parquet`.

### Vælg en anden periode

`--start` og `--end` bruger formatet `ÅÅÅÅ-MM`, og begge måneder er med. Eksempelvis giver `--start 2025-01 --end 2025-12` 12 måneder.

Angiv **altid** start, slut og destination. Scriptets standardperiode er stadig 2009–2024, mens standarddestinationen er `/raw/taxi`. En bar kommando uden argumenter passer derfor ikke til vores nye mappeopdeling.

Vælg kun måneder, der er udgivet på [TLC's dataside](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page). Et fejlende link skal undersøges; det betyder ikke automatisk, at måneden ikke findes.

## 5. Upload af vejrdata

Vejrdataene kommer fra vores downloadede CSV-filer. Taxi-scriptet downloader ikke vejrdata.

### A. Klargør på din computer

Opret `weather-raw` i Downloads og læg følgende originale filer i mappen:

- `LCD_USW00094728_2025.csv`
- `LCD_USW00094728_2026.csv`

Brug den aftalte version af hvert datasæt. Filer med navne som `(1)` og `(2)` kan være dubletter eller forskellige udtræk; upload dem ikke blindt sammen med originalen.

### B. Kopiér — PowerShell

```powershell
Set-Location "$env:USERPROFILE\Downloads"
Get-ChildItem .\weather-raw
kubectl -n bd-gr-02 cp ./weather-raw taxi-import:/tmp/
kubectl -n bd-gr-02 exec -it taxi-import -- /bin/bash
```

### C. Upload — Bash inde i taxi-import

```bash
ls -lh /tmp/weather-raw
python /tmp/upload_hdfs.py --source /tmp/weather-raw --dest /raw/weather --dry-run
python /tmp/upload_hdfs.py --source /tmp/weather-raw --dest /raw/weather
hdfs dfs -fs hdfs://taxi-platform-namenode:8020 -ls /raw/weather
```

Ved vores gennemførte upload viste HDFS:

| Fil | Størrelse i bytes |
| --- | ---: |
| `LCD_USW00094728_2025.csv` | 8.135.627 |
| `LCD_USW00094728_2026.csv` | 5.588.945 |

Det dokumenterer de versioner, vi uploadede. En nyere fil kan have en anden størrelse.

Vi fandt ikke 2025- og 2026-filerne i `/historical/weather`; derfor kopierede vi dem ind fra computeren. Historiske filer til og med 2024 skal blive under `/historical/weather`.

Kontrollér CSV'ernes faktiske datoer, når data bruges i Spark. Vores taxibatch slutter i september 2026, mens vejrfilens slutdato skal undersøges særskilt.

## 6. Opsætning fra bunden

Brug dette afsnit første gang eller når import-podden er blevet erstattet.

### A. Forudsætninger

- `kubectl` på computeren. K9s er valgfrit.
- Gruppens kubeconfig, udleveret til dig, med adgang til namespace `bd-gr-02`.
- Netværksadgang til universitetets Kubernetes-API; brug universitetets krævede netværk/VPN, hvis forbindelsen kræver det.
- Python-scriptsene `upload_hdfs.py` og `download_taxi_hdfs.py` fra samme mappe som denne README.
- Filer, der skal uploades, skal være downloadet og pakket ud på computeren.

Kubeconfig er din adgang til clusteret. Den skal ikke lægges i Git eller indgå i datapakker.

### B. Vælg kubeconfig — PowerShell

Gem filen i `.kube` under din Windows-bruger. Her er navnet på den gruppefil, vi brugte:

```powershell
$env:KUBECONFIG = "$env:USERPROFILE\.kube\bd-gr-02-sa-bd-gr-02-kubeconfig.yaml"
Test-Path $env:KUBECONFIG
kubectl config get-contexts
kubectl config current-context
kubectl -n bd-gr-02 get pods
kubectl -n bd-gr-02 auth can-i create pods/exec
```

`Test-Path` skal give `True`. Sidste kommando skal give `yes`, hvis du skal åbne en shell i podden.

Windows Stifinder kan skjule `.yaml`-endelsen. Tjek det faktiske navn, hvis stien ikke findes:

```powershell
Get-ChildItem "$env:USERPROFILE\.kube" -File | Select-Object Name
```

At lægge en ekstra YAML-fil i `.kube` får ikke automatisk `kubectl` til at vælge den. Derfor sætter vi `KUBECONFIG` eksplicit.

Valgfrit: gem valget til fremtidige terminalprocesser:

```powershell
[Environment]::SetEnvironmentVariable("KUBECONFIG", "$env:KUBECONFIG", "User")
```

Det første `$env:KUBECONFIG`-valg gælder den nuværende PowerShell. Det gemte valg læses af nye processer; luk og genstart eventuelt hele Windows Terminal.

### C. Genbrug eller opret taxi-import — PowerShell

Tjek først:

```powershell
kubectl -n bd-gr-02 get pod taxi-import
```

Hvis podden allerede kører, genbrug den. **Kun hvis den ikke findes**, opret den:

```powershell
kubectl -n bd-gr-02 run taxi-import --image=registry.gitlab.sdu.dk/jah/bigdatarepo/interactive:latest --restart=Never --command -- sleep infinity
```

Vent derefter på, at den er klar:

```powershell
kubectl -n bd-gr-02 wait --for=condition=Ready pod/taxi-import --timeout=120s
```

`taxi-import` er en manuelt oprettet pod, ikke et Job eller en Deployment. Hvis den fjernes, skal den oprettes igen. Fejlen `AlreadyExists` betyder, at du skal undersøge/genbruge den eksisterende pod.

### D. Hent scripts og find den rigtige mappe — PowerShell

Hent pakken `taxi-hdfs-guide.zip`, og gem den i Downloads. Pakken indeholder denne README og de to scripts i mappen `taxi-hdfs-guide`.

Pak den ud, og gå til scriptmappen:

```powershell
Expand-Archive -LiteralPath "$env:USERPROFILE\Downloads\taxi-hdfs-guide.zip" -DestinationPath "$env:USERPROFILE\Downloads" -Force
Set-Location "$env:USERPROFILE\Downloads\taxi-hdfs-guide"
Get-ChildItem
```

Brug det faktiske ZIP-filnavn, hvis browseren har tilføjet eksempelvis `(1)`. `-Force` erstatter lokale guidefiler med pakkens version; det ændrer ingen HDFS-data.

Har du allerede hentet eller pakket filerne ud, så åbn i stedet mappen med de to `.py`-filer i Stifinder, skriv `powershell` i adresselinjen og tryk Enter.

**Kontrollér med `Get-ChildItem`, at scriptsene ligger direkte i den aktuelle mappe.** Ved ZIP-udpakning kan du ende med to mapper med samme navn, eksempelvis `taxi-hdfs-guide\taxi-hdfs-guide`; gå ind i den inderste mappe.

### E. Kopiér scripts ind — PowerShell fra scriptmappen

```powershell
kubectl -n bd-gr-02 cp ./upload_hdfs.py taxi-import:/tmp/upload_hdfs.py
kubectl -n bd-gr-02 cp ./download_taxi_hdfs.py taxi-import:/tmp/download_taxi_hdfs.py
kubectl -n bd-gr-02 exec -it taxi-import -- /bin/bash
```

`kubectl cp` kan afslutte uden at skrive noget ved succes. Bekræft filerne i næste trin.

### F. Klargør og test — Bash inde i taxi-import

```bash
ls -lh /tmp/upload_hdfs.py /tmp/download_taxi_hdfs.py
python -m pip install hdfs requests
export HADOOP_USER_NAME=root
python /tmp/upload_hdfs.py --check
hdfs dfs -fs hdfs://taxi-platform-namenode:8020 -ls /
hdfs dfs -fs hdfs://taxi-platform-namenode:8020 -df -h /
```

`--check` viser mapperne i HDFS-roden, eksempelvis `historical`, `raw`, `processed` og `models`. Det tester NameNode-forbindelsen; en faktisk upload kræver også forbindelse til DataNode.

Diskoversigten viser ledig plads i HDFS. Ledig plads er delt og kan ændre sig; den er ikke en reserveret personlig kvote. Downloaderen tjekker plads før overførslen og undervejs.

Du kan nu følge hurtig upload, taxidata eller vejrdata ovenfor.

### G. Brug K9s

**PowerShell med den korrekte `KUBECONFIG`:**

```powershell
k9s -n bd-gr-02 -c pod
```

| Handling | Tast/kommando i K9s |
| --- | --- |
| Vis pods | `:pods` og Enter |
| Vælg namespace | `:ns` og Enter, vælg `bd-gr-02` |
| Vælg en pod | Piletaster |
| Åbn shell i taxi-import | Vælg podden og tryk `s` |
| Forlad shell | Skriv `exit` og Enter |
| Vis pod-log | `l` |
| Luk K9s | `:q` og Enter |

Se context og user øverst. Hvis din personlige bruger står der, kan det forklare manglende shellrettigheder, selv om gruppens pods kan ses.

## 7. Genskab historiske data

Dette afsnit er til genopbygning eller manglende historiske filer. Brug ikke de historiske datoer til en ny raw-upload.

### Historisk taxi — Bash inde i taxi-import

```bash
python /tmp/download_taxi_hdfs.py --start 2009-01 --end 2024-12 --dest /historical/taxi --plan
python /tmp/download_taxi_hdfs.py --start 2009-01 --end 2024-12 --dest /historical/taxi
hdfs dfs -fs hdfs://taxi-platform-namenode:8020 -ls /historical/taxi
```

Hele perioden giver **192 månedsfiler**. Downloaderen genbruger filer med samme størrelse som kilden og overskriver dem ikke.

### Historisk vejr

Opret en lokal mappe `weather-historical` i Downloads med de 16 relevante CSV-filer for 2009–2024.

**PowerShell:**

```powershell
Set-Location "$env:USERPROFILE\Downloads"
kubectl -n bd-gr-02 cp ./weather-historical taxi-import:/tmp/
kubectl -n bd-gr-02 exec -it taxi-import -- /bin/bash
```

**Bash inde i taxi-import:**

```bash
python /tmp/upload_hdfs.py --source /tmp/weather-historical --dest /historical/weather --dry-run
python /tmp/upload_hdfs.py --source /tmp/weather-historical --dest /historical/weather
hdfs dfs -fs hdfs://taxi-platform-namenode:8020 -ls /historical/weather
```

Dette er ikke nødvendigt, hvis filerne allerede ligger korrekt. Uploaderen afviser eksisterende navne.

### Referencefil til taxazoner

En referencemappe bliver ikke automatisk fyldt. Den relevante fil er typisk `taxi_zone_lookup.csv`, som kobler `LocationID` til borough og zone og bruges til at vælge Manhattan.

Vi brugte tidligere `/raw/reference` som destination. Tjek den placering, jeres Spark-job faktisk læser fra, inden du uploader en ny kopi:

```bash
hdfs dfs -fs hdfs://taxi-platform-namenode:8020 -ls /raw/reference
```

Hvis referencefilen mangler, hent den fra TLC's dataside, læg den i en lokal mappe, kopiér mappen til podden og brug samme uploadforløb med den aftalte HDFS-destination.

## 8. Kontrol af upload og scriptadfærd

### Nyttige HDFS-kommandoer — Bash inde i taxi-import

```bash
hdfs dfs -fs hdfs://taxi-platform-namenode:8020 -ls /
hdfs dfs -fs hdfs://taxi-platform-namenode:8020 -ls /historical/taxi
hdfs dfs -fs hdfs://taxi-platform-namenode:8020 -ls /historical/weather
hdfs dfs -fs hdfs://taxi-platform-namenode:8020 -ls /raw/taxi
hdfs dfs -fs hdfs://taxi-platform-namenode:8020 -ls /raw/weather
hdfs dfs -fs hdfs://taxi-platform-namenode:8020 -count /raw/taxi
hdfs dfs -fs hdfs://taxi-platform-namenode:8020 -du -h -s /raw/taxi /raw/weather
```

`-ls` viser filnavne og størrelser. `-count` viser antal mapper, antal filer, samlet logisk størrelse i bytes og sti. `-du` viser størrelser; med replikering kan fysisk plads afvige fra logisk filstørrelse.

Filantal alene beviser ikke, at alle de rigtige måneder er med. Kontrollér også periodens navne og scriptets afsluttende resultat.

### Hvad er forskellen på scriptsene?

| Funktion | `upload_hdfs.py` | `download_taxi_hdfs.py` |
| --- | --- | --- |
| Kilde | Filer, der allerede ligger inde i podden | TLC's månedlige Yellow Taxi-links |
| Typisk brug | Vejrdata og referencefiler | Mange måneders taxidata |
| Vis plan uden upload | `--dry-run` | `--plan` |
| Eksisterende fil | Afviser uploaden, hvis et målnavn allerede findes | Springer over, hvis størrelsen matcher kilden; ellers fejl |
| Kontrol | Lokal filstørrelse sammenlignes med HDFS | Kildestørrelse, overførte bytes, Parquet-markører og HDFS-størrelse |
| Genoptagelse | Lav en ny kildemappe med kun de manglende filer | Kør samme periode og destination igen |

Kontrollerne beskytter mod almindelige ufuldstændige overførsler. De er ikke en kontrol af alle datarækker eller en kryptografisk sammenligning. Kolonner, datatyper, datoer og dubletter skal fortsat kontrolleres i databehandlingen.

### Delvist gennemført upload af lokale filer

`upload_hdfs.py` kan nå at uploade nogle filer, før en senere fil fejler. Ved næste kørsel afvises batchen, hvis de færdige navne stadig er i kildemappen.

Se derfor HDFS-listen først. Lav en separat lokal mappe med kun de manglende filer og upload den. Hvis en målfil findes med forkert størrelse, skal den undersøges med holdet før en eventuel erstatning. Slet ikke hele datamappen for at starte forfra.

## 9. Genoptagelse og lange overførsler

### Når en taxioverførsel fejler

Det opdaterede taxi-script prøver netværksfejl og visse HTTP-fejl igen, normalt op til fem forsøg. Måneder, der fortsat fejler, rapporteres med `FAILED` og til sidst `INCOMPLETE`; andre måneder kan stadig blive færdige.

Kør samme kommando igen med **samme destination**. Eksempel for raw:

```bash
python /tmp/download_taxi_hdfs.py --start 2025-01 --end 2026-09 --dest /raw/taxi
```

Færdige filer med matchende størrelse vises som `SKIP`. De bliver ikke hentet igen. Scriptet kontakter stadig kilden for at sammenligne størrelser, så en kildefejl kan også ramme en allerede uploadet måned.

HTTP `403 Forbidden` er et svar fra serveren, ikke i sig selv en timeout. En pause og genkørsel hjalp os tidligere, men ved gentagne fejl skal adressen og adgangen undersøges.

### Når terminalen eller K9s bliver afbrudt

Åbn `taxi-import` igen. Kontroller, om den gamle Python-proces stadig kører, før du starter endnu en overførsel. Denne kontrol virker også, hvis `ps` ikke findes:

```bash
python - <<'PY'
from pathlib import Path
found = False
for path in Path("/proc").glob("[0-9]*/cmdline"):
    try:
        args = path.read_bytes().split(b"\0")
    except (OSError, PermissionError):
        continue
    if any(arg.endswith(b"download_taxi_hdfs.py") for arg in args[1:]):
        print("PID", path.parent.name, b" ".join(args).decode(errors="replace"))
        found = True
if not found:
    print("Ingen taxi-downloadproces fundet.")
PY
```

Hvis processen stadig kører, lad den arbejde færdig. Hvis den er stoppet, genoptag med samme kommando. Koordinér med holdet, så to personer ikke uploader samme batch samtidig.

### Valgfrit: kør i baggrunden

Start kun én gang, når ingen anden taxi-download kører. **Bash inde i taxi-import:**

```bash
nohup python -u /tmp/download_taxi_hdfs.py --start 2025-01 --end 2026-09 --dest /raw/taxi > /tmp/taxi-download.log 2>&1 < /dev/null &
echo $!
tail -f /tmp/taxi-download.log
```

`Ctrl+C` afslutter visningen fra `tail`; baggrundsprocessen fortsætter. Åbn loggen igen med:

```bash
tail -n 60 /tmp/taxi-download.log
```

`nohup` hjælper ved mistet shellforbindelse, men beskytter ikke mod, at podden slettes eller genstarter. Loggen og scriptsene i `/tmp` kan også forsvinde. K9s' `l` viser hovedcontainerens log; det er ikke automatisk output fra en Python-proces startet i en shell.

## 10. Fejlfinding

| Det du ser | Betydning og næste skridt |
| --- | --- |
| `No resources found in asido23-personal namespace` | Du kigger i det personlige namespace. Vælg gruppens kubeconfig og angiv `-n bd-gr-02`. Det er ikke bevis på et tomt gruppecluster. |
| `cannot create resource pods/exec` / `Forbidden` ved shell | Tjek context, user og kubeconfig. At kunne se pods er ikke det samme som at kunne åbne shell. `kubectl -n bd-gr-02 auth can-i create pods/exec` skal give `yes`; få rettighederne rettet, hvis den korrekte gruppeadgang stadig afvises. |
| `taxi-import` mangler i K9s | Tjek namespace og `kubectl -n bd-gr-02 get pod taxi-import`. Hvis den ikke findes, opret den igen og kopiér scripts/input ind på ny. |
| `AlreadyExists` ved oprettelse | Podden findes allerede; genbrug den, hvis den kører. |
| Podden bliver ikke Ready | Kør `kubectl -n bd-gr-02 describe pod taxi-import` og læs Events, eksempelvis ved image- eller netværksproblemer. |
| `cd ... cannot find path` | Den lokale mappe findes ikke på den sti. Find den i Stifinder; en ZIP skal pakkes ud først. |
| `./upload_hdfs.py doesn't exist in local filesystem` | Du står i den forkerte PowerShell-mappe. Brug `Get-ChildItem`; gå eventuelt ét niveau ind i den ekstra `taxi-hdfs-guide`-mappe. |
| `/tmp/upload_hdfs.py` findes ikke | Scriptsene er ikke kopieret til denne pod, eller podden er blevet erstattet. Kopiér dem ind igen fra PowerShell. |
| `No files found in /tmp/...` | Kildemappen er tom. Kopiér de rigtige inputfiler fra computeren; en tom referencefolder bliver ikke automatisk fyldt. |
| `PLAN ONLY` eller `Preview only` | Du har kun kørt en plan. Fjern `--plan` eller `--dry-run` for at udføre uploaden. |
| `Target already exists` ved lokale filer | En fil med samme målnavn findes. Upload kun manglende filer fra en ny inputmappe; afklar eventuel erstatning med holdet. |
| `Existing target differs` ved taxi | Målfiler og kilde har forskellig størrelse/type. Scriptet overskriver ikke. Undersøg filen, før der ændres noget. |
| `403` fra nyc.gov-siden | Vores tidligere katalogmetode blev afvist. Brug det medfølgende opdaterede script, der henter månedlige filer direkte. |
| `403`, `429`, timeout eller `5xx` fra en taxifil | Kilden eller forbindelsen fejler. Lad retries køre; genoptag senere og undersøg gentagne fejl. Antag ikke automatisk, at data mangler. |
| `404` / en senere måned kan ikke hentes | Kontrollér udgivelsesdato og filadresse på TLC's side. Vælg en udgivet slutmåned. |
| `No such file or directory` for 2025 under historical | Vores historiske periode slutter i 2024. Brug de lokale 2025/2026-filer til `/raw/weather`. |
| `ModuleNotFoundError` for hdfs eller requests | Kør `python -m pip install hdfs requests` inde i podden. |
| Pip advarer om root | Det var en advarsel i vores arbejdscontainer; kontrollér, at installationen faktisk lykkes. Du behøver ikke opdatere pip for at uploade. |
| `Unable to load native-hadoop library ... using builtin-java classes` | I vores forløb fortsatte Hadoop med Java-klasser. Se på kommandoens resultat og eventuelle efterfølgende fejl. |
| HDFS kan listes, men upload fejler | NameNode kan svare, selv om DataNode eller skriveadgangen fejler. Kontrollér den konkrete fejl og at DataNode kører. |
| Ikke nok plads | Kontroller `-df -h /`, koordinér plads med holdet, og vælg en mindre batch. Slet ikke fælles data uden en aftale. |

### Hvilke adresser bruges hvor?

| Formål | Adresse |
| --- | --- |
| Python-scripts gennem WebHDFS | `http://taxi-platform-namenode:9870` |
| Hadoop CLI og HDFS-klienter | `hdfs://taxi-platform-namenode:8020` |
| Kubernetes-namespace | `bd-gr-02` |

Servicenavnene kan bruges inde i clusteret. De forventes ikke at kunne slås op direkte fra din Windows-computer. Kursusøvelsens eksempel `hdfs://namenode:9000` er et eksempel; vores projekt bruger servicename og port fra tabellen.

## 11. Afslutning og overlevering

Når du er færdig:

1. Kontrollér HDFS-destinationen og uploadens slutresultat.
2. Notér periode, kilde, destination og eventuelt manglende filer til holdet.
3. Skriv `exit` for at forlade poddens shell.
4. Behold originale inputfiler, så uploaden kan gentages.

`exit` eller lukning af K9s sletter ikke HDFS-data. Filer i poddens `/tmp` er midlertidige; de er ikke en backup. Slet kun den fælles import-pod efter aftale, og når ingen bruger den.

Uploaden i denne guide bruger Python, WebHDFS og Hadoop CLI. Kafka indgik ikke i denne batch-upload; replay og streaming beskrives separat i projektet.

## Links

- [Projektets hoved-README](https://github.com/LindAndersen/big-data-taxi/blob/main/README.md)
- [HDFS-konfiguration i Helm](https://github.com/LindAndersen/big-data-taxi/blob/main/deploy/helm/taxi-platform/templates/hdfs.yaml)
- [Projektets Helm-værdier og inputstier](https://github.com/LindAndersen/big-data-taxi/blob/main/deploy/helm/taxi-platform/values.yaml)
- [Spark SQL og klargøring af features](https://github.com/LindAndersen/big-data-taxi/blob/main/components/spark-sql/README.md)
- [Spark ML](https://github.com/LindAndersen/big-data-taxi/blob/main/components/spark-ml/README.md)
- [TLC Trip Record Data](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page)
- [Kursusets interaktive container](https://github.com/JakobHviidBDDST/BigDataCourseExercises/tree/main/services/interactive)
