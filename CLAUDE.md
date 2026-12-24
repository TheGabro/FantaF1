# FantaF1 – istruzioni per Claude Code

Fantasy game di Formula 1: Django 4.2 (`fantaApp`, progetto `FantaF1`), Python 3.14 in `.venv/`, Airflow 3.3.1 in
`airflow/`, Tailwind v4 in `frontend/`. Database: Neon Postgres (prod e dev) via `DATABASE_URL`, SQLite in locale.
Sito e Airflow girano sulla VM Oracle (vedi README).

## Comandi (dalla radice, senza `cd`)

| Cosa | Comando |
|---|---|
| Test di un'area | `.venv/bin/python manage.py test fantaApp.tests.<area> --settings=FantaF1.test_settings` (`services`, `site`, `account`, `championship`, `weekend`) |
| Tutti i test | `.venv/bin/python manage.py test --settings=FantaF1.test_settings` |
| Lint | `.venv/bin/ruff check <file toccati>` (nessuna config, 395 segnalazioni storiche: non aggiungerne) |
| Nuova migrazione | `.venv/bin/python manage.py makemigrations fantaApp --settings=FantaF1.test_settings` |
| Migrazioni mancanti? | `.venv/bin/python manage.py makemigrations --check --dry-run --settings=FantaF1.test_settings` |
| Server locale | `.venv/bin/python manage.py runserver 8137 --settings=dev_settings` (copia SQLite `frontend/dev_db.sqlite3`) |
| DAG Airflow | `.venv/bin/ruff check airflow/dags` e `.venv/bin/python -m py_compile airflow/dags/<file>.py` |

Mentre si lavora si lancia l'area toccata; tutta la suite se cambiano `models.py`, `rules.py` o `base.html`, e
sempre una volta prima della PR. Il CSS Tailwind (`frontend/build.ps1`) si compila solo su Windows.

**Database:** senza `--settings` ogni `manage.py` legge il `DATABASE_URL` del `.env`, cioè Neon. Solo
`FantaF1.test_settings` (SQLite in memoria) e `dev_settings` (copia locale) sono sicuri.

## Convenzioni

- Codice, commenti, docstring, errori interni e PR in inglese; CHANGELOG e testi per i giocatori in italiano
  (dando del tu). Glossario: fantamilioni/FM (mai «crediti»), manager, scheda, Gran Premio; niente `pluralize`.
- Costanti del regolamento solo in `fantaApp/services/rules.py`; docstring con sezione e issue, es. «(D.2, #165)».
- Logica di gioco in `fantaApp/services/`; sorgenti dati in `services/sources/` (Jolpica: calendario, piloti,
  classifiche; OpenF1: griglia, risultati, GP cancellati).
- Comandi chiamati da Airflow: codice di uscita 0 ok, 3 dato non ancora pubblicato (evento in attesa), 99 niente
  da fare; devono poter girare due volte senza effetti doppi. Fantamilioni dentro `transaction.atomic` +
  `select_for_update`.
- DAG: `fantaf1_pair_events` (catena qualifica → gara, si rilancia da solo) e `fantaf1_cancelled_weekends` (`@daily`).
- View: un modulo per pagina in `fantaApp/views/<sezione>/`; URL inglesi con trattini, si usano solo i `name=`.
  Ogni pagina nuova va in `PageSmokeTests`. JS vanilla in `static/fantaApp/js/`, niente `<script>` nei template,
  classi CSS mai costruite in Python.
- Commit conventional (`feat:`, `fix:`, `test:`, `chore:`, `docs:`), un branch per issue, PR verso `develop`.

## Flusso di lavoro con i subagent (`.claude/agents/`)

1. La conversazione principale analizza e propone un piano, poi aspetta l'ok dell'utente.
2. Delega l'implementazione all'agent giusto (`django-dev` per `fantaApp/`, template e frontend; `airflow-dev` per
   `airflow/`) con tutto il contesto: i subagent non vedono la conversazione. Nel prompt: obiettivo, regole del
   regolamento coinvolte, file da toccare, casi limite, decisioni già prese con l'utente.
3. Poi `test-runner` (sulle aree toccate) e `code-reviewer` (sul diff, con lo scopo della modifica).
4. Le correzioni tornano all'agent che ha implementato, con i problemi riportati da test e review.
5. La conversazione principale aggiorna `[Unreleased]` in `CHANGELOG.md`.

Il workflow GitHub `deploy.yml` aggiorna dev sulla VM a ogni push su `develop`; prod lo avvia l'utente: Claude non fa deploy.
In parallelo solo task che non toccano gli stessi file. Le modifiche piccole si fanno direttamente, senza subagent.
Gli agent si lanciano in primo piano: in background le richieste di permesso vengono rifiutate.

## Limiti (valgono per tutti, agent compresi)

- Si parte sempre da `develop`, su un branch dedicato.
- Niente commit, push, merge o deploy senza conferma dell'utente.
- Niente `migrate`, `rollback_event` o `flush` su Neon: le migrazioni le applica il deploy. Niente Airflow o
  `docker compose` in locale.
- Scritture su Neon (comandi `manage.py` che scrivono, `shell -c`, `psql`) solo nella sessione per il database,
  lanciata dall'utente con `claude --settings '{"sandbox":{"enabled":false}}' --permission-mode default`: un comando
  per volta, ognuno confermato dall'utente. Il `.env` locale punta al Neon **dev**; prod solo se l'utente lo chiede
  esplicitamente, e prima l'utente crea un branch di backup su Neon.
- Non leggere né stampare il contenuto dei file `.env`.

`.claude/settings.json` fa rispettare questi limiti: `deny` sui comandi irreversibili e sui `.env`, `ask` sui comandi
che scrivono sul database e su commit/push/PR/ssh, e sandbox: nelle sessioni normali i `.env` sono illeggibili anche
dai comandi Bash e le connessioni dirette (come quella Postgres verso Neon) sono bloccate; passa solo HTTP(S) dal
proxy, GitHub e PyPI senza domande.
`FantaF1/test_settings.py` non dipende dal `.env`, quindi i test girano anche dentro la sandbox.
