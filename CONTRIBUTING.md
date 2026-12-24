# Contribuire a FantaF1 con Claude Code

Comandi, convenzioni e limiti del progetto sono in [CLAUDE.md](CLAUDE.md); qui c'è come usare i subagent.

## L'idea di base

Tu parli solo con la conversazione principale di Claude. È lei che lancia i quattro agent in
[.claude/agents/](.claude/agents/), e il flusso è già scritto in `CLAUDE.md`. Non devi chiamarli tu né ripetere
le loro istruzioni: il tuo lavoro è dare un buon punto di partenza e prendere le decisioni.

| Agent | Cosa fa | Modello |
|---|---|---|
| `django-dev` | Scrive codice in `fantaApp/` (modelli, servizi, view, template, JS) e i relativi test | come la conversazione |
| `airflow-dev` | Lavora su DAG e infrastruttura in `airflow/` | Sonnet |
| `test-runner` | Lancia i test e riporta solo quelli falliti. Non modifica nulla | Haiku |
| `code-reviewer` | Rivede il diff: punteggi, fantamilioni, casi limite, migrazioni. Non modifica nulla | Opus |

## 1. Prima richiesta: dai obiettivo e regole

Basta il numero della issue, se c'è, più quello che la issue non dice. Ad esempio:

> «Issue #420: il malus qualifica non deve applicarsi nei weekend sprint. Prima proponi un piano.»

I subagent **non vedono la conversazione**: sanno solo quello che la principale passa loro. Quindi metti in chat
ogni regola del regolamento che conta, con la sezione se la sai (es. «D.2»). Su un punto di regolamento non
specificato, `django-dev` non inventa: si ferma e lo scrive nei «Dubbi aperti».

## 2. Approva il piano

Claude analizza il problema, propone un piano e aspetta il tuo ok. È il momento di correggere i file da toccare,
i casi limite (sprint, penalità in griglia, sostituti, GP cancellati, saldo negativo) e le scelte di gioco. Quello
che decidi qui finisce nel prompt dell'agent: è il passo che conta di più.

## 3. Lascia girare la catena

Dopo il tuo ok, l'ordine è questo:

1. `django-dev` o `airflow-dev` implementa il piano;
2. `test-runner` lancia i test dell'area toccata, o tutta la suite se cambiano `models.py`, `rules.py` o `base.html`;
3. `code-reviewer` rivede il diff rispetto allo scopo della modifica;
4. i problemi trovati tornano allo stesso agent che ha implementato;
5. la conversazione principale aggiorna `[Unreleased]` nel `CHANGELOG.md`.

Ogni agent chiude con un riepilogo fisso in italiano. Leggi soprattutto **«Dubbi aperti»** e i problemi
CRITICO/ALTO della review: sono le cose che spettano a te.

## 4. Commit e PR restano a te

Nessun agent fa commit, push o merge. Claude te li chiede, e la PR va verso `develop`. Il deploy di prod non lo fa
mai Claude.

## Consigli pratici

- **Le modifiche piccole non hanno bisogno degli agent.** Per un testo o una classe CSS di' «fallo direttamente».
- **Puoi chiedere un agent per nome**, per esempio «fai girare code-reviewer sul branch» o «lancia test-runner su
  `services`».
- **Lancia gli agent in primo piano.** In background le richieste di permesso vengono rifiutate e l'agent si blocca.
- **Lavori in parallelo solo su file diversi**, ad esempio un DAG e una pagina.
- **I database sono protetti.** [.claude/settings.json](.claude/settings.json) blocca `migrate`, i comandi che
  scrivono dati, la lettura dei `.env` e le connessioni a Neon. Se un comando viene negato è voluto: non cercare di
  aggirarlo.
- **Le classi Tailwind nuove sono un caso a parte.** Se servono classi che non sono già in `main.css`, l'agent lo
  segnala: il CSS va ricompilato su Windows con `frontend/build.ps1`.

## Cosa ti serve

`.venv/` con le dipendenze installate e una repo partita da `develop`. Il branch dedicato alla issue lo crea Claude.
