# Oro: agente, grafico e report Markdown

Ogni giorno, dopo la chiusura della borsa, un cron esterno avvia il workflow **chiusura-oro**. Il workflow legge LBMA, ETC e rivenditori e salva i risultati nel repository:

- **`ORO.md`**: l'ultimo aggiornamento, leggibile su GitHub anche da telefono e in un repository privato. Contiene il verdetto dell'agente con i motivi, la classifica dei rivenditori per costo totale, il confronto LBMA contro ETC per periodo (1 giorno, 1/3 mesi, 1/5/10 anni, con lo scarto in punti) gli ultimi 15 giorni e, per i lingotti da 10 g e 20 g, il confronto Orovilla contro Italpreziosi (prezzo, premio sull'oro, differenza e ultimi giorni registrati).
- **`grafici/ultime-2-settimane.svg`** e **`grafici/ultimi-5-anni.svg`**: i due grafici, incorporati in `ORO.md` (oro e lingotti in euro al grammo, così stanno sulla stessa scala; il premio del rivenditore è la distanza dalla linea dell'oro). Sono immagini SVG: GitHub le mostra anche da telefono. Se hai ancora `grafici/ultima-settimana.svg` della versione precedente, cancellalo: non serve più.
- **`storico/AAAA-MM.md`**: una riga al giorno (oro, verdetto, miglior offerta). Rilanciare lo stesso giorno aggiorna la riga.
- **`docs/data/*.json`**: dati per le pagine HTML facoltative `docs/index.html` (grafico LBMA contro ETC), `docs/agente.html` (agente) e `docs/lingotti.html` (lingotti 10 g e 20 g).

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

## Lingotti 10 g e 20 g: Orovilla contro Italpreziosi

L'agente legge ogni giorno **tutti** i rivenditori in `config.toml`, di ogni taglio, e li registra in `data/quotes.csv`. Per Orovilla legge i lingotti LBMA (Chimet) da 10 g e 20 g dalla pagina `https://www.orovilla.com/lingotti-oro-lbma.htm`; per Italpreziosi i lingotti da 10 g e 20 g. La pagina `docs/lingotti.html` mostra, a scelta 10 g o 20 g e per **1 settimana** o **5 anni**:

- il valore dell'oro contenuto (serie dell'oro in euro per quel peso, con la fonte indicata nel nome; nelle 2 settimane anche l'oro spot letto dall'agente);
- il prezzo di listino dei rivenditori, spedizione esclusa; la distanza dall'oro è il loro premio;
- la tabella dell'ultimo prezzo letto, con premio sull'oro e differenza Orovilla contro Italpreziosi.

**Limite da conoscere:** i prezzi passati dei rivenditori non esistono da nessuna parte. Le loro linee partono dal primo giorno in cui l'agente li registra, quindi nel grafico a 5 anni solo l'oro ha cinque anni di storia. Per una settimana più fitta fai partire il cron più volte al giorno (ogni lettura è un punto).

## Costi di spedizione e di rivendita

Per ogni rivenditore l'agente calcola quanto spendi davvero e quanto recuperi se rivendi subito. Nelle tabelle di `ORO.md`:

- **Totale** = prezzo + spedizione. **Sped.** mostra la spedizione; **?** vuol dire non verificata (non è nel totale).
- **Riacq. netto** = riacquisto del rivenditore meno i costi per rivendere (corriere di ritiro, spedizione di ritorno).
- **Perdita** = (totale pagato − riacquisto netto) in % del totale. **~** davanti a un valore = stima: il sito non pubblica il riacquisto.

In `config.toml`, per ogni `[[dealers]]`:

| Campo | Significato |
|---|---|
| `shipping_flat`, `shipping_free_above` | spedizione fissa, gratis oltre una soglia |
| `shipping_tiers = [[3000, 60.0]]` | scaglioni: da 3.000 € di prezzo la spedizione costa 60 € |
| `sell_cost`, `sell_cost_estimated` | costo fisso per rivendere; `true` se è una stima |
| `buyback_url`, `buyback_regex` | pagina del sito con il prezzo di riacquisto del lingotto (gruppo 1 = euro) |
| `buyback_per_gram_regex` | come sopra ma il sito dà un prezzo al grammo |
| `buyback_discount_pct` | stima di ripiego: riacquisto = oro − X%, usata solo se la pagina non si legge |
| `note` | frase mostrata sotto la tabella (condizioni del rivenditore) |

Valori letti dai siti a fine dicembre 2026: **Italpreziosi** spedizione circa 18 € sotto i 3.000 € e circa 60 € sopra, riacquisto pubblicato (spot meno 3,2%, uguale per ogni taglio), ritiro con corriere 60 € fino a 1 kg (zero se consegni tu); **Orovilla** riacquisto pubblicato (107,41 €/g il 24/12, spot meno circa il 2,4%), si rivende solo di persona a Milano o Pero, spedizione non pubblicata; **StoneX** spedizione 29,90 € (gratis da 5.000 €), riacquisto sulla pagina del prodotto, spedizione di ritorno a carico tuo e non pubblicata (stimata come l'andata). Se un rivenditore cambia le condizioni, aggiorna `config.toml`.

## Pagine HTML (facoltative)

Settings > Pages > Deploy from a branch > main > cartella `/docs`. Con un account gratuito il repository deve essere pubblico. Le pagine leggono i JSON già salvati nel repository: il grafico va da 1 giorno a 10 anni con ETC a scelta; la pagina Agente mostra verdetto, offerte e storico.

## Da controllare al primo giro

- Se un rivenditore non si legge, ORO.md scrive "Non letti: ..." e il log dell'Action dà il motivo (di solito la pagina è cambiata: aggiorna `price_regex` o l'URL).
- La spedizione di Italpreziosi, Intercoins e Orovilla **non è verificata**: scrivi in `config.toml` il costo del checkout. L'indirizzo del lingotto Italpreziosi da 20 g è da verificare.
- Un ETC non letto: aggiungi `symbol = "XXXX.MI"` (simbolo di Yahoo Finance) nel suo blocco `[[etc]]`.
- Se i dati hanno più di 36 ore, ORO.md lo segnala con un avviso.
- Se nei grafici manca la linea dell'oro e ORO.md scrive "Motivo dell'ultimo tentativo di lettura", nessuna fonte dello storico ha risposto dal server di GitHub. Il motivo di ogni fonte (LBMA, Yahoo, Stooq, DBnomics) è nella stessa riga: guardala, oppure apri il log dello step "Dati LBMA ed ETC" nell'Action. L'elenco dei siti non letti mostra ora anche l'errore (per esempio 403 = il sito blocca i server di GitHub).
- Grafico a 2 settimane: ha un punto per ogni lettura dell'agente. Con un solo giro vedi solo puntini; con più giri al giorno diventa una linea.
- Nei giorni festivi di borsa il job gira comunque: il report mostra l'ultima chiusura disponibile.

## Fonti e limiti

- Oro di riferimento: gold-api.com con cambio BCE. Storico dell'oro: la prima fonte che risponde tra fixing LBMA PM in euro, Yahoo Finance (future sull'oro diviso il cambio euro/dollaro), Stooq e DBnomics; il nome della serie dice quale è stata usata. Dai server di GitHub il fixing LBMA risponde 403, quindi di norma si usa il future di Yahoo (prezzo vicino allo spot, ma non identico al fixing). Gli ETC vengono da Yahoo (endpoint non ufficiale, quotazioni ritardate). A 1 giorno l'LBMA non ha dati intraday: si usa l'oro spot.
- I prezzi LBMA sono soggetti a licenza di ICE Benchmark Administration per uso e ridistribuzione dei dati storici. Per uso personale in un repository **privato** il rischio è basso; pubblicare lo storico in un repository pubblico o su Pages è una ridistribuzione.
- Il parsing dei siti è fragile per natura. Il codice è stato collaudato solo offline (100 test, pagine in un browser simulato, grafici SVG controllati a vista): il primo giro reale va controllato a mano.
- Telegram è facoltativo (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` e `--notify`) e non serve.
- Con qualunque acquisto conserva la **fattura**: senza, in Italia il 26% si applica all'intero incasso della vendita.
