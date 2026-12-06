# Modem Console Configurator (Windows)

Applicazione desktop per Windows (realizzata in **Python + PySide6 + pyserial**, compilabile in un singolo file `ModemConsoleConfigurator.exe`) pensata per tecnici di rete che configurano modem, router e switch tramite **cavo console seriale (COM / USB-to-RJ45)**.

## Funzionalità principali

1. **Connessione CLI Multi-Canale (Cavo Console COM + Cavo LAN Telnet/SSH) + Terminale Live**
   - **Cavo Console (COM Seriale)** per Huawei, Aethra, Cisco: rilevamento automatico delle porte COM di Windows (FTDI, Prolific, CH340, Cisco USB Console, ecc.) e parametri seriali configurabili (baud rate, data bits, parity, stop bits, XON/XOFF, RTS/CTS, ritardo tra righe).
   - **Cavo LAN (Telnet / SSH)** per **ADB** (e qualsiasi altro router raggiungibile via rete): connessione diretta via IP (es. `192.168.1.1`) con porta configurabile (`23` Telnet / `22` SSH) e login automatico.
   - Terminale interattivo sempre visibile a destra con cronologia comandi (Frecce Su/Giù), tasti rapidi (`Invio`, `Ctrl+C`, `Salva Router`), gestione automatica della paginazione (`--More--`), salvataggio automatico dei log di sessione ed esportazione manuale.
   - **Modalità Simulatore integrata** (`SIMULATORE - Console Router Virtuale`) per provare tutte le funzioni e gli script anche senza un router fisicamente collegato.

2. **Aggiornamento Firmware — da Chiavetta USB (CLI) oppure via Web (ADB / LAN)** (`1. Aggiornamento (USB / Web)`)
   - **Da Chiavetta USB (Huawei, Aethra, Cisco):** pulsante rapido **Elenca file su USB** (`dir usbflash0:`, `dir usb0:/`, `show storage`) + generazione automatica dei comandi di aggiornamento USB con opzione riavvio (`reload` / `reboot`) e conferma di sicurezza.
   - **Via Web (ADB / LAN):** seleziona il file di aggiornamento dal PC, verifica la raggiungibilità della WebGUI del modem, apre direttamente la pagina Web di aggiornamento nel browser (copiando il percorso file negli appunti per selezionarlo al volo) oppure invia il firmware tramite **Upload HTTP POST** diretto se supportato dal modello.

3. **Configurazioni Pronte "Minime" dal Cloud** (`2. Minime (Cloud)`)
   - Supporta **3 modalità** per collegarsi al proprio cloud:
     - **Cartella Cloud sincronizzata** (OneDrive, Google Drive, Dropbox, Nextcloud Desktop): selezioni la cartella locale e l'app carica tutti i file o il catalogo `index.json`.
     - **URL Catalogo Cloud (`index.json`) via HTTPS/HTTP** (es. tuo server web, Nextcloud, GitHub/GitLab privato, S3) con autenticazione opzionale **Bearer Token** o **Basic Auth**.
     - **URL diretto** a un singolo file di configurazione.
   - **Cache offline automatica**: se sei dal cliente senza internet, l'app usa l'ultima copia scaricata in cache.
   - Rilevamento automatico di eventuali variabili `{{HOSTNAME}}`, `{{LAN_IP}}`, `{{ADMIN_PASSWORD}}`, ecc. con compilazione guidata prima dell'invio.

4. **Configurazione Completa da File Scaricato** (`3. Config Completa (File)`)
   - Selezione di qualsiasi file locale `.cfg`, `.conf`, `.txt`, `.rsc`, `.cli`.
   - Anteprima modificabile, filtro commenti/righe vuote, pacing configurabile (ritardo in ms tra righe per evitare perdite sulla seriale), barra di avanzamento, **Pausa / Riprendi / Stop**, e pulsante rapido **Leggi Running-Config**.

5. **Integrazioni Rapide (Moduli Guidati)** (`4. Wi-Fi / IP LAN / Porte`)
   - **Wi-Fi (Aggiungi / Modifica)**: interfaccia radio, SSID, password WPA2/WPA3, VLAN associata, banda, attiva/disattiva.
   - **Cambio IP LAN**: interfaccia/VLAN, nuovo IP, Subnet Mask o CIDR (conversione automatica `255.255.255.0` ↔ `/24`), aggiornamento opzionale del pool DHCP.
   - **Porte Access / Trunk**: interfaccia o range (es. `GigabitEthernet0/1`, `ether2`), descrizione, modalità **Access** (VLAN ID + Voice VLAN opzionale) o **Trunk** (Native/PVID VLAN + VLAN consentite), stato amministrativo (`no shutdown` / `shutdown`).
   - Ogni modulo mostra l'**anteprima esatta e modificabile** dei comandi CLI generati per il profilo attivo prima di inviarli.

6. **Profili Vendor Personalizzabili** (`5. Profili & Impostazioni`)
   - Profili già inclusi in `config/profiles/`:
     - **Huawei VRP (Router AR / Switch S-Series)** (`huawei_vrp.json`)
     - **Aethra (BG8542 / BG8544 / ATOS)** (`aethra_atos.json`)
     - **Cisco IOS / IOS-XE** (`cisco_ios.json`)
     - **ADB (VV / VX / VSG / epiCentro CLI)** (`adb_router.json`)
     - **MikroTik RouterOS** (`mikrotik_routeros.json`)
     - **Generico / Personalizzabile** (`generic_cli.json`)
   - Puoi modificare i comandi JSON, duplicare un profilo per aggiungere nuovi modelli/marche, esportare e importare profili direttamente dall'interfaccia.

---

## Avvio rapido su Windows (da sorgente)

1. Installa **Python 3.11 / 3.12 / 3.13** su Windows (spuntando *"Add Python to PATH"*).
2. Apri Prompt dei Comandi o PowerShell nella cartella del progetto:
   ```cmd
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   python main.py
   ```

## Compilazione in file `.exe` portatile per Windows

### Metodo 1: Direttamente su PC Windows (1 click)
Fai doppio clic su **`build_windows.bat`** (oppure eseguilo da Prompt dei Comandi).
Lo script crea l'ambiente virtuale, installa le dipendenze, esegue tutti i test automatici e genera il file singolo:
```
dist\ModemConsoleConfigurator.exe
```

### Metodo 2: Automaticamente tramite GitHub Actions
Se carichi questa cartella su un repository GitHub, il workflow `.github/workflows/build-windows.yml` compila automaticamente `ModemConsoleConfigurator.exe` su un runner Windows e lo rende scaricabile nella sezione **Actions → Artifacts**.

---

## Come preparare il tuo Cloud per le configurazioni "Minime"

Nella cartella `cloud_example/` trovi un esempio pronto all'uso.

- **Opzione A (più semplice — OneDrive / Google Drive / Nextcloud Desktop):**
  Crea una cartella nel tuo cloud (es. `OneDrive\RouterMinime`), inserisci i tuoi file `.cfg` / `.rsc` / `.txt` (ed eventualmente un `index.json` come in `cloud_example/index.json`), e seleziona quella cartella nella tab **2. Minime (Cloud)**.
- **Opzione B (URL HTTPS del tuo server/cloud):**
  Carica i file e un file `index.json` con la struttura di `cloud_example/index.json`:
  ```json
  {
    "name": "Catalogo Configurazioni Minime",
    "configs": [
      {
        "id": "cisco-minima-base",
        "name": "Cisco IOS - Minima Base Ufficio",
        "vendor": "Cisco",
        "profile_id": "cisco_ios",
        "version": "1.2",
        "description": "Configurazione base con hostname, SSH e LAN.",
        "url": "cisco_minima_base.cfg"
      }
    ]
  }
  ```
  Poi inserisci l'URL completo di `index.json` nella tab **2. Minime (Cloud)** (aggiungendo opzionalmente Bearer Token o Basic Auth se il cloud è protetto).

## Test automatici

```bash
python3 -m unittest discover -s tests -v
```
