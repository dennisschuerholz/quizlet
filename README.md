# Quizlet – Jeopardy-Quiz & Live-Buzzer-System

Eine leichtgewichtige, selbstgehostete Web-Anwendung für Jeopardy-ähnliche Quizrunden mit **Beamer-/Board-Ansicht**, **Spielleiter-Steuerung** und **Smartphone-Buzzern** in Echtzeit (FastAPI + WebSockets + Tailwind CSS).

---

## Inhaltsverzeichnis
1. [Funktionen](#funktionen)
2. [Projektstruktur](#projektstruktur)
3. [Schnellstart mit Docker (Empfohlen)](#schnellstart-mit-docker-empfohlen)
4. [Lokale Installation ohne Docker](#lokale-installation-ohne-docker)
5. [Quiz-Boards konfigurieren (`boards/`)](#quiz-boards-konfigurieren-boards)
6. [Spielablauf & Ansichten](#spielablauf--ansichten)
7. [Sicherheit & Netzwerk-Hinweise](#sicherheit--netzwerk-hinweise)
8. [Lizenz, Autor & Careware](#lizenz-autor--careware)

---

## Funktionen

* **Drei synchronisierte Ansichten über WebSockets:**
  * **Board (`/board`):** Kategorien-Raster, Live-Rangliste (nach Punkten sortiert), QR-Code zum schnellen Beitreten, Buzzer-Signalton und manueller Antwort-Timer-Balken.
  * **Spielleiter (`/host`):** Smartphone-optimierte Steuerung mit geheimer Lösungsansicht, Richtig/Falsch-Wertung, Timer-Start, manueller Punktekorrektur, Team-Verwaltung (Umbenennen, Namens-Sperre lösen, Kicken) sowie vollständigem Board-Reset.
  * **Spieler-Buzzer (`/`):** Vollflächiger Smartphone-Buzzer mit Vibration, Sperr-Status bei falscher Antwort und Eingabemaske für die Masterfrage.
* **Masterfrage (Final Jeopardy):**
  * Dreistufiger Ablauf: (1) Geheimer Einsatz (`0` bis aktueller Punktestand), (2) Freischaltung der Frage und geheime Antwortabgabe, (3) Einzelnes Aufdecken und Bewerten pro Team (`+Einsatz` / `-Einsatz`).
* **Dateibasierte Konfiguration & Persistenz:**
  * Quiz-Boards als `.json`, `.yml` oder `.yaml` im Ordner `boards/`.
  * Automatische Speicherung der Spielstände in `state/<board-code>_state.json`.
  * Unterstützung für Fragen- und Lösungsbilder (`static/images/`).

---

## Projektstruktur

```text
quizlet/
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── main.py                 # FastAPI-Backend & WebSocket-Logik
├── boards/                 # Quiz-Konfigurationen (z. B. demo.json, informatik.yml)
│   └── demo.json
├── state/                  # Automatisch gespeicherte Spielstände (JSON)
└── static/
    ├── index.html          # Spieler-Buzzer (Smartphone)
    ├── board.html          # Beamer- / Zuschauer-Board
    ├── host.html           # Spielleiter-Ansicht
    └── images/             # Bilder für Fragen und Lösungen
```

## Schnellstart mit Docker (Empfohlen)

Über Docker lassen sich `boards/`, `state/` und `static/images/` direkt aus dem Host-Dateisystem einbinden. Änderungen an Fragen oder Bildern werden nach einem einfachen Neustart des Containers übernommen.

### 1. Verzeichnisse vorbereiten

Lege im Projektverzeichnis die Unterordner `boards/`, `state/` und `static/images/` an und platziere mindestens eine Board-Datei (z. B. `boards/demo.json`).

### 2. Container bauen und starten

```bash
docker compose up -d --build
```

Die Anwendung ist anschließend erreichbar unter:

* Spieler-Buzzer: `http://<server-ip>:8000/`
* Beamer-Board: `http://<server-ip>:8000/board`
* Spielleiter-Panel: `http://<server-ip>:8000/host`

### 3. Änderungen übernehmen

Neue/geänderte Boards oder Bilder:
```bash
docker compose restart
```

Änderungen an main.py oder HTML-Dateien:
```bash
docker compose up -d --build
```

## Lokale Installation ohne Docker

Voraussetzung: Python 3.11+
```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8000
```

## Quiz-Boards konfigurieren (`boards/`)

Jede Datei im Ordner `boards/` entspricht einem eigenen Raum.
Der Dateiname (ohne Endung, kleingeschrieben) ist gleichzeitig der Board-Code beim Login (z. B. `boards/demo.json` → Code `demo`).

### Unterstützte Optionen (JSON-Beispiel)
```json
{
  "title": "Informatik & Allgemeinwissen",
  "password": "geheim",
  "answer_seconds": 10,
  "wrong_penalty_factor": 0.5,
  "final": {
    "category": "Masterfrage",
    "question": "Wie viele IPv4-Adressen existieren theoretisch insgesamt (in Milliarden, auf 2 Nachkommastellen)?",
    "question_image": null,
    "answer": "ca. 4,29 Milliarden (2^32 = 4.294.967.296)",
    "answer_image": null
  },
  "categories": [
    {
      "name": "Netzwerke",
      "color": "blue",
      "questions": [
        {
          "points": 100,
          "question": "Welcher Port wird standardmäßig für HTTPS verwendet?",
          "question_image": null,
          "answer": "Port 443",
          "answer_image": null
        },
        {
          "points": 200,
          "question": "Welches Protokoll ordnet IP-Adressen MAC-Adressen im lokalen Netz zu?",
          "question_image": "/static/images/beispiel.png",
          "answer": "ARP (Address Resolution Protocol)"
        }
      ]
    }
  ]
}
```

### Konfigurationsfelder im Überblick

| Feld                          | Ebene         | Beschreibung                                                                         |
|-------------------------------|---------------|--------------------------------------------------------------------------------------|
| title                         | Root          | Angezeigter Titel des Quiz-Boards                                                    |
| password                      | Root          | Passwort für /board und /host (leer lassen = kein Passwort)                          |
| answer_seconds                | Root          | Dauer des manuellen Antwort-Timer-Balkens in Sekunden (Standard: 10)                 |
| wrong_penalty_factor          | Root          | Punktabzug bei falscher Antwort als Faktor der Fragepunkte (Standard: 0.5 = 50 %)    |
| wrong_penalty_fixed           | Root          | Optional: Fester Punktabzug bei falscher Antwort (überschreibt wrong_penalty_factor) |
| color                         | Kategorie     | "Farbschema der Spalte: blue, emerald, purple, rose, cyan, amber, indigo"            |
| question_image / answer_image | Frage / Final | Web-Pfad zum Bild unter /static/images/<dateiname>                                   |
| final                         | Root          | Optionaler Block für die abschließende Masterfrage                                   |

## Spielablauf & Ansichten

1. Board öffnen (`/board`): Board-Code und Passwort eingeben. Unten rechts erscheint ein QR-Code (per Klick vergrößerbar), über den Teams direkt mit vorausgefülltem Code beitreten können. 
2. Spielleiter anmelden (`/host`): Mit demselben Code und Passwort anmelden (funktioniert parallel auf einem eigenen Smartphone/Tablet).
3. Teams beitreten (`/`): Teams geben den Code und ihren Teamnamen ein. Der Name wird per Token im Browser gesichert, sodass versehentliches Neuladen möglich ist, andere Personen den Namen aber nicht übernehmen können. 
4. Fragerunde spielen:
   * Frage auf dem Board oder im Spielleiter-Panel auswählen.
   * Teams buzzern; das schnellste Team wird auf dem Board mit Signalton hervorgehoben.
   * Optional: Spielleiter startet nach Aufruf des Teams den Antwort-Timer.
   * Spielleiter wertet mit Richtig (+Punkte) oder Falsch (-Strafpunkte, Team wird für diese Frage gesperrt).
5. Team-Verwaltung & Reset (`/host`):
   * Über die Team-Buttons im Spielleiter-Panel lassen sich Punkte manuell korrigieren, Teamnamen live umbenennen (✏️), Namens-Sperren für einen Rejoin freigeben (🔓) oder Teams entfernen (✖).
   * Über Reset im Header wird der gesamte Spielstand inklusive aller registrierten Teams, Tokens und Punkte zurückgesetzt.
6. Masterfrage (optional zum Abschluss):
   * Im Spielleiter-Panel „1. Masterfrage starten (Einsatz)“ wählen (Frage bleibt zunächst verborgen).
   * Teams setzen geheim 0 bis max. ihren aktuellen Punktestand.
   * „2. Frage freischalten“ → Teams tippen ihre Antwort ein.
   * „3. Antworten & Lösung aufdecken“ → Spielleiter deckt Team-Antworten einzeln auf dem Board auf und vergibt Richtig (+Einsatz) oder Falsch (-Einsatz).

## Sicherheit & Netzwerk-Hinweise

* Isolierte Gäste-/Schul-WLANs: Wenn im WLAN Client-Isolation aktiv ist, können Smartphones nicht direkt auf eine lokale LAN-IP zugreifen. Betreibe den Container in diesem Fall hinter einem Reverse Proxy (z. B. Nginx / HAProxy) über eine erreichbare Domain mit HTTPS (wss:// für WebSockets).
* Reverse Proxy WebSocket-Timeouts: Stelle am Proxy ggf. ausreichend hohe Read-/Idle-Timeouts (z. B. 300s oder höher) für WebSocket-Verbindungen ein, damit Smartphones während längerer Überlegungsphasen verbunden bleiben.
* Lösungsschutz: Nicht ausgespielte Fragen, unaufgedeckte Antworten und geheime Einsätze werden serverseitig zurückgehalten und erst nach Freigabe durch den Spielleiter an Spieler-Clients gesendet.

## Lizenz, Autor & Careware

Dieses Projekt steht unter der **MIT-Lizenz** (siehe `LICENSE`). Nutzung, Anpassung und Weitergabe sind damit unkompliziert möglich.

Entwickelt und konzipiert von [**Dennis Schürholz**](https://dennisschuerholz.de) aus Bremen für den Einsatz im Unterricht und in Gruppenrunden. Bei Fragen, Ideen oder Verbesserungen darf das Projekt gerne frei genutzt, angepasst und weitergeteilt werden. Die Idee geht auf verbreitete Spielprinzipien zurück, der Code wurde teilweise mit Unterstützung von Gemini entwickelt.

**Careware-Hinweis:** Falls du das Tool in Unterricht, Workshops oder privaten Runden einsetzt oder weiterentwickelst und Freude daran hast, freue ich mich – ganz ohne Verpflichtung oder Erwartung –, wenn du die ehrenamtliche Arbeit der [**DLRG Bremen**](https://bremen.dlrg.de/spenden/spenden/) (Wasserrettung, (Rettungs-)Schwimmausbildung und schulische Kooperationen) mit einer kleinen Spende oder Unterstützung bedenkst.
