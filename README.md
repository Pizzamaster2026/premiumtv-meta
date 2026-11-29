# PremiumTV Metadaten-Cache

Öffentlicher Zwischenspeicher für Filminfos (Genres, Bewertung, Beschreibung, Laufzeit, Schauspieler) der Titel, die es bei **PremiumTV** und **One** gibt. Die Player-App kann die Dateien ohne Schlüssel lesen. Es stehen nur öffentlich verfügbare TMDB-Daten darin, keine Zugangsdaten und keine Streams.

This product uses the TMDB API but is not endorsed or certified by TMDB.

## Was der Job macht

Jede Nacht holt ein GitHub-Action-Job die **Listen** der Filme (`get_vod_streams`) und Serien (`get_series`) von den Anbietern und fragt bei TMDB nur **neue** oder **ältere als 30 Tage** Einträge ab. Es werden keine Streams und keine Einzel-Infos (`get_vod_info` / `get_series_info`) angefordert. Der Zugang wird also nur kurz für die Listen benutzt.

Die Ergebnisse liegen unter:

- `https://raw.githubusercontent.com/Pizzamaster2026/premiumtv-meta/main/data/index.json`
- `https://raw.githubusercontent.com/Pizzamaster2026/premiumtv-meta/main/data/meta.json`

(Wird die Datei sehr groß, teilt das Skript sie automatisch in `data/meta-a.json`, `data/meta-b.json`, … auf. Die Index-Datei zeigt dann auf die Teile.)

## Zeitplan

Der Job läuft **jede Nacht** um **02:00 UTC**.

- Im Winter (MEZ, UTC+1) ist das **03:00 Europe/Berlin**.
- Im Sommer (MESZ, UTC+2) ist das **04:00 Europe/Berlin**.

GitHub kann Cron-Jobs nur in UTC planen, daher diese Verschiebung um eine Stunde in der Sommerzeit. Zusätzlich kannst du den Job jederzeit von Hand starten (siehe unten).

## Secrets selbst eintragen

Die Zugänge kommen **nicht** in den Chat und nicht in Dateien im Repository. Du trägst sie selbst in GitHub ein – gerne mit deinem eigenen PremiumTV- bzw. One-Konto.

1. Öffne das Repository [Pizzamaster2026/premiumtv-meta](https://github.com/Pizzamaster2026/premiumtv-meta).
2. Oben **Settings**.
3. Links **Secrets and variables** → **Actions**.
4. **New repository secret** und nacheinander genau diese Namen anlegen:

| Name | Inhalt |
| --- | --- |
| `TMDB_API_KEY` | dein TMDB-API-Schlüssel (v3) |
| `PTV_URL` | Server-Adresse von PremiumTV, z. B. `http://premiumtvline.com:8080` |
| `PTV_USER` | Benutzername (dein Zugang) |
| `PTV_PASS` | Passwort |
| `ONE_URL` | Server-Adresse von One, z. B. `http://line.premiumtvline.de` |
| `ONE_USER` | Benutzername (dein Zugang) |
| `ONE_PASS` | Passwort |

Wenn du vorerst nur einen Anbieter nutzt, reicht der jeweilige Block (`PTV_*` **oder** `ONE_*`) plus `TMDB_API_KEY`. Fehlt ein Secret, beendet der Job sich ohne Fehler mit einer klaren Meldung und ändert nichts.

## Job manuell starten

1. Im Repository auf den Reiter **Actions**.
2. Links den Workflow **Sync TMDB-Metadaten** wählen.
3. Rechts **Run workflow**. Beim Feld **mode**:
   - **full** (Standard): kompletter TMDB-Abgleich und danach die Erwachsenen-Cover. Der nächtliche Plan und der Button „Jetzt abgleichen“ im Manager starten immer diesen Modus, auch wenn keine Eingabe mitgeschickt wird (`{"ref":"main"}`).
   - **adult**: nur die Erwachsenen-Cover (ThePornDB, danach StashDB), ohne den rund zweistündigen TMDB-Lauf (etwa 30–35 Minuten). Neue Erwachsenen-Titel aus dem Katalog kommen erst nach einem vollständigen Abgleich in die Liste.
4. **Run workflow** klicken.

Beim ersten vollen Lauf kann es länger dauern (viele neue Titel). Danach bleiben bekannte Einträge liegen, und es werden nur noch neue oder veraltete Titel bei TMDB abgefragt.

Der Job hat bei GitHub ein Zeitlimit von 120 Minuten. Das Skript holt die großen Listen mit bis zu 300 Sekunden Wartezeit und nur zwei Versuchen (pro Anbieter über `SYNC_LIST_TIMEOUT_PREMIUMTV_SEC` / `SYNC_LIST_TIMEOUT_ONE_SEC` änderbar). Anschließend bleiben für neue TMDB-Abfragen höchstens 100 Minuten, abzüglich der bereits verbrauchten Listenzeit und einer Reserve zum Speichern. Der Zwischenstand wird geschrieben, der Job endet ohne Fehler, und alle 500 neuen Einträge wird zusätzlich gespeichert. Der nächste Lauf macht bei den restlichen Titeln weiter. Filme und Serien werden dabei abwechselnd abgeglichen, damit ein Zeitlimit nicht nur eine Sorte übrig lässt.

Titel, die bei keinem der Anbieter mehr in den Listen stehen, werden aus dem Cache entfernt.

## PremiumTV-Titel aus der Manager-App

Der PremiumTV-Server blockiert die Rechner von GitHub (Verbindung läuft in einen Timeout). Deshalb lädt die **PremiumTV Manager**-App (ab 1.5.45) die Titellisten über das Handy und legt nur eine verkleinerte Liste hier ab:

- Datei: `data/titles_premiumtv.json.gz` (gzip-komprimiertes JSON)
- Inhalt pro Titel nur: `id`, `name`, `year`, `tmdb` (falls der Anbieter eine TMDB-ID mitliefert), `cat` (Kategorie-ID). **Keine** Zugangsdaten, **keine** Stream-Links.

```json
{"format":"premiumtv-titles","version":1,"provider":"premiumtv",
 "generatedAt":"2026-11-15T12:00:00Z","app":"de.premiumtv.manager 1.5.45",
 "counts":{"movie":1,"series":1},
 "movie":[{"id":"1001","name":"DE - Der Pate (1972) 4K","year":"1972","tmdb":238,"cat":"12"}],
 "series":[{"id":"2001","name":"Breaking Bad (2008)","year":"2008","cat":"5"}]}
```

So nutzt der nächtliche Job die Datei:

1. Ist die Datei höchstens **7 Tage** alt (`generatedAt`, änderbar über `SYNC_TITLES_MAX_AGE_DAYS` bzw. `SYNC_TITLES_MAX_AGE_DAYS_PREMIUMTV`), wird der PremiumTV-Server **gar nicht** abgefragt.
2. Ist sie älter, versucht der Job den Server. Klappt das nicht, nimmt er die alte Datei und entfernt diesmal nichts aus dem Cache.
3. Im Protokoll steht pro Anbieter `Quelle Titeldatei … (Alter x Tage …)` oder `Quelle Server …`, in `data/index.json` unter `stats.sources`.

Die PTV-Secrets können bleiben; sie werden nur noch gebraucht, wenn die Datei fehlt oder zu alt ist.

**Token für die App:** Ein Fine-grained Token mit Zugriff nur auf `premiumtv-meta` und den Rechten **Contents: Read and write** (zum Hochladen der Datei) und **Actions: Read and write** (für „Jetzt abgleichen“). Ein klassisches Token braucht `repo` (bzw. `public_repo`) und `workflow`.

## Sportplan (sport.json) für „Sport live“

Der Workflow **„Sportplan aktualisieren“** (`.github/workflows/sync-sport.yml`) läuft alle 6 Stunden und baut `data/sport.json` aus dem EPG von **One** (eine Anfrage an `xmltv.php`, keine Streams, kein TMDB). Er nutzt nur die vorhandenen Secrets `ONE_URL`, `ONE_USER`, `ONE_PASS`.

- Zeitraum: die nächsten 3 Tage (`SYNC_SPORT_DAYS`), Sendungen ab 3 Stunden vor dem Lauf.
- Strenge Erkennung nur über Titel, Untertitel und EPG-Kategorie. Die Beschreibung zählt nie (z. B. „Wer stiehlt mir die Show?“ bleibt draußen, „NFL: …“ auf RTL kommt rein). Teleshopping, Nachrichten, Magazine und Krimis werden aussortiert. Seit 0.2.12 zählt der Sendername nie: „Hausmeister Krause“ oder „Garagengold“ auf Sport1/Magenta bleiben draußen. „Team A – Team B“ zählt nur mit Sport-Kategorie oder erkennbaren Mannschaften (z. B. „FC …“, „Bayern – Dortmund“). Fußball bis runter zur Kreisliga ist drin. Dieselben Regeln nutzt der Player (gemeinsame Testfälle `tests/fixtures/sport_cases.json`).
- Begrenzt auf `SYNC_SPORT_BUDGET_SEC` (Standard 300 s) und `SYNC_SPORT_MAX_MB` (Standard 400 MB). Klappt etwas nicht, bleibt die alte Datei stehen. Der Lauf schlägt deshalb nicht fehl.
- Der Player lädt die Datei höchstens alle 30 Minuten. Er ordnet die Sendungen über `epg` (= `epg_channel_id`) oder den Sendernamen den eigenen Sendern zu. Ist die Datei älter als 36 Stunden, fehlt sie oder passt nichts, nimmt er sein lokales EPG.
- Lokal: `python3 scripts/sync_meta.py --data-dir data --sport-only`. Im TMDB-Abgleich lässt sich der Schritt mit `SYNC_SPORT=1` mitlaufen lassen; im nächtlichen Workflow ist er aus (`SYNC_SPORT: "0"`), damit nicht zwei Jobs dieselbe Datei pushen.

Format (Zeiten in UTC-Sekunden):

```json
{"v": 1, "generatedAt": 1794751200, "source": "one-xmltv", "days": 3,
 "items": [{"epg": "skysportbundesliga1.de", "ch": ["DE: Sky Sport Bundesliga 1 HD"],
            "title": "Bayern München – Borussia Dortmund", "start": 1794749400, "end": 1794759600,
            "kind": "bl", "league": "Bundesliga", "cat": "Sport"}]}
```

`cat` (optional) = EPG-Sportkategorie. `kind`: `bl`, `bl2`, `cl`, `dfb`, `pl`, `fb` (anderer Fußball), `f1`, `moto`, `nfl`, `nba`, `ih` (Eishockey), `tennis`, `box`, `hb`, `darts`, `other`.

## Erwachsenen-Cover (ThePornDB, danach StashDB)

Für Titel, die der Abgleich als Erwachsenenfilm erkennt (gleiche Erkennung wie beim TMDB-Ausschluss: Katalog-Präfix `(XXX-)`, `title.looks_adult` / `sync_meta.is_adult_group`), sucht ein eigener Job **nach** dem TMDB-Abgleich passende Cover zuerst bei [ThePornDB](https://theporndb.net). Titel, die ThePornDB sicher verfehlt hat (`status=miss`, keine Hash-Namen), werden danach bei [StashDB](https://stashdb.org) nachgefragt. Offene ThePornDB-Titel (noch nie gefragt) bleiben zuerst bei ThePornDB.

- Workflow `sync-meta.yml`, Job `adult-covers` (läuft nach dem Job `sync`, auch wenn der fehlschlägt oder im Modus `adult` übersprungen wird; nicht nach Abbruch). Manueller Start: Actions → **Sync TMDB-Metadaten** → **Run workflow** → mode **adult**, oder im Manager der Button „Nur Cover für Erwachsenenfilme“.
- Schlüssel: Repository-Secrets `TPDB_API_KEY` (Bearer) und `STASHDB_API_KEY` (Header `ApiKey`). Beide stehen nie in Dateien oder im Log. Fehlt `STASHDB_API_KEY`, wird nur ThePornDB genutzt und der Job bleibt grün.
- Höchstens ~1 Anfrage pro Sekunde, höchstens 1500 Anfragen und 28 Minuten pro Nacht (`TPDB_MIN_INTERVAL_SEC`, `TPDB_MAX_REQUESTS`, `TPDB_BUDGET_MIN`), gemeinsam: zuerst offene ThePornDB-Titel, das Restbudget für StashDB. Der Rest kommt in den nächsten Nächten dran.
- Nur sichere Treffer: Titelähnlichkeit ≥ 0,9, bei „Seite - Titel“ muss die Seite (oder die genannten Darsteller) passen, bei „seite.JJ.MM.TT.name“ das genaue Datum; Jahr ±1; zwei gleich gute verschiedene Treffer = kein Treffer. Namen, die nur aus IDs/Hashes bestehen, werden gar nicht gesucht.
- Darstellerbild ohne Bild in der Szene (ThePornDB): `/performers?q=` und nur, wenn genau ein Darsteller exakt so heißt. StashDB liefert Bilder in der Suchantwort mit.
- StashDB hat öffentlich nur eine Szenensuche; Treffer erhalten `source=stashdb-scene` und `stashId`. Die Kunden-Map `src` bleibt `"scene"` oder `"movie"`.
- Nie tödlich: Fehler (auch 401/429/5xx) werden geloggt (nur Zahlen, keine Titel), der Job endet immer erfolgreich, der Kunden-Export läuft weiter. Bricht der Lauf unerwartet ab (z. B. `IncompleteRead`), wird der bisherige Stand im Cache gespeichert; offene Titel kommen im nächsten Lauf dran.
- **Bessere Namensbereinigung (`scripts/adult_names.py`, Version `CLEAN_VERSION`)**: Der Suchschlüssel (`key`, Cache und Kunden-Map) bleibt unverändert. Für Titel ohne Treffer kommen zusätzliche Suchvarianten dazu (höchstens 3): Qualitäts-/Codec-/Sprach-Zusätze (HD, FHD, 4K, x265, XXX am Rand, `_720`), Container und Release-Reste, Szenen- und Teilnummern (`Scene 4. …`, `Part 2`, `Teil 1`), Jahre und Datumsreste, „Darsteller - Titel“ (nur Titel, und „Darsteller Titel“ als Freitext), „Studio - Datum - Namen“, bekannte Studio-Präfixe und CamelCase (`DoubleKrossed` → `Double Krossed`). Die Annahme bleibt streng: Titelähnlichkeit ≥ 0,9, Zahlen müssen übereinstimmen, ein anderes Wort (`November`/`September`) ist ein anderer Titel, Jahr-, Studio- und Darstellerprüfung, keine Gleichstände; Darsteller/Studio werden nur entfernt, wenn sie bei genau diesem Treffer genannt sind.
- **Einmalige Wiederholung**: Fehlversuche ohne Marker `clean` (älter als `CLEAN_VERSION`) werden einmal mit den neuen Varianten wiederholt, aber nur, wenn diese eine Anfrage stellen, die vorher nicht gestellt wurde (`skip_base`). Sie kommen nach den neuen Titeln und vor den 30-Tage-Wiederholungen dran; danach tragen sie `clean=2`. Der StashDB-Vermerk (`fallback.stashdb`) bleibt erhalten und wird mit den neuen Varianten einmal wiederholt.
- **FansDB (optional, dritte Quelle)**: Nur mit Secret `FANSDB_API_KEY` (stash-box, Einladung nötig, `https://fansdb.cc/graphql`). Fehlt das Secret, wird der Schritt übersprungen. Treffer: `source=fansdb-scene`, Vermerk `fallback.fansdb`. Restbudget nach ThePornDB und StashDB.
- Treffer werden nach 180 Tagen, ThePornDB-Fehlversuche nach 30 Tagen, Darsteller-Abfragen nach 60 Tagen neu gefragt. Ein StashDB-Fehlversuch (`fallback.stashdb.checkedAt`) wird nach 30 Tagen wiederholt. Netzwerkfehler werden nicht gespeichert (nächste Nacht erneut).

### Dateien

| Datei | Wer schreibt | Inhalt |
| --- | --- | --- |
| `data/adult-titles.json` | `sync_meta.py` (Job `sync`) | `{"version":1,"generatedAt":ISO,"items":{"<provider>:<type>:<id>":"<Originalname>"}}` – nur Erwachsenen-Einträge |
| `data/adult-tpdb.json` | `adult_tpdb.py` (Job `adult-covers`) | interner Cache, siehe unten |
| `data/client-v1/adult-<bucket>-<sha16>.json` | `export_client.py` | Kundendaten für die App (Map `adult`) |
| `data/status.json` (Feld `adult`) | `sync_meta.py` und `adult_tpdb.py` | nur Zahlen für die Manager-Leiste: `titles`, `withCover`, `noMatch`, `pending`, `coveragePct`, `items` – keine Titel, keine Cover-URLs |

Die PremiumTV Manager-App liest die Abdeckung aus `data/status.json` (wie beim TMDB-Abgleich). Das Feld `adult` zählt eindeutige Suchbegriffe (nicht jede Stream-ID einzeln). Bis der erste nächtliche Lauf `adult-titles.json` geschrieben hat, stehen die Zahlen auf 0.

Interner Cache `data/adult-tpdb.json` (die App liest ihn **nicht**):

```json
{"version":1,"updatedAt":"2026-11-22T02:40:00Z",
 "titles":{"<suchschluessel>":{"status":"match","checkedAt":"…","source":"scene|movie|stashdb-scene","tpdbId":"…","stashId":"…|''",
                               "title":"…","site":"…","year":"2024","poster":"https://…","background":"https://…|''","overview":"…",
                               "performers":[{"name":"…","image":"https://…|''"}],"score":0.97},
           "<suchschluessel>":{"status":"miss","checkedAt":"…",
                               "fallback":{"stashdb":{"status":"miss","checkedAt":"…"}}}},
 "performers":{"<name normalisiert>":{"image":"https://…|''","checkedAt":"…"}}}
```

### Schema für die Player-App (ab 0.2.18)

`data/client-v1/manifest.json` bekommt (nur wenn es mindestens einen Treffer gibt) die Map `maps.adult` und immer `counts.adult`:

```json
"maps":{"adult":{"count":64,"chunks":{"<bucket>":{"file":"adult-<bucket>-<sha16>.json","bytes":123,"sha256":"…"}}}},
"counts":{"adult":1234}
```

- Bucket = `bucket(key, 64)` – derselbe Hash wie bei `id`/`title`/`meta` (djb2-XOR: `h=5381; h=((h*33)^charCode) & 0xffffffff`, dann `h % 64`).
- `key` = `<provider>:<type>:<streamId>`, z. B. `premiumtv:movie:613276` (wie die Map `id`).
- Chunk-Datei: `{"version":1,"items":{"<key>":ENTRY}}`

ENTRY (alle Felder immer vorhanden):

| Feld | Typ | Bedeutung |
| --- | --- | --- |
| `adult` | `true` | immer `true`: nur hinter der PIN zeigen |
| `q` | string | normalisierter Suchbegriff (Name ohne `(XXX-)`, bereinigt wie `title.clean`, dann klein, ß→ss, ohne Akzente, Nicht-Alphanumerisch→Leerzeichen). Die App vergleicht ihn mit dem aktuellen Namen der Zeile, bevor sie den Eintrag nutzt (Stream-IDs können neu vergeben werden). |
| `src` | `"scene"` \| `"movie"` | Szene oder Film (ThePornDB `/scenes` bzw. `/movies`, oder StashDB-Szene als `"scene"`) |
| `title` | string | Titel bei der Quelle (≤ 200) |
| `site` | string | Studio/Seite (≤ 80, kann leer sein) |
| `year` | string | `JJJJ` oder `""` |
| `poster` | string | https-URL des Covers (immer gesetzt) |
| `backdrop` | string | https-URL Hintergrundbild oder `""` |
| `overview` | string | Kurzbeschreibung (≤ 600, englisch, kann leer sein) |
| `performers` | array | bis 6 × `{"name": string, "photo": https-URL oder ""}` |

Regeln für die App: Die Map `adult` nur lesen, wenn Erwachsenen-Inhalte per PIN freigeschaltet sind; nie für Bildschirmschoner, Empfehlungen, Startseite, Suche ohne PIN oder Vorschauen verwenden. Fehlt `maps.adult`, gibt es (noch) keine Cover – normal weiterarbeiten.

### Schauspieler-Index (Map `people`)

Die nächtliche Sync holt bei Filmen die Credits, bei Serien `credits,aggregate_credits` (Gastrollen aller Staffeln, eine Anfrage). In den Meta-Shards bleibt nur die **Top-12-Besetzung** der Detailseite. Für den Suchindex gelten sinnvolle Grenzen, damit das öffentliche Repo und die TV-Downloads klein bleiben: Filme die ersten 50 nach Billing, Serien die Top 20 plus wiederkehrende Gäste (`total_episode_count` ≥ 2), höchstens 100. Die weiteren Namen liegen schlank in `castExtra` (nur id+name) und werden nur in die Map `people` invertiert, nicht in die Kunden-Meta-Map. Einträge ohne `creditsRev` 2 werden nachgeladen, budgetiert über mehrere Nächte. Alte `people`-Chunks werden nach 7 Tagen gelöscht (übrige Maps nach 35).

`export_client.py` baut aus den **Roh-Einträgen** (nicht aus der auf 8 Namen gekürzten Meta-Map) die Map `people`:

```json
"maps":{"people":{"count":577,"scheme":"prefix3","index":"people-index.json","chunks":{"ada":{"file":"people-ada-<sha16>.json"}}}},
"counts":{"people":123456}
```

Die App 0.2.20 liest nur `chunks.<prefix>.file` aus `manifest.json`. Deshalb stehen im Manifest selbst keine `bytes`/`sha256` der People-Dateien (sonst wird es größer als 512 KB). Die vollständigen Hashes liegen in `people-index.json`.

- Bucket = die ersten drei Buchstaben des normalisierten Namens (`adam sandler` → `ada`). Ein 2-Buchstaben-Suchbegriff lädt alle Buckets, deren Schlüssel so beginnt. Wird ein Bucket größer als 2 MiB, wird er auf 4 Buchstaben gesplittet.
- Volle Einträge liegen im Bucket des ganzen Namens: `{"n":"Adam Sandler","i":66580,"p":"/….jpg","m":[123,456],"s":[789],"d":[],"ds":[]}`. `m`/`s` sind TMDB-IDs (Filme / Serien), `d`/`ds` Regie.
- Im Bucket des Nachnamens liegt ein Stub `{"r":"adam sandler","n":"Adam Sandler","i":…,"p":…}`, damit die Suche nach „Sandler“ denselben Eintrag findet.
- Die App löst die TMDB-IDs über die Map `meta` und den lokalen Katalog (Titel+Jahr) auf und zeigt alle Treffer der Bibliothek ohne nach und nach `get_vod_info` abzufragen.

Bis der nächste Sync die alten, auf 12 Namen gekürzten Einträge nachzieht, enthält der veröffentlichte Index nur die bisher gespeicherte Besetzung. Jede Nacht kommt ein weiteres Stück der vollen Credits dazu.

## Hinweise

- Das Repository ist öffentlich, damit die App die Dateien ohne Token lesen kann. Lege hier **keine** Passwörter oder API-Schlüssel in Dateien ab.
- Das Skript schreibt Zugangsdaten niemals in die Protokolle.
- `premiumtv-news` bleibt unberührt.
