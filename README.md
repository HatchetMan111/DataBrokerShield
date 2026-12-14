# BrokerShield

**Lokales Dashboard für digitale Souveränität: Datenbroker-Löschungsanfragen verwalten, statt 100 €/Jahr für Incogni/DeleteMe zu zahlen.**

BrokerShield läuft komplett lokal in einem Proxmox-LXC, ohne Cloud, ohne Account. Es verwaltet:

- **~2200 Broker** vorgeladen – Seed aus [eraser](https://github.com/digisamroc/eraser) (MIT), kuratierte EU-/DE-Broker (SCHUFA, Boniversum, CRIF, BÜRGEL, DeltaVista, …) **und die Register-Liste der fdb-Engine** (Kalifornien, Oregon, Texas — 1477 Broker, upstream stündlich aktuell)
- **Löschungsanfragen** mit automatisch erzeugten Texten: DSGVO Art. 17 + Art. 21 (Widerspruch), CCPA oder generisch — **regionabhängig**: deutscher Brief mit vollständigen Identifikatoren für EU-/DE-Broker, englischer fdb-Brief mit Datenminimierung (nur Name, E-Mail, Ort) für US-Broker
- **Status-Pipeline**: geplant → angefragt → bestätigt → gelöscht → wieder-aufgetaucht
- **Reply-Engine**: Broker-Antwort in die Detailseite einfügen → fdb-Klassifikation ordnet ein (gelöscht, Ausweis-Forderung, Formular-Verweis, Verweigerung, Bounce, Adresswechsel …), setzt den Status und schreibt die passende Antwort als Ausgang-Entwurf
- **noid-Flow**: Formular verlangt Ausweis? Nie schicken — der Brief geht schriftlich weiter, ohne E-Mail-Adresse direkt zur Aufsichtsbehörde
- **Eskalationsleiter**: Frist verstrichen (30/45 Tage je nach Recht) → Mahnung → Final Notice (14 Tage) → Beschwerde bei der Aufsichtsbehörde (7 Tage) — per Button oder täglichem Timer
- **Wiedervorlagen**: Datenbroker re-scrapen laufend – nach „gelöscht“ erinnert BrokerShield nach N Tagen an den Re-Check
- **Formulare-Seite**: Broker, die nur ihr Web-Formular akzeptieren, mit Link und Text zum Pasten
- **IMAP-Poll-Timer** (alle 30 min): liest ungelesene Broker-Antworten aus der Zweit-E-Mail, ordnet sie per Referenz zu (Regex zuerst, KI bei „unclear“), setzt Status + Antwort-Entwurf — Versand bleibt dein Klick
- **Optional**: SMTP-Versand (z. B. Gmail-App-Password) und LLM-Assistent — **OpenRouter** (Cloud, OpenAI-kompatibel) oder Ollama (externer Server): formulate Briefe und ordnet Broker-Antworten per KI ein („KI einordnen“-Button)

Die Reply-/Eskalations-/Brief-Logik kommt aus der vendorierten Engine
[gary23w/f-ck_data_brokers](https://github.com/gary23w/f-ck_data_brokers) (MIT, `app/engine/`,
Details in `app/engine/VENDORED.txt`). BrokerShields SQLite-Datenbank ist die alleinige
Datenquelle — fdb's eigener State-Store wird nicht benutzt.

## Installation (Proxmox VE, Einzeiler auf dem Host)

```bash
bash -c "$(wget -qLO - https://raw.githubusercontent.com/HatchetMan111/DataBrokerShield/v1.0.0/install/brokershield.sh)"
```

> **Hinweis:** Der Installer ist auf eine feste Revision (`APP_REF` im Script-Kopf) gepinnt und klappt exakt diese Revision in den Container – kein ungeprüftes `main`. Zum Aktualisieren `APP_REF`/`FDB_REF` im Installer auf die neue Commit-SHA bzw. den neuen Release-Tag setzen (`git tag vX.Y.Z` auf dem Release-Commit). Bei einem Fork `UPSTREAM_REPO`, `APP_REF`, `FDB_REF` und `SCRIPT_URL` entsprechend anpassen.

Der Installer (Community-Scripts-Stil) erstellt automatisch:
- unprivilegierten LXC (Debian 13, Standard: 2 vCPU / 2 GB RAM / 8 GB Disk, `onboot: 1`)
- systemd-Service `brokershield` (bindet `0.0.0.0:8080`, `Restart=always`)
- fdb-Clone unter `/opt/fdb` + **drei systemd-Timer**: Broker-Update wöchentlich (`git pull` + Import), Eskalationslauf täglich, IMAP-Poll alle 30 min (alle `Persistent=true` — verpasste Läufe holen nach Reboots nach)
- SQLite-Datenbank unter `/var/lib/brokershield` (überlebt Updates)
- prüft selbst: Service aktiv + Web-UI antwortet (HTTP-Check) + finale URL

Erwartete Ausgabe am Ende:

```
========================================================================
  Installation abgeschlossen ✔  —  Deine Daten. Deine Hoheit.
------------------------------------------------------------------------
  Web-UI   :  http://<CT-IP>:8080
  Login    :  Passwort 'admin' (in der UI ändern!)
  ...
========================================================================
```

**Login-Passwort ändern:** Nach dem Login unter **Einstellungen** (`/settings`) ein neues Passwort eingeben und speichern. Das neue Passwort ist sofort aktiv – der alte Login-Session-Cookie wird dadurch ungültig (Sicherheitsfeature).

Alternative: `pct enter <CTID>` → `/etc/brokershield/brokershield.env` → `BROKERSHIELD_ADMIN_PASSWORD=...` → `systemctl restart brokershield`.

## Erste Schritte in der UI

1. **Profil anlegen** (`/profiles/new`): Name, Adresse, E-Mail – dient Brokern zur Identifikation. Bleibt lokal in der SQLite-DB. US-Broker erhalten bewusst nur Name, E-Mail und Ort (Datenminimierung); die vollständigen Angaben gehen nur an EU-/DE-Broker, die sie zur Zuordnung brauchen.
2. **Broker aussuchen** (`/brokers`): filterbar nach Region (eu/us/global) und Name.
3. **Anfrage erzeugen** (`/requests/new`): Rechtsgrundlage wählen (in DE: DSGVO Art. 17), Text wird automatisch erzeugt. Der Betreff trägt die Referenz (`req-xxxxxxxx`) — Broker-Antworten zitieren sie.
4. **Versenden**: per SMTP (falls konfiguriert) oder Text kopieren und an die Broker-E-Mail / übers Opt-out-Formular senden.
5. **Antworten verarbeiten**: Broker-Mail in die Detailseite einfügen → „Antwort auswerten“. Die Engine einordnet und legt bei Bedarf Antwort/Mahnung/Final Notice in den Ausgang.
6. **Eskalation & Wiedervorlage** (`/rechecks`): Eskalationslauf anstoßen oder den täglichen Timer arbeiten lassen.
7. **Formulare** (`/forms`): Broker ohne E-Mail-Weg mit Formular-Link und Text zum Pasten.

## IMAP-Poll (optional — Antworten automatisch einlesen)

Der dritte Timer (alle 30 min, `Persistent=true`) verarbeitet dein Broker-Postfach: ungelesene Mails holen, Referenz `req-xxxxxxxx` im Betreff/Text gegen die Anfragen matchen, einordnen (fdb-Regex zuerst — die KI nur bei „unclear“, wenn ein LLM-Backend aktiv ist), Status setzen, Antwort-Entwurf in den Ausgang. Mails ohne Referenz werden ignoriert und als gelesen markiert; verarbeitete Mail ebenso.

Konfiguration in den Einstellungen (App-Passwort der Zweitadresse; Gmail: `imap.gmail.com`):

```
BROKERSHIELD_IMAP_HOST=imap.gmail.com
BROKERSHIELD_IMAP_USER=zweitadresse@gmail.com
BROKERSHIELD_IMAP_PASSWORD=<App-Passwort>
```

Manuell: `python -m app.cli imap-poll [--limit 50]`. **Bewusst ohne Autoversand:** Ausgang-Entwürfe gehen nur per Klick raus — falsch eingeordnete Antworten kann man so korrigieren, bevor sie bei einem Broker ankommen.

## Kommandozeile (für Timer / Administration)

Im Container (als `brokershield`-User, mit `BROKERSHIELD_DB` gesetzt):

```bash
# Broker-Liste aktualisieren (macht der wöchentliche Timer automatisch)
cd /opt/brokershield && ./venv/bin/python -m app.seed_fdb /opt/fdb/brokers.json

# Eskalationsleiter fahren (macht der tägliche Timer automatisch)
cd /opt/brokershield && ./venv/bin/python -m app.cli escalate
```

## OpenRouter (optional, Cloud-LLM) — oder Ollama

Für den Assistenten (`/assistant`) und die **KI-Einordnung von Broker-Antworten** (Button „KI einordnen" auf der Anfrage-Detailseite). OpenRouter hat Vorrang, wenn ein Key gesetzt ist; ohne LLM arbeitet alles Andere normal weiter.

Key erstellen unter [openrouter.ai/keys](https://openrouter.ai/keys), Guthaben nötig (ab ~$5; die Einordnung kostet pro Antwort Bruchteile eines Cents mit kleinen Modellen). In den Einstellungen eintragen oder per Env:

```
BROKERSHIELD_OPENROUTER_API_KEY=sk-or-v1-…
BROKERSHIELD_OPENROUTER_MODEL=openai/gpt-4o-mini     # Default; gut & günstig: anthropic/claude-3.5-haiku, google/gemini-2.0-flash-001
```

Wie die KI-Einordnung funktioniert: Das LLM wählt per Forced-Choice **eine der fdb-Kategorien** (gelöscht / Ausweis verlangt / Formular / Verweigerung / Empfangsbestätigung / …). Erkennt es eine Kategorie, läuft der Rest durch die normale State-Maschine (Statuswechsel, Antwort-Entwurf im Ausgang, Eskalation) — die KI ist die Vordertür der Maschine, kein Ersatz. Bei „unclear“ gibt es nur eine Begründung, kein Statuswechsel. Status und Entwürfe kannst du immer manuell korrigieren.

## Ollama (optional, extern)

BrokerShield hostet selbst kein LLM (spart RAM im LXC). Stattdessen in den Einstellungen die URL eines vorhandenen Ollama-Servers eintragen, z. B.:

```
BROKERSHIELD_OLLAMA_URL=http://192.168.1.50:11434
BROKERSHIELD_OLLAMA_MODEL=llama3.1:8b
```

Dann hilft der Assistent (`/assistant`) beim Formulieren von Nachfass-Erinnerungen und Datenschutz-Fragen.

## SMTP (optional)

Für direkten Mailversand aus der UI (z. B. Gmail mit App-Password):

```
BROKERSHIELD_SMTP_HOST=smtp.gmail.com
BROKERSHIELD_SMTP_PORT=587
BROKERSHIELD_SMTP_FROM=du@gmail.com
BROKERSHIELD_SMTP_USER=du@gmail.com
BROKERSHIELD_SMTP_PASSWORD=<16-stelliges App-Passwort>
```

Tipp: eine eigene Zweit-E-Mail-Adresse nur für Broker-Anfragen — deren Antworten landen nicht im echten Postfach. Ohne SMTP: Anfragetexte einfach aus der Detailseite kopieren. Hinweis: Gmail erlaubt ~500 Mails/Tag – Bulk-Versand besser auf mehrere Tage verteilen.

## Update

Einzeiler erneut auf dem Proxmox-Host ausführen – der Installer erkennt den vorhandenen Container automatisch und installiert den neuesten Stand (Datenbank bleibt erhalten; neue fdb-Engine-Spalten werden beim Start automatisch per ALTER TABLE ergänzt, Bestandsanfragen erhalten rückwirkend Referenzen). Oder gezielt:

```bash
./brokershield.sh --update
```

## Deinstallation

```bash
./brokershield.sh --uninstall   # fragt interaktiv nach Bestätigung
```

Entfernt den Container inklusive aller Daten (Profile, Anfrage-Historie).

## Troubleshooting

- **Volles Trace-Log bei Fehlern:** `DEBUG=1 bash -c "$(wget -qLO - …)"` schreibt jede Anweisung mit – **Achtung:** Das Trace-Log kann Secrets enthalten (Passwort-Umgebung), danach nur gesichert weitergeben oder löschen.
- Log auf dem Host: `/tmp/brokershield-install-*.log` · Log im Container: `/var/log/brokershield-install.log`
- `journalctl -u brokershield -n 100` im Container (`pct enter <CTID>`)
- Timer-Status: `systemctl list-timers | grep brokershield`
- Bei Installationsfehlern gibt das Script automatisch die komplette Fehlerkette aus: Exit-Code, fehlgeschlagener Befehl, Call-Stack, Service-Status, Ports, Log-Auszüge.

## Akzeptanztest / Reboot-Verifikation

Nach der Installation einmal durchführen und die Ausgaben belegen:

```bash
# 1. Service-Status im Container
pct exec <CTID> -- systemctl is-active brokershield
# erwartet: active

# 2. HTTP-Check im Container
pct exec <CTID> -- curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8080/healthz
# erwartet: 200

# 3. Container-Config: Autostart
pct config <CTID> | grep onboot
# erwartet: onboot: 1

# 4. Reboot-Test: Container neu starten und erneut prüfen
pct reboot <CTID> && sleep 15
pct exec <CTID> -- systemctl is-active brokershield
curl -s -o /dev/null -w '%{http_code}\n' http://<CT-IP>:8080/healthz
# erwartet: active bzw. 200 – Web-UI nach Reboot wieder erreichbar
```

Beispiel-Beleg (Soll-Ausgabe):

```
$ pct exec 160 -- systemctl is-active brokershield
active
$ pct config 160 | grep onboot
onboot: 1
$ curl -s -o /dev/null -w '%{http_code}\n' http://192.168.1.60:8080/healthz
200
```

## Projektstruktur

```
install/brokershield.sh   # Proxmox-Einzeiler-Installer (Host- + Gast-Phase + Timer)
deploy/                      # systemd-Units+Timer (Single Source; Installer kopiert sie in den CT, Port via %WEB_PORT%-Platzhalter)
app/                      # FastAPI-App (routers, templates, static)
app/engine/               # vendorierte fdb-Engine (MIT) + learned.json + VENDORED.txt
app/fdb_common.py         # Brücke: Shield-Objekte ↔ fdb-Dicts, Fristen
app/templates_mail.py     # Brief-Engine: regionabhängige Anfragen (DE/US)
app/engine_adapter.py     # Reply-Verarbeitung: classify → Status + Antwort-Entwurf
app/escalation.py         # Eskalationsleiter: Mahnung → Final Notice → Aufsicht
app/seed_fdb.py           # Broker-Import aus fdb's brokers.json (Dedupe, Upsert)
app/cli.py                # CLI für Timer: escalate, update-brokers
app/llm.py                # Einheitlicher LLM-Client: OpenRouter (Cloud) oder Ollama
app/imap_poll.py          # IMAP-Poll: Antworten einlesen, ref-Match, Regex→KI-Kaskade
app/data/brokers_seed.json # 764 Broker aus eraser (MIT)
app/seed.py               # + 8 kuratierte EU-/DE-Broker
tests/                    # pytest: Bestand + Engine-Merge (26 Tests)
```

## Quellen & Lizenzen

- Broker-Seed: [digisamroc/eraser](https://github.com/digisamroc/eraser) (MIT) – automatische Löschungsanfragen an 750+ Broker
- Reply-/Brief-/Eskalations-Engine + Register-Liste: [gary23w/f-ck_data_brokers](https://github.com/gary23w/f-ck_data_brokers) (MIT) – vendoriert unter `app/engine/`; Broker-Liste aus offiziellen Registern (California Privacy Protection Agency, Oregon Division of Financial Regulation, Texas Secretary of State)
- Konzept-Inspiration: [k7cfo/remove-your-data](https://github.com/k7cfo/remove-your-data) (AGPL) – First-Party-Opt-outs; nicht als Code übernommen (AGPL + „Do not fork“)
- BrokerShield selbst: MIT

**Keine Rechtsberatung.** Nicht jeder Broker muss reagieren; Fristen variieren (DSGVO: i. d. R. 30 Tage). Datenbroker re-scrapen – regelmäßig erneut prüfen. Die Engine meldet „Broker sagt: gelöscht“, nie „ist gelöscht“ — die Wiedervorlage kontrolliert es.
