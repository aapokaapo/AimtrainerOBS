# AimtrainerOBS

Live-overlay OBS:ään **AapoKaapo Aim Trainer** -custom gamelle (Halo Infinite).

Overlay lukee pelikuvaa ruudulta ja tekee seuraavat asiat:

- **tunnistaa matsin alun**, kun latausruutu (vinkkiteksti vasemmassa alakulmassa) katoaa
- **laskee pelaajan tapot killfeedistä** tekstintunnistuksella (OCR) ja tarkistaa määrän HUDin pistemäärästä
- **tunnistaa matsin lopun** post-game-ruudusta (*OPERATION … / CHALLENGES*). Aika päättyy samaan kohtaan kuin pelin oma matsiaika.
- näyttää kuluneen ajan, tapot, tapot/min ja **ennusteen loppuajasta** nykyisellä tahdilla
- näyttää **yhdessä palkissa** nykyisen runin edistymisen sekä sen, missä **PB** ja **Current #1** olivat samalla ajanhetkellä. PB ja #1 haetaan [leaderboard-sivun](https://aimtrainer.aapokaapostats.site) API:sta.

![overlay](docs/overlay.png)

## Asennus (Windows)

1. Asenna **Python 3.11+** ([python.org](https://www.python.org/downloads/)).
2. Asenna **Tesseract OCR**, esimerkiksi [UB Mannheimin Windows-asennuspaketilla](https://github.com/UB-Mannheim/tesseract/wiki).
3. Kloonaa repo ja asenna riippuvuudet:

```bash
python -m venv .venv
```

```bash
.venv\Scripts\activate
```

```bash
pip install -r requirements.txt
```

4. Kopioi `config.example.json` → `config.json` ja aseta vähintään:
   - `"gamertag"`: oma gamertagisi täsmälleen niin kuin se näkyy killfeedissä
   - `"capture": {"tesseract_cmd": "C:/Program Files/Tesseract-OCR/tesseract.exe"}`, jos Tesseract ei ole PATHissa

## Asennus (Linux)

Tesseract on erillinen ohjelma. Pelkkä `pip install pytesseract` ei riitä.

Fedora:

```bash
sudo dnf install tesseract tesseract-langpack-eng
```

Ubuntu/Debian:

```bash
sudo apt install tesseract-ocr
```

Tarkista asennus komennolla `tesseract --version`. Asenna Python-riippuvuudet kuten yllä
(`source .venv/bin/activate`).

### Wayland (PipeWire): kuva OBS:ltä

Waylandissa tavallinen ohjelma ei voi lukea ruutua. OBS kaappaa pelin jo PipeWiren kautta, joten
overlay hakee kuvan suoraan OBS:ltä sen WebSocket-palvelimen avulla (OBS 28+). Tämä on oletus
Wayland-istunnossa (`"backend": "auto"`).

1. OBS: **Tools → WebSocket Server Settings → Enable WebSocket server**. Kopioi salasana kohdasta
   *Show Connect Info*.
2. `config.json`:

```json
"capture": {
  "backend": "obs",
  "obs": {
    "password": "salasana-OBS:stä",
    "source": "Screen Capture (PipeWire)"
  }
}
```

`source` on sen OBS-lähteen nimi, jossa peli näkyy, täsmälleen kuten se on OBS:n *Sources*-listassa.
Seuraava komento listaa OBS:n lähteet ja hakee jokaisesta kaappauslähteestä testikuvan:

```bash
python -m aimtrainer_overlay obs-sources
```

Käytä kaappauslähdettä, älä sceneä: muuten overlay lukisi myös itsensä.
Kuvaa haetaan vain OBS:n ollessa käynnissä. Jos OBS suljetaan, overlay yhdistää uudelleen automaattisesti.

## Käynnistys

```bash
python -m aimtrainer_overlay
```

- **Overlay:** lisää OBS:ään *Browser Source*, URL `http://127.0.0.1:8765/`, koko 740×230.
  Suomenkieliset tekstit saat osoitteella `http://127.0.0.1:8765/?lang=fi`, ja koon voi muuttaa parametrilla `&scale=1.5`.
- **Ohjauspaneeli:** `http://127.0.0.1:8765/control`. Sen voi lisätä OBS:ään custom dockiksi (*Docks → Custom Browser Docks*).
  Paneelissa on Start/Stop/Reset- ja ±1 kill -napit sekä OCR:n lukema killfeed, joten tunnistusta on helppo tarkistaa.

Kuva luetaan näytöltä (X11/Windows) tai Waylandissa OBS:ltä (ks. yllä).

## Kalibrointi

Oletusalueet on tehty 16:9-näytölle. Jos killfeedin tunnistus ei toimi, piirrä alueet itse:

```bash
python -m aimtrainer_overlay calibrate
```

Ohjelma ottaa kuvakaappauksen 5 sekunnin päästä, joten vaihda sillä välin peliin, kun killfeedissä näkyy tappoja. Rajaa sitten hiirellä:

| Alue | Pakollinen | Mihin sitä käytetään |
|---|---|---|
| `killfeed` | kyllä | Tapporivien lukeminen. Ohjelma tulostaa heti, mitä OCR luki ja mitkä rivit se tulkitsi omiksi tapoiksi (`KILL`). |
| `score` | ei (oletus valmiina) | HUDin oma pistemäärä alhaalla keskellä kellon vasemmalla puolella. Korjaa tappomäärää, jos killfeedistä jää rivi lukematta. |
| `in_game` | ei | HUD-elementti, joka näkyy vain matsin aikana (tallennetaan kuvana). |
| `end` | ei | Post-game-ruudun teksti, jos oletusalue ei osu. |

Pelkkiä yksittäisiä alueita voi kalibroida esimerkiksi näin: `calibrate --only killfeed`. Kuvakaappauksesta toimii myös `calibrate --image ruutu.png`.

Tunnistusta voi testata tallennetulla kuvakaappauksella:

```bash
python -m aimtrainer_overlay test ruutu.png
```

### Tunnistuksen asetukset (`config.json`)

- `killfeed.newest_at`: `bottom`, jos uusin rivi ilmestyy alimmaksi (oletus), muuten `top`.
- `killfeed.max_line_left`: rivit, jotka alkavat tätä kauempana alueen vasemmasta reunasta (osuus leveydestä), ohitetaan. Näin tähtäimen viereinen "Killed …"-ilmoitus ei sekoita killfeediä.
- `score`: HUDin pistealue. `null` poistaa sen käytöstä.
- `killfeed.text_threshold`: kirkkausraja tekstille (0–255). Laske arvoa, jos OCR ei löydä tekstiä.
- `detection.loading`: latausruudun vinkkitekstin alue. Run alkaa, kun teksti katoaa.
- `detection.end`: post-game-ruudun alue ja avainsanat (`challenges`, `operation`).
- `detection.start_delay_seconds`: korjaa aloitusaikaa, jos matsi alkaa hieman latausruudun jälkeen.
- `detection.end_fallback_seconds`: jos post-game-ruutua ei tunnisteta, run päättyy 100. tappoon tämän ajan kuluttua.

## Miten tappojen laskenta toimii

Killfeedin rivit näkyvät ruudulla useita sekunteja, joten sama rivi luetaan monessa peräkkäisessä ruudussa.
Halo Infinite -killfeedin rivi on muotoa `AapoKaapo [ase] [mitali] 343 BF Scrub`, eli siinä ei ole
"killed"-sanaa. Kuolema ilman tappajaa on muotoa `☠ 343 BF Scrub`. Rivi lasketaan omaksi tapoksi, kun se
**alkaa omalla gamertagillasi** (pienet OCR-virheet sallitaan) ja sen perässä on uhrin nimi.

Rivit näkyvät ruudulla useita sekunteja, joten sama rivi luetaan monessa peräkkäisessä ruudussa.
`KillfeedTracker` pitää kirjaa jo nähdyistä riveistä ja kohdistaa jokaisen uuden ruudun niihin
(tekstin samankaltaisuus + rivien siirtymä), joten vain uudet rivit lasketaan. Jos OCR ei saa yhdestä
ruudusta mitään irti (esim. räjähdys tekstin takana), rivejä ei lasketa uudelleen.

Aim Trainerissa jokainen tappo on yksi piste, joten HUDin pistemäärä (alhaalla keskellä) toimii
tarkistuksena. Pistelukema hyväksytään, kun se toistuu muutamassa ruudussa peräkkäin, ei pienene eikä
hyppää epäuskottavasti.

Rajoitus: jos kaikki killfeedin rivit ovat täsmälleen samat (sama uhrin nimi) ja vanhin rivi katoaa samassa
ruudussa kuin uusi ilmestyy, tämä yksi tappo voi jäädä laskematta. `score`-alue tai post-game-ruudun
korjaus (`end_missing_kills_tolerance`) paikkaa tällaiset tilanteet.

Kirkas tausta killfeedin takana (esim. taivas) voi heikentää tunnistusta. Tarkista ohjauspaneelista,
mitä OCR lukee, ja säädä tarvittaessa `text_threshold`-arvoa.

## Leaderboard-API

Overlay käyttää näitä [aapokaapo-aim-trainer](https://github.com/aapokaapo/aapokaapo-aim-trainer)-sivun endpointeja:

- `GET /api/players/{gamertag}/best`: oma PB (aika, sekunnit, tapot/min, sijoitus)
- `GET /api/records/best`: leaderboardin #1

## Testit

```bash
python -m pytest
```

`tests/test_pipeline.py` ajaa synteettiset pelikuvat oikean Tesseractin läpi. Testi ohitetaan, jos Tesseractia ei ole asennettu.
