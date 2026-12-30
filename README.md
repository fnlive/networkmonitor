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
