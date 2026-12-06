# AimtrainerOBS

Live-overlay OBS:ään **AapoKaapo Aim Trainer** -custom gamelle (Halo Infinite).

Overlay lukee pelikuvaa ruudulta ja tekee seuraavat asiat:

- **käynnistää kellon**, kun matsia edeltävä avaruusruutu (latausruutu) katoaa, ja **pysäyttää sen**, kun avaruusruutu tulee matsin jälkeen uudelleen
- **laskee pelaajan tapot** HUDin pistemäärästä ja killfeedistä tekstintunnistuksella (OCR: PaddleOCR, NanoPi R6C:n NPU:lla tai prosessorilla; vaihtoehtona Tesseract)
- näyttää isolla **nykyisen tapot/min-tahdin**. Väri kertoo, oletko **nopeampi vai hitaampi kuin PB ja WR**:
  - **kultainen**: nopeampi kuin WR (#1)
  - **vihreä**: nopeampi kuin PB
  - **valkoinen**: hitaampi kuin PB

  PB- ja WR-laatat näyttävät eron tapot/min-lukuna: ▲ vihreä (PB) tai kultainen (WR) = nopeampi, ▼ valkoinen = hitaampi.
- näyttää **yhdessä edistymispalkissa** nykyisen runin sekä sen, missä **PB** ja **WR** olivat samalla ajanhetkellä. Palkki on samaa väriä kuin tahti (valkoinen / vihreä / kultainen), PB-merkki on vihreä ja WR-merkki kultainen. PB ja #1 haetaan [leaderboard-sivun](https://aimtrainer.aapokaapostats.site) API:sta.
- WR:n tilalle voi valita **minkä tahansa toisen pelaajan**: Control panel → Settings → *Compare against* (lista tulee leaderboardilta, tyhjä = nykyinen #1). Laatta ja merkki näyttävät silloin pelaajan nimen.

![overlay](docs/overlay.png)

## Asennus: Docker-kontti NanoPi R6C:lle (suositus)

Overlay pyörii omalla laitteellaan, esimerkiksi NanoPi R6C:llä, eikä kuormita pelikonetta.
Kontti hakee pelikuvan OBS:ltä verkon yli ja tunnistaa tekstin PaddleOCR-neuroverkolla
RK3588:n **NPU:lla**. Kaikki asetukset tehdään selaimella ohjauspaneelista.

```
Pelikone (OBS) ──WebSocket──▶ NanoPi R6C (Docker: OCR NPU:lla + web-palvelin)
      ▲                                    │
      └──── Browser Source http://nanopi:8765/ ◀┘
```

**1. OBS (pelikone):** *Tools → WebSocket Server Settings → Enable WebSocket server*. Ota ylös salasana
(*Show Connect Info*). Pelikoneen palomuurin pitää päästää portti 4455 läpi lähiverkosta.

Fedora:

```bash
sudo firewall-cmd --add-port=4455/tcp --permanent
```

```bash
sudo firewall-cmd --reload
```

**2. NanoPi:** Asenna Docker. FriendlyWrtissä Docker on valmiina, ja Debianissa/Ubuntussa sen saa komennolla
`curl -fsSL https://get.docker.com | sh`. Kopioi sitten repon `docker-compose.yml` NanoPi:lle ja käynnistä:

```bash
docker compose up -d
```

Valmis image (`ghcr.io/aapokaapo/aimtrainerobs`) syntyy GitHub Actionsilla, kun muutokset ovat
`master`-haarassa. Jos image on yksityinen, kirjaudu ensin komennolla `docker login ghcr.io`
tai tee paketista julkinen GitHubin *Packages*-asetuksista.

Imagen voi myös buildata itse NanoPi:llä (vie kerran noin 10–20 min, koska mallit muunnetaan NPU-muotoon):

```bash
docker compose up -d --build
```

**3. Ohjauspaneeli:** avaa selaimella `http://<nanopi-ip>:8765/control`.

- **Settings:** gamertag, OBS:n IP-osoite, portti ja salasana. *Find sources* listaa OBS:n
  lähteet: valitse se, jossa peli näkyy. Tallenna.
- **Calibrate:** näyttää OBS:n kuvan ja luettavat alueet. Alueen voi piirtää uudelleen hiirellä.
  *Test OCR* näyttää, mitä kuvasta luettiin.
- **Live:** runin tila, tapot, killfeedin lukemat, tapahtumat ja Start/Stop/±1 kill -napit.

**4. OBS:n overlay:** lisää *Browser Source*, URL `http://<nanopi-ip>:8765/`, koko 740×205.

Paneelin oikeassa yläkulmassa näkyy, käyttääkö OCR NPU:ta (`paddle (npu)`) vai prosessoria (`paddle (cpu)`)
ja montako kuvaa sekunnissa luetaan. Asetukset tallentuvat tiedostoon `./data/config.json`.

### NPU kontissa

`docker-compose.yml` antaa kontille laitteen `/dev/dri`, jonka kautta RK3588:n NPU-ajuri
(rknpu) toimii. Jos paneelissa lukee `paddle (cpu)` ja lokissa (`docker logs aimtrainerobs`) on
*NPU not usable*, tarkista:

- NanoPi:n kernelissä on NPU-ajuri: `cat /sys/kernel/debug/rknpu/version` (vaatii rootin). FriendlyElecin
  omissa imageissa ajuri on mukana.
- Viimeisenä keinona lisää palveluun `privileged: true`.

Ilman NPU:ta kaikki toimii samoin prosessorilla, vain hitaammin.

Ohjauspaneelin voi suojata salasanalla (*Settings → Security*). Overlay-sivu pysyy silti avoimena OBS:lle.

## Asennus ilman Dockeria (Windows)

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

Hae PaddleOCR-mallit. Ne ovat tarkempia ja nopeampia kuin Tesseract, ja ilman niitä käytetään Tesseractia:

```bash
python tools/fetch_models.py
```

4. Kopioi `config.example.json` → `config.json` ja aseta vähintään:
   - `"gamertag"`: oma gamertagisi täsmälleen niin kuin se näkyy killfeedissä
   - `"capture": {"tesseract_cmd": "C:/Program Files/Tesseract-OCR/tesseract.exe"}`, jos Tesseract ei ole PATHissa

## Asennus ilman Dockeria (Linux)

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

onnxruntimesta (PaddleOCR) on paketit Python 3.11–3.14:lle. Jos järjestelmäsi Python on uudempi
(esim. Fedoran 3.15), tee virtuaaliympäristö Python 3.14:llä:

```bash
sudo dnf install python3.14
```

```bash
python3.14 -m venv .venv
```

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

### NVIDIA-näytönohjain (esim. RTX 4070)

PaddleOCR voi käyttää NVIDIA-näytönohjainta pelin aikana. Mallit ovat pieniä (noin 13 Mt), joten
yksi kuva vie näytönohjaimelta muutaman millisekunnin. Vaikutus pelin FPS:ään on mitätön,
ja prosessori jää kokonaan pelille.

1. NVIDIA-ajuri on asennettuna. Fedorassa ajuri tulee RPM Fusionin `akmod-nvidia`-paketista. Erillistä CUDA-asennusta ei tarvita.
2. Vaihda virtuaaliympäristössä onnxruntime GPU-versioon. Se tuo CUDA- ja cuDNN-kirjastot pip-paketteina:

```bash
pip uninstall -y onnxruntime
```

```bash
pip install "onnxruntime-gpu[cuda,cudnn]"
```

3. Ohjauspaneelissa *Settings → PaddleOCR runs on* on `auto` tai `GPU`. Oikeassa yläkulmassa pitää
   lukea `paddle (gpu)`.

Jos pip ilmoittaa *No matching distribution found for onnxruntime*, Python-versiosi on liian uusi.
onnxruntimesta on paketit Python 3.11–3.14:lle. Tee silloin virtuaaliympäristö Python 3.14:llä
(ks. *Asennus ilman Dockeria (Linux)*).

## Käynnistys

```bash
python -m aimtrainer_overlay
```

- **Overlay:** lisää OBS:ään *Browser Source*, URL `http://127.0.0.1:8765/`, koko 740×205.
  Suomenkieliset tekstit saat osoitteella `http://127.0.0.1:8765/?lang=fi`, ja koon voi muuttaa parametrilla `&scale=1.5`.
- **Ohjauspaneeli:** `http://127.0.0.1:8765/control`. Sen voi lisätä OBS:ään custom dockiksi (*Docks → Custom Browser Docks*).
  Paneelissa on Start/Stop/Reset- ja ±1 kill -napit, OCR:n lukema killfeed, asetukset (*Settings*) sekä
  alueiden kalibrointi selaimessa (*Calibrate*).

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
- `detection.loading`: avaruusruudun tunnistus. Siinä on kaksi ehtoa, joiden molempien pitää täyttyä:
  - `color`: koko kuva on tumman sininen (sinisen ja punaisen ero, kirkkaus, valkoisten pikselien osuus)
  - `text_amount`: vasemmassa alakulmassa on vinkin otsikko ja lause
- `detection.end_offset_seconds` (oletus 5,4): avaruusruutu ilmestyy matsin jälkeen tämän verran pelin oman kellon pysähtymisen jälkeen. Siksi loppuaika on avaruusruudun alku miinus tämä arvo. Säädä arvoa, jos aikasi eroaa leaderboardin ajasta aina saman verran.
- `detection.start_delay_seconds`: korjaa aloitusaikaa, jos matsi alkaa hieman avaruusruudun jälkeen.
- `detection.end`: varatunnistus post-game-ruudulle (*OPERATION / CHALLENGES*), jos avaruusruutu jää huomaamatta.
- `detection.end_fallback_seconds`: jos loppuruutua ei tunnisteta, run päättyy 100. tappoon tämän ajan kuluttua. Jos avaruusruutu tulee myöhemmin, aika korjataan sen mukaan.

## Miten tappojen laskenta toimii

**Ensisijaisesti HUDin pistemäärästä.** Aim Trainerissa jokainen tappo on yksi piste, joten
alhaalla keskellä näkyvä pistemäärä on täsmälleen tappojen määrä. Kun pistemäärä on luettu kerran
luotettavasti, run laskee tapot siitä (ohjauspaneelin Events: *counting kills from the HUD score*).
Lukema hyväksytään, kun se toistuu muutamassa ruudussa peräkkäin, ei pienene eikä hyppää epäuskottavasti.

**Killfeed on varajärjestelmä** ennen kuin pistemäärä on luettu, tai jos `score` on pois päältä.
Rivi on muotoa `AapoKaapo [ase] [mitali] 343 BF Scrub`, eli siinä ei ole "killed"-sanaa. Rivi on oma
tappo, kun se alkaa omalla gamertagillasi ja perässä on uhrin nimi. Mitalirivit, kuten
*AapoKaapo earned an OVERKILL* tai *AapoKaapo achieved a KILLTACULAR*, eivät ole tappoja.

Halon killfeedissä uusin rivi on aina alimpana, ja jokainen uusi rivi siirtää vanhoja yhden paikan
ylöspäin. Seuranta muistaa, mikä rivi on missäkin paikassa, ja valitsee jokaisessa ruudussa
siirtymän (uusien rivien määrän), joka selittää luetut rivit parhaiten:

- ikonien kohdalla vaihtelevat roskamerkit eivät haittaa, koska riviä verrataan tappajan ja uhrin nimistä
- yksittäisen ruudun lukuvirhe (puuttuva tai sotkuinen rivi) ei lisää eikä poista tappoja
- tappo lasketaan vasta, kun rivi on luettu kahdessa ruudussa

Rajoitus: jos killfeedin kaikki rivit ovat täsmälleen samat (sama uhrin nimi) ja vanhin rivi katoaa
samalla hetkellä kuin uusi ilmestyy, ruutu näyttää täsmälleen samalta kuin ennen. Silloin killfeedistä ei voi
nähdä uutta tappoa. Siksi pistemäärä on ensisijainen laskuri.

## Alun ja lopun tunnistus

Halo näyttää saman avaruusruudun ennen jokaista matsia ja jokaisen matsin jälkeen.

- **Alku:** avaruusruutu katoaa.
- **Loppu:** avaruusruutu ilmestyy uudelleen. Aika on avaruusruudun alku miinus `end_offset_seconds`, jolloin se osuu samaan kohtaan kuin pelin oma matsiaika.
- Avaruusruutu tunnistetaan värin **ja** vinkkitekstin perusteella. Kuolinruutu tai muu teksti pelin aikana ei siksi enää käynnistä tai pysäytä kelloa.
- Kesken runin avaruusruudun pitää näkyä vähintään `end_confirm_seconds` (oletus 2 s) ennen kuin run päättyy. Oikea ruutu näkyy noin 5 s. Lyhyemmät ruudut ohitetaan (Events: *ignored short space-like screen during run*). Aika pysähtyy silti siihen kohtaan, jossa ruutu ilmestyi.
- Jos `config.json`:ssa on vanha `detection.loading` ilman värintunnistusta, ohjelma lisää värintunnistuksen automaattisesti ja varoittaa siitä terminaalissa.
- Jos run päättyy alle 100 tappoon (esim. *End game* valikosta), se näytetään keskeytettynä (*Aborted*).
- Matsin jälkeinen avaruusruutu ei aloita uutta runia. Jos käynnistät matsin heti uudelleen (*Restart match*), uusi run alkaa ensimmäisestä tapostasi, ja sen aika lasketaan avaruusruudun katoamisesta.

Ohjauspaneelin Events-lista kertoo, mikä sääntö laukesi.

### Testaus tallenteella

Tunnistusta voi kokeilla OBS-tallenteella ilman peliä:

```bash
python -m aimtrainer_overlay replay tallenne.mp4
```

Komento tulostaa tapahtumat videon ajan mukaan (alku, tapot, loppu) sekä lopuksi ajan ja tappomäärän. `--verbose` näyttää myös jokaisen killfeed-lukeman.

## Leaderboard-API

Overlay käyttää näitä [aapokaapo-aim-trainer](https://github.com/aapokaapo/aapokaapo-aim-trainer)-sivun endpointeja:

- `GET /api/players/{gamertag}/best`: oma PB (aika, sekunnit, tapot/min, sijoitus)
- `GET /api/records/best`: leaderboardin #1

## Testit

```bash
python -m pytest
```

`tests/test_pipeline.py` ajaa synteettiset pelikuvat oikean Tesseractin läpi. Testi ohitetaan, jos Tesseractia ei ole asennettu.
