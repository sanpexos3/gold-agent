# Oro: agente, grafico e report Markdown

Ogni giorno, dopo la chiusura della borsa, un cron esterno avvia il workflow **chiusura-oro**. Il workflow legge LBMA, ETC e rivenditori e salva i risultati nel repository:

- **`ORO.md`**: l'ultimo aggiornamento, leggibile su GitHub anche da telefono e in un repository privato. Contiene il verdetto dell'agente con i motivi, la classifica dei rivenditori per costo totale, il confronto LBMA contro ETC per periodo (1 giorno, 1/3 mesi, 1/5/10 anni, con lo scarto in punti) e gli ultimi 15 giorni.
- **`storico/AAAA-MM.md`**: una riga al giorno (oro, verdetto, miglior offerta). Rilanciare lo stesso giorno aggiorna la riga.
- **`docs/data/*.json`**: dati per le pagine HTML facoltative `docs/index.html` (grafico) e `docs/agente.html` (agente).

GitHub non ha nessun orario programmato: lo scatta il cron esterno, quindi niente ritardi dei cron di GitHub e niente sospensione dopo 60 giorni di inattività.

## Cosa fa l'agente

Legge i prezzi dei lingotti sui siti in `config.toml`, calcola il costo totale (prezzo + spedizione) rispetto all'oro contenuto e guarda se l'oro è caro o scontato rispetto alla sua storia (media a 20 giorni, massimo a 52 settimane). **Non prevede il prezzo dell'oro** e non è una consulenza finanziaria.

| Verdetto | Significato |
|---|---|
| COMPRA | costo totale sotto soglia **e** oro non sopra la media a 20 giorni |
| ASPETTA | almeno una condizione non è rispettata (il report dice quale) |
| COMPRA (scadenza) | passata la data `buy_by`, accetta un costo fino a `hard_max` |
| DATI INSUFFICIENTI | nessun prezzo letto |

## Installazione

1. Carica i file in un repository (anche **privato**) e vai in Settings > Actions > General > Workflow permissions: **Read and write permissions**.
2. Crea un token: GitHub > Settings > Developer settings > Personal access tokens > Fine-grained tokens > Generate. Repository access: *Only select repositories* (solo questo). Permissions > Repository permissions > **Actions: Read and write**. Scadenza 90 giorni: segnati la data per rinnovarlo.
3. Nel servizio di cron esterno crea un job così:
   - URL: `https://api.github.com/repos/UTENTE/REPO/actions/workflows/chiusura_oro.yml/dispatches`
   - Metodo: **POST**
   - Intestazioni: `Authorization: Bearer IL_TUO_TOKEN`, `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`, `Content-Type: application/json`
   - Corpo: `{"ref":"main"}`
   - Orario: lun-ven alle **16:45 UTC** (le 17:45 in inverno e le 18:45 in estate; Borsa Italiana chiude alle 17:30). Se il servizio accetta il fuso Europe/Rome, usa le 17:45.
   - Risposta attesa: **204**. Attiva l'email in caso di errore.
4. Fai una prova dal servizio e controlla nel tab Actions che parta "chiusura-oro". Oppure avvialo a mano: Actions > chiusura-oro > Run workflow.
5. Adatta `config.toml`: soglie, taglio (5 o 10 g), rivenditori, ETC.

Il servizio deve poter inviare una POST con intestazioni e corpo. cron-job.org lo permette (ignora solo un User-Agent personalizzato, e GitHub ne riceve comunque uno). Per FreeCron controlla che offra queste opzioni.

**Sicurezza:** il token resta nel servizio esterno. Tienilo limitato a questo repository e al solo permesso Actions; se lo perdi, revocalo da GitHub.

## Pagine HTML (facoltative)

Settings > Pages > Deploy from a branch > main > cartella `/docs`. Con un account gratuito il repository deve essere pubblico. Le pagine leggono i JSON già salvati nel repository: il grafico va da 1 giorno a 10 anni con ETC a scelta; la pagina Agente mostra verdetto, offerte e storico.

## Da controllare al primo giro

- Se un rivenditore non si legge, ORO.md scrive "Non letti: ..." e il log dell'Action dà il motivo (di solito la pagina è cambiata: aggiorna `price_regex` o l'URL).
- La spedizione di Italpreziosi, Intercoins e Orovilla **non è verificata**: scrivi in `config.toml` il costo del checkout.
- Un ETC non letto: aggiungi `symbol = "XXXX.MI"` (simbolo di Yahoo Finance) nel suo blocco `[[etc]]`.
- Se i dati hanno più di 36 ore, ORO.md lo segnala con un avviso.
- Nei giorni festivi di borsa il job gira comunque: il report mostra l'ultima chiusura disponibile.

## Fonti e limiti

- Oro di riferimento: gold-api.com con cambio BCE. Storico e grafico: fixing LBMA PM in euro e Yahoo Finance (endpoint non ufficiale, quotazioni ritardate). A 1 giorno l'LBMA non ha dati intraday: si usa l'oro spot.
- Il parsing dei siti è fragile per natura. Il codice è stato collaudato solo offline (53 test, pagine in un browser simulato): il primo giro reale va controllato a mano.
- Telegram è facoltativo (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` e `--notify`) e non serve.
- Con qualunque acquisto conserva la **fattura**: senza, in Italia il 26% si applica all'intero incasso della vendita.
