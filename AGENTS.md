---
description: Regola di rilascio automatico su GitHub per ModemConsoleConfigurator
---

# Rilascio automatico aggiornamenti — ModemConsoleConfigurator

Ogni volta che modifichi il codice o le configurazioni di `ModemConsoleConfigurator` (salvo che l'utente chieda esplicitamente di non pubblicare ancora):

1. Leggi la versione attuale `__version__` in `app/__init__.py` e calcola la versione successiva (incrementa la patch, es. `1.0.0` → `1.0.1`, oppure la minor per nuove funzionalità importanti).
2. Prepara commit, test e tag in locale eseguendo (in modalità sandbox):
   ```bash
   /home/peppe/progetti/ModemConsoleConfigurator/pubblica_aggiornamento.sh --no-push <NUOVA_VERSIONE> "<breve descrizione modifiche>"
   ```
3. Pubblica subito branch e tag su GitHub eseguendo:
   ```bash
   git -C /home/peppe/progetti/ModemConsoleConfigurator push origin main v<NUOVA_VERSIONE>
   ```
   *(Repository remoto: `git@github.com:Peppe-0111/ModemConsoleConfigurator-.git`. Il push del tag `v*` avvia automaticamente GitHub Actions, che compila `ModemConsoleConfigurator.exe` con il token `UPDATE_READ_TOKEN` e pubblica la Release privata per l'auto-aggiornamento all'avvio.)*
4. Comunica all'utente il numero di versione rilasciato (`v<NUOVA_VERSIONE>`) e ricorda che tra ~2-3 minuti l'aggiornamento sarà disponibile automaticamente all'avvio dell'`.exe`.
