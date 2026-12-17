# FantaF1
An app for a Fanta F1 game

## Test

I test sono divisi per area in `fantaApp/tests/`: `services` (regole, costi, punteggi), `site`, `account`,
`championship` e `weekend`. Mentre si lavora basta l'area toccata; la suite completa si lancia una volta prima della PR.

```bash
python manage.py test fantaApp.tests.weekend                  # un'area
python manage.py test fantaApp.tests.championship.test_join   # un file
python manage.py test -k sprint                               # per nome
python manage.py test                                         # tutto
```

Se si toccano `models.py`, `rules.py` o `base.html`, usati da tutte le aree, conviene lanciare tutto.

`manage.py test` usa da solo `FantaF1/test_settings.py`: SQLite in memoria, mai il database di `.env`. SQLite ignora
`select_for_update`, quindi i blocchi tra richieste contemporanee non sono coperti dai test.
