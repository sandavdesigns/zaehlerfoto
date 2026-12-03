# Zählerfoto

Lokale FastAPI-Anwendung zur nächtlichen Erfassung von Zählerständen aus Fotos. Die Anwendung ist für bis zu 100 Fotos pro Nacht ausgelegt. Architektur: einfache FastAPI-API, SQLite-Datenbank, Worker und Vanilla-JavaScript-Frontend.

## Docker / Portainer

In Docker Standalone (auch Portainer Git Repository) verwenden:

- Repository: `https://github.com/sandavdesigns/zaehlerfoto`
- Reference: `refs/heads/main`
- Compose-Datei: `compose.yaml`

Das normale `compose.yaml` verwendet das öffentliche, von CI gebaute Image `ghcr.io/sandavdesigns/zaehlerfoto:latest`; ein optionaler `APP_IMAGE`-Wert kann das Image überschreiben. Das Paket ist öffentlich; ein Registry-Login ist nicht erforderlich. Danach im Browser `http://SERVER-IP:8080` öffnen; `APP_PORT` ändert den Port. In Portainer: **Stacks → Add stack → Repository**, obige Werte eintragen, ausdrücklich `compose.yaml` auswählen und **Deploy the stack** wählen. Die Daten liegen dauerhaft im benannten Volume `meter_data` unter `/data` (SQLite und Fotos). Beim Update das neueste Image laden und den Stack neu deployen; das Volume beibehalten.

### Port beim Erstellen einstellen

Vor **Deploy the stack** im Bereich **Environment variables** eine Variable hinzufügen:

| Name | Beispielwert | Bedeutung |
| --- | --- | --- |
| `APP_PORT` | `8095` | Freier Port auf eurem Docker-Server |

Mit diesem Beispiel ist die App unter `http://SERVER-IP:8095` erreichbar. Ohne Angabe verwendet sie Port `8080`. Wählt einen freien Port zwischen `1` und `65535`. Die Compose-Datei muss dafür nicht geändert werden; sie verwendet `${APP_PORT:-8080}:8000`. Der interne Container-Port bleibt `8000`.

Bei einem bestehenden Stack `APP_PORT` ändern und den Stack neu deployen. Das Datenvolume beibehalten. Diese Einstellung gehört zum Portainer-Stack, nicht zu den Ollama-Einstellungen in der App.

Alternativ beim Start über die Kommandozeile:

```bash
docker compose pull
APP_PORT=8095 docker compose up -d
```

In Portainer beim Aktualisieren – sofern die Option vorhanden ist – **Re-pull image and redeploy** bzw. **Always pull the image** aktivieren. `APP_PORT` bleibt konfigurierbar; der interne Container-Port bleibt `8000`.

### Lokaler Entwickler-Build

`compose.build.yaml` ist nur ein Entwickler-Override und ergänzt den Build-Kontext `.` sowie `Dockerfile`. Für einen lokalen Build:

```bash
docker compose -f compose.yaml -f compose.build.yaml up -d --build
```

Der normale Stack aus `compose.yaml` baut nicht lokal. Portainer sollte daher nicht mit dem Build-Override betrieben werden. Ein Fehler wie `http2: frame too large` tritt im Remote-Agent-Buildpfad auf; in diesem Fall `compose.yaml` ohne `compose.build.yaml` verwenden und das vorgefertigte Image per Pull beziehen.

Der Container läuft als Nicht-root-Benutzer UID 10001, hört intern auf Port 8000 und hat genau einen Uvicorn-Worker. `/healthz` prüft die SQLite-Verbindung. Vor einem Backup Container stoppen und das Volume bzw. dessen Snapshot sichern; dadurch werden Datenbank und Fotos gemeinsam gesichert.

### Image- und Update-Workflow

Bei einem Push auf `main` baut und testet CI die Anwendung und veröffentlicht anschließend das Image unter `ghcr.io/sandavdesigns/zaehlerfoto:latest`. Auf dem Zielsystem genügt danach `docker compose pull` und ein Redeploy. Das Image wird nicht in Portainer gebaut; dadurch bleiben Daten im Volume erhalten und Updates ändern nur den Container.

## Ollama

Standardwerte sind `OLLAMA_URL=http://host.docker.internal:11434` und `OLLAMA_MODEL=qwen3-vl:8b-instruct`. Ollama muss auf einer vom Container erreichbaren Schnittstelle lauschen; `localhost` im Container ist nicht der Host. Das Vision-Modell auf dem Ollama-Server laden:

```bash
ollama pull qwen3-vl:8b-instruct
```

Für diese Extraktion die **Instruct-Variante** verwenden. Der kurze Tag `qwen3-vl:8b` kann auf die Thinking-Variante zeigen, die das Ausgabelimit schon vor dem fertigen JSON erreicht. Bestehende Installationen behalten ihr gespeichertes Modell: nach dem Pull in den App-Einstellungen ausdrücklich `qwen3-vl:8b-instruct` auswählen und speichern.

Der Web-Container benötigt keine GPU; die Bilderkennung läuft auf eurem vorhandenen Ollama-Server und dessen GPU. Das Modell und die Ollama-Basisadresse können in den Einstellungen getestet werden. Einstellungen werden in SQLite gespeichert; Umgebungsvariablen greifen nur bei der ersten Initialisierung.

## Bedienung und fachliche Grenzen

Der Nachtlauf ist standardmäßig 22:00–06:00 Uhr (Zeitzone Europe/Berlin), editierbar in den Einstellungen. Es gibt eine einzelne Warteschlange: Beim Pausieren beendet das aktuelle Foto seine Verarbeitung, danach pausiert die Queue. Nach einem Neustart werden laufende Verarbeitungseinträge wieder eingereiht. Ergebnisse können geprüft, bestätigt oder bearbeitet werden.

Fotos werden einzeln oder per Mehrfachauswahl hochgeladen, nicht als ZIP. Das Original bleibt erhalten; zusätzlich wird ein orientiertes, auf maximal 2400 px verkleinertes JPEG gespeichert. Je Datei gelten 25 MB und 40 MP. HEIC wird unterstützt. Doppelte Uploads werden nur bei identischen Bytes per SHA-256 erkannt. Für die Aufnahmezeit gilt: EXIF `DateTimeOriginal` hat Vorrang. Fehlt es, wird ein gültiger Zeitblock `_YYYYMMDD_HHMMSS` am Ende des Dateinamens übernommen und als **Dateiname** gekennzeichnet. Die Uploadzeit ist ein separates Feld. Fehlt die Zeitzone, bleibt sie unbekannt; die Einstellung Europe/Berlin für das Nachtfenster wird nicht auf diese Zeit übertragen. Ein manuell geänderter Zeitpunkt bekommt die Quelle **Manuell**.

Der CSV-Export ist semikolongetrennt, UTF-8 mit BOM, mit deutschem Dezimalformat und einer Zeile pro Zähler, angezeigtem Register und Foto. Beim Import in Excel die Spalte „Zählernummer“ ausdrücklich als Text importieren, damit führende Nullen erhalten bleiben. CSV selbst speichert keinen Spaltentyp.

Die App hat keine Authentifizierung und ist nur für ein vertrauenswürdiges LAN gedacht. Nicht direkt ins Internet exponieren; falls erforderlich, einen abgesicherten Reverse Proxy davor setzen. Die tatsächliche Zählergenauigkeit wurde nicht getestet: Vor produktiver Nutzung sind reale Testdaten und ein fachlicher Abgleich erforderlich.

## Viele Fotos bearbeiten

Die Übersicht zeigt Fotos als kompakte Tabelle mit Suche, Statusfilter, Sortierung und Seiten zu 25, 50 oder 100 Einträgen. Ein Foto mit mehreren Zählern bleibt eine Tabellenzeile; beim CSV-Export entsteht weiterhin eine Zeile pro Zähler und Register.

Die Auswahl bleibt beim Seitenwechsel erhalten. „Diese Seite auswählen“ betrifft nur die sichtbare Seite; „Alle gefilterten auswählen“ bezieht auch weitere Seiten des aktuellen Filters ein. Vor Sammelaktionen die Anzahl der ausgewählten Fotos prüfen. Pro Aktion sind höchstens 1000 Fotos möglich.

- **Erneut auslesen:** nur fehlgeschlagene oder noch zu prüfende Fotos; ihre vorhandene Zeitplanung bleibt erhalten.
- **Jetzt / Nachts:** ändert nur die Zeitplanung wartender Fotos. Eine pausierte Warteschlange bleibt pausiert.
- **Bestätigung zurücknehmen:** bestätigte Fotos werden wieder zur Prüfung gestellt.
- **Löschen:** entfernt die ausgewählten Fotos samt Originalen und Ergebnissen nach Bestätigung im Browser. Laufende Fotos bleiben erhalten.
- **Auswahl exportieren:** enthält ausschließlich ausgewählte Fotos, einschließlich unbestätigter Ergebnisse nach Rückfrage. Die bestehenden Exporte für alle bestätigten Fotos bzw. den gesamten Bestand bleiben separat verfügbar.

Nicht passende oder inzwischen gelöschte Fotos werden bei Sammelaktionen einzeln als übersprungen gemeldet. Eine Sammelbestätigung ist nicht vorgesehen; Werte werden weiterhin am einzelnen Foto geprüft. Suche und Seitenaufteilung erfolgen derzeit im Browser; die API lädt noch den gesamten Bestand. Das ist für die geplanten Stapel um 100 Fotos gedacht, nicht als unbegrenzt skalierendes Archiv.

## Zählerfotos und handschriftliche Belege

- **Mehrere Zähler:** Das Modell unterscheidet Zählerfoto, Ableseformular und sonstiges Dokument. Jeder Zähler erhält eigene Nummer, Art, Ablesewerte und Hinweise. Im Prüfdialog lassen sich Zähler und Werte hinzufügen oder entfernen.
- **HT/NT und OBIS:** Sichtbare Bezeichnungen bleiben erhalten. HT/NT werden nicht automatisch in 1.8.1/1.8.2 umgeschrieben. Fehlt ein Register bei Strom, erscheint ein Prüfhinweis. Gas benötigt kein Stromregister.
- **Dateiname als Hinweis:** Eine Kennung im Muster `_S<Nummer>_S2...` wird separat angezeigt und mit den Bilddaten verglichen. Sie ersetzt niemals automatisch eine abgeschnittene Zählernummer. Ein Nummernkonflikt muss vor der Bestätigung ausdrücklich geprüft werden. Leerzeichen und Trennzeichen werden beim Vergleich ignoriert.
- **Drehung:** Die normale EXIF-Ausrichtung wird beim Upload berücksichtigt. Meldet das Modell eine andere Orientierung, erfolgt standardmäßig eine zweite Erkennung auf dem gedrehten Bild (maximal ein zusätzlicher Durchlauf pro Auftrag). Das benötigt zusätzliche GPU-Zeit und ist in den Einstellungen abschaltbar. Bei Fehlschlag bleibt die erste Erkennung erhalten und wird mit einem Hinweis versehen. Im Prüfdialog kann die Vorschau zusätzlich manuell um 90° gedreht werden. Danach kann erneut ausgelesen werden. Das Original bleibt unverändert. Eine manuelle Drehung nimmt eine bestehende Bestätigung zurück.
- **Zwei unterschiedliche Zeitangaben:** Aufnahmezeit samt Quelle gehört zum Foto. Ein ausdrücklich beim Zählerstand notiertes Ablesedatum gehört zum jeweiligen Zähler. Ein Termin auf einem Anschreiben gilt nicht automatisch als Ablesedatum.
- **Unvollständige Angaben:** Abgeschnittene oder unleserliche Werte bleiben leer. Entwürfe dürfen unvollständig sein; zum Bestätigen braucht jeder enthaltene Zähler eine Nummer, Art und gültige Werte mit passenden Einheiten. Prüfhinweise müssen zusätzlich quittiert werden. Bestätigt wird jeweils das gesamte Foto mit allen enthaltenen Zählern.

Leere oder unbrauchbare Modellantworten werden einmal mit einem alternativen JSON-Ausgabeformat erneut angefragt. Bleibt die Erkennung leer, bekommt der Auftrag einen Fehlerstatus. Unter Details kann die letzte Modellantwort als Textdatei heruntergeladen werden; sie kann vertrauliche Bildinhalte enthalten und bleibt lokal. Jede Bildausrichtung benötigt damit höchstens zwei Anfragen. Modellnotizen sind auf kurze Hinweise begrenzt. Bei abgeschnittenem Antworttext folgt einmal eine Kurzantwort ohne Modellnotizen; deren Daten werden ausdrücklich zur Sichtprüfung markiert. Unvollständiges JSON wird nicht als Messwert gerettet. Phasenanzeigen L1/L2/L3 als Register erzeugen einen Prüfhinweis.

Die Erkennung bleibt modellabhängig: insbesondere Handschrift, Reflexionen und fehlende Bildteile erfordern Sichtprüfung. Ein erfolgreicher technischer Test ist kein Nachweis einer bestimmten OCR-Trefferrate. Vertrauliche Beispielfotos werden nicht mit dem Quellcode veröffentlicht.

### Update vorhandener Installationen

Das neue Image mit **Re-pull image and redeploy** laden und das vorhandene Datenvolume beibehalten. Die Datenbank wird beim Start additiv erweitert: vorhandene Einzelzähler und Bestätigungszustände bleiben erhalten. Bei bereits hochgeladenen Bildern ohne Aufnahmezeit werden Dateiname-Hinweise einmalig ergänzt; später manuell entfernte Zeitangaben bleiben entfernt. Vor dem Update ein Backup des gestoppten Datenvolumes anlegen. Ein Downgrade auf die alte Einzelzähler-Version ist für neue Mehrzähler-Datensätze nicht geeignet.

Bereits ausgelesene Fotos werden nicht automatisch neu an Ollama gesendet. Für eine neue Erkennung im Detaildialog **Erneut auslesen** wählen; bei bestätigten Fotos zunächst **Entwurf speichern**.

## Entwicklung lokal

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt pytest
DATA_DIR=./work/data uvicorn app.main:app --reload
python -m pytest -q
```

Das maschinenlesbare API-Schema ist unter `/openapi.json` erreichbar. Keine Zugangsdaten oder Bilder in Git einchecken.

## Technische Entscheidungen

- Eine Instanz mit genau einem Worker; nicht horizontal skalieren. SQLite-WAL und eine atomare Queue-Übernahme verhindern doppelte Verarbeitung innerhalb dieser Instanz.
- Nachtfenster bestimmt, wann neue Nachtaufträge beginnen dürfen; ein bereits laufendes Foto wird zu Ende verarbeitet. Sofortaufträge dürfen auch tagsüber starten, eine globale Pause gilt für beide.
- Ollama bekommt ein JSON-Schema, Temperatur 0 und die Bildvorschau. Das Modell wird nach jeder Anfrage freigegeben (`keep_alive=0s`), damit Hermes den Grafikspeicher wieder nutzen kann. Dies kann zusätzliche Ladezeit verursachen.
- Jeder erkannte Datensatz benötigt manuelle Bestätigung. Technisch ungültige Modellantworten führen zu „Fehlgeschlagen“. Inhaltliche Erkennungsfehler bleiben trotz Schema möglich; Wiederholen erfolgt bewusst per Schaltfläche.
- Keine automatische Verbrauchsberechnung, Stammdatenprüfung, Rollenverwaltung oder Cloudanbindung in dieser ersten Version.
- Die Vorschau enthält keine EXIF-Metadaten; das unveränderte Original kann im Detaildialog heruntergeladen werden. Mehrere Zähler pro Foto oder Formular bleiben innerhalb eines Dokuments getrennte Datensätze.

## Quellen

- [Ollama Chat-API](https://docs.ollama.com/api/chat)
- [Ollama Vision](https://docs.ollama.com/capabilities/vision)
- [Portainer: Stack aus Git anlegen](https://docs.portainer.io/user/docker/stacks/add)
