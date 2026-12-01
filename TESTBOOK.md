# Testbook manuale: Minutia

Questi sono i test che i test automatici non possono coprire: audio reale, call reale, LLM reale e usabilità.
Per ogni test segna **OK / KO** e, in caso di KO, annota cosa è successo.

**Prima di iniziare**
- Esegui `.\.venv\Scripts\python.exe -m pytest`: devono passare tutti i 45 test.
- Inserisci la chiave OpenRouter da **Note AI → ⚙ Impostazioni**. Non va più nel `.env`.
- Avvia l'app con `.\.venv\Scripts\python.exe main.py`.
- Tieni pronte le cuffie e una call di prova: per esempio una Teams/Meet con un collega, oppure un video YouTube in italiano.

---

## A. Avvio

| # | Passi | Atteso | Esito |
|---|---|---|---|
| A1 | Primo avvio, con il database vuoto | Lista vuota. Pulsante Registra disabilitato finché non crei una riunione. Nessun errore | |
| A2 | Avvio senza chiave OpenRouter | La barra di stato avvisa che le note AI sono disattivate. L'app funziona | |
| A3 | Avvio con `VOSK_MODEL_PATH` sbagliato, poi Registra | Messaggio chiaro sul modello mancante. L'app non va in crash | |

## B. Registrazione e trascrizione

| # | Passi | Atteso | Esito |
|---|---|---|---|
| B1 | **＋ Nuova riunione** → **● Registra** | Il pulsante diventa rosso "■ Stop" e il timer parte. La barra di stato mostra il microfono e la periferica di loopback | |
| B2 | Parla al microfono per 10 s | La barra "Io" si muove. In basso compare il testo parziale, poi una riga verde **Io** con la frase | |
| B3 | Fai partire un video YouTube in italiano (in cuffia) | La barra "Altri" si muove. Compaiono righe blu **Altri** | |
| B4 | Parla mentre il video va | Le righe Io/Altri si alternano correttamente | |
| B5 | Volume di Windows a 0 durante B3 | Il loopback registra ancora (WASAPI cattura prima del volume) oppure tace. **Annota quale dei due** | |
| B6 | Durante la registrazione clicca un'altra riunione nella lista | La trascrizione live non compare lì e Stop è disabilitato. Tornando alla riunione live tutto è al suo posto | |
| B7 | **■ Stop** | Il timer si ferma, la durata è salvata nella lista e partono da sole le note AI | |
| B8 | **Registra** di nuovo sulla stessa riunione | Viene creata una **nuova** riunione: la vecchia trascrizione non viene toccata | |

## C. Call reale (lo scenario principale)

| # | Passi | Atteso | Esito |
|---|---|---|---|
| C1 | Call Teams o Meet di 3-5 minuti con un collega, **in cuffia**. Registra tutto | Le frasi del collega sono "Altri", le tue sono "Io" | |
| C2 | Stessa call **con le casse** | Possibili doppioni (limite noto). Annota quanto è grave | |
| C3 | Durante la call scrivi 2-3 appunti in "I miei appunti" | Gli appunti si salvano: chiudi e riapri l'app per verificarlo | |
| C4 | Dopo lo Stop apri "Note AI" | Ci sono titolo, riassunto, punti chiave, decisioni e azioni sensati e coerenti con la call. Gli appunti di C3 sono stati considerati | |
| C5 | Nella call detta un'email e un numero di telefono finti | Nelle note compaiono i valori reali. Con `Privacy: solo regex` / `Presidio attivo` il valore **non** è stato inviato all'LLM (puoi verificarlo dal log di OpenRouter) | |

## D. Note AI ed esportazione

| # | Passi | Atteso | Esito |
|---|---|---|---|
| D1 | **✨ Genera note** su una riunione già fatta | Il pulsante mostra "Generazione…" e torna normale. Le note si aggiornano | |
| D2 | Rinomina la riunione a mano, poi genera le note | Il titolo scelto da te resta. L'AI non lo sovrascrive | |
| D3 | Chiave OpenRouter sbagliata → genera | Messaggio "Generazione non riuscita" con l'errore 401. Nessun crash | |
| D4 | Wi-Fi spento → genera | Messaggio d'errore di rete. Nessun crash | |
| D5 | **Copia** → incolla in un editor | Markdown completo | |
| D6 | **Esporta .md** → apri il file | Note + sezione "Trascrizione" con orari e speaker | |

## E. Robustezza

| # | Passi | Atteso | Esito |
|---|---|---|---|
| E1 | Stacca le cuffie USB / Bluetooth durante la registrazione | Avviso nella barra di stato. L'app resta usabile. Quanto già trascritto è salvato | |
| E2 | Chiudi la finestra mentre registri | La registrazione si ferma e la durata è salvata. Alla riapertura la riunione c'è | |
| E3 | Registrazione lunga (30+ minuti) | La UI resta fluida, la RAM è stabile (Task Manager), la trascrizione è completa | |
| E4 | **Elimina** una riunione | Viene chiesta conferma e la riunione sparisce. Non si può eliminare quella in registrazione | |
| E5 | Microfono negato in *Impostazioni → Privacy → Microfono* | Errore chiaro sul canale "Io". Il canale "Altri" continua a funzionare | |

## F. Sicurezza (vedi SECURITY.md)

| # | Passi | Atteso | Esito |
|---|---|---|---|
| F1 | Apri `data\minutia.db` con un editor esadecimale o con DB Browser for SQLite | File illeggibile: nessun testo delle riunioni e nessun header `SQLite format 3` | |
| F2 | Apri *Gestione credenziali di Windows → Credenziali generiche* | Ci sono due voci `Minutia` (database-key, openrouter-api-key). Il valore non è visibile in chiaro | |
| F3 | Metti `OPENROUTER_API_KEY=sk-…` nel `.env` e avvia | La chiave sparisce dal `.env` e le note AI funzionano lo stesso | |
| F4 | Aggiungi un file qualsiasi in `models\vosk-model-small-it-0.22\` e premi Registra | Errore "Modello vocale non integro (inattesi: …)". Nessuna registrazione | |
| F5 | `$env:PYTHONSTARTUP="C:\percorso\script.py"` con uno script che crea un file, poi avvia `python main.py` | Il file **non** viene creato | |
| F6 | Nelle note AI, clicca un link | Compare una conferma con l'URL completo. Niente si apre senza "Sì" | |
| F7 | Dopo `scripts\build.ps1`: `Get-AuthenticodeSignature dist\Minutia\Minutia.exe` | Firmato da `CN=Minutia Dev Signing`, con timestamp DigiCert | |
| F8 | Copia di `Minutia.exe` con un byte modificato → `Get-AuthenticodeSignature` | `HashMismatch` | |

---

**Esito finale:** ___ / 35 OK   **Data:** ________   **Tester:** ________
