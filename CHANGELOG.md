# Changelog

Tutte le modifiche rilevanti del progetto. Formato basato su [Keep a Changelog](https://keepachangelog.com/it/1.1.0/), versioni secondo [Semantic Versioning](https://semver.org/lang/it/).

## [Unreleased]

### Added
- Workflow GitHub `deploy.yml` con lo script `deploy/release.sh`: aggiorna dev sulla VM a ogni push su `develop`, rilascia prod su richiesta con approvazione, e controlla che sito e Airflow ripartano.

### Changed
- Claude Code: i comandi che scrivono sul database passano da vietati a «con conferma», da usare solo nella sessione dedicata con il sandbox spento; `migrate`, `rollback_event` e `flush` restano vietati.

## [1.0.0] - 2026-12-23

### Added
- Configurazione di Claude Code nella repo: `CLAUDE.md` con comandi, convenzioni e flusso di lavoro; subagent in `.claude/agents/` (`django-dev`, `airflow-dev`, `test-runner`, `code-reviewer`); `.claude/settings.json` con i permessi che bloccano i comandi che scrivono sul database, la lettura dei `.env`, commit e push senza conferma, e la sandbox, che rende illeggibili i `.env` e blocca le connessioni dirette al database.
- `FantaF1/test_settings.py` non dipende più dal `.env`: chiave fissa e niente redirect HTTPS, così i test passano anche senza `.env` leggibile.
- `set_seat` con un pilota sostituito cancella le scelte di qualifica fatte su di lui (singola, multipla e Sprint) nelle qualifiche non ancora iniziate; le altre e quelle dei Gran Premi cancellati restano. Il giocatore trova un avviso nella pagina del weekend e in «Prossimo weekend», con il link per rifare la scelta; l'avviso sparisce quando sceglie di nuovo (nella Sprint quando ha riempito tutti e tre gli slot) o al via della qualifica (`PlayerChoiceNotice`, migrazione 0061). Uno scambio di sedili tra due piloti va fatto con due spostamenti senza sostituito.

## [0.5.0] - 2026-12-17

### Removed
- Render: il sito gira sulla VM Oracle. Via `render.yaml` e la variabile `RENDER_EXTERNAL_HOSTNAME`; il dominio si imposta solo in `ALLOWED_HOSTS`.
- Dipendenza `fastf1`.

### Added
- Il sito può girare sulla VM accanto ad Airflow: `docker-compose.yaml` per l'app e `deploy/Caddyfile` per dominio e HTTPS. Comandi di rilascio nel README.
- Accesso e iscrizione al sito con Google (#363): «Continua con Google» su Accedi e Registrati. Chi è nuovo sceglie lo username in un passaggio finale, poi l'account nasce con email, nome e cognome di Google e senza password. Se l'email Google, verificata, è già di un account, Google viene collegato a quell'account. Chi è entrato con Google può impostare una password da Account → Sicurezza. Servono le variabili d'ambiente `GOOGLE_CLIENT_ID` e `GOOGLE_CLIENT_SECRET`: senza, il pulsante non compare.
- Ultima staccata (#341): una volta sola nella stagione una scelta può portare i fantamilioni sotto zero, fino a −30 (`MIN_CREDIT` in `rules.py`). Scatta quando si salva una scelta che porta sotto zero, anche di poco; se la si cambia prima della gara con una che resta sopra zero, l'ultima staccata torna disponibile. Dopo, si sceglie solo finché il saldo è sopra zero e mai sotto: a zero o sotto niente scelte, nemmeno gratuite. Il giocatore ricorda la gara della sua ultima staccata (`ChampionshipPlayer.last_outbrake_race`, migrazione 0059).
- Gran Premi cancellati (#161): un weekend con `deleted_at` è cancellato. A ogni giocatore della stagione si tolgono 85 fantamilioni per GP cancellato dai fantamilioni rimasti (sempre per intero, anche sotto zero: #341) e tornano se il GP viene recuperato; chi si iscrive dopo parte già dai fantamilioni ridotti. I numeri sono in `rules.py` (`STARTING_CREDIT`, `CANCELLED_GP_CREDIT`) e il campionato ricorda quante cancellazioni ha già applicato, quindi rilanciare non toglie due volte.
- Comando `apply_cancelled_gp_credits --season <anno> [--dry-run]`: allinea i fantamilioni ai GP cancellati, da lanciare dopo aver segnato o tolto una cancellazione dall'admin.
- Comando `sync_cancelled_weekends --season <anno> [--dry-run]`: legge da OpenF1 i meeting con `is_cancelled`, segna o recupera il weekend la cui gara cade nelle date del meeting e poi allinea i fantamilioni. I meeting senza un weekend nel calendario (per esempio un GP spostato) vengono solo segnalati.
- Airflow: DAG giornaliero `fantaf1_cancelled_weekends`, lancia `sync_cancelled_weekends` per la stagione in corso e riprova fino a 3 volte, a 3 ore di distanza, se OpenF1 è bloccato da una sessione live.
- Smoke test che apre ogni pagina del sito, da loggati e da anonimi; fallisce se si aggiunge una rotta senza coprirla.
- Pagina del gioco su `/game/`, aperta a tutti: chi ha già un account trova il link ai suoi campionati al posto delle schede di iscrizione e accesso. `/` la mostra ancora ai visitatori anonimi finché non arriva la home del sito.
- Classifica piloti F1 su `/standings/drivers/`, aperta a tutti: posizione, pilota, scuderia del weekend, vittorie e punti dopo l'ultimo round importato. Raggiungibile dalla home e dal footer.
- Home del sito su `/`, aperta a tutti: banner del gioco, prossimo Gran Premio con gli orari delle sessioni, programma della stagione (i weekend già corsi sono raccolti a parte), link alle classifiche F1 e spazio per le news. Chi ha fatto l'accesso non viene più rimandato ai suoi campionati.
- Area account su `/account/` (voce «Account» nel menu utente): panoramica con username, email, data di iscrizione e link ai propri campionati. Menu laterale su desktop, in alto su mobile.
- Account → Dati personali: si cambiano username, nome e cognome (facoltativi); i nomi giocatore già scelti nei campionati restano gli stessi. L'email si vede ma per ora non si cambia.
- Account → Sicurezza: cambio password con la password attuale, regole visibili e testi in italiano; dopo il cambio si resta collegati.
- Scheda Disiscrizione del campionato, per i giocatori che non sono manager: avvisa che si perdono scelte, risultati e fantamilioni e che non ci si potrà reiscrivere; si conferma con «Sei sicuro?» e scrivendo il nome del campionato, che il server ricontrolla. I manager non possono disiscriversi.
- Scheda Gestione del campionato, visibile solo ai manager: i giocatori iscritti divisi per lega. Un manager può nominare manager un altro giocatore del campionato o togliergli il ruolo, anche a sé stesso; il campionato resta sempre con almeno un manager. Tutti i manager hanno gli stessi poteri.

### Changed
- Pagina privacy: sito e database sono nell'Unione europea (Oracle Cloud a Milano, Neon a Francoforte) e i log durano al massimo 30 giorni (#318).
- `airflow/.env` non finisce più dentro le immagini Docker: `.dockerignore` esclude i `.env` di tutte le cartelle.
- Test divisi per area in `fantaApp/tests/` (servizi, sito, account, campionato, weekend), così si lancia solo quella toccata: comandi nel README. `manage.py test` usa SQLite in memoria (`FantaF1/test_settings.py`) e non più il database di `.env`; la suite completa passa da circa 60 a 5 secondi.
- Utente più snello (#363, migrazione 0060): al posto di `user_type` si usano `is_staff`/`is_superuser` di Django più un nuovo `is_premium`. Tolti i campi doppi o mai usati (`active`, `created_at`, `modified_at`, `deleted_at`, `birthday`) e il manager personalizzato. La migrazione riporta ruoli e disattivazioni sui nuovi campi e all'indietro li ricostruisce.
- Chi non può più scegliere le gare (#342), cioè dopo l'ultima staccata a zero fantamilioni o sotto, oppure sotto −30: in Gioca (Prossimo weekend e pagina del weekend) «Scegli» è spento, con il motivo e il promemoria che le qualifiche si possono ancora scegliere, e quelle gare non contano tra le scelte da fare. Nelle pagine di scelta della Sprint e del GP griglia e «Salva» sono spenti, con lo stesso avviso. Classifiche generale, di lega e sprint e riquadro dei fantamilioni (Gioca, Le mie scelte) mostrano il badge «Ultima staccata usata»; finché non è usata, il riquadro mostra «Ultima staccata: disponibile».
- Risultati qualifica e Qualifiche Sprint: quando c'è la griglia di partenza la classifica segue la griglia (del GP o della Sprint), penalità incluse, perché è quella che conta nel gioco. La posizione in qualifica resta in una colonna a parte, con un segno per chi è stato penalizzato.
- Penalità per scelta mancata del Gran Premio (#154) e della qualifica (#153): si pagano per intero anche sotto zero e non fanno scattare l'ultima staccata (#341).
- GP cancellati (#161): il DAG e `process_pending_events` non elaborano i loro eventi, le scelte già fatte restano ma non prenotano fantamilioni, «Budget/gara» e «Proiezione» contano solo le gare che si corrono e le scadenze di iscrizione partono dal primo GP che si corre. Calendario, Prossimo weekend e Le mie scelte non li mostrano più e la loro pagina del weekend risponde 404.
- Regolamento, domande frequenti, pagina del gioco e pagina di iscrizione leggono i fantamilioni iniziali da `rules.py`; la pagina di iscrizione mostra quelli del campionato, già ridotti dalle cancellazioni (#161).
- Classifica qualifiche: a parità di punti qualifica valgono gli spareggi della classifica generale (meno sucate, più magate, più fantamilioni rimasti, ordine di iscrizione), perché il regolamento non ne prevede. Legenda aggiornata: i punti seguono la griglia di partenza del GP (#169).
- Classifica Sprint: a parità di punti decidono, in ordine, più scelte nelle Sprint, più scelte nelle Qualifiche Sprint, più bonus delle Qualifiche Sprint, meno fantamilioni spesi nelle Sprint, più fantamilioni rimasti e l'ordine di iscrizione (regolamento D.3); contano solo gli eventi già iniziati. Colonne «Scelte» (Sprint, Qualifiche Sprint) e «Rimasti», voce «A parità di punti» nella legenda (#169).
- Classifica generale e di lega: a parità di punti decidono, in ordine, più punti qualifica, meno sucate, più magate, più fantamilioni rimasti e l'ordine di iscrizione (regolamento E.2). Nuova colonna «Qualifica ∂» e voce «A parità di punti» nella legenda (#168).
- Punti qualifica (∂) salvati per giocatore e qualifica quando si importa la griglia di partenza del GP (regular e multichoice); la scelta mancata vale 0 ∂. La classifica qualifiche li legge con una sola query invece di ricalcolarli a ogni apertura, e `rollback_event` sulla qualifica li cancella (#166).
- I punti qualifica seguono la griglia di partenza del GP (penalità incluse), come sconto, malus e moltiplicatore, non più la classifica della qualifica: risultati della qualifica, scelte di tutti, riepilogo del weekend, regolamento e domande frequenti (#166).
- Qualifica del sabato non scelta: il malus (30 FM) si scala dai fantamilioni subito dopo la qualifica, come addebito a parte, anche se poi non si sceglie il Gran Premio; il pupillo e gli sconti non lo riducono e la penalità per GP non scelto non lo somma di nuovo. Nella scelta del GP compare una riga «Penalità qualifica non scelta», solo informativa. Le penalità non portano mai sotto zero e chi ha finito i fantamilioni non perde punti per le scelte mancate (#153).
- Valori del regolamento 2026: costi della Sprint P4–P8 a 35/30/25/20/15 FM, sconto del multichoice Q2 a 30 FM, malus della qualifica regular in P19 a +15 FM (#164). Qualifiche Sprint con le fasce delle 22 auto: SQ1 indovinato dalla 17ª posizione, SQ2 tra l'11ª e la 16ª, SQ3 tra la 6ª e la 10ª (#257).
- Pupillo (regolamento D.2): la parte dello sconto che supera il costo del pupillo si toglie dal costo dell'altro pilota, senza mai scendere sotto 0; il malus della qualifica si aggiunge dopo e non viene ridotto. Il riepilogo della scelta del GP mostra lo sconto davvero applicato (#165).
- I miei campionati: un campionato in cui giochi e che gestisci compare una volta sola, con il badge Manager; «Campionati che gestisci» elenca quelli in cui non giochi, con il numero di leghe e di giocatori (prima compariva «1 legha»). La pagina fa lo stesso numero di query qualunque sia il numero di campionati.
- Aprendo un campionato chi gioca va su Gioca → Prossimo weekend, un manager che non gioca sulla scheda Gestione, gli altri sulla classifica generale. Le schede sono Gioca · Classifiche · Info · Gestione (solo per i manager); la scheda Classifiche apre la classifica della propria lega, o la generale per chi non gioca. «Prossimo weekend» è su `/championships/<id>/play/` e la scheda Gioca mostra quante scelte restano da fare nel prossimo weekend.
- Pagine del weekend (dettaglio, scelte e risultati): in cima un percorso cliccabile al posto del link indietro. Dal calendario è campionato › Calendario gare › weekend › sessione; da Prossimo weekend è campionato › Prossimo weekend › sessione, per tornare lì direttamente (anche dopo aver salvato o passando dalla pagina del weekend). Su mobile il percorso va a capo, senza scroll orizzontale.
- Risultati del Grand Prix e della Sprint con la griglia di partenza: durante la gara si vede la griglia con i propri piloti (e nel GP il pupillo); con i risultati la pagina ha due schede, «Ordine d'arrivo» e «Griglia di partenza», per controllare da quale griglia e a quali costi si è scelto.
- Scelta della Sprint con la stessa griglia di partenza del GP: per ogni pilota la scuderia e il solo costo; un clic su un altro pilota sostituisce la scelta. Il riepilogo ora sottrae lo sconto della Sprint Qualifying, come fa il calcolo vero (prima il «Costo totale» mostrava il prezzo pieno), e lo mostra su una riga.
- Scelta del GP con la griglia di partenza al posto della tabella: una casella per pilota nell'ordine della griglia ufficiale (due colonne sfalsate su desktop, una su mobile), con la card del pilota, i costi griglia e classifica e il totale in FM. La casella si sceglie con un clic e si toglie col secondo; il pilota scelto ha un bordo fisso (bianco nel tema scuro, quasi nero nel chiaro), con 2 piloti scelti le altre caselle si spengono e compare la stellina per indicare il pupillo. I piloti fuori budget sono spenti.
- Prossimo weekend: anche le sessioni già iniziate, con il pulsante «Risultati»; la scelta di GP e Sprint resta spenta finché non c'è la griglia, con il motivo scritto. Sotto ogni sessione quanti hanno già scelto nella propria lega e nel campionato (solo numeri, mai nomi).
- Scelte della qualifica del sabato (weekend regular e sprint) e delle Qualifiche Sprint: dal via portano ai risultati della sessione, senza più la pagina in sola lettura (#188). Nei weekend sprint, accanto al titolo, il pulsante «Risultati Sprint», ombreggiato finché la Sprint non ha risultati.
- Scelte del GP e della Sprint: si aprono solo quando si può scegliere. Senza griglia rimandano alla pagina del weekend, dal via portano ai risultati della gara. Nel GP, accanto al titolo c'è il pulsante «Risultati qualifica», ombreggiato finché la classifica non è pubblicata. Nuovo stile unico per le azioni non ancora disponibili.
- Risultati della qualifica dei weekend sprint (quella a slot), sulla stessa pagina: i propri piloti per slot e i livelli Q1, Q2 e Top 3 con ✓ o ✗, a cascata, due volte: sulla classifica della qualifica (con i punti qualifica) e sulla griglia del GP (con lo sconto e il moltiplicatore sul GP).
- Risultati della qualifica del sabato (weekend regular), nuova pagina del campionato: classifica ufficiale con i tempi Q1, Q2 e Q3 e il proprio pronostico (posizione, punti qualifica e, con la griglia del GP, sconto o malus e moltiplicatore sul GP). Si apre dal via: «Qualifica in corso» per 2 ore, poi «Risultati non ancora pubblicati» finché la classifica non viene importata.
- Risultati del Grand Prix e della Sprint: la pagina si apre dal via della gara e mostra subito la propria scelta. Dice «Gara in corso» per 3 ore dal via nel GP e per 2 nella Sprint, poi «Risultati non ancora pubblicati» finché i risultati non vengono importati, poi la classifica come prima. Prima del via rimanda alla pagina del weekend.
- «Crea campionato» si apre in un pop-up sopra I miei campionati; se il form ha errori la pagina si ricarica col pop-up aperto. Senza JavaScript resta la pagina a parte. Con un nome già usato nell'anno compare un solo messaggio d'errore, in italiano (prima ne comparivano due).
- Testo più grande e una scala tipografica comune: testo normale a 16px, pulsanti, menu, schede e campi dei form a 16px, note e dati secondari a 14px; titoli di pagina, di card e di sezione con le stesse misure in tutto il sito. Su mobile le pagine Info e Calendario non scorrono più in orizzontale.
- Colore ed etichetta della scuderia di ogni pilota sono quelli del weekend (roster `WeekendParticipant`), non quelli di inizio stagione: chi cambia sedile a stagione in corso ha il colore giusto nelle pagine di scelta, nei risultati e in Le mie scelte. Il limite di scelte per scuderia della qualifica non cambia.
- Indirizzi delle pagine in inglese (`/championships/…`, `…/standings/…`, `…/weekends/…`, `/auth/register/`); i nomi delle URL non cambiano. I vecchi indirizzi della lista campionati, della pagina di un campionato e dei link d'invito rimandano ai nuovi.
- Header e footer uguali su tutto il sito. Nell'header solo il logo, che porta alla home, il tema e Accedi/Registrati oppure il menu utente (Account, I miei campionati, Esci), anche su mobile; Classifiche F1 e Il gioco sono nella home e nel footer. Menu accessibile da tastiera e screen reader (Escape chiude, `aria-expanded`), messaggi annunciati agli screen reader.
- Pagine di accesso e iscrizione rifatte: testi in italiano, regole della password visibili prima di inviare il form. Dopo l'iscrizione si entra subito e si va ai propri campionati (o all'invito da cui si arrivava), senza ripassare dal login.
- Risultati di qualifiche, sprint e gare presi da OpenF1 invece che da Jolpica (e da FastF1 per le qualifiche sprint). OpenF1 li pubblica circa 30 minuti dopo la fine della sessione; Jolpica resta per anagrafiche, calendario e classifica piloti. I piloti si riconoscono dal numero di gara. I non classificati vanno in fondo all'ordine di arrivo, come faceva Jolpica.
- `RaceResult.starting_grid` viene dalla griglia ufficiale già importata da `insert_starting_grid`.
- Airflow: l'attesa dei risultati scende da 36 a 6 ore.

### Added
- Airflow: DAG `fantaf1_pair_events`, elabora una coppia qualifica + gara dello stesso tipo per run. Attende l'`eligible_after` di ogni evento con un sensore deferrable (`DateTimeSensorAsync`), poi controlla ogni 15 minuti, per al massimo 36 ore, se i risultati sono pubblicati. A fine coppia lancia da solo la run successiva; la prima va avviata a mano.
- Comando `next_pair_events`: restituisce la prima coppia qualifica + gara con eventi non ancora processati, errori compresi, anche se l'evento è nel futuro.
- Airflow: servizio `airflow-triggerer` nel `docker-compose.yaml`, necessario per i sensori deferrable.

### Changed
- `mark()` non trasforma più l'attesa in errore dopo un numero massimo di tentativi: il limite è il timeout del sensore e `attempts` è solo un contatore.
- `process_pending_events` spostato in `commands/manual/`: non è più eseguibile con `manage.py`.

### Removed
- DAG `fantaf1_qualifying` e `fantaf1_race` (polling ogni 15 minuti) e comando `next_pending_event`.
- Costante `MAX_WAITING_ATTEMPTS`.

### Fixed
- Sprint: il bonus delle Qualifiche Sprint ora è a cascata, come da regolamento: SQ2 conta solo con SQ1 indovinato, SQ3 solo con SQ1 e SQ2. Prima bastava SQ3 per avere il bonus massimo. I punti delle Sprint già calcolate e i fantamilioni già scalati non cambiano da soli.
- Sprint: chi non fa nessun pronostico per le Qualifiche Sprint non riceve più lo sconto di 10 fantamilioni, riservato a chi sceglie ma sbaglia SQ1, come da regolamento. I fantamilioni già scalati non cambiano; una scelta già salvata prende il costo giusto se la si salva di nuovo.
- Crea campionato: il campionato nasce nella stagione giusta. Quando è partito l'ultimo Gran Premio dell'anno (quelli cancellati non contano) la stagione è quella dell'anno dopo. La decide il server a ogni richiesta, non più all'avvio né dal form, che ora la mostra (#394).
- Iscrizione: le regole della password (lunghezza minima, password comuni, solo numeri, troppo simile ai dati dell'account) vengono applicate davvero; prima erano solo configurate.
- Accesso: un solo messaggio per utente inesistente e password errata, così la pagina non rivela quali account esistono.
- `insert_quali_result`: la qualifica sprint viene importata solo da FastF1, senza richiedere la qualifica regular su Jolpica; se i risultati sprint non sono ancora disponibili il comando restituisce il codice 3.
- `MAX_WAITING_ATTEMPTS` portato da 10 a 32.
- Pagine dei risultati gara: chi non ha effettuato l'accesso viene mandato al login invece di ricevere un errore 500.
- Pagine del weekend per chi non è iscritto al campionato (es. un manager che non gioca): le pagine di scelta rimandano al weekend con un messaggio invece di dare un errore 500, i risultati mostrano solo la classifica ufficiale e i pulsanti «Scegli» sono nascosti.
- Classifiche: sucate e magate contano anche il valore limite, come da regolamento (sucata 5 punti o meno, magata 43 punti o più). Prima una gara da 5 punti non era una sucata e una da 43 non era una magata.
- Date, orari, conti alla rovescia ed errori dei form in italiano e in ora italiana su tutte le pagine (prima in inglese e in UTC).
- Build del CSS: Tailwind legge solo template e JS, quindi `main.css` è lo stesso da qualunque cartella si lanci la build (prima, dalla radice del repo, entravano classi inutili prese dai file Python e Markdown).
- Una qualifica in errore non blocca più in silenzio le gare successive: la dipendenza qualifica → gara è un arco del DAG e un fallimento è visibile in Airflow.

## [0.4.1] - 2026-10-12

### Added
- Comando per ricalcolare i costi delle scelte gara esistenti in base alla griglia di partenza.

### Changed
- Calcolo dei costi Sprint e Grand Prix aggiornato per applicare le soglie delle posizioni in griglia e dei passaggi Q1/Q2.
- Dashboard e informazioni del campionato chiariscono l'impatto della qualifica e della posizione in griglia.

## [0.4.0] - 2026-10-04

### Added
- Modello `RaceStartingGrid`: griglia di partenza ufficiale di ogni gara (penalità incluse), modificabile dall'admin per correggere a mano le penalità tardive.
- Sorgente `openF1Source` e comando `insert_starting_grid` per importare la griglia da OpenF1 (`/v1/starting_grid`).
- Airflow: il DAG `fantaf1_qualifying` importa la griglia dopo i risultati di qualifica; l'evento passa a `processed` solo quando anche la griglia è disponibile.
- Comando interattivo `set_seat`: sposta un pilota in un altro team dal round indicato in poi, con l'eventuale pilota sostituito (`WeekendParticipant`).
- Airflow: secondo stack `dev` sulla stessa VM, configurabile da `.env` (`COMPOSE_PROJECT_NAME`, `AIRFLOW_PORT`, `IMAGE_TAG`).

### Changed
- Il costo dei piloti per Sprint e Grand Prix si calcola dalla griglia di partenza ufficiale invece che dalla posizione in qualifica.
- Airflow: rimossi i `container_name` fissi dal `docker-compose.yaml` per permettere più stack in parallelo.

### Fixed
- I piloti senza risultato in qualifica ma presenti in griglia ora sono selezionabili.
- Griglia OpenF1 non ancora pubblicata (404) o API bloccata durante una sessione live (401): l'evento resta in attesa e viene ritentato invece di andare in errore.

## [0.3.1] - 2026-09-23

### Added
- `WeekendParticipant`: roster dei piloti per ogni weekend, con sincronizzazione a inizio stagione (`sync_weekend_participants`).
- Limite di scelta per scuderia nella qualifica regular.
- Comando `import_drivers` per importare i piloti di una stagione.
- Airflow: DAG `fantaf1_qualifying` e `fantaf1_race` per elaborare automaticamente qualifiche e gare (risultati, consolidamento crediti, punteggi), con scheduling solo nei giorni di gara.
- Comandi `next_pending_event`, `mark_event`, `process_pending_events`, `rollback_event`.
- Deploy di Airflow sulla VM Oracle.
- Restyling completo del frontend (design system Tailwind, tema chiaro/scuro, pagine di scelta piloti e risultati).
- Campionati gestiti visibili nella dashboard utente.

### Changed
- Sorgenti dati (`jolpicaSource`, `fastf1Source`) spostate in `services/sources`; logica dei piloti spostata in `services/drivers.py`.

### Fixed
- Errore corretto quando i risultati di qualifica/gara non sono ancora disponibili.
- `qualifying_ready` restituisce true solo se la qualifica collegata è `PROCESSED`.
- Nome della variabile d'ambiente della secret key e configurazione di `airflow-init`.

### Removed
- Rimossi dal repository file generati: `db.sqlite3`, cache di graphify, `__pycache__`, `.DS_Store`.

## [0.3.0] - 2026-08-20

### Added
- Modello `EventProcessingStatus`, inizializzato da `import_start_season`.
- `point_modifier` su `PlayerRaceResult`, usato nel calcolo del punteggio (bonus sprint).

## [0.2.1] - 2026-08-13

### Added
- Bonus sulla scelta della sprint qualifying.

## [0.2] - 2026-07-31

### Changed
- Migrazione a PostgreSQL (Neon) e deploy su Render con Docker.

## [0.1] - 2026-07-30

### Added
- Prima versione funzionante con le funzionalità base.

[Unreleased]: https://github.com/TheGabro/FantaF1/compare/v1.0.0...develop
[1.0.0]: https://github.com/TheGabro/FantaF1/compare/v0.5.0...v1.0.0
[0.5.0]: https://github.com/TheGabro/FantaF1/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/TheGabro/FantaF1/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/TheGabro/FantaF1/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/TheGabro/FantaF1/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/TheGabro/FantaF1/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/TheGabro/FantaF1/compare/v0.2...v0.2.1
[0.2]: https://github.com/TheGabro/FantaF1/compare/v0.1...v0.2
[0.1]: https://github.com/TheGabro/FantaF1/releases/tag/v0.1
