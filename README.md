# Zählerfoto

Lokale FastAPI-Anwendung zur nächtlichen Erfassung von Zählerständen aus Fotos. Die Anwendung ist für bis zu 100 Fotos pro Nacht ausgelegt. Architektur: einfache FastAPI-API, SQLite-Datenbank, Worker und Vanilla-JavaScript-Frontend.

## Docker / Portainer

In Docker Standalone (auch Portainer Git Repository) verwenden:

- Repository: `https://github.com/sandavdesigns/zaehlerfoto`
- Reference: `refs/heads/main`
- Compose-Datei: `compose.yaml`

Das normale `compose.yaml` verwendet das öffentliche, von CI gebaute Image `ghcr.io/sandavdesigns/zaehlerfoto:latest`; ein optionaler `APP_IMAGE`-Wert kann das Image überschreiben. Ein Registry-Login ist nicht erforderlich, sobald das Paket öffentlich ist. Danach im Browser `http://SERVER-IP:8080` öffnen; `APP_PORT` ändert den Port. In Portainer: **Stacks → Add stack → Repository**, obige Werte eintragen, ausdrücklich `compose.yaml` auswählen und **Deploy the stack** wählen. Die Daten liegen dauerhaft im benannten Volume `meter_data` unter `/data` (SQLite und Fotos). Beim Update das neueste Image laden und den Stack neu deployen; das Volume beibehalten.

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

Standardwerte sind `OLLAMA_URL=http://host.docker.internal:11434` und `OLLAMA_MODEL=qwen3-vl:8b`. Ollama muss auf einer vom Container erreichbaren Schnittstelle lauschen; `localhost` im Container ist nicht der Host. Das Vision-Modell auf dem Ollama-Server laden:

```bash
ollama pull qwen3-vl:8b
```

Der Web-Container benötigt keine GPU; die Bilderkennung läuft auf eurem vorhandenen Ollama-Server und dessen GPU. Das Modell und die Ollama-Basisadresse können in den Einstellungen getestet werden. Einstellungen werden in SQLite gespeichert; Umgebungsvariablen greifen nur bei der ersten Initialisierung.

## Bedienung und fachliche Grenzen

Der Nachtlauf ist standardmäßig 22:00–06:00 Uhr (Zeitzone Europe/Berlin), editierbar in den Einstellungen. Es gibt eine einzelne Warteschlange: Beim Pausieren beendet das aktuelle Foto seine Verarbeitung, danach pausiert die Queue. Nach einem Neustart werden laufende Verarbeitungseinträge wieder eingereiht. Ergebnisse können geprüft, bestätigt oder bearbeitet werden.

Fotos werden einzeln oder per Mehrfachauswahl hochgeladen, nicht als ZIP. Das Original bleibt erhalten; zusätzlich wird ein orientiertes, auf maximal 2400 px verkleinertes JPEG gespeichert. Je Datei gelten 25 MB und 40 MP. HEIC wird unterstützt. Doppelte Uploads werden nur bei identischen Bytes per SHA-256 erkannt. Für den Messzeitpunkt wird EXIF `DateTimeOriginal` verwendet, nicht Datei- oder Upload-Zeit. Fehlt die Zeitzone, bleibt sie unbekannt; daraus folgt kein Beweis für eine bestimmte lokale Zeit.

Der CSV-Export ist semikolongetrennt, UTF-8 mit BOM, mit deutschem Dezimalformat und einer Zeile pro angezeigtem Register und Foto. Beim Import in Excel die Spalte „Zählernummer“ ausdrücklich als Text importieren, damit führende Nullen erhalten bleiben. CSV selbst speichert keinen Spaltentyp.

Die App hat keine Authentifizierung und ist nur für ein vertrauenswürdiges LAN gedacht. Nicht direkt ins Internet exponieren; falls erforderlich, einen abgesicherten Reverse Proxy davor setzen. Die tatsächliche Zählergenauigkeit wurde nicht getestet: Vor produktiver Nutzung sind reale Testdaten und ein fachlicher Abgleich erforderlich.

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
- Jeder erkannte Datensatz benötigt manuelle Bestätigung. Modellfehler führen zu „Fehlgeschlagen“, nicht zu erfundenen Werten; Wiederholen erfolgt bewusst per Schaltfläche.
- Keine automatische Verbrauchsberechnung, Stammdatenprüfung, Rollenverwaltung oder Cloudanbindung in dieser ersten Version.
- Die Vorschau enthält keine EXIF-Metadaten; das unveränderte Original kann im Detaildialog heruntergeladen werden. Fotos mit mehreren Zählern sollten vor dem Upload getrennt werden: ein Zähler pro Foto.

## Quellen

- [Ollama Chat-API](https://docs.ollama.com/api/chat)
- [Ollama Vision](https://docs.ollama.com/capabilities/vision)
- [Portainer: Stack aus Git anlegen](https://docs.portainer.io/user/docker/stacks/add)
