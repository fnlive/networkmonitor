# Network monitor

A small, dependency-free Python script that periodically checks internet
reachability and records outages in a readable text log.

## Run on Windows

Open PowerShell in this folder and run:

```powershell
py .\monitor.py
```

The script appends to `network-monitor.log` in the current folder. Stop it with
`Ctrl+C`. The default check interval is 30 seconds, with a 5-second timeout for
each endpoint.

## Configure

```powershell
py .\monitor.py --interval 15 --timeout 3 --log-file .\logs\fiber.log
```

By default, the script checks TCP port 443 on `1.1.1.1` and `8.8.8.8`. It also
tries to detect and ping the default gateway (Windows and Linux); override the
address with `--gateway 192.168.1.1`. The gateway result is logged separately
and does not determine internet availability. The gateway check requires the
system `ping` command; if that is unavailable, the script logs a warning and
continues with internet checks.

An internet outage is recorded only when **all** configured internet endpoints
fail; it is considered recovered as soon as at least one responds. Supply one
or more custom endpoints with repeated `--target HOST:PORT` options:

```powershell
py .\monitor.py --target 1.1.1.1:443 --target example.com:443
```

The log contains a result for each check and explicit `OUTAGE STARTED` and
`CONNECTION RESTORED` entries, including the outage duration.

## What this measures

The endpoint checks test whether the computer can establish TCP connections
to the selected internet endpoints. Together with the gateway ping, this can
help distinguish a local gateway problem from an internet reachability problem,
but it does not measure bandwidth or prove that the fiber link itself failed.
Reduced false alarms, container packaging, InfluxDB, and Grafana are left for
later increments.

## Run tests

```powershell
py -m unittest -v
```

## Network monitor – inkrementplan

### Grundläggande övervakning — klart

Kontrollera internetåtkomst med jämna mellanrum mot flera mål.
Kontrollera gateway separat, så lokala nätverksproblem kan skiljas från problem med internetåtkomst.
Logga resultat, när nedtid börjar, när anslutningen återkommer och avbrottets längd i en läsbar textfil.
Konfigurera intervall, timeout, mål och loggfil.
Implementerat i monitor.py, med körinstruktioner i README.md.

### Robustare drift och loggning

Minska falsklarm, exempelvis genom att kräva flera misslyckade kontroller i följd.
Hantera omstart under ett pågående avbrott.
Begränsa loggstorleken genom rotation.
Testa avbrott, återhämtning och kortvariga störningar.

### Container och TrueNAS

Paketera skriptet i en container.
Lägg konfiguration och loggar i externa volymer.
Dokumentera start, åtkomst till loggen, tidszon och filrättigheter.

### InfluxDB

Skicka mätvärden, exempelvis tillgänglighet och svarstid, till InfluxDB.
Behåll textloggen som lättläst historik.
Låt övervakningen fortsätta fungera om databasen tillfälligt inte är tillgänglig.

### Grafana

Visa tillgänglighet, svarstid och avbrott över tid.
Lägg till summeringar per tidsperiod, exempelvis antal avbrott och total nedtid per dygn eller månad.
